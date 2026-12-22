"""Integer, Large Analog and Positive Integer Values in Chromium (Section 5).

The device is a bacpypes3 device on loopback in this process (the objects of
tests/test_value_objects.py); the console is the real app in a guarded
process.  The table shows the values exactly, each type gets its editor, a
value that cannot be sent is refused before the confirmation, a point
without a priority array is a direct write, and the writes reach the device
as typed.
"""
import importlib.util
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

import testenv  # noqa: E402

CHECKS = [
    "the three value objects are in the point list",
    "an integer value is shown as a whole number",
    "a positive integer beyond a float is shown exactly",
    "a large analog value uses the Decimal places setting",
    "an integer value gets a whole-number editor with priority and relinquish",
    "a fraction for an integer value is refused before the confirmation",
    "an integer value outside 32 bits is refused before the confirmation",
    "the integer value confirmation names the value and priority",
    "a positive integer value without a priority array is a direct write",
    "the positive integer editor starts from the exact value",
    "a negative positive integer is refused before the confirmation",
    "a positive integer outside 32 bits is refused before the confirmation",
    "the positive integer confirmation names the exact value",
    "a large analog value gets a number editor with priority",
    "the large analog value confirmation names the value",
    "each value object has its own type badge",
    "the Analog filter keeps the large analog value",
    "settings offers the three value objects as point types, on",
    "settings describes each value object type",
    "no page errors",
]


@pytest.fixture(scope="module")
def run():
    from conftest import start_guarded_app, stop_guarded_app
    from b3stack import B3Stack
    import test_value_objects as values
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    if importlib.util.find_spec("bacpypes3") is None:
        testenv.pytest_skip("bacpypes3 not installed")
    dev = B3Stack(values._objects, values.INST).start()
    data = tempfile.mkdtemp(prefix="bacpro-values-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/value_objects.js"), base,
                              f"127.0.0.1:{dev.port}", str(values.INST)],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=240, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("value_objects.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {"results": {r["id"]: r for r in rows},
               "iv_p8": dev.attr("integer-value,1", "priorityArray")[7],
               "piv": int(dev.attr("positive-integer-value,1", "presentValue")),
               "lav_p8": dev.attr("large-analog-value,1", "priorityArray")[7]}
    finally:
        stop_guarded_app(proc, log)
        dev.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_value_objects_ui(run, check):
    results = run["results"]
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra


def test_the_writes_reached_the_device_as_typed(run):
    assert int(run["iv_p8"].integer) == -40
    assert run["piv"] == 4294967295
    assert float(run["lav_p8"].double) == 0.1
