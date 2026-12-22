"""The Modbus RTU sidebar adopted from friendly-bohr, in Chromium.

Converter names and port holders are listed; the transmitter direction is
offered and sent; Find line settings sends the port, unit and direction,
fills in what it found, never replaces the operator's unit id with one
heard from another master, and shows its message as text.  The serial
routes are stubbed in the browser (no converter on a test machine);
everything else is the real app on loopback.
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
    "RTU ports listed with the converter's name",
    "RTU a port held by MS/TP says so",
    "RTU framing offers 8N1 8E1 8O1 8N2",
    "RTU direction offers automatic and both RTS levels",
    "Find line settings sends the port, unit and direction",
    "settings found fill in baud and framing",
    "the finder's message is shown as text",
    "a unit heard from another master does not replace the unit typed",
    "connect sends baud, framing, unit and direction",
    "nothing from the stubs ran as HTML",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-modbus-rtu-ui-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/modbus_rtu_panel.js"), base],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_modbus_rtu_panel(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
