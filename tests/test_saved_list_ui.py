"""The console with a point list saved by an earlier session (test_saved_list).

bacpro runs once, opens AHU-1 and is closed.  AV 101 is renamed on the
controller, with the same object count and the same Database_Revision, and
bacpro is started again on the same data folder.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet import simulator as simmod  # noqa: E402
import testenv  # noqa: E402

NEW_NAME = "Renamed On Site"
CHECKS = [
    "the saved points are shown before any value is read",
    "the status bar says the values are being read",
    "alarms are not counted as 0 before anyone has looked",
    "the list is marked as not checked yet",
    "an export waits for the values",
    "the values follow by themselves",
    "the test starts from the old name",
    "no confirmation when the point cannot be checked",
    "a renamed point stops the write and shows its new name",
    "the mark goes once the list has been checked",
    "the confirmation names the point as the controller does now",
    "nothing was written without a confirmation",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    sim = simmod.BacnetSimulator(port=0)
    sim.devices = {1001: sim.devices[1001]}
    point = next(p for p in sim.devices[1001]["points"]
                 if (p["type"], p["instance"]) == (2, 101))
    old_name = point["name"]
    sim.start()
    target = f"127.0.0.1:{sim.port}"
    data = tempfile.mkdtemp(prefix="bacpro-saved-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    try:
        proc, base = start_guarded_app(data, log)
        try:
            urllib.request.urlopen(f"{base}/api/device?address={target}&instance=1001&live=1",
                                   timeout=20).read()
        finally:
            stop_guarded_app(proc, log)
        point["name"] = NEW_NAME
        proc, base = start_guarded_app(data, log)
        try:
            out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/saved_list.js"), base,
                                  target, old_name, NEW_NAME],
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=180, cwd=ROOT)
        finally:
            stop_guarded_app(proc, log)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("saved_list.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {r["id"]: r for r in rows}
    finally:
        sim.stop()


@pytest.mark.parametrize("name", CHECKS)
def test_saved_list_ui(results, name):
    assert name in results, results.get("script completed", list(results))
    assert results[name]["ok"], results[name]["detail"]
