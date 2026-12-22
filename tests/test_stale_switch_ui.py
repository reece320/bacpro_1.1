"""Switching from a large controller to a small one polls the small one at
its own interval, in Chromium.

The live poll sets each timer from the open controller's size: the Refresh
interval plus a second per 250 objects, capped at 60 s.  The timer lived in
boot() and was only ever re-armed by itself.  After the operator left a
5,000-object controller (about 24 s), the timer already set ran out first.
A small controller that went quiet in that time kept showing "Updated
HH:MM:SS" for up to a minute.  friendly-bohr 248c89b's tools/ui_e2e.js
caught it ("a controller that goes offline shows Not answering", after its
20,000-point controller).

The controllers are simulators on loopback in this process.  The small one
stops answering reads when the script creates its flag file.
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


class _Switchable(simmod.BacnetSimulator):
    """One controller that stops answering reads once its flag file exists."""

    def __init__(self, instance, flag, **kwargs):
        super().__init__(**kwargs)
        self.devices = {instance: self.devices[instance]}
        self.flag = flag

    def _muted(self):
        return os.path.exists(self.flag)

    def _handle_read_property(self, apdu, addr, route=None):
        if not self._muted():
            return super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if not self._muted():
            return super()._handle_rpm(apdu, addr, route)


CHECKS = [
    "the status bar shows the small controller's interval after the switch",
    "a small controller that stops answering is flagged within one poll, not the large one's",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    flags = tempfile.mkdtemp(prefix="bacpro-flags-")
    flag = os.path.join(flags, "small.mute")
    big = _Switchable(4004, os.path.join(flags, "never"), port=0, large_points=5000)
    small = _Switchable(1001, flag, port=0)
    for sim in (big, small):
        sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-stale-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        targets = f"127.0.0.1:{big.port}, 127.0.0.1:{small.port}"
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/stale_switch.js"), base,
                              targets, flag],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=240, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        assert rows, (out.stdout[-2000:], out.stderr[-2000:])
        yield rows
    finally:
        try:
            stop_guarded_app(proc, log)
        finally:
            for sim in (big, small):
                sim.stop()
            shutil.rmtree(data, ignore_errors=True)
            shutil.rmtree(flags, ignore_errors=True)
            shutil.rmtree(os.path.dirname(log), ignore_errors=True)


@pytest.mark.parametrize("check_id", CHECKS)
def test_stale_after_switch(results, check_id):
    harness = [r for r in results if r["id"] == "script completed"]
    assert not harness, harness[0]["detail"]
    found = [r for r in results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]
