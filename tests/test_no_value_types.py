"""One lost batch does not stop a point type from being polled.

A type none of whose points came back in a sweep was dropped from every later
poll while other types answered.  A lost datagram looks the same: the type was
never read again, and its old values lost their "last" mark.
"""
import pytest

import server as srv

PV, SF = 85, 111
ADDRESS, KEY = "127.0.0.1:47999", "ip:('127.0.0.1', 47999)/9"


@pytest.fixture
def sweep(monkeypatch):
    srv._forget_no_value_types()
    state = {"bi": "lost", "asked": []}

    def read(_address, groups, _key, device=None, probe=True):
        out = {}
        for t, i, _props in (spec for group in groups for spec in group):
            state["asked"].append(t)
            if t != 3:
                out[(t, i)] = {PV: 55.0, SF: [0, 0, 0, 0]}
            elif state["bi"] == "ok":
                out[(t, i)] = {PV: 1, SF: [0, 0, 0, 0]}
            elif state["bi"] == "no value":
                out[(t, i)] = {SF: [0, 0, 0, 0]}
        return out
    monkeypatch.setattr(srv, "_parallel_read_many", read)

    def run(rows):
        state["asked"] = []
        return srv.read_live_batch(ADDRESS, rows, device=9)
    yield state, run
    srv._forget_no_value_types()


def points(value):
    return [{"type": 0, "instance": 1, "present_value": 1.0},
            {"type": 3, "instance": 1, "present_value": value},
            {"type": 3, "instance": 2, "present_value": value}]


def test_points_that_had_a_value_are_always_asked_again(sweep):
    state, run = sweep
    rows = points(0)
    for _ in range(6):
        rows = run(rows)
        assert 3 in state["asked"]
        assert [r["stale"] for r in rows] == [False, True, True]
    state["bi"] = "ok"
    rows = run(rows)
    assert [(r["present_value"], r["stale"]) for r in rows[1:]] == [(1, False)] * 2


def test_silence_has_to_repeat_before_a_type_is_dropped(sweep):
    state, run = sweep
    rows = points(None)
    for _ in range(srv.NO_VALUE_SWEEPS):
        run(rows)
        assert 3 in state["asked"]
    run(rows)
    assert 3 not in state["asked"], "a type that never answers costs a timeout every poll"


def test_an_answer_resets_the_count(sweep):
    state, run = sweep
    rows = points(None)
    for _ in range(srv.NO_VALUE_SWEEPS - 1):
        run(rows)
    state["bi"] = "ok"
    run(rows)
    state["bi"] = "lost"
    run(rows)
    run(rows)
    assert 3 in state["asked"]


def test_a_type_that_answers_without_a_value_is_dropped_at_once(sweep):
    state, run = sweep
    state["bi"] = "no value"
    run(points(None))
    run(points(None))
    assert 3 not in state["asked"]


def test_a_dropped_type_is_asked_again_later(sweep, monkeypatch):
    state, run = sweep
    state["bi"] = "no value"
    run(points(None))
    assert not srv._has_value(3, KEY)
    now = srv.time.monotonic()
    monkeypatch.setattr(srv.time, "monotonic", lambda: now + srv.NO_VALUE_TTL + 1)
    assert srv._has_value(3, KEY)
