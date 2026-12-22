"""A device opened mid-scan is named as the controller names itself.

The scan lists a device as soon as it answers Who-Is, under a placeholder
("Device-431001") until it has read the Device object.  An operator who
opened the device in that window kept the placeholder in the header and in
every write confirmation, although loading the points had already read the
controller's own name.  The confirmation is how the operator catches a
wrong target, so it must carry the name the controller gives itself.

The controller is a bacpypes3 device on loopback; the console is the real
app in a guarded process.  Nothing is written (the confirmation is
cancelled).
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
    "the device was opened while the scan was still reading it",
    "the header names the controller once its points load",
    "the write confirmation names the controller",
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
    data = tempfile.mkdtemp(prefix="bacpro-name-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/name_mid_scan.js"), base,
                              f"127.0.0.1:{dev.port}", str(INST), "B3-NoPA"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("name_mid_scan.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {"results": {r["id"]: r for r in rows}, "writes": list(writes)}
    finally:
        stop_guarded_app(proc, log)
        dev.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_name_mid_scan(run, check):
    results = run["results"]
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra


def test_nothing_was_written(run):
    assert run["writes"] == []
