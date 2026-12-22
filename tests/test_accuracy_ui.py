"""Phase 3: the console shows what the device holds (tests/e2e/accuracy.js).

The controller is a bacpypes3 device on loopback in this process; the
console is the real app in a guarded process.

* The Decimal places setting governs every analog value: the table, the
  drawer, the CSV and the value shown right after a write.  It used to
  reach only the value shown after a write, so the table showed two places
  whatever the setting, and 0.004 showed as "0.00".
* A multi-state output written from the console shows its state's name at
  once (it showed the number until the next poll).
* A write at priority 8 to a point held at priority 5 says that priority 5
  is in control and what the value is.
* The drawer's main value is Present_Value as the device reports it.  It
  used to show the value in the highest occupied priority slot, so a point
  in hand at the panel (Overridden) showed the commanded value, not the
  real one.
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

INST = 432300
CHECKS = [
    "a small value is not shown as zero",
    "the table uses the Decimal places setting",
    "the drawer shows the value as the table does",
    "the CSV holds the values as the table shows them",
    "a written multi-state output shows its state text at once",
    "a write held off by a higher priority says which priority is in control",
    "the row shows the device's value after that write",
    "the drawer shows the device's present value, not the commanded slot",
    "changing Decimal places changes the table",
    "no page errors",
]


def _objects():
    from bacpypes3.basetypes import StatusFlags
    from bacpypes3.local.analog import AnalogInputObject, AnalogValueObjectCmd
    from bacpypes3.local.binary import BinaryOutputObject
    from bacpypes3.local.cmd import Commandable
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.multistate import MultiStateOutputObject

    class HandBO(BinaryOutputObject):
        """A binary output whose hand switch at the panel overrides the
        priority array: Present_Value follows ``_hand``, Status_Flags say
        overridden.  bacpypes3 still encodes every property."""
        _hand = None

        def recalculating(self):
            super().recalculating()
            if self._hand is not None:
                super(Commandable, self).__setattr__("presentValue", self._hand)

        @property
        def statusFlags(self):
            return StatusFlags([0, 0, 1 if self._hand is not None else 0, 0])

        @statusFlags.setter
        def statusFlags(self, value):
            pass

    sf = [0, 0, 0, 0]
    return [
        DeviceObject(objectIdentifier=("device", INST), objectName="B3-Accuracy-UI",
                     vendorIdentifier=260, maxApduLengthAccepted=1476,
                     segmentationSupported="segmentedBoth"),
        AnalogInputObject(objectIdentifier=("analog-input", 1), objectName="Duct Static",
                          presentValue=0.004, statusFlags=sf, units="inchesOfWater",
                          outOfService=False),
        AnalogInputObject(objectIdentifier=("analog-input", 7), objectName="Zone Temp",
                          presentValue=21.456, statusFlags=sf, units="degreesCelsius",
                          outOfService=False),
        MultiStateOutputObject(objectIdentifier=("multi-state-output", 1),
                               objectName="Damper Mode", presentValue=2, numberOfStates=3,
                               stateText=["Closed", "Min", "Open"], statusFlags=sf,
                               outOfService=False, relinquishDefault=2),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 1), objectName="Held Setpoint",
                             presentValue=20.0, statusFlags=sf, units="degreesCelsius",
                             outOfService=False, relinquishDefault=20.0),
        HandBO(objectIdentifier=("binary-output", 1), objectName="Fan", presentValue="inactive",
               outOfService=False, polarity="normal", relinquishDefault="inactive",
               activeText="Running", inactiveText="Stopped"),
    ]


def _prepare(dev):
    """Priority 5 holds AV 1 at 30.0; the fan is in hand (running) while
    slot 8 commands it stopped."""
    from bacpypes3.basetypes import BinaryPV
    from bacpypes3.primitivedata import ObjectIdentifier, Real

    async def go():
        av = dev.app.get_object_id(ObjectIdentifier("analog-value,1"))
        await av.write_property("presentValue", Real(30.0), priority=5)
        bo = dev.app.get_object_id(ObjectIdentifier("binary-output,1"))
        bo._hand = BinaryPV("active")
        await bo.write_property("presentValue", BinaryPV("inactive"), priority=8)
    dev.call(go)


@pytest.fixture(scope="module")
def run():
    from conftest import start_guarded_app, stop_guarded_app
    from b3stack import B3Stack
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    if importlib.util.find_spec("bacpypes3") is None:
        testenv.pytest_skip("bacpypes3 not installed")
    dev = B3Stack(_objects, INST).start()
    _prepare(dev)
    data = tempfile.mkdtemp(prefix="bacpro-accuracy-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/accuracy.js"), base,
                              f"127.0.0.1:{dev.port}", str(INST)],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=240, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("accuracy.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {"results": {r["id"]: r for r in rows},
               "av_p8": dev.attr("analog-value,1", "priorityArray")[7],
               "mso": int(dev.attr("multi-state-output,1", "presentValue"))}
    finally:
        stop_guarded_app(proc, log)
        dev.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_accuracy_ui(run, check):
    results = run["results"]
    row = results.get(check)
    assert row is not None, f"not run: {check} (script: {sorted(results)})"
    assert row["ok"], row["detail"]
    extra = [r for r in results.values() if r["id"] not in CHECKS and not r["ok"]]
    assert not extra, extra


def test_the_writes_reached_the_device(run):
    assert run["mso"] == 3
    assert float(run["av_p8"].real) == 50.0
