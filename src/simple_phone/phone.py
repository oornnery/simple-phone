"""AsyncPhone (the implementation) and Phone (the same API, synchronous).

    async with AsyncPhone(server="pbx", user="1001", password="...") as phone:
        async with phone.call("1002") as call:          # answered, or CallFailed
            await call.dtmf("1234#")

    with Phone(server="pbx", user="1001", password="...") as phone:   # no await
        with phone.call("1002") as call:
            call.dtmf("1234#")

PJSIP keeps running on the Engine's thread; this module routes its events
to the Call they belong to and turns its commands into awaitables.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import sys
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import replace
from functools import partial
from itertools import count
from uuid import uuid4

from .call import Call, E
from .core.config import DEVICES, MAX_CALLS
from .core.engine import Engine
from .core.profiles import derive_account, load_account, load_profile
from .events import CallEvents, PhoneEvents
from .media import Microphone, Playback, playing
from .models import (
    Capabilities,
    Limits,
    PhoneError,
    PoolTimeout,
    PortInUse,
    Settings,
    Timeouts,
    WaitTimeout,
    phone_error,
    registration_failed,
)
from .version import __version__

log = logging.getLogger(__name__)
_request_ids = count(1)  # Response.request_id of phone.request()


class AsyncPhone(PhoneEvents):
    """One SIP account. The first one opened owns the PJSIP endpoint; more
    accounts on the same endpoint come from phone.account().

    Handlers: `@phone.on(Call.Dtmf, digit="#")`. Streams: `phone.events()`.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        password: str | None = None,
        limits: Limits | None = None,
        timeouts: Timeouts | None = None,
        stt=None,
        tts=None,
        **fields,
    ):
        if settings is None:
            settings = Settings(**fields)
        elif fields:
            settings = replace(settings, **fields)
        self.stt, self.tts = stt, tts  # for call.listen() / call.say()
        self.limits = limits or Limits()
        self.timeouts = timeouts or Timeouts()
        # The endpoint takes up to MAX_CALLS calls (the compiled limit);
        # Limits only paces the calls this phone dials.
        self.settings = replace(settings, max_calls=MAX_CALLS)
        if not settings.user:  # PJSIP alone; "": what belongs to no account
            self.settings.account_id = ""
        self.password = password  # Digest; the login is Settings.auth_user
        self.registered = False
        self.reg = None  # last REGISTER status, e.g. "200 OK"
        self.errors = []  # exceptions raised by handlers
        self._hub: _Hub | None = None
        self._owner = True
        self._closing = None  # set while an account closes
        self._handlers = []  # (event type, filters, function)
        self._incoming = asyncio.Queue()
        self._listeners = []  # (queue, types) of events()
        self._pending = {}  # request_id -> future of request()
        self._tasks = set()
        self._reg_failure = None
        self._reg_changed = asyncio.Event()

    @classmethod
    def from_profile(cls, path, **kwargs) -> AsyncPhone:
        """A JSON or TOML profile (see examples/accounts). The password comes from the
        variable named by its password_env (default SIP_PASSWORD)."""
        values = load_profile(path)
        variable = values.pop("password_env", "SIP_PASSWORD")
        kwargs.setdefault("password", os.environ.get(variable))
        return cls(Settings(**values), **kwargs)

    @property
    def account_id(self) -> str:
        return self.settings.account_id

    @property
    def uri(self) -> str:
        """Where to dial this account (with the port when not registered)."""
        s = self.settings
        port = f":{s.local_port}" if not s.register and s.local_port else ""
        kind = "" if s.transport == "udp" else f";transport={s.transport}"
        return f"sip:{s.user}@{s.domain}{port}{kind}"

    # -- lifecycle --

    async def __aenter__(self):
        if not self._owner:  # `async with await phone.account(...)`: open already
            self._require()
            return self
        if self._hub is not None:
            raise PhoneError("Phone is already open")
        engine = Engine(self.settings, self.password)
        self._hub = _Hub(engine, asyncio.get_running_loop(), self.limits)
        self._hub.phones[self.account_id] = self
        try:
            await self._boot(engine)
            await self._ready()
        except BaseException:
            await self.close()
            raise
        return self

    async def _boot(self, engine):
        """Start PJSIP on its thread. A failure there (port in use, unknown
        codec or audio device...) becomes a PhoneError."""
        try:
            await asyncio.to_thread(engine.start)
        except (RuntimeError, TimeoutError) as exc:
            raise phone_error(exc) from exc

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self) -> None:
        """The phone that opened PJSIP: hang up, unregister and stop it, with
        every account (to close and reopen each one alone, open the phone
        without server and user, and every account with account()). An account
        from phone.account(): end its calls, unregister and free its SIP port;
        the other accounts go on."""
        if self._hub is not None and not self._owner:
            if self._closing is not None:  # already closing: wait for it
                await self._closing.wait()
                return
            self._closing = asyncio.Event()
            try:
                await self._run(self._endpoint.close_account, self.account_id)
            except PhoneError:
                pass  # the phone itself has closed: the account went with it
            finally:
                self._hub.phones.pop(self.account_id, None)
                self._hub, self.registered = None, False
                self._closing.set()
            return
        hub, self._hub = self._hub, None
        if hub is None:
            return
        await asyncio.to_thread(hub.engine.stop)
        await asyncio.sleep(0)  # deliver the last events
        hub.unsubscribe()
        for phone in hub.phones.values():
            phone.registered = False

    async def _ready(self):
        s = self.settings
        if s.user and s.register and s.auto_register:
            await self.wait_registered()

    async def account(
        self, settings=None, *, password=None, limits=None, **fields
    ) -> AsyncPhone:
        """Another identity on this endpoint, with its own SIP port (the next
        free one), RTP range and calls.

            await phone.account(user="1002")  # this phone's settings, another user
            await phone.account("1002.json")  # a JSON or TOML profile
            await phone.account(Settings(...))
            async with await phone.account(user="1002") as far:  # closed after it

        limits: slots and pacing of its own, inside the phone's.
        """
        hub = self._require()
        given = settings, password, fields
        while True:
            settings, password = self._account_settings(*given)
            closing = getattr(hub.phones.get(settings.account_id), "_closing", None)
            if closing is None:
                break
            # The same account, still closing: reopen after. Its ports are
            # chosen then, among the accounts open by that time.
            await closing.wait()
        if not (settings.server and settings.user):
            raise ValueError("server and user are required")
        # taken e.g. by Settings() left at its default port
        port = hub.free_port(settings.local_port)
        other = AsyncPhone(
            replace(settings, local_port=port),
            password=password,
            limits=limits or hub.limits,
            timeouts=self.timeouts,
            stt=self.stt,
            tts=self.tts,
        )
        if other.account_id in hub.phones:
            raise PhoneError(f"Duplicate account_id: {other.account_id}")
        other._hub, other._owner = hub, False
        hub.phones[other.account_id] = other
        try:
            await self._open_account(other)
            await other._ready()
        except BaseException:  # cancelled, or not registered: no account left
            await other.close()
            raise
        return other

    def _account_settings(self, settings, password, fields):
        """What account() was given, as (Settings, password)."""
        phones = self._require().phones.values()
        accounts = [p.settings for p in phones if p.settings.user]
        if isinstance(settings, Settings):
            return replace(settings, **fields), password
        if settings is not None:  # a profile path
            settings, variable = load_account(settings, self.settings, accounts)
            return settings, password or os.environ.get(variable)
        if "user" not in fields:
            raise ValueError("account() needs user=... (or Settings, or a profile)")
        values = {"account_id": fields["user"], **fields}
        return derive_account(self.settings, values, accounts), password

    async def _open_account(self, other):
        """Open it in the core. PJSIP keeps the port of a closed account for
        some seconds, for the answer to its last requests: take the next one."""
        hub, first = self._require(), other.settings.local_port
        while True:
            try:
                await other._run(
                    hub.engine.endpoint.open_account, other.password, other.settings
                )
                return
            except PortInUse:
                if first not in hub.engine.endpoint.closed_ports:
                    raise
            port = hub.free_port(other.settings.local_port + 1)
            other.settings = replace(other.settings, local_port=port)

    def _require(self):
        if self._hub is None:
            raise PhoneError("Phone is not open: use 'async with AsyncPhone(...)'")
        return self._hub

    @property
    def _endpoint(self):
        """The core Endpoint: its methods only run through _run()."""
        endpoint = self._require().engine.endpoint
        if endpoint is None:
            raise PhoneError("The PJSUA2 engine has stopped")
        return endpoint

    async def _run(self, function, *args, undo=None):
        """_Hub.run(), while this phone or account is open."""
        return await self._require().run(function, *args, undo=undo)

    # -- registration --

    async def wait_registered(self, timeout=None) -> None:
        timeout = timeout or self.timeouts.register

        async def until():
            while not self.registered:
                if self._reg_failure:
                    raise registration_failed(*self._reg_failure)
                self._reg_changed.clear()
                await self._reg_changed.wait()

        try:
            await asyncio.wait_for(until(), timeout)
        except TimeoutError:
            raise WaitTimeout("REGISTER", timeout, self.reg) from None

    async def register(self, timeout=None) -> None:
        self._reg_failure = None
        await self._run(self._endpoint.set_registration, True, self.account_id)
        await self.wait_registered(timeout)

    async def unregister(self, timeout=None) -> None:
        await self._run(self._endpoint.set_registration, False, self.account_id)

        async def until():
            while self.registered:
                self._reg_changed.clear()
                await self._reg_changed.wait()

        timeout = timeout or self.timeouts.register
        try:
            await asyncio.wait_for(until(), timeout)
        except TimeoutError:
            raise WaitTimeout("unREGISTER", timeout, self.reg) from None

    # -- calls --

    async def dial(self, target, *, headers=None, codec=None) -> Call:
        """Call a number (sip:number@domain) or a sip: URI. Waits for a free
        slot (Limits), then returns at once; await call.answered() for the
        answer, or use `async with phone.call(...)`. codec: for this call,
        in place of Settings.codec."""
        hub = self._require()
        # The Call exists before the core dials, so its first events find it.
        call = Call(self, uuid4().hex[:12])
        lines = tuple(f"{k}: {v}" for k, v in (headers or {}).items())
        endpoint = self._endpoint
        try:
            await hub.acquire(call, self.timeouts.pool)
            call.destination = await self._run(
                endpoint.start_call,
                target,
                lines,
                self.account_id,
                call.ref,
                codec,
                undo=lambda _: endpoint.end_call(call.ref),  # cancelled: hang up
            )
        except BaseException:
            hub.forget(call)
            raise
        return call

    @contextlib.asynccontextmanager
    async def call(
        self, target, *, headers=None, codec=None, timeout=None
    ) -> AsyncGenerator[Call]:
        """An answered call for the `async with` block, hung up after it.
        Raises CallFailed (486, 404...) if it is not answered."""
        call = await self.dial(target, headers=headers, codec=codec)
        try:
            await call.answered(timeout)
            yield call
        finally:
            if call.report is None:
                with contextlib.suppress(PhoneError):
                    await call.hangup()

    async def dial_all(
        self, targets, handle, *, headers=None, codec=None
    ) -> list[tuple[str, object]]:
        """Dial every target within the Limits, run `await handle(call)` on
        each and hang up after. Returns [(target, result)] in the order given;
        a failure (CallFailed, WaitTimeout...) is that target's result."""

        async def one(target):
            try:
                call = await self.dial(target, headers=headers, codec=codec)
            except PhoneError as error:
                return target, error
            try:
                return target, await handle(call)
            except Exception as error:  # noqa: BLE001 - reported per target
                return target, error
            finally:
                with contextlib.suppress(PhoneError):
                    await call.hangup()

        return await asyncio.gather(*(one(target) for target in targets))

    async def incoming(self, timeout=None) -> Call:
        """The next ringing call, when no handler takes Phone.Incoming."""
        try:
            return await asyncio.wait_for(self._incoming.get(), timeout)
        except TimeoutError:
            raise WaitTimeout("an incoming call", timeout) from None

    # -- requests outside a call --

    async def request(
        self, method, target, body="", *, headers=None, content_type="", timeout=None
    ) -> PhoneEvents.Response:
        """Any request outside a dialog (OPTIONS, MESSAGE, NOTIFY...).
        Returns the final Phone.Response (method, code, reason). PJSUA sends
        these without credentials: a PBX that challenges them answers 401."""
        method = method.upper()
        future = asyncio.get_running_loop().create_future()
        request_id = next(_request_ids)
        self._pending[request_id] = future  # before sending: the answer may be fast
        lines = tuple(f"{k}: {v}" for k, v in (headers or {}).items())
        try:
            await self._run(
                self._endpoint.send_request,
                method,
                target,
                lines,
                body,
                content_type,
                self.account_id,
                request_id,
            )
            timeout = timeout or self.timeouts.request
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            raise WaitTimeout(f"response to {method}", timeout) from None
        finally:
            self._pending.pop(request_id, None)

    async def options(self, target, **kwargs) -> PhoneEvents.Response:
        return await self.request("OPTIONS", target, **kwargs)

    async def message(
        self, target, text, content_type="text/plain", **kwargs
    ) -> PhoneEvents.Response:
        return await self.request(
            "MESSAGE", target, text, content_type=content_type, **kwargs
        )

    # -- presence --

    async def subscribe(self, target, *, dialog=False) -> str:
        """Watch `target`: Phone.Presence on each status change, or with
        dialog=True Phone.DialogState instead (BLF: idle, ringing, in a
        call). PJSUA keeps one of the two per target."""
        return await self._run(
            self._endpoint.subscribe, target, dialog, self.account_id
        )

    async def unsubscribe(self, target) -> None:
        await self._run(self._endpoint.unsubscribe, target, self.account_id)

    async def set_presence(self, online=True, note="", activity=None) -> None:
        """What subscribers of this account see (Phone.Presence); `activity`
        is "away", "busy" or None."""
        await self._run(
            self._endpoint.set_presence, online, note, activity, self.account_id
        )

    async def typing(self, target, typing=True) -> None:
        """Tell `target` we are (not) typing a MESSAGE: Phone.Typing there."""
        await self._run(self._endpoint.send_typing, target, typing, self.account_id)

    # -- endpoint --

    async def nat_type(self, timeout=None) -> PhoneEvents.Nat:
        """The NAT in front of this endpoint, by STUN (Settings.stun_servers):
        a Phone.Nat event, e.g. type "Symmetric" or "Full Cone"."""
        queue = asyncio.Queue()
        entry = (queue, (self.Nat,))
        self._listeners.append(entry)  # before detecting: no result missed
        try:
            await self._run(self._endpoint.detect_nat)
            timeout = timeout or self.timeouts.request
            return await asyncio.wait_for(queue.get(), timeout)
        except TimeoutError:
            raise WaitTimeout("NAT detection", timeout) from None
        finally:
            self._listeners.remove(entry)

    async def configure(self, **changes) -> None:
        """Settings a call reads when it starts (media, wav, speaker, record,
        amd and its limits, text, follow_redirects, accept_transfers): from
        the next call on. capture_device and playback_device change at once,
        calls in progress included, for every account. The others need the
        account, or the phone, opened again."""
        await self._run(self._endpoint.configure, changes, self.account_id)
        self.settings = replace(self.settings, **changes)
        shared = {key: changes[key] for key in DEVICES & set(changes)}
        for phone in self._require().phones.values():
            phone.settings = replace(phone.settings, **shared)

    async def play(self, path, loop=False) -> None:
        """Play a WAV on this phone's speaker, the calls' playback_device
        (a ringtone, key tones). Returns when it has played; cancel the task
        to stop it sooner. With loop=True it plays until cancelled.
        call.play() sends a WAV to the other side instead."""
        async with self.playing(path, loop) as sound:
            await sound.wait()

    @contextlib.asynccontextmanager
    async def playing(self, path, loop=False, start=0.0) -> AsyncGenerator[Playback]:
        """play() during the `async with` block, which goes on meanwhile, from
        `start` seconds into the file. The sound stops with the block; pause()
        and resume() it, and ask its position()."""
        endpoint = self._endpoint
        run = self._require().run  # works after an account of ours closes

        async def set_paused(token, paused):
            await run(endpoint.pause_local, token, paused)

        async def stop(token):
            await run(endpoint.stop_local, token)

        open_ = partial(
            run, endpoint.play_local, str(path), loop, undo=endpoint.stop_local
        )
        async with playing(path, loop, start, open_, set_paused, stop) as sound:
            yield sound

    @contextlib.asynccontextmanager
    async def recording(self, path) -> AsyncGenerator[Microphone]:
        """Record this phone's microphone, the calls' capture_device, to a WAV
        during the `async with` block, with no call. The file is complete
        after it; meanwhile level() feeds a meter. call.recording() records a
        call instead."""
        endpoint = self._endpoint
        run = self._require().run  # works after an account of ours closes
        stop = endpoint.stop_local_recording
        token = await run(endpoint.record_local, str(path), undo=stop)
        try:
            yield Microphone(partial(run, endpoint.microphone_level))
        finally:
            with contextlib.suppress(PhoneError):  # the phone has closed
                await run(stop, token)

    async def capabilities(self) -> Capabilities:
        """What this install can do: PJSIP version, transports, TLS, SRTP,
        video, codecs and the limits of a process."""
        native = await self._run(self._endpoint.capabilities)
        return Capabilities(version=__version__, platform=sys.platform, **native)

    async def devices(self) -> list[dict]:
        return await self._run(self._endpoint.devices)

    async def codecs(self) -> list[dict]:
        return await self._run(self._endpoint.codecs)

    async def ip_changed(self) -> None:
        """Tell PJSUA the network changed (Wi-Fi/VPN): it re-registers and
        updates live calls."""
        await self._run(self._endpoint.handle_ip_change)

    # -- events and handlers --

    def on(self, event_type, **filters) -> Callable[[Callable], Callable]:
        """Decorator: `handler(event)` for each `event_type` whose attributes
        match `filters`, e.g. @phone.on(Call.Dtmf, digit="#"). Sync or async."""

        def register(handler):
            self._handlers.append((event_type, filters, handler))
            return handler

        return register

    async def events(self, *types: type[E]) -> AsyncIterator[E]:
        """Every event of this account (or of `types`), as it happens."""
        queue = asyncio.Queue()
        entry = (queue, types)
        self._listeners.append(entry)
        try:
            while True:
                yield await queue.get()
        finally:
            self._listeners.remove(entry)

    async def serve(self) -> None:
        """Keep running the handlers until cancelled (Ctrl+C)."""
        self._require()
        await asyncio.Event().wait()

    def _push(self, event):
        if isinstance(event, self.Registration):
            self._registration(event)
        elif isinstance(event, self.Response):
            self._resolve(event)
        for queue, types in self._listeners:
            if not types or isinstance(event, types):
                queue.put_nowait(event)
        handlers = [
            handler
            for event_type, filters, handler in self._handlers
            if isinstance(event, event_type)
            and all(
                getattr(event, key, None) == value for key, value in filters.items()
            )
        ]
        for handler in handlers:
            self._start(handler, event)
        if isinstance(event, self.Incoming) and not handlers and event.call is not None:
            self._incoming.put_nowait(event.call)

    def _registration(self, event):
        self.registered = event.active
        self.reg = f"{event.code} {event.reason}"
        # PJSUA answers the Digest challenge itself: a 401/407 here is
        # final (wrong password, or none).
        if event.code >= 300:
            self._reg_failure = (event.code, event.reason)
        self._reg_changed.set()

    def _resolve(self, response):
        """Hand a Response to its request(); one that gave up drops it."""
        future = self._pending.pop(response.request_id, None)
        if future is not None and not future.done():
            future.set_result(response)

    def _start(self, handler, event):
        try:
            result = handler(event)
        except Exception as exc:  # noqa: BLE001 - a handler must not stop dispatch
            self._handler_failed(handler, exc)
            return
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            self._tasks.add(task)
            task.add_done_callback(lambda t: self._task_done(handler, t))

    def _task_done(self, handler, task):
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self._handler_failed(handler, task.exception())

    def _handler_failed(self, handler, exc):
        self.errors.append(exc)
        log.error(
            "handler %s failed", getattr(handler, "__name__", handler), exc_info=exc
        )


