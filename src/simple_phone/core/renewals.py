"""Subscriptions that ended and start again."""

import contextlib
import re
import time

from .._native import pjsua2 as pj

RENEWAL = re.compile(r"Resubscribing buddy id (\d+) in (\d+) ms")
EARLY = 0.25  # s before PJSUA: more than one libHandleEvents() takes


class Renewals:
    """PJSUA starts an ended subscription again from a timer of its own, which
    takes the route of the account whatever the URI. It logs when: for a URI
    that goes straight, we do it a little before, and its timer finds nothing
    to do."""

    def __init__(self, accounts, set_route):
        self.accounts, self.set_route = accounts, set_route
        self.due = {}  # PJSUA's number of the buddy -> when

    def log(self, text):
        found = RENEWAL.search(text)
        if found is not None:
            self.due[int(found[1])] = time.monotonic() + int(found[2]) / 1000 - EARLY

    def poll(self):
        now = time.monotonic()
        ready = {number for number, when in self.due.items() if when <= now}
        if not ready:
            return
        for number in ready:
            del self.due[number]
        for account in self.accounts.values():
            for buddy in account.buddies.values():
                straight = not account.config.by_route(buddy.uri)
                if straight and buddy.getId() in ready:
                    self.set_route(account.account_id, buddy.uri)
                    with contextlib.suppress(pj.Error):  # then PJSUA's timer does it
                        buddy.renew()
