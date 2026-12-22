"""The "Network load" setting bounds what bacpro puts on a live network.

From claude/safety-review-v1.9 (b9fd19a), test_wire_gate_caps_in_flight_
requests.  A controller that does not implement ReadPropertyMultiple is read
one property at a time, and that fallback used to fan out up to 32 parallel
ReadProperty requests at a single controller.  The limits now live in the
BACnet client (every request passes through it) and come from the setting.

Ported with one change: the counter wraps ``_transact_once``, the point at
which a request actually goes on the wire.  safety-review's gate sat in
server.py around ``_transact``, so it counted there; here a request that is
queued for a slot inside ``_transact`` has not been sent and is not in
flight.

Balanced's cap was 4 (decision A).  Since 22 Dec 2026 it starts at 4 and may
rise to 8 on a controller that copes, by the owner's choice; when it rises and
when it falls is tested in test_adaptive_limit.py.
"""
import threading

import pytest

import settings


@pytest.fixture
def counted(server):
    client = server.ip_client
    counter = {"now": 0, "peak": 0}
    guard = threading.Lock()
    original = client._transact_once

    def wrapped(*args, **kwargs):
        with guard:
            counter["now"] += 1
            counter["peak"] = max(counter["peak"], counter["now"])
        try:
            return original(*args, **kwargs)
        finally:
            with guard:
                counter["now"] -= 1
    client._transact_once = wrapped
    yield counter
    client._transact_once = original
    settings.update(net_pace="balanced")


@pytest.mark.parametrize("pace, limit", [("balanced", 8), ("gentle", 1), ("fast", 8)])
def test_pace_caps_requests_in_flight_per_controller(server, bsim_factory, counted,
                                                     pace, limit):
    sim = bsim_factory(refuse_rpm=True, latency=0.01)
    settings.update(net_pace=pace)
    counted["peak"] = 0
    data = server.load_device(("127.0.0.1", sim.port), 1001, refresh=True)
    named = sum(1 for o in data["objects"] if o.get("name") and o["type"] != 8)
    assert named >= 20, "the no-RPM controller must still be read in full"
    assert counted["peak"] <= limit, counted["peak"]
    if pace != "gentle":
        assert counted["peak"] > 1, "the limit is a cap, not a serialiser"


def test_pace_setting_is_validated():
    assert settings.update(net_pace="ludicrous")["net_pace"] == "balanced"
    assert settings.update(net_pace="gentle")["net_pace"] == "gentle"
    settings.update(net_pace="balanced")


def test_router_limit_follows_the_setting(server):
    client = server.ip_client
    for pace, expected in (("gentle", (1, 1, 1)), ("balanced", (4, 2, 1)),
                           ("fast", (8, 4, 2))):
        settings.update(net_pace=pace)
        assert client._limits() == expected
    settings.update(net_pace="balanced")


def test_a_poll_reports_how_long_its_sweep_took(server, bsim_factory):
    """The console stretches its poll interval to four sweep-times (app.js
    pollDelay), so the server must say how long a value sweep took."""
    import time
    sim = bsim_factory(latency=0.02)
    addr = ("127.0.0.1", sim.port)
    first = server.load_device(addr, 1001, refresh=True)
    assert first["stats"]["sweep_ms"] is None          # a walk, not a sweep
    time.sleep(2.1)                                    # past the reuse window
    polled = server.load_device(addr, 1001, refresh=False)
    assert isinstance(polled["stats"]["sweep_ms"], int)
    assert polled["stats"]["sweep_ms"] >= 20
