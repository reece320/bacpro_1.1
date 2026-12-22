"""Change-of-value (COV) subscriptions for the points on screen.

A controller that supports SubscribeCOV reports a point when it changes, so
the console need not wait for the next poll.  Each subscription takes a place
in a table of the controller's own, and the site's BMS front end takes its
places from the same table.  bacpro is a visitor there:

* it subscribes only when the operator has turned it on, only for the points
  on screen, for one controller at a time and MAX_POINTS at most;
* every subscription has a lifetime (LIFETIME_SECONDS), so a laptop that is
  unplugged leaves nothing behind for longer than that;
* they are cancelled when the points leave the screen, when the console stops
  asking (IDLE_SECONDS) and when bacpro closes;
* a controller that has no room, or does not know the service, gets every
  place back at once and is not asked again for REFUSED_SECONDS.

Requests go out one at a time, through the same limits as every other request.
A report never replaces polling: an unconfirmed notification can be lost, and
a controller does not report a change smaller than the point's COV_Increment.
"""
from __future__ import annotations

import random
import threading
import time

from bacnet.client import BacnetTimeout

MAX_POINTS = 32
LIFETIME_SECONDS = 120
RENEW_SECONDS = 50.0
IDLE_SECONDS = 15.0
REFUSED_SECONDS = 600.0

ERROR_CLASS_RESOURCES = 3
COV_SUBSCRIPTION_FAILED = 43


