"""The Command log says when bacpro could not send the log, in Chromium.

When the log could not be fetched, the Command log said "No commands issued
yet": a claim about what was written to the plant, made without the log.

The browser script refuses /api/audit (as the browser would with bacpro
stopped) and then lets it through.  The real app on loopback, in its own
process, with an empty data folder.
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
    "the Command log does not say no commands were issued when it could not read the log",
    "it says the log could not be read",
    "the Command log offers a Retry",
    "once read, an empty log says no commands were issued",
    "no page errors",
]
WHICH = "audit"


@pytest.fixture(scope="module")
def run():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-unreachable-ui-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/view_load_errors.js"), base, WHICH],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_command_log_unreachable(run, check_id):
    harness = [r for r in run if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in run if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
