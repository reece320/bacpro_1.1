"""A PC clock that is set back does not stop bacpro.

Durations and deadlines were taken from the wall clock.  After it was set back
(NTP, a technician fixing the time) a list read "an hour from now" counted as
fresh, so polls answered from memory, unmarked, until the clock caught up.
"""
import os
import re
import time

import inventory as inv
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_polls_go_on_after_the_clock_is_set_back(server, bsim_factory, monkeypatch):
    sim = bsim_factory(large_points=20)
    address = f"127.0.0.1:{sim.port}"
    server.load_device(address, 4004)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() - 3600)
    time.sleep(2.1)                       # past the "just read" window
    before = sim.requests
    server.load_device(address, 4004)
    assert sim.requests > before, "the poll was answered from memory"


def test_quarantine_does_not_grow_with_the_clock(monkeypatch):
    for _ in range(inv.BREAK_THRESHOLD):
        inv.breaker_fail("clock", "test")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() - 3600)
    try:
        assert inv.breaker_state("clock")["retry_in"] <= inv.BREAK_SECONDS
    finally:
        inv.breaker_reset("clock")


# Compared with a time saved on disk: that has to be the wall clock.
WALL = {("server.py", 'if time.time() - blob.get("saved_at", 0) > ttl:')}


@pytest.mark.parametrize("name", [
    "server.py", "inventory.py", "run.py", "cov.py", "bacnet/client.py", "bacnet/mstp.py",
    "modbus/api.py", "modbus/master.py", "modbus/slave.py"])
def test_no_duration_or_deadline_uses_the_wall_clock(name):
    maths = re.compile(r"time\.time\(\)\s*[-+<>]|[-+<>]=?\s*time\.time\(\)")
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        bad = [f"{n}: {line.strip()}" for n, line in enumerate(handle, 1)
               if maths.search(line) and (name, line.strip()) not in WALL]
    assert not bad, bad
