"""An unreadable settings file, in Chromium.

The data folder's settings.json is cut short, as a crash part-way through a
save would leave it.  The console says at start that bacpro is on the
defaults and where the file was kept, the Settings view says so, a save
clears it, and the site's file is still there afterwards.  The real app on
loopback, in its own process.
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

BROKEN = '{"version": 3, "bacnet_port": 47809, "poll_ms": 40'

CHECKS = [
    "the console says at start that bacpro is on the defaults",
    "the warning says where the file was kept",
    "the Settings view says the defaults are in use",
    "a save clears the warning",
    "no page errors",
]


@pytest.fixture(scope="module")
def run():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-unreadable-ui-")
    with open(os.path.join(data, "settings.json"), "w", encoding="utf-8") as fh:
        fh.write(BROKEN)
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/settings_unreadable.js"), base],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
    try:
        with open(os.path.join(data, "settings.json.unreadable"), encoding="utf-8") as fh:
            kept = fh.read()
    except OSError:
        kept = None
    shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows, kept


@pytest.mark.parametrize("check_id", CHECKS)
def test_settings_unreadable(run, check_id):
    results, _kept = run
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]


def test_the_sites_file_survives_the_save(run):
    _results, kept = run
    assert kept == BROKEN
