"""A controller that slows down is read again, not shown as "not answering"
for ever.

A controller that answers in a few milliseconds trains its adaptive timeout
down to the 250 ms floor (inventory.RttModel: three times the p95 round
trip, at least 0.25 s).  If it then slows down (a busy controller, a
congested VPN, a BBMD link over a cellular router) every wait is shorter
than its reply: an RPM waits 0.25 s, its retry 0.45 s, the plain-read probe
0.25 s, and a reply that arrives after its transaction has ended is dropped.
Nothing is ever "heard", so the device counts as silent, and once silent it
gets one 0.25 s try per poll.  Found in the 3c review of the 250 ms floor:
with 0.8 s of latency every poll came back stale for as long as the test ran,
showing the values from before the slowdown, although the controller
answered every request.

Each timeout now doubles the device's timeout, up to the unknown-device
default, until a reply is timed again (inventory.RttModel.missed).  Here
the slowdown is wire latency (replies overlap, sim.latency).
"""
import time

import pytest

from bacnet.simulator import BacnetSimulator


class Busy(BacnetSimulator):
    """Takes ``delay`` seconds to process each RPM, one at a time."""
    delay = 0.0

    def _handle_rpm(self, apdu, addr, route=None):
        if self.delay:
            time.sleep(self.delay)
        return super()._handle_rpm(apdu, addr, route)


def _fresh_values(data):
    return {o["instance"]: o.get("present_value") for o in data["objects"]
            if o["type"] == 0}


@pytest.mark.parametrize("slowdown", ["latency 0.8 s"])
def test_a_controller_that_slows_down_is_read_again(server, bsim_factory, slowdown):
    sim = bsim_factory(cls=Busy, large_points=300)
    addr = ("127.0.0.1", sim.port)
    key = server._dev_key(addr, 4004)
    server.load_device(addr, 4004, refresh=True)
    server.load_device(addr, 4004, refresh=True)
    assert server.inv.timeout_for(key, 1.5) == pytest.approx(0.25), \
        "the case needs a controller trained down to the floor"

    # New values on the controller, so last values on screen cannot pass
    # for fresh ones.
    for point in sim.devices[4004]["points"]:
        point["pv"] = 55.0 + point["instance"] % 7
    if slowdown.startswith("latency"):
        sim.latency = 0.8
    else:
        sim.delay = 0.2
    # A poll is done with the slowdown when the device answered and every
    # row was read in it.  A poll that answered but lost a batch is not:
    # its rows are marked stale (test_partial_sweep), and the next poll
    # must read them.
    polls = []
    try:
        for _ in range(4):
            started = time.time()
            data = server.load_device(addr, 4004, refresh=True)
            unread = sum(1 for o in data["objects"] if o.get("stale"))
            polls.append((round(time.time() - started, 2), bool(data["stats"].get("stale")), unread))
            if not data["stats"].get("stale") and not unread:
                break
            time.sleep(0.5)
    finally:
        sim.latency = 0
        sim.delay = 0
    assert not polls[-1][1], f"still 'not answering' after {len(polls)} polls: {polls}"
    assert not polls[-1][2], f"rows still not read after {len(polls)} polls: {polls}"
    values = _fresh_values(data)
    want = {p["instance"]: 55.0 + p["instance"] % 7 for p in sim.devices[4004]["points"]}
    wrong = {i: v for i, v in values.items()
             if v is None or abs(float(v) - want[i]) > 0.01}
    assert not wrong, f"{len(wrong)} of 300 not the controller's current value: " \
                      f"{list(wrong.items())[:3]}; polls {polls}"


def test_the_backoff_doubles_to_the_unknown_default_and_a_reply_resets_it():
    from inventory import RttModel
    model = RttModel()
    for _ in range(5):
        model.record(0.004)
    assert model.timeout() == pytest.approx(0.25)
    seen = []
    for _ in range(4):
        model.missed()
        seen.append(round(model.timeout(), 3))
    assert seen == [0.5, 1.0, 1.5, 1.5]
    model.record(0.004)
    assert model.timeout() == pytest.approx(0.25)


def test_a_timeout_learned_above_the_default_is_not_lengthened():
    """An offline controller whose replies used to take a second keeps its
    learned timeout: the backoff only climbs back to what an unknown device
    gets, so an offline poll costs no more than it did."""
    from inventory import RttModel
    model = RttModel()
    for _ in range(5):
        model.record(1.0)
    assert model.timeout() == pytest.approx(3.0)
    model.missed()
    model.missed()
    assert model.timeout() == pytest.approx(3.0)
