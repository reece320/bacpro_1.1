"""The Command log when the disk refuses the log file, in Chromium.

The data folder's ``audit.jsonl`` is a folder, so no entry can be appended:
the view says how many entries are in memory only and why, marks the entry,
and the CSV export still carries it.  The real app on loopback, in its own
process.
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
    "the command log says an entry could not be saved, and why",
    "the command log says the entry is lost when bacpro stops",
    "the entry itself is marked not saved",
    "the CSV export still carries the entry",
    "no page errors",
]


def os_reason(path, mode):
    """The reason this OS gives for refusing to open ``path`` (a folder).

    Linux says "Is a directory" and Windows "Permission denied"; the check
    is that the view shows whatever reason the OS gave.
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
    data = tempfile.mkdtemp(prefix="bacpro-log-ui-")
    os.mkdir(os.path.join(data, "audit.jsonl"))          # cannot be appended to
    reason = os_reason(os.path.join(data, "audit.jsonl"), "a+b")   # as audit_log opens it
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/command_log_disk.js"), base, reason],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_command_log_disk(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
