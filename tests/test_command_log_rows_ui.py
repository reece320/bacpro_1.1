"""Every kind of Command log entry, in Chromium.

The Command log drew every entry as if it were a point write: a settings
change, a cache clear, a BBMD registration, an MS/TP connection or an
adapter check showed a blank name and an empty red pill where the outcome
goes, and a refused BBMD registration was counted as ok in the header while
the CSV export called it failed.  Each row now says what was done, and its
outcome follows the export's rule (audit_log._row).

The log is seeded with one entry of each kind, in the shape server.py and
modbus/api.py write them, before the app starts; the real app on loopback,
in its own process.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CHECKS = [
    "no row shows an empty or unknown outcome",
    "every row names what was done",
    "each outcome badge is coloured by its outcome",
    "a settings change names what changed and is ok",
    "a refused BBMD registration is shown failed",
    "a cache clear says what and how many",
    "an MS/TP connection shows port, baud and MAC",
    "an adapter check shows its verdict",
    "a Modbus line search shows its result, not a blank unit",
    "the header counts agree with the rows",
    "no page errors",
]

NOW = time.time() - 60
ENTRIES = [
    {"time": NOW + 1, "action": "settings", "changed": ["poll_ms"]},
    {"time": NOW + 2, "action": "settings-reset"},
    {"time": NOW + 3, "action": "cache-clear", "what": "all", "removed": 12},
    {"time": NOW + 4, "action": "bbmd-register", "target": "192.168.1.10", "ttl": 300,
     "ok": False},
    {"time": NOW + 5, "action": "bbmd-unregister", "ok": True, "message": "Deleted"},
    {"time": NOW + 6, "action": "mstp-connect", "port": "/dev/ttyUSB0", "baud": 38400,
     "mac": 3, "max_master": 127, "adapter": "FTDI FT232R"},
    {"time": NOW + 7, "action": "adapter-check", "port": "/dev/ttyUSB0",
     "adapter": "FTDI FT232R", "verdict": "fail"},
    {"type": "modbus-detect", "target": "/dev/ttyUSB1",
     "result": "Found 2 units at 9600 8N1", "time": NOW + 8},
    {"time": NOW + 9, "device": "AHU-1", "address": "127.0.0.1:47808", "object": "AV 1",
     "point": "Supply setpoint", "value": 21.5, "priority": 8, "action": "write",
     "outcome": "ok", "elapsed_ms": 40, "error": None},
    {"time": NOW + 10, "device": "AHU-1", "address": "127.0.0.1:47808", "object": "AV 2",
     "point": "Return setpoint", "value": 19, "priority": 8, "action": "write",
     "outcome": "failed", "elapsed_ms": 900, "error": "write-access-denied"},
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-log-rows-")
    with open(os.path.join(data, "audit.jsonl"), "w", encoding="utf-8") as fh:
        for entry in ENTRIES:
            fh.write(json.dumps({**entry, "timestamp": entry["time"]}) + "\n")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/command_log_rows.js"), base],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


def test_the_seeded_entries_get_the_export_outcomes():
    """The UI is checked against the export's rule: pin that rule here."""
    import audit_log
    outcomes = [audit_log._row(e)[audit_log.CSV_FIELDS.index("outcome")] for e in ENTRIES]
    assert outcomes.count("failed") == 2 and outcomes.count("ok") == 8, outcomes


@pytest.mark.parametrize("check_id", CHECKS)
def test_command_log_rows(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
