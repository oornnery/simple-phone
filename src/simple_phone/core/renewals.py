"""Subscriptions to another host that ended and start again."""

import contextlib
import re
import time

from .._native import pjsua2 as pj

# Its whole start: other lines carry names that a caller chose
RENEWAL = re.compile(
    r"\A[\d:.]+\s+pjsua_pres\.c[\s.!]+Resubscribing buddy id (\d+) in (\d+) ms"
)
USER_HOST = re.compile(r"\bsips?:([^@>]*@(?:\[[^\]]+\]|[^:;?>]+))", re.IGNORECASE)


def user_host(uri):
    found = USER_HOST.search(uri[uri.rfind("<") + 1 :])  # not the display name
    return found and found[1].lower()


class Renewals:
    """PJSUA starts an ended subscription again by itself, by the route of the
    account whatever the URI: from a timer, whose time it logs, or when that
    person subscribes to us. For a URI that goes straight, we tell PJSUA to
    stop watching as soon as the subscription ends, and watch again in time."""

    def __init__(self, accounts, routed):
        self.accounts, self.routed = accounts, routed
        self.due = {}  # PJSUA's number of the buddy -> when
        self.stopped = set()  # the numbers that PJSUA does not watch now

    def log(self, text):
        found = RENEWAL.search(text)
        if found is not None:
            number, wait = int(found[1]), int(found[2])
            self.stopped.discard(number)
            self.due[number] = time.monotonic() + wait / 1000

    def forget(self, number):
        self.due.pop(number, None)
        self.stopped.discard(number)

    def _straight(self):
        return {
            buddy.getId(): (account, buddy)
            for account in self.accounts.values()
            for buddy in account.buddies.values()
            if not account.config.by_route(buddy.uri)
        }

    def _stop(self, number, buddy):
        if number not in self.stopped:
            buddy.watch(False)
            self.stopped.add(number)

    def subscribed(self, uri):
        """`uri` subscribed to us, so it is there: no need to wait."""
        for number, (_, buddy) in self._straight().items():
            if number in self.due and user_host(buddy.uri) == user_host(uri):
                self.due[number] = 0
                with contextlib.suppress(pj.Error):  # poll() tries again
                    self._stop(number, buddy)

    def poll(self):
        if not self.due:
            return
        straight, now = self._straight(), time.monotonic()
        for number, when in list(self.due.items()):
            if number not in straight:  # PJSUA does it well
                self.forget(number)
                continue
            account, buddy = straight[number]
            try:
                self._stop(number, buddy)
                if when <= now:
                    self.forget(number)  # first: a failure logs the next time
                    with self.routed(account, buddy.uri):
                        buddy.watch(True)
            except pj.Error:  # PJSUA has the buddy locked: at the next poll
                self.due.setdefault(number, when)
