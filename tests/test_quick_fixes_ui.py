"""Small console details asked for on 22 Dec 2026: the menu says BACnet, every
time is in 24-hour form whatever the browser's language (it was "9:42:01 PM"
beside "21:42:04"), and "/" goes to the point search.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CHECKS = [
    "the menu says BACnet",
    "with no points on screen / does nothing",
    "the scan time is in 24-hour form",
    "/ goes to the point search",
    "the / itself is not typed",
    "inside a box / is an ordinary character",
    "/ does not leave an open write confirmation",
    "the command log is in 24-hour form",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    from bacnet.simulator import BacnetSimulator
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    sim = BacnetSimulator(port=0)
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-qf-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/quick_fixes.js"), base,
                              f"127.0.0.1:{sim.port}"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        sim.stop()
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_quick_fixes(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
