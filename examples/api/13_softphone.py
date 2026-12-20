"""A small softphone window: tkinter in one thread, AsyncPhone in another.

    python 13_softphone.py     # needs Tk (python3-tk on Debian and Ubuntu)

tkinter only takes calls from the thread of the window, and the phone lives on
its asyncio loop. So the buttons send coroutines to the loop, and the handlers
put events in a queue that the window reads. Nothing blocks: the window stays
alive while a call rings.

The far end, 1002, is a second account here that answers with an echo. "Call
me" has it ring this phone.
"""

import asyncio
import queue
import threading
import tkinter as tk

from simple_phone import AsyncPhone, Call, PhoneError

POLL_MS = 50


class PhoneThread:
    """An AsyncPhone on its own loop. `events` is read by the window."""

    def __init__(self):
        self.events = queue.SimpleQueue()
        self.call = None  # the last call; only the loop's thread touches it
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        asyncio.run_coroutine_threadsafe(self.open(), self.loop).result()

    async def open(self):
        self.phone = AsyncPhone(server="127.0.0.1", user="1001", register=False)
        await self.phone.__aenter__()
        self.far = await self.phone.account(user="1002")
        self.far.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
        for kind in (AsyncPhone.Incoming, Call.StateChanged, Call.Ended):
            self.phone.on(kind)(self.receive)

    def receive(self, event):
        if isinstance(event, AsyncPhone.Incoming):
            self.call = event.call
        self.events.put(event)

    def run(self, coroutine):
        """Start a phone action from the window; its error becomes an event."""

        async def guarded():
            try:
                await coroutine
            except PhoneError as error:
                self.events.put(error)

        return asyncio.run_coroutine_threadsafe(guarded(), self.loop)

    async def dial(self, uri):
        self.call = await self.phone.dial(uri)

    async def answer(self):
        if self.call is not None:
            await self.call.answer(media="echo")  # "mic" and speaker with a card

    async def hang_up(self):
        if self.call is not None:
            await self.call.hangup()

    async def press(self, key):
        if self.call is not None:
            await self.call.dtmf(key)

    async def call_me(self):
        await self.far.dial(self.phone.uri)


class Window:
    def __init__(self, root, phone):
        self.root, self.phone = root, phone
        self.number = tk.StringVar(value=phone.far.uri)
        self.status = tk.StringVar(value=f"Ready: {phone.phone.uri}")
        tk.Entry(root, textvariable=self.number, width=36).grid(columnspan=3)
        tk.Label(root, textvariable=self.status).grid(columnspan=3)
        keypad = [(key, lambda k=key: phone.press(k)) for key in "123456789*0#"]
        actions = [
            ("Call", lambda: phone.dial(self.number.get())),
            ("Answer", phone.answer),
            ("Hang up", phone.hang_up),
            ("Call me", phone.call_me),
        ]
        self.buttons = {}
        for i, (text, action) in enumerate(keypad + actions):
            button = tk.Button(root, text=text, command=lambda a=action: phone.run(a()))
            button.grid(row=2 + i // 3, column=i % 3, sticky="ew")
            self.buttons[text] = button
        root.after(POLL_MS, self.read_events)

    def read_events(self):
        while not self.phone.events.empty():
            self.status.set(self.describe(self.phone.events.get()))
        self.root.after(POLL_MS, self.read_events)

    def describe(self, event):
        match event:
            case AsyncPhone.Incoming():
                return f"Incoming: {event.call.remote_uri}"
            case Call.StateChanged():
                return f"{event.state} {event.code or ''}"
            case Call.Ended():
                return f"Ended by {event.report.ended_by}: {event.report.end_reason}"
        return str(event)


def main():
    phone = PhoneThread()
    root = tk.Tk()
    root.title("simple-phone")
    Window(root, phone)
    try:
        root.mainloop()
    finally:
        phone.run(phone.phone.close()).result()


if __name__ == "__main__":
    main()
