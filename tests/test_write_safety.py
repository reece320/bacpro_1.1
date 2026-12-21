"""Write and relinquish safety rules brought across from
claude/safety-review-v1.9 (b9fd19a) and combined with main's D-01/D-02 guards.

The priority array is shared with every other system on the site: fire and
smoke control (P1-P2), critical equipment (P5), minimum on/off (P6), the BMS
front end and the controller's own program (often P16).  bacpro must only
ever release what it put there itself, and must never send a value a
controller could act on in a way nobody intended (NaN, infinity, state 0, a
typo read as Inactive).

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import pytest

PV = 85


def _addr(sim):
    return ("127.0.0.1", sim.port)


def _occupied(server, sim, obj_type, inst):
    arr = server.link_read(_addr(sim), obj_type, inst, 87, device=1001)
    return [i + 1 for i, v in enumerate(arr[:16]) if v is not None]


def _body(sim, **extra):
    body = {"address": f"127.0.0.1:{sim.port}", "object_type": 1, "instance": 101,
            "device_instance": 1001}
    body.update(extra)
    return body


def _sent(sim, since):
    return [(e["priority"], e["outcome"]) for e in sim.write_log[since:]]


@pytest.fixture
def held(server, api, bsim):
    """AO 101 held by other systems at P2 and P16, and by bacpro at P8, P10."""
    server.WRITTEN.clear()
    server.load_device(_addr(bsim), 1001, refresh=True)
    server.link_write(_addr(bsim), 1, 101, PV, 99.0, priority=2, device=1001)
    server.link_write(_addr(bsim), 1, 101, PV, 22.0, priority=16, device=1001)
    for prio, val in ((8, 11.0), (10, 12.0)):
        res = api.post("/api/write", json=_body(bsim, value=val, priority=prio))
        assert res.status_code == 200, res.get_json()
    assert _occupied(server, bsim, 1, 101) == [2, 8, 10, 16]
    yield bsim
    for slot in range(1, 17):
        server.link_write(_addr(bsim), 1, 101, PV, None, priority=slot, device=1001)
    server.WRITTEN.clear()


def test_relinquish_all_releases_only_bacpros_own_slots(server, api, held):
    res = api.post("/api/write", json=_body(held, relinquish=True,
                                            relinquish_all=True, priority=8))
    assert res.status_code == 200, res.get_json()
    assert sorted(res.get_json()["audit"]["priorities_cleared"]) == [8, 10]
    assert _occupied(server, held, 1, 101) == [2, 16], \
        "life-safety P2 or the program's P16 was released"


def test_relinquish_all_never_releases_bacpros_slot_above_the_operator(server, api, held):
    """D-01 still holds: an owned P3 is above an operator relinquish at P8."""
    res = api.post("/api/write", json=_body(held, value=13.0, priority=3))
    assert res.status_code == 200, res.get_json()
    res = api.post("/api/write", json=_body(held, relinquish=True,
                                            relinquish_all=True, priority=8))
    assert res.status_code == 200, res.get_json()
    assert sorted(res.get_json()["audit"]["priorities_cleared"]) == [8, 10]
    assert _occupied(server, held, 1, 101) == [2, 3, 16]


def test_api_relinquish_default_is_owned_slots_only(server, api, held):
    """A direct API caller that sends no relinquish_all must get the same rule."""
    res = api.post("/api/write", json=_body(held, relinquish=True, priority=8))
    assert res.status_code == 200, res.get_json()
    assert 16 in _occupied(server, held, 1, 101)
    assert 2 in _occupied(server, held, 1, 101)


def test_relinquish_without_priority_and_nothing_owned_is_refused(server, api, bsim):
    server.WRITTEN.clear()
    server.load_device(_addr(bsim), 1001, refresh=True)
    server.link_write(_addr(bsim), 1, 101, PV, 22.0, priority=16, device=1001)
    since = len(bsim.write_log)
    res = api.post("/api/write", json=_body(bsim, relinquish=True, relinquish_all=True))
    assert res.status_code == 400, res.get_json()
    assert "Choose the priority" in res.get_json()["error"]
    assert _sent(bsim, since) == [], "a relinquish was sent without a priority"
    server.link_write(_addr(bsim), 1, 101, PV, None, priority=16, device=1001)


def test_relinquish_without_priority_releases_only_owned(server, api, held):
    res = api.post("/api/write", json=_body(held, relinquish=True, relinquish_all=True))
    assert res.status_code == 200, res.get_json()
    assert sorted(res.get_json()["audit"]["priorities_cleared"]) == [8, 10]
    assert _occupied(server, held, 1, 101) == [2, 16]


@pytest.mark.parametrize("payload", [
    {"value": 5.0, "priority": 6},
    {"relinquish": True, "priority": 6},
], ids=["write", "relinquish"])
def test_priority_6_is_refused(server, api, bsim, payload):
    """135 clause 19.2: priority 6 is the device's own minimum on/off slot."""
    server.load_device(_addr(bsim), 1001, refresh=True)
    since = len(bsim.write_log)
    res = api.post("/api/write", json=_body(bsim, **payload))
    assert res.status_code == 400, res.get_json()
    assert "reserved" in res.get_json()["error"]
    assert _sent(bsim, since) == []


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity",
                                   float("inf"), 1e39, -1e39, True, "abc", ""],
                         ids=lambda v: repr(v))
