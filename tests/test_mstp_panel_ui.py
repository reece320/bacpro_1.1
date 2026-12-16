"""The MS/TP sidebar panel adopted from friendly-bohr, in Chromium.

Auto-detect baud and auto MAC are offered and sent; a MAC outside 0-127 is
refused in the page; converter notes, the Test adapter report and the join
hint are shown as text (a hostile string in each never runs as HTML); the
link health line says "In token ring" or "Waiting for the token"; and the
settings are locked while connected.  The serial endpoints are stubbed in
the browser (no converter on a test machine); everything else is the real
app on loopback.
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
    "MSTP ports listed with the converter's name",
    "MSTP a port held by Modbus RTU says so",
    "MSTP converter notes shown as text",
    "MSTP baud offers Auto-detect and 57600",
    "MSTP our MAC defaults to auto",
    "MSTP MAC 200 refused before sending",
    "MSTP adapter report lists each check with its status",
    "MSTP adapter report shows the fix",
    "MSTP adapter test sent the port and auto baud",
    "MSTP a baud heard by the test fills in the baud",
    "MSTP connect sends auto baud, auto MAC, direction and Max Master",
    "MSTP status says in token ring, with the auto MAC",
    "MSTP settings locked while connected",
    "MSTP waiting for the token is shown with the join hint",
    "MSTP nothing in the hints ran as HTML",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-mstp-ui-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/mstp_panel.js"), base],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_mstp_panel(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
