"""The "BACnet/IP UDP port" setting in Chromium (Section 5 build).

A bad port is refused with the reason and nothing is saved; a good one is
saved, the receiver moves to it at once, and the status bar and the Network
view show the port in use.  The real app on loopback, in its own process.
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
    "the Adapters section shows the BACnet/IP UDP port at 47808",
    "a port below 1024 is refused with the reason",
    "nothing is saved when the port is refused",
    "a good port is saved and the receiver moves to it",
    "the status bar shows the port in use",
    "the Network view shows the port in use",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import free_port, start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-port-ui-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/settings_port.js"), base,
                              str(free_port())],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_settings_port(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
