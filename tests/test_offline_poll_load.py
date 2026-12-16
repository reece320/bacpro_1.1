"""A controller that goes offline is not sent every batch of a poll at once.

A point load sends its first RPM group on its own, then the rest in parallel.
When the controller had stopped answering, the first group came back empty
after about 1.25 s (RPM attempts, then one plain read from each source
socket), but the device only counts as silent after two seconds with nothing
heard (the liveness rule, which keeps a busy controller from being written
off).  So every remaining group was launched in parallel, each paid its own
RPM timeouts and retries, and ~45 datagrams went to a controller that was not
answering -- 61 on the Linux CI runner, failing test_points' "a handful of
requests, not thousands" (limit 60).

Now, when the first group heard nothing at all, the remaining groups go one
at a time, each only while the device is not yet silent.  The two-second rule
is unchanged, and a controller that was only busy for a moment is still read
in full.
"""
import time

from bacnet.simulator import BacnetSimulator


class Muteable(BacnetSimulator):
    """Stops answering reads while muted (or until ``mute_until``), and counts
    what it was sent meanwhile."""
    mute = False
    mute_until = 0.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.unanswered = {"rp": 0, "rpm": 0}
        self.dropped_at = []            # (time, kind, source port) of each one

    def _drop(self, kind, addr):
        self.unanswered[kind] += 1
        self.dropped_at.append((time.time(), kind, addr[1] if addr else None))

    def _quiet(self):
        return self.mute or time.time() < self.mute_until

    def _handle_read_property(self, apdu, addr, route=None):
        if self._quiet():
            self._drop("rp", addr)
            return None
        return super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if self._quiet():
            self._drop("rpm", addr)
            return None
        return super()._handle_rpm(apdu, addr, route)


def _loaded(server, bsim_factory):
    sim = bsim_factory(cls=Muteable, large_points=300)
    addr = ("127.0.0.1", sim.port)
    server.load_device(addr, 4004, refresh=True)
    server.load_device(addr, 4004, refresh=True)      # batch sizes now known good
    return sim, addr


def test_an_offline_poll_sends_few_requests(server, bsim_factory):
    sim, addr = _loaded(server, bsim_factory)
    sim.mute = True
    try:
        started = time.time()
        data = server.load_device(addr, 4004, refresh=True)
        took = time.time() - started
    finally:
        sim.mute = False
    sent = sim.unanswered["rp"] + sim.unanswered["rpm"]
    assert data["stats"].get("stale"), data["stats"]
    values = [o for o in data["objects"]
              if o["type"] != 8 and o.get("present_value") is not None]
    assert len(values) == 300, "the last values must stay on screen"
    assert took < 10.0, f"{took:.1f}s"
    timeline = " ".join(f"{at - started:.2f}:{kind}@{port}"
                        for at, kind, port in sim.dropped_at)
    assert sent <= 20, (f"{sent} requests to an offline controller {sim.unanswered}; "
                        f"took {took:.2f}s; {timeline}")


def test_a_controller_busy_for_a_moment_is_still_read_in_full(server, bsim_factory):
    sim, addr = _loaded(server, bsim_factory)
    sim.mute_until = time.time() + 1.0       # drops everything for one second
    data = server.load_device(addr, 4004, refresh=True)
    assert sim.unanswered["rpm"] >= 1, "the case needs the first group to go unanswered"
    assert not data["stats"].get("stale"), data["stats"]
    values = [o for o in data["objects"]
              if o["type"] != 8 and o.get("present_value") is not None]
    assert len(values) == 300, f"{len(values)} of 300 read after a one-second stall"
