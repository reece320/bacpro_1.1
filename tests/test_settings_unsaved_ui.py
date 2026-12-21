"""Settings the disk will not take, in Chromium.

The data folder's ``settings.json.tmp`` is a folder, so the settings file
can never be written.  The save still applies, but the toast is a warning,
not "Settings saved", and the Settings view says the values last until
bacpro stops.  The real app on loopback, in its own process.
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
    "the toast does not say the settings were saved",
    "the Settings view says the values last until bacpro stops",
    "the change still applies for this session",
    "no page errors",
]


def os_reason(path, mode):
    """The reason this OS gives for refusing to open ``path`` (a folder).

    Linux says "Is a directory" and Windows "Permission denied"; the check
    is that the screen shows whatever reason the OS gave.
    """
    try:
        open(path, mode).close()
    except OSError as exc:
        return exc.strerror
    raise AssertionError(f"{path} opened; the test needs it refused")


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    data = tempfile.mkdtemp(prefix="bacpro-settings-ui-")
    os.mkdir(os.path.join(data, "settings.json.tmp"))     # the file cannot be written
    reason = os_reason(os.path.join(data, "settings.json.tmp"), "w")   # as settings.save opens it
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/settings_unsaved.js"), base, reason],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_settings_unsaved(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