def _retrieve(future):
    """A job nobody waits for any more: its error is not "never retrieved"."""
    if not future.cancelled():
        future.exception()


def for_call(event, phone, call):
    """The event as seen by `call` (plus Answered on the first CONFIRMED)."""
    if isinstance(event, PhoneEvents.Sip):  # matched to the call by Call-ID
        event = CallEvents.Sip(
            message=event.message, at=event.at, account_id=event.account_id
        )
    event = replace(event, phone=phone, call=call, ref=call.ref)
    if (
        isinstance(event, CallEvents.StateChanged)
        and event.state == "CONFIRMED"
        and call.answered_at is None
    ):
        return [event, CallEvents.Answered(at=event.at, phone=phone, call=call)]
    return [event]


class _Hub:
    """Routes engine events (engine thread) to Phones and Calls (event loop),
    and keeps the endpoint's call slots (Limits)."""

    def __init__(self, engine, loop, limits):
        self.engine = engine
        self.loop = loop
        self.limits = limits
        self.phones: dict[str, AsyncPhone] = {}
        self.calls: dict[str, Call] = {}  # live calls by ref
        # Calls that just ended: the BYE and its 200 are logged after the
        # call is over, and still belong to it.
        self.ended: dict[str, Call] = {}
        # An incoming INVITE is logged before PJSIP creates its call:
        # (account_id or None, Call-ID) -> those events, until Phone.Incoming.
        self.early: dict = {}
        self.next_dial = {}  # account_id (None: the phone) -> the next call
        self.queued = Counter()  # account_id -> dials in its slots, not yet in ours
        self.slots_changed = asyncio.Event()
        self.unsubscribe = engine.subscribe(self._from_engine)

    async def run(self, function, *args, undo=None):
        """function(*args) on the engine thread. Cancelling the task that
        waits does not cancel the function, which still runs; `undo(result)`
        then runs after it, so what it started is not left behind."""
        engine = self.engine
        job = engine.submit(function, *args)
        waiting = asyncio.wrap_future(job)
        waiting.add_done_callback(_retrieve)
        try:
            return await asyncio.shield(waiting)
        except asyncio.CancelledError:
            if undo is not None:
                job.add_done_callback(
                    lambda done: done.exception() or engine.submit(undo, done.result())
                )
            raise
        except RuntimeError as exc:
            raise phone_error(exc) from exc

    # -- limits --

    async def acquire(self, call, timeout):
        """A slot for `call` (Limits.max_calls), then the pacing of
        calls_per_second. The call holds the slot from here on. An account
        with limits of its own goes through them first, so that its queue
        takes no slot from the other accounts."""
        phone, own = call.phone, call.phone.limits
        left = timeout
        key = None
        if own is not self.limits:
            key = phone.account_id
            left = await self._slot(
                lambda: self.outgoing(phone) + self.queued[key] < own.max_calls,
                left,
                timeout,
            )
        self.queued[key] += 1
        try:
            while True:
                left = await self._slot(
                    lambda: self.outgoing() < self.limits.max_calls, left, timeout
                )
                early = self.next_dial.get(key, 0) - self.loop.time()
                if key is None or early <= 0:
                    break
                await asyncio.sleep(early)  # its own pace, holding no slot of ours
            self.calls[call.ref] = call
        finally:
            self.queued[key] -= 1
            self.slots_changed.set()
        now = self.loop.time()
        start = max(now, self.next_dial.get(None, now))
        for name, limits in ((None, self.limits), (key, own)):
            if limits.calls_per_second:
                self.next_dial[name] = start + 1 / limits.calls_per_second
        await asyncio.sleep(start - now)

    async def _slot(self, free, left, timeout):
        """Wait until free(). Returns what remains of `left`, the part of
        `timeout` not yet spent."""
        started = self.loop.time()
        try:
            # not wait_for(): on 3.11 it checks in a task of its own, and
            # several dials would find the same slot free
            async with asyncio.timeout(left):
                while not free():
                    self.slots_changed.clear()
                    await self.slots_changed.wait()
        except TimeoutError:
            raise PoolTimeout("a free call slot", timeout) from None
        return left and max(0, left - (self.loop.time() - started))

    def outgoing(self, phone=None):
        """Dialed calls, of one account or of all."""
        return sum(
            1
            for call in self.calls.values()
            if not call.incoming and phone in (None, call.phone)
        )

    def free_port(self, port):
        """`port`, or the next one that no account has (0: any)."""
        used = {p.settings.local_port for p in self.phones.values() if p.settings.user}
        while port and port in used:
            port += 1
        return port

    def forget(self, call):
        """A dial that failed before the core took the call."""
        self.calls.pop(call.ref, None)
        self.slots_changed.set()

    # -- routing --

    def _from_engine(self, event):
        try:
            self.loop.call_soon_threadsafe(self.dispatch, event)
        except RuntimeError:
            pass  # the loop is closed: nobody is listening any more

    def _hold(self, key, event):
        self.early.setdefault(key, []).append(event)
        while len(self.early) > 100:
            self.early.pop(next(iter(self.early)))

    def adopt(self, phone, ref, call_id):
        """The Call of a new incoming call, with the SIP logged before it."""
        call = self.calls[ref] = Call(phone, ref, incoming=True)
        self.slots_changed.set()
        self.claim(phone, call, call_id)
        return call

    def claim(self, phone, call, call_id):
        """Give `call` the SIP logged before its Call-ID was known."""
        # (None, Call-ID): its To named no account, e.g. a DID the PBX put there
        held = self.early.pop((phone.account_id, call_id), [])
        held += self.early.pop((None, call_id), [])
        for event in sorted(held, key=lambda e: e.at):
            event = replace(event, account_id=phone.account_id)
            self._deliver(call, for_call(event, phone, call))

    def dispatch(self, event):
        """A typed event from the core: give it its phone and call."""
        phone = self.phones.get(event.account_id or "")
        call = self._call_for(event, phone)
        if call is None:
            if not event.ref and isinstance(event, (CallEvents.Sip, PhoneEvents.Sip)):
                self._hold((event.account_id, event.message.call_id), event)
            if phone is not None:
                phone._push(replace(event, phone=phone))
            return
        phone = phone or call.phone
        if isinstance(event, PhoneEvents.Transferred):
            origin = self.calls.get(event.origin_ref) or self.ended.get(
                event.origin_ref
            )
            event = replace(event, origin=origin)
        if event.call_id and call.call_id is None:
            # with ICE the INVITE leaves after dial(), once the candidates are in
            self.claim(phone, call, event.call_id)
        events = for_call(event, phone, call)
        self._deliver(call, events)
        for typed in events:
            phone._push(typed)

    def _call_for(self, event, phone):
        """The Call an event belongs to; a new one for an incoming call."""
        if not event.ref:
            return None
        call = self.calls.get(event.ref) or self.ended.get(event.ref)
        if call is None and isinstance(event, PhoneEvents.Incoming) and phone:
            call = self.adopt(phone, event.ref, event.call_id)
        if call is None and isinstance(event, PhoneEvents.Transferred) and phone:
            call = self.calls[event.ref] = Call(phone, event.ref, event.incoming)
            self.slots_changed.set()
        return call

    def _deliver(self, call, events):
        for event in events:
            call._push(event)
        if call.report is not None and call.ref in self.calls:
            self.calls.pop(call.ref, None)
            self.ended[call.ref] = call
            while len(self.ended) > 100:
                self.ended.pop(next(iter(self.ended)))
            self.slots_changed.set()