def test_analog_value_must_be_a_finite_real(server, api, bsim, value):
    server.load_device(_addr(bsim), 1001, refresh=True)
    since = len(bsim.write_log)
    res = api.post("/api/write", json=_body(bsim, value=value, priority=8))
    assert res.status_code == 400, (value, res.get_json())
    assert _sent(bsim, since) == []


@pytest.mark.parametrize("value", ["maybe", "open", "2", "-1", "0.5", "yes please"],
                         ids=lambda v: repr(v))
def test_binary_garbage_is_refused_not_written_inactive(server, api, bsim, value):
    """main's encoder turned any unrecognised text into Inactive (0)."""
    server.load_device(_addr(bsim), 1001, refresh=True)
    since = len(bsim.write_log)
    res = api.post("/api/write", json=_body(bsim, object_type=5, instance=101,
                                            value=value, priority=8))
    assert res.status_code == 400, (value, res.get_json())
    assert _sent(bsim, since) == []


@pytest.mark.parametrize("value", [0, -1, 1.5, "0"], ids=lambda v: repr(v))
def test_multistate_value_must_be_a_state_number(server, api, bsim, value):
    server.load_device(_addr(bsim), 1001, refresh=True)
    since = len(bsim.write_log)
    res = api.post("/api/write", json=_body(bsim, object_type=14, instance=101,
                                            value=value, priority=8))
    assert res.status_code == 400, (value, res.get_json())
    assert _sent(bsim, since) == []


@pytest.mark.parametrize("value, expected", [
    (True, 1), (False, 0), (1, 1), (0, 0), ("active", 1), ("Inactive", 0),
    ("on", 1), ("off", 0), ("true", 1), ("false", 0)])
def test_valid_binary_values_still_write(server, api, bsim, value, expected):
    server.load_device(_addr(bsim), 1001, refresh=True)
    res = api.post("/api/write", json=_body(bsim, object_type=5, instance=101,
                                            value=value, priority=8))
    assert res.status_code == 200, res.get_json()
    got = server.link_read(_addr(bsim), 5, 101, PV, device=1001)
    assert int(bool(got)) == expected
    server.link_write(_addr(bsim), 5, 101, PV, None, priority=8, device=1001)


def test_default_priority_is_never_6():
    import settings
    try:
        assert settings.update(write_priority=6)["write_priority"] == 8
        assert settings.update(write_priority=7)["write_priority"] == 7
    finally:
        settings.reset()
