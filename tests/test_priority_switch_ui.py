"""A priority array that arrives after the operator has moved on is not drawn
on the next point.

The drawer stored every Priority_Array answer it got, whichever point it was
asked for.  Open one point, open another before the first answer is in, and
the second point's drawer showed the first point's commands; its relinquish
confirmation listed them as "left in place".

The controller is bacpro's simulator in this process (AHU-1, 1001).  Analog
Value 101 holds 9.9 at priority 8, and its Priority_Array is answered a
second late (inside bacpro's 1.5 s read timeout, so the answer does arrive).
Analog Value 103 ("Spare AV 3") holds nothing and is answered at once.
The console is the real app in a guarded process.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import testenv  # noqa: E402

CHECKS = [
    "the other point's drawer does not show the late priority array",
    "its relinquish confirmation does not list the other point's slot",
    "the slow point still shows its own priority array once it is read",
    "no page errors",
]
SLOW = b"\x0c" + struct.pack(">I", (2 << 22) | 101) + b"\x19\x57"   # RP AV 101 Priority_Array
LATE = 1.0


@pytest.fixture(scope="module")
def run():
    from conftest import free_port, start_guarded_app, stop_guarded_app
    from bacnet.simulator import BacnetSimulator
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")

    timers = []

    class Late(BacnetSimulator):
        def _handle_read_property(self, apdu, addr, route=None):
            if SLOW in apdu:
                answer = super()._handle_read_property
                timer = threading.Timer(LATE, answer, args=(apdu, addr, route))
                timers.append(timer)
                timer.start()
                return None
            return super()._handle_read_property(apdu, addr, route)

    sim = Late(port=free_port())
    point = next(p for p in sim.devices[1001]["points"]
                 if p["type"] == 2 and p["instance"] == 101)
    point["prio"][7] = 9.9
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-prio-switch-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/priority_switch.js"), base,
                              f"127.0.0.1:{sim.port}", "1001", "2:101", "2:103"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("priority_switch.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {"results": {r["id"]: r for r in rows}, "writes": list(sim.write_log)}
    finally:
        stop_guarded_app(proc, log)
        for timer in timers:           # no late answer after the socket is closed
            timer.cancel()
            timer.join()
        sim.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_priority_switch_ui(run, check):
    results = run["results"]
    row = results.get(check)
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    # Plain strings: pytest shortens a list message, which hid the detail.
    why = "; ".join(f"{r['id']}: {r['detail']}" for r in extra)
    assert row is not None, f"not run: {check} ({why or sorted(results)})"
    assert row["ok"], row["detail"]
    assert not extra, why


def test_nothing_was_written(run):
    assert run["writes"] == []
