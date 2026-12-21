"""A Binary Input shows the controller's own state text in the drawer
(TEST_REPORT section 4, open risk 12).

The drawer read Active_Text and Inactive_Text together with the priority
array, which is fetched only for commandable objects, so a Binary Input
showed "Active" where the controller says "Proven" or "Alarm".  The texts
now come from their own route, /api/binary_texts, for any binary object.
Since Phase 5 item 7 the table and the CSV export name the state in the
controller's words too ("On (Proven)").

The controller is a simulator on loopback in this process: AHU-1 with BI 101
(active) and BI 103 (inactive) given texts, BI 102 without.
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

CHECKS = [
    "the table names an active state in the device's words",
    "the table names an inactive state in the device's words",
    "the table keeps On/Off for a point without texts",
    "the CSV names the state in the device's words",
    "an active Binary Input shows its Active_Text",
    "an inactive Binary Input shows its Inactive_Text",
    "the state word stays next to the text",
    "a Binary Input without texts shows the plain state",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    sim = simmod.BacnetSimulator(port=0)
    sim.devices = {1001: sim.devices[1001]}
    points = {(p["type"], p["instance"]): p for p in sim.devices[1001]["points"]}
    points[(3, 101)].update(pv=1, texts=("Proven", "No Flow"))
    points[(3, 103)].update(pv=0, texts=("Proven", "No Flow"))
    points[(3, 102)].update(texts=None)
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-bi-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/bi_texts.js"), base,
                              f"127.0.0.1:{sim.port}"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("bi_texts.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {r["id"]: r for r in rows}
    finally:
        stop_guarded_app(proc, log)
        sim.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_bi_texts(results, check):
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values()
             if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra
