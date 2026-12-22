"""How many reads to have in flight at one controller.

A plant controller answers eight overlapping requests happily.  A small one
works on a single request at a time and has room to queue two or three more;
everything beyond that is dropped, and each drop costs a timeout.  The console
used to send every device up to 8 batches -- and, to a device without
ReadPropertyMultiple, up to 32 single reads -- so the smallest controllers were
the slowest to load and some never finished.

No fixed number suits both, so each device gets a ``Pacer`` that starts at two
and watches the round trip.  If replies take no longer with more requests in
flight, the device is overlapping them and the limit rises.  If they take
proportionally longer, the extra requests are only waiting in the device's
queue, and the limit settles there (the idea behind TCP Vegas).

The limit a device settled at is kept in the inventory, so the next session
starts near it instead of feeling its way up from two again.
"""
from __future__ import annotations

import threading
import time

START = 2
CEILING = 32
MAX_WAIT = 10.0          # a slot is never waited for longer than this
QUEUED_LOW = 1.0         # fewer requests than this waiting in the device: go up
QUEUED_HIGH = 2.0        # more than this: come down
JITTER = 0.010           # round-trip variation that means nothing
IDLE_RESET = 30.0        # after this long unused, learn the round trip afresh
RECOVERED = 6.0          # a reply this many times the best RTT was re-sent


class Pacer:
    def __init__(self, ceiling: int = CEILING, start: int = START):
        self.ceiling = max(1, int(ceiling))
        self.limit = float(min(start, self.ceiling))
        self.in_flight = 0
        self._cond = threading.Condition()
        self._best: dict = {}            # request kind -> quickest round trip
        self._used_at = 0.0
        self._ramping = True
        self.settled = False             # has a ceiling been found yet?
        self._queued = 0.0
        self._cut_at = 0.0
        self._losses = 0

    def acquire(self) -> int:
        """Wait for a slot.  Returns how many are in flight including this
        one; hand it back to ``release``."""
        give_up = time.monotonic() + MAX_WAIT
        with self._cond:
            while self.in_flight >= int(self.limit):
                left = give_up - time.monotonic()
                if left <= 0:
                    break                # never wedge a read behind the pacer
                self._cond.wait(left)
            self.in_flight += 1
            return self.in_flight

    def release(self, ahead: int, seconds: float, outcome: str,
                kind: str = "") -> None:
        """Finish one request: ``outcome`` is "ok", "refused" or "lost".

        ``kind`` keeps small reads from being compared with wide batches, which
        take longer on any device.  A refusal is quick whatever the load, so
        its time is not used."""
        with self._cond:
            self.in_flight = max(0, self.in_flight - 1)
            if outcome == "ok":
                self._answered(ahead, max(seconds, 1e-4), kind)
            elif outcome == "lost":
                self._lost()
            self._cond.notify_all()

    def _answered(self, ahead: int, seconds: float, kind: str) -> None:
        # The quickest reply seen, not a recent average: under steady load every
        # recent reply has queued, and the queueing would become invisible.
        now = time.monotonic()
        if now - self._used_at > IDLE_RESET:
            self._best.clear()
        self._used_at = now
        best = self._best[kind] = min(self._best.get(kind, seconds), seconds)
        if seconds > best * RECOVERED and seconds > 0.3:
            self._lost()                 # answered, but only after a re-send
            return
        self._losses = 0
        # A few milliseconds either way is jitter, not a queue.
        jitter = min(JITTER, best * 0.25)
        self._queued = ahead * (1.0 - best / max(best, seconds - jitter))
        if self._queued < QUEUED_LOW:
            if ahead < int(self.limit):
                return                   # a lone read says nothing about more
            step = 1.0 if self._ramping else 1.0 / self.limit
            self.limit = min(float(self.ceiling), self.limit + step)
            self.settled = self.settled or self.limit >= self.ceiling
            return
        self._ramping = False
        self.settled = True
        if self._queued > QUEUED_HIGH:
            self.limit = max(1.0, self.limit - 1.0 / self.limit)

    def _lost(self) -> None:
        """One lost datagram on an otherwise quick device is the network, not
        the device.  Losses in a row, or on a device that was already
        queueing, mean too many requests."""
        self._ramping = False
        self.settled = True
        self._losses += 1
        now = time.monotonic()
        if (self._losses >= 2 or self._queued >= QUEUED_LOW) and now - self._cut_at > 0.5:
            self.limit = max(1.0, self.limit / 2.0)
            self._cut_at = now
