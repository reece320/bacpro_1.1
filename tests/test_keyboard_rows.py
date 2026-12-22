"""The point table works from the keyboard (vigilant da67320; WCAG 2.2
success criterion 2.1.1 Keyboard, 2.4.7 Focus Visible).

Point rows took clicks only: a technician on a laptop without a mouse, or
anyone using the keyboard, could not open a point.  Rows are now in the tab
order, Enter or Space opens the point, the arrow keys move between rows
(drawing the rows ahead in the virtualised table), the focused row has an
outline, and focus stays on the same point when the live poll rebuilds the
rows.  Checked in Chromium against the simulator's 297-object site
controller.  Loopback only.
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
    "KB rows are in the tab order", "KB a row takes focus",
    "KB ArrowDown moves to the next row", "KB ArrowUp moves back",
    "KB ArrowDown walks past the first screen of rows",
    "KB the focused row is scrolled into view", "KB the focused row shows a focus outline",
    "KB a live repaint happened during the check",
    "KB focus stays on the same point across a repaint",
    "KB Enter opens the focused point", "KB Space opens the focused point",
    "KB Space does not scroll the table", "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    from bacnet.simulator import BacnetSimulator
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    sim = BacnetSimulator(port=0, site_device=True)
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-kb-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/keyboard_rows.js"), base,
                              f"127.0.0.1:{sim.port}", "5005"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
    finally:
        stop_guarded_app(proc, log)
        sim.stop()
        shutil.rmtree(data, ignore_errors=True)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


@pytest.mark.parametrize("check_id", CHECKS)
def test_keyboard(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
