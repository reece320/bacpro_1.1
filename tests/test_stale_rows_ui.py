"""A point the last poll did not read looks like an earlier value in the
browser, not a live one (see test_partial_sweep for the server side).

The controller is bacpro's simulator in this process with its 300-point
device (4004), told to lose every read that asks for Analog Input 1299 while
the browser script asks it to.  The controller keeps answering the other
batches of each poll, as in the case Windows CI found.  (The last point,
not the first: the first batch of a poll goes alone as a probe, and a
device that answers nothing for two seconds is "not answering".)  Then the
controller stops answering altogether, and a JSON export must say so.  The
console is the real app in a guarded process.

The exports used to carry no mark: a CSV taken while a point (or the whole
device) was not answering showed its last value as if it had just been read.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import testenv  # noqa: E402

CHECKS = [
    "a point that was read is not marked",
    "a point the last poll did not read is marked on its row",
    "the mark says why",
    "the open drawer says the value is not from the last poll",
    "the status bar counts the points not read",
    "pausing Live keeps the mark",
    "a search keeps the mark",
    "sorting keeps the mark",
    "a filter chip keeps the mark",
    "the mark clears once the point is read again",
    "and the drawer note goes with it",
    "and the status bar no longer counts it",
    "the CSV marks the value the last poll did not read",
    "and leaves the values it did read unmarked",
    "a JSON export from a device that is not answering says so",
    "and marks every value as a last value",
    "no page errors",
]
LOST = b"\x0c" + struct.pack(">I", (0 << 22) | 1299)    # Analog Input 1299


@pytest.fixture(scope="module")
def run():
    from conftest import free_port, start_guarded_app, stop_guarded_app
    from bacnet.simulator import BacnetSimulator
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")

    class Lossy(BacnetSimulator):
        losing = False
        muted = False

        def _handle_rpm(self, apdu, addr, route=None):
            if self.muted or (self.losing and LOST in apdu):
                return None
            return super()._handle_rpm(apdu, addr, route)

        def _handle_read_property(self, apdu, addr, route=None):
            if self.muted or (self.losing and LOST in apdu):
                return None
            return super()._handle_read_property(apdu, addr, route)

    sim = Lossy(port=free_port(), large_points=300)
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-stale-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    node = None
    try:
        node = subprocess.Popen(
            ["node", os.path.join(ROOT, "tests/e2e/stale_rows.js"), base,
             f"127.0.0.1:{sim.port}", "4004", "0:1299", "Bulk Sensor 299"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", cwd=ROOT)
        rows, raw = [], []
        for line in node.stdout:
            raw.append(line)
            if not line.startswith("{"):
                continue
            item = json.loads(line)
            if item.get("phase") == "lose":
                sim.losing = True
            elif item.get("phase") == "restore":
                sim.losing = False
            elif item.get("phase") == "mute":
                sim.muted = True
            elif item.get("phase") == "unmute":
                sim.muted = False
            else:
                rows.append(item)
                continue
            node.stdin.write("ok\n")
            node.stdin.flush()
        node.wait(timeout=180)
        if not rows:
            pytest.fail("stale_rows.js produced no results:\n" + "".join(raw)[-2000:]
                        + node.stderr.read()[-2000:])
        yield {r["id"]: r for r in rows}
    finally:
        if node and node.poll() is None:
            node.kill()
        stop_guarded_app(proc, log)
        sim.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_stale_rows(run, check):
    row = run.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(run)})"
    assert row["ok"], row["detail"]
    extra = [r for r in run.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra
