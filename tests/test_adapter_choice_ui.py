"""The adapter in the scan panel is the adapter the scan uses.

With a "Preferred adapter" saved, the panel said "All adapters" and "Broadcasting
on every local subnet" while every scan went out of the saved one; and once an
adapter had been used, choosing "All adapters" did not release it.  The same
page checks that an untouched command box holds the point's value: 0.004 was
offered as 0.00, so pressing Write changed the point.

The controller is a bacpypes3 device on loopback; nothing is written.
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
    "the panel shows the preferred adapter",
    "a scan uses the adapter shown",
    "all adapters is sent as a choice",
    "the command box starts from the value itself",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    from b3stack import B3Stack
    from test_no_priority_array import INST, _objects
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    testenv.pytest_importorskip("bacpypes3")
    dev = B3Stack(_objects, INST).start()
    data = tempfile.mkdtemp(prefix="bacpro-adapter-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/adapter_choice.js"), base,
                              f"127.0.0.1:{dev.port}", str(INST)],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("adapter_choice.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {r["id"]: r for r in rows}
    finally:
        stop_guarded_app(proc, log)
        dev.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_adapter_choice(results, check):
    row = results.get(check)
    assert row is not None, f"not run: {check} ({results})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra
