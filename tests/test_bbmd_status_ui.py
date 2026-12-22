"""The BBMD card in Chromium (friendly-bohr bb27292).

A failing foreign-device renewal is shown with the BBMD's last answer and
the time left before the BBMD drops this PC, instead of "Registered" until
long after the entry expired; Unregister says whether the BBMD confirmed
the removal.  /api/bbmd/status and /api/bbmd/unregister are stubbed in the
browser; everything else is the real app on loopback.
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
    "a healthy registration says when it was last renewed",
    "the dot is on for a healthy registration",
    "a failing renewal is shown with the BBMD's last answer",
    "the time left before the BBMD drops this PC is shown",
    "the dot is off while the renewal fails",
    "unregister says when the BBMD did not confirm the removal",
    "unregister says the entry was removed from the BBMD",
    "nothing from the stubs ran as HTML",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-bbmd-ui-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/bbmd_status.js"), base],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_bbmd_status(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
