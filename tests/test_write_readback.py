"""Phase 3: after a write, the answer says what the point now is and who is
in control of it.

The controller is bacpypes3 (an independent stack) on loopback.  A write
lands in one slot of the priority array; what the point does depends on
every slot above it.  Before this change the write answer carried only the
present value read back, so a write at priority 8 to a point held at
priority 5 reported success and the console said "Wrote 50 ... @ P8" while
the point stayed at 30.  The answer now carries the priority array, read in
the same ReadPropertyMultiple as the value (still one round trip), and the
active priority: the highest occupied slot, or None when the relinquish
default applies.
"""
from __future__ import annotations

import importlib.util
import json

import pytest

import testenv
from b3stack import B3Stack

INST = 432400


def _objects():
    from bacpypes3.local.analog import AnalogValueObject, AnalogValueObjectCmd
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.multistate import MultiStateOutputObject

    sf = [0, 0, 0, 0]
    return [
        DeviceObject(objectIdentifier=("device", INST), objectName="B3-Readback",
                     vendorIdentifier=260, maxApduLengthAccepted=1476,
                     segmentationSupported="segmentedBoth"),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 1), objectName="Held SP",
                             presentValue=20.0, statusFlags=sf, units="degreesCelsius",
                             outOfService=False, relinquishDefault=20.0),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 2), objectName="Override SP",
                             presentValue=20.0, statusFlags=sf, units="degreesCelsius",
                             outOfService=False, relinquishDefault=20.0),
        AnalogValueObject(objectIdentifier=("analog-value", 3), objectName="Plain Value",
                          presentValue=1.0, statusFlags=sf, units="noUnits",
                          outOfService=False),
        MultiStateOutputObject(objectIdentifier=("multi-state-output", 1),
                               objectName="Damper Mode", presentValue=2, numberOfStates=3,
                               stateText=["Closed", "Min", "Open"], statusFlags=sf,
                               outOfService=False, relinquishDefault=2),
    ]


def _hold_at_priority_5(dev):
    from bacpypes3.primitivedata import ObjectIdentifier, Real

    async def go():
        for inst in (1, 2):
            av = dev.app.get_object_id(ObjectIdentifier(f"analog-value,{inst}"))
            await av.write_property("presentValue", Real(30.0), priority=5)
    dev.call(go)


@pytest.fixture(scope="module")
def dev():
    if importlib.util.find_spec("bacpypes3") is None:
        testenv.pytest_skip("bacpypes3 not installed")
    stack = B3Stack(_objects, INST).start()
    _hold_at_priority_5(stack)
    yield stack
    stack.stop()


@pytest.fixture(scope="module")
def client(dev, server):
    api = server.app.test_client()
    server.ip_client.demo_target = False
    server.CACHE.clear()
    res = api.get(f"/api/device?address=127.0.0.1:{dev.port}&instance={INST}&refresh=1")
    assert res.status_code == 200, res.get_data(as_text=True)[:500]
    yield api
    server.CACHE.clear()


def _write(client, dev, obj_type, instance, **body):
    res = client.post("/api/write", json={
        "address": f"127.0.0.1:{dev.port}", "object_type": obj_type,
        "instance": instance, "device_instance": INST, **body})
    data = json.loads(res.get_data(as_text=True))
    assert res.status_code == 200, data
    return data


def test_a_write_held_off_by_a_higher_priority_says_so(client, dev):
    got = _write(client, dev, 2, 1, value=50.0, priority=8)
    assert dev.attr("analog-value,1", "priorityArray")[7] is not None, "the write must land"
    assert got["present_value"] == pytest.approx(30.0)
    assert got["active_priority"] == 5, got
    assert got["priority_array"][4] == pytest.approx(30.0)
    assert got["priority_array"][7] == pytest.approx(50.0)
    assert got["present_value_display"] == "30.00"


def test_a_write_above_the_holder_takes_control_and_its_release_hands_it_back(client, dev):
    got = _write(client, dev, 2, 2, value=25.0, priority=3)
    assert got["active_priority"] == 3, got
    assert got["present_value"] == pytest.approx(25.0)
    got = _write(client, dev, 2, 2, priority=3, relinquish=True)
    assert got["audit"]["priorities_cleared"] == [3]
    assert got["active_priority"] == 5, got
    assert got["present_value"] == pytest.approx(30.0)


def test_a_multistate_write_reads_back_its_state_text_and_release_says_no_one_commands_it(
        client, dev):
    got = _write(client, dev, 14, 1, value=3, priority=8)
    assert got["active_priority"] == 8, got
    assert got["present_value_display"] == "Open"
    got = _write(client, dev, 14, 1, priority=8, relinquish=True)
    assert got["active_priority"] is None, got
    assert got["priority_array"] == [None] * 16, got
    assert got["present_value_display"] == "Min", "the relinquish default"


def test_a_direct_write_claims_no_priority(client, dev):
    got = _write(client, dev, 2, 3, value=4.5, priority=8, confirm_no_priority_array=True)
    assert got["audit"].get("direct") is True, got["audit"]
    assert got["present_value"] == pytest.approx(4.5)
    assert got["active_priority"] is None
    assert got["priority_array"] is None
