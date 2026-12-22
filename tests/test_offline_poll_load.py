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
    # Each attempt walks the source ladder: one datagram per source socket
    # (this adapter's socket, the 47808 receiver, one per other adapter), so
    # the total scales with the PC's adapters -- 15 here with one, 21 on the
    # two-adapter CI runner against a flat limit of 20 (run 49910091843).
    # Count rounds instead: the first group's proven rung, its two RPM
    # attempts and one plain read, then at most two attempts of the next
    # group before the controller counts as silent.  Before 9b712f1 every
    # group went out in parallel: 15 rounds.
    sockets = len({port for _at, _kind, port in sim.dropped_at})
    assert sent <= 5 * sockets + 1, (
        f"{sent} requests from {sockets} source sockets to an offline controller "
        f"{sim.unanswered}; took {took:.2f}s; {timeline}")


def test_a_controller_busy_for_a_moment_is_still_read_in_full(server, bsim_factory):
    sim, addr = _loaded(server, bsim_factory)
    sim.mute_until = time.time() + 1.0       # drops everything for one second
    data = server.load_device(addr, 4004, refresh=True)
    assert sim.unanswered["rpm"] >= 1, "the case needs the first group to go unanswered"
    assert not data["stats"].get("stale"), data["stats"]
    values = [o for o in data["objects"]
              if o["type"] != 8 and o.get("present_value") is not None]
    assert len(values) == 300, f"{len(values)} of 300 read after a one-second stall"


def test_a_retry_is_not_sent_once_the_controller_counts_as_silent(server, bsim_factory):
    """read_many decided "two attempts" when it started.  A controller that
    crossed the silence line (two misses and two seconds with nothing heard)
    during the first attempt was still sent the second, one datagram per
    source socket: the bulk of the extra requests the offline poll sent on a
    runner with two adapters (21 against 15).  The rule already gives a silent
    controller a single try; it now applies when it becomes silent mid-call."""
    sim, addr = _loaded(server, bsim_factory)
    key = server._dev_key(addr, 4004)
    specs = [(0, i, [85]) for i in range(1, 21)]      # wide: no single-read probe
    timeout = 0.6
    sim.mute = True
    try:
        # Nothing heard for 1.8 s and two misses: silent 0.2 s into the read.
        with server._LIVENESS_GUARD:
            server._LIVENESS[key] = {"misses": 2, "heard": time.monotonic() - 1.8}
        assert not server.device_silent(key)
        started = time.time()
        server.read_many(addr, specs, timeout=timeout, device=4004)
        took = time.time() - started
    finally:
        sim.mute = False
    ports = {port for _at, _kind, port in sim.dropped_at}
    sent = sim.unanswered["rpm"] + sim.unanswered["rp"]
    timeline = " ".join(f"{at - started:.2f}:{kind}@{port}"
                        for at, kind, port in sim.dropped_at)
    assert server.device_silent(key)
    # One pass of the ladder: one datagram per source socket, plus the
    # proven (pinned) rung that leads it.
    assert sent <= len(ports) + 1, (f"{sent} datagrams from {len(ports)} sockets in "
                                    f"{took:.2f}s: {timeline}")
    assert took < timeout * 1.5, f"{took:.2f}s"


class _CoarseClock:
    """``time`` as Python 3.11 on Windows has it: ``time.time()`` moves in
    steps of about 15.6 ms (GetSystemTimeAsFileTime; 3.13 changed to the
    precise call).  Everything else is the real module."""
    TICK = 1 / 64

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return (time.time() // self.TICK) * self.TICK


def test_a_sweep_that_heard_nothing_counts_as_silent_on_a_coarse_clock(server, monkeypatch):
    """Found by the Windows CI run 49966632879 (Python 3.11): the offline poll
    above sent four RPM groups at once from one socket (19 datagrams from two
    sockets, limit 11).  The poll starts within a few milliseconds of the last
    reply of the previous one, so on a clock that moves in 15.6 ms steps
    "heard" and the sweep's start mark were the same number.  silent_since
    compared them with ``<`` and so decided the probe group had heard
    something: the remaining groups went out in parallel instead of one at a
    time.  Whether a reply came after the mark is now a count of replies, not
    a clock reading."""
    monkeypatch.setattr(server, "time", _CoarseClock())
    key = "coarse-clock|1"
    try:
        # A reply, then the sweep starts in the same tick and hears nothing.
        server._heard(key)
        mark = server.liveness_mark(key)
        server._missed(key)
        assert server.silent_since(key, mark), "nothing was heard after the mark"
        # The sweep starts, then a reply comes in the same tick: not silent.
        mark = server.liveness_mark(key)
        server._missed(key)
        server._heard(key)
        server._missed(key)
        assert not server.silent_since(key, mark), "a reply came after the mark"
    finally:
        with server._LIVENESS_GUARD:
            server._LIVENESS.pop(key, None)