class CovManager:
    def __init__(self, send):
        """*send(address, obj_type, instance, process_id, lifetime, device=)*
        makes one SubscribeCOV request; ``lifetime=None`` cancels."""
        self._send = send
        self._cond = threading.Condition()
        # Tells our subscriptions from those another program on this PC made.
        self.process_id = random.randint(1, 0x3FFFFF)
        self._target = None         # (key, address, instance, [points])
        self._seen = 0.0
        self._live: dict = {}       # point -> (target key, address, instance, renew at)
        self._skip: set = set()     # (key, point) that cannot report
        self._refused: dict = {}    # key -> (why, until)
        self._values: dict = {}     # (key, point) -> (seq, {property: value}, received at)
        self._seq = 0
        self._thread = None
        self._running = False

    # ------------------------------------------------------------ the console
    def watch(self, key: str, address, instance: int, points) -> None:
        """These are the points on screen now.  Call it again to keep them."""
        points = list(dict.fromkeys(points))[:MAX_POINTS]
        with self._cond:
            if self._target is None or self._target[0] != key:
                self._values.clear()
            self._target = (key, tuple(address), int(instance), points)
            self._seen = time.monotonic()
            if self._thread is None:
                self._running = True
                self._thread = threading.Thread(target=self._loop, name="cov", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def state(self, key: str) -> tuple:
        """("off" | "starting" | "on" | "refused", why)."""
        with self._cond:
            if self._target is None or self._target[0] != key:
                return "off", ""
            why, until = self._refused.get(key, ("", 0))
            if until > time.monotonic():
                return "refused", why
            wanted = self._wanted()
            if self._target[3] and not wanted:
                return "refused", "none of these points can report changes"
            if all(p in self._live and self._live[p][0] == key for p in wanted):
                return "on", ""
            return "starting", ""

    def mark(self) -> int:
        """Now, as a ``since`` for changes().  A count, not a clock reading:
        on Windows two events within one 15.6 ms tick have the same time."""
        with self._cond:
            return self._seq

    def changes(self, key: str, since: int) -> tuple:
        """(seq, [(point, {property: value}, received at)]) newer than *since*."""
        with self._cond:
            rows = [(point, dict(values), at)
                    for (k, point), (seq, values, at) in self._values.items()
                    if k == key and seq > since]
            return self._seq, rows

    def forget(self, key: str, point) -> None:
        """Drop what was reported for a point before bacpro wrote to it."""
        with self._cond:
            self._values.pop((key, point), None)

    # --------------------------------------------------------- the controller
    def note(self, address, report: dict) -> None:
        """A notification arrived.  Anything not asked for is ignored."""
        point = (report["object_type"], report["object_instance"])
        with self._cond:
            held = self._live.get(point)
            if held is None or report["process_id"] != self.process_id:
                return
            key, asked, instance, _renew = held
            if (report["device"] != instance
                    or (str(address[0]), int(address[1])) != (str(asked[0]), int(asked[1]))):
                return
            self._seq += 1
            before = self._values.get((key, point), (0, {}, 0))[1]
            self._values[(key, point)] = (self._seq, {**before, **report["values"]}, time.monotonic())

    # -------------------------------------------------------------- the worker
    def _wanted(self) -> list:
        if self._target is None:
            return []
        key, _address, _instance, points = self._target
        if self._refused.get(key, ("", 0))[1] > time.monotonic():
            return []
        return [p for p in points if (key, p) not in self._skip]

    def _next(self):
        """The next request to make: ("cancel" | "ask", point), or None."""
        now = time.monotonic()
        if self._target is not None and now - self._seen > IDLE_SECONDS:
            self._target = None
        wanted = self._wanted()
        key = self._target[0] if self._target else None
        for point, (held_key, *_rest) in self._live.items():
            if held_key != key or point not in wanted:
                return "cancel", point
        for point in wanted:
            if point not in self._live or self._live[point][3] <= now:
                return "ask", point
        return None

    def _loop(self) -> None:
        while True:
            with self._cond:
                if not self._running:
                    return
                step = self._next()
                if step is None:
                    self._cond.wait(0.2)
                    continue
                target = self._target
            if step[0] == "cancel":
                self._cancel(step[1])
            else:
                self._ask(step[1], target)

    def _cancel(self, point) -> bool:
        with self._cond:
            held = self._live.pop(point, None)
        if held is None:
            return True
        _key, address, instance, _renew = held
        try:
            self._send(address, point[0], point[1], self.process_id, None, device=instance)
        except BacnetTimeout:
            return False
        except Exception:  # noqa: BLE001 - its lifetime ends it
            pass
        return True

    def _ask(self, point, target) -> None:
        key, address, instance, _points = target
        with self._cond:
            renewing = point in self._live
            # Before the request: the first report can arrive before its answer.
            self._live[point] = (key, address, instance, time.monotonic() + RENEW_SECONDS)
        try:
            self._send(address, point[0], point[1], self.process_id, LIFETIME_SECONDS,
                       device=instance)
            return
        except Exception as exc:  # noqa: BLE001
            problem = exc
        with self._cond:
            if not renewing:
                self._live.pop(point, None)
            same_type_works = any(p != point and p[0] == point[0] for p in self._live)
            if self._only_this_point(problem, same_type_works):
                self._skip.add((key, point))
                self._live.pop(point, None)
                return
            self._refused[key] = (str(problem), time.monotonic() + REFUSED_SECONDS)
        # The table is full, the service is unknown, or nobody answers: the
        # loop now gives back everything held (_wanted is empty).

    @staticmethod
    def _only_this_point(problem, same_type_works: bool) -> bool:
        """An object that cannot report, against a controller that has no room.

        A Reject or Abort (no error class), a timeout and any "resources"
        error are about the controller.  "COV subscription failed" is used for
        both: when an object of the same type was accepted, it means no room.
        """
        error_class = getattr(problem, "error_class", None)
        if error_class is None or error_class == ERROR_CLASS_RESOURCES:
            return False
        return not (getattr(problem, "error_code", None) == COV_SUBSCRIPTION_FAILED
                    and same_type_works)

    def stop(self) -> None:
        """Cancel everything held.  Bounded: it gives up on a silent device."""
        with self._cond:
            thread, self._thread = self._thread, None
            self._running = False
            self._target = None
            self._cond.notify_all()
        if thread is not None:
            thread.join(timeout=5)
        for point in list(self._live):
            if not self._cancel(point):
                break
        with self._cond:
            self._live.clear()
            self._values.clear()
            self._skip.clear()
            self._refused.clear()
