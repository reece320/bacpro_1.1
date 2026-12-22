"""The console at every size the brief names: 1280x720, 1366x768, 1920x1080,
and 125% and 150% display scaling (brief, Phase 5).

At each size, on discovery, the device list, the points screen with the
drawer closed and open, and the Modbus, Alarms, Command log, Network and
Settings views:

* axe-core finds no WCAG 2.0, 2.1 or 2.2 level A or AA violation;
* the browser console logs no error and the page throws none;
* nothing scrolls sideways.

At 1280x720 the point list shows at least 10 full rows with the drawer
closed and 9 with it open (8 and 7 before Phase 5), the device instance and
address chips are never cut, and "Advanced routing" is not cut to "Advanced
routi...".

axe-core is a test-only tool, like Playwright.  The test finds axe.min.js
from $BACPRO_AXE_JS, or node_modules/axe-core in this checkout (CI installs
it there).  Without it the test is skipped, which fails under
BACPRO_REQUIRE_E2E.

The controller is a simulator on loopback in this process; the console is
the real app in a guarded process.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet import simulator as simmod  # noqa: E402
import testenv  # noqa: E402

SIZES = ["1280x720", "1366x768", "1920x1080", "125pct", "150pct"]
PER_SIZE = [
    "discovery has no WCAG A/AA violations",
    '"Advanced routing" is not cut',
    "device list has no WCAG A/AA violations",
    "points screen has no WCAG A/AA violations",
    "points screen does not scroll sideways",
    "point drawer has no WCAG A/AA violations",
    "points screen with the drawer open does not scroll sideways",
    "the device instance and address are not cut",
] + [f"{view} view {what}" for view in ("modbus", "alarms", "commissioning", "network",
                                         "settings")
     for what in ("has no WCAG A/AA violations", "does not scroll sideways")] + [
    "no console errors",
]


def _fallback_fonts():
    """Fonts of the console's stack that other machines draw with, where this
    one has them: Segoe UI and Arial on Windows, DejaVu Sans (most Linux
    desktops' system-ui) and Liberation Sans (Arial's metrics) on Linux.
    The layout was tuned in Inter; wider text wrapped the toolbar on CI."""
    wanted = {"Segoe UI": "segoeui.ttf", "Arial": "arial.ttf",
              "DejaVu Sans": None, "Liberation Sans": None}
    if os.name == "nt":
        folder = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        return [f for f, file in wanted.items()
                if file and os.path.isfile(os.path.join(folder, file))]
    if not shutil.which("fc-list"):
        return []
    out = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True).stdout
    have = {name.strip() for line in out.splitlines() for name in line.split(",")}
    found = [f for f in wanted if f in have]
    # Windows' taller lines, simulated where Segoe UI is not installed (CI on
    # Windows failed 9 rows in Segoe UI while every Linux font passed).
    if "Liberation Sans" in have:
        found.append("Segoe UI metrics")
    return found


FONTS = _fallback_fonts()
CHECKS = [f"{size}: {name}" for size in SIZES for name in PER_SIZE] + [
    "1280x720: at least 10 full point rows with the drawer closed",
    "1280x720: at least 9 full point rows with the drawer open",
] + [f"1280x720 in {font}: {what}" for font in FONTS
     for what in ("the filter toolbar is one row",
                  "at least 10 full point rows with the drawer closed",
                  "at least 9 full point rows with the drawer open")]


def _axe_js():
    for path in (os.environ.get("BACPRO_AXE_JS"),
                 os.path.join(ROOT, "node_modules", "axe-core", "axe.min.js")):
        if path and os.path.isfile(path):
            return path
    return None


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    axe = _axe_js()
    if axe is None:
        testenv.pytest_skip("axe-core not found (set BACPRO_AXE_JS or npm install axe-core)")
    sim = simmod.BacnetSimulator(port=0)
    sim.devices = {1001: sim.devices[1001]}
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-sizes-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/ui_sizes.js"), base,
                              f"127.0.0.1:{sim.port}", axe, json.dumps(FONTS)],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=600, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("ui_sizes.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {r["id"]: r for r in rows}
    finally:
        stop_guarded_app(proc, log)
        sim.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_ui_sizes(results, check):
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)[:8]}...)"
    assert row["ok"], row["detail"]


def test_ui_sizes_script_has_no_other_failures(results):
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra
