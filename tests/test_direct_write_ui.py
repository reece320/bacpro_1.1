"""The console offers a direct write, never a priority and a Relinquish, on
a value object without a priority array (see test_no_priority_array.py).

The controller is a bacpypes3 device on loopback in this process; the
console is the real app in a guarded process.  The bacpypes3 object's own
state shows what reached the device.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import testenv  # noqa: E402

CHECKS = [
    "the drawer says the point has no priority array",
    "no priority is offered",
    "no Relinquish is offered",
    "no priority-array table is drawn",
    "the confirmation names a direct write with no priority",
    "the confirmation names the point",
    "the result says it was a direct write",
    "a commandable value object keeps its priority and Relinquish",
    "no page errors",
]


@pytest.fixture(scope="module")
def run():
    from conftest import start_guarded_app, stop_guarded_app
    from b3stack import B3Stack
    from test_no_priority_array import INST, _objects
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    testenv.pytest_importorskip("bacpypes3")
    dev = B3Stack(_objects, INST).start()
    writes = []
    original = dev.app.do_WritePropertyRequest

    async def counting(apdu):
        writes.append(apdu)
        return await original(apdu)

    dev.app.do_WritePropertyRequest = counting
    data = tempfile.mkdtemp(prefix="bacpro-direct-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/direct_write.js"), base,
                              f"127.0.0.1:{dev.port}", str(INST)],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("direct_write.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {"results": {r["id"]: r for r in rows}, "writes": list(writes),
               "pv": int(dev.attr("multi-state-value,1", "presentValue"))}
    finally:
        stop_guarded_app(proc, log)
        dev.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_direct_write_ui(run, check):
    results = run["results"]
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra


def test_the_device_received_one_write_without_a_priority(run):
    assert len(run["writes"]) == 1, run["writes"]
    assert run["writes"][0].priority is None
    assert run["pv"] == 2
