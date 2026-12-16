"""Controllers that miss the scan's summary read are recovered, in the browser.

Ported from claude/vigilant-pasteur-20dy6u (12256f8, 12ef110), where these
were field reports: a busy trunk or a controller mid-reboot answers Who-Is and
then misses its Device-object read, and the operator was left with
"Unreadable" rows and a "Could not load device" page although the controller
answered a moment later.

* one automatic retry after a scan re-reads them, without a click;
* the Retry button re-reads the rest;
* Diagnose asks the device on the port it answered from, and a working route
  loads the controller at once;
* a successful load marks its scan row Operational, so the summary, the
  sidebar and the retry count agree with what is on screen.

Three one-controller simulators (bacpro's own, for UDP plumbing only) start
muted; the browser script unmutes each by deleting a flag file. Loopback only,
and the app runs under the network guard.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet import simulator as simmod  # noqa: E402
import testenv  # noqa: E402


class _Muted(simmod.BacnetSimulator):
    """One controller that answers Who-Is but no read while its flag exists."""

    def __init__(self, instance, flag, **kwargs):
        super().__init__(**kwargs)
        self.devices = {instance: self.devices[instance]}
        self.flag = flag
        open(flag, "w").close()

    def _muted(self):
        return os.path.exists(self.flag)

    def _handle_read_property(self, apdu, addr, route=None):
        if not self._muted():
            return super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if not self._muted():
            return super()._handle_rpm(apdu, addr, route)


def _need_browser():
    if not shutil.which("node"):
        testenv.pytest_skip("node is not installed")
    probe = subprocess.run(["node", "-e", "require('playwright')"], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
    if probe.returncode != 0:
        testenv.pytest_skip("playwright (node) not available")


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    _need_browser()
    flags = tempfile.mkdtemp(prefix="bacpro-flags-")
    sims = {name: _Muted(inst, os.path.join(flags, f"{name}.mute"), port=0)
            for name, inst in (("A", 1001), ("B", 2002), ("C", 3003))}
    for sim in sims.values():
        sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-recovery-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        targets = ",".join(f"127.0.0.1:{sims[n].port}" for n in "ABC")
        out = subprocess.run(
            ["node", os.path.join(ROOT, "tests/e2e/scan_recovery.js"), base, targets,
             flags, str(sims["B"].port)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=240, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines()
                if line.startswith("{")]
        assert rows, (out.stdout[-2000:], out.stderr[-2000:])
        yield rows
    finally:
        try:
            stop_guarded_app(proc, log)
        finally:
            for sim in sims.values():
                sim.stop()
            shutil.rmtree(data, ignore_errors=True)
            shutil.rmtree(flags, ignore_errors=True)
            shutil.rmtree(os.path.dirname(log), ignore_errors=True)


CHECKS = [
    "scan marks all three unreadable",
    "one automatic retry reads a controller that missed the scan",
    "the automatic retry leaves a still-silent controller unreadable",
    "diagnose asks the device on the port it answered from",
    "a working diagnose route loads the controller",
    "a successful load marks its scan row operational",
    "the retry button counts what is still unreadable",
    "the retry button reads it again",
    "no page errors",
]


@pytest.mark.parametrize("check_id", CHECKS)
def test_scan_recovery(results, check_id):
    row = next((r for r in results if r["id"] == check_id), None)
    assert row is not None, [r for r in results if not r["ok"]]
    assert row["ok"], row
