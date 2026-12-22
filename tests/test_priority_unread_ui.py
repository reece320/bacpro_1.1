"""A priority array bacpro has not read is not drawn as sixteen NULL slots.

NULL in a priority slot means nothing commands it.  The drawer used to draw
every slot NULL while the read was on its way and kept them NULL when the
controller did not answer, so a point another system holds at a higher
priority looked free.  The relinquish confirmation then listed no other
slots, and the write confirmation said nothing.

The controller is bacpro's simulator in this process (AHU-1, 1001), told to
drop every read of Analog Value 101's Priority_Array until the browser
script says "restore".  The console is the real app in a guarded process.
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
    "while the priority array is being read, no slot says NULL",
    "an unread priority array is not drawn as NULL slots",
    "the drawer says the priority array could not be read, and why",
    "and that a higher priority may be holding the point",
    "the relinquish confirmation says the other slots are not known",
    "the write confirmation says the priority array was not read",
    "a Retry reads the priority array again",
    "once read, the empty slots say NULL and the note goes",
    "no page errors",
]
POINT = b"\x0c" + struct.pack(">I", (2 << 22) | 101)     # Analog Value 101
PRIORITY_ARRAY = b"\x19\x57"           # ReadProperty, property identifier 87


@pytest.fixture(scope="module")
def run():
    from conftest import free_port, start_guarded_app, stop_guarded_app
    from bacnet.simulator import BacnetSimulator
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")

    def asks_for_the_array(apdu):
        # The object identifier and the property right after it, so a
        # ReadProperty of anything else (or a poll) is answered as usual.
        return POINT + PRIORITY_ARRAY in apdu

    class Lossy(BacnetSimulator):
        losing = True

        def _handle_read_property(self, apdu, addr, route=None):
            if self.losing and asks_for_the_array(apdu):
                return None
            return super()._handle_read_property(apdu, addr, route)

    sim = Lossy(port=free_port())
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-prio-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    node = None
    try:
        node = subprocess.Popen(
            ["node", os.path.join(ROOT, "tests/e2e/priority_unread.js"), base,
             f"127.0.0.1:{sim.port}", "1001", "2:101"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", cwd=ROOT)
        rows, raw = [], []
        for line in node.stdout:
            raw.append(line)
            if not line.startswith("{"):
                continue
            item = json.loads(line)
            if item.get("phase") == "restore":
                sim.losing = False
            else:
                rows.append(item)
                continue
            node.stdin.write("ok\n")
            node.stdin.flush()
        node.wait(timeout=180)
        if not rows:
            pytest.fail("priority_unread.js produced no results:\n" + "".join(raw)[-2000:]
                        + node.stderr.read()[-2000:])
        yield {"results": {r["id"]: r for r in rows}, "writes": list(sim.write_log)}
    finally:
        if node and node.poll() is None:
            node.kill()
        stop_guarded_app(proc, log)
        sim.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_priority_unread_ui(run, check):
    results = run["results"]
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra


def test_nothing_was_written(run):
    """Both confirmations were cancelled: the controller saw no write."""
    assert run["writes"] == []
