"""The simulator answers a large controller in linear time (friendly-bohr
248c89b: "indexed point and object-list lookups, 20,000-point fixture
116 s -> 5.5 s").

Every property read scanned the whole point list, and every Object_List
element read rebuilt the whole list.  Reading a 20,000-point controller
was then quadratic inside the simulator.  The 10,000-object load time in
TEST_REPORT and the Phase 4 benchmarks would have measured the simulator,
not bacpro.

The bound below is loose (a quadratic lookup over 20,000 points takes
tens of seconds, the indexed one a fraction of one).  The test also
checks that lookups still find points added after the first read, and
that the first of two points sharing an identifier wins, as with the
linear scan.
"""
from __future__ import annotations

import time

from bacnet.simulator import BacnetSimulator, P_OBJECT_LIST, P_PRESENT_VALUE, _point

N = 20000


def _large():
    sim = BacnetSimulator(port=0, large_points=N)   # never started: no socket
    return sim, sim.devices[4004]


def test_reading_every_point_of_a_20000_point_controller_is_fast():
    sim, device = _large()
    started = time.perf_counter()
    for i in range(N):
        value, kind = sim._lookup(0, 1000 + i, P_PRESENT_VALUE, None, device=device)
        assert value is not None, i
    took = time.perf_counter() - started
    assert took < 5.0, f"{N} present-value reads took {took:.1f} s"


def test_reading_the_object_list_element_by_element_is_fast():
    sim, device = _large()
    started = time.perf_counter()
    count, _ = sim._lookup(8, 4004, P_OBJECT_LIST, 0, device=device)
    assert count == N + 1
    for index in range(1, count + 1):
        item, kind = sim._lookup(8, 4004, P_OBJECT_LIST, index, device=device)
        assert kind == "objid", (index, kind)
    took = time.perf_counter() - started
    assert took < 5.0, f"{count} Object_List element reads took {took:.1f} s"


def test_a_point_added_after_the_first_read_is_found_and_listed():
    sim, device = _large()
    assert sim._lookup(2, 77, P_PRESENT_VALUE, None, device=device) == (None, None)
    device["points"].append(_point(2, 77, "Added later", "", 5.0, 62))
    value, _ = sim._lookup(2, 77, P_PRESENT_VALUE, None, device=device)
    assert value == 5.0
    count, _ = sim._lookup(8, 4004, P_OBJECT_LIST, 0, device=device)
    assert count == N + 2
    assert sim._lookup(8, 4004, P_OBJECT_LIST, count, device=device)[0] == (2, 77)


def test_the_first_of_two_points_with_one_identifier_answers():
    sim, device = _large()
    device["points"].append(_point(0, 1000, "Duplicate", "", -1.0, 62))
    value, _ = sim._lookup(0, 1000, P_PRESENT_VALUE, None, device=device)
    assert value == 20.0
