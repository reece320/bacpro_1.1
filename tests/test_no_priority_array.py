"""A value object without a Priority_Array is not commanded at a priority.

Priority_Array is optional for Analog, Binary and Multi-state Value objects
(always present on the Output objects): clause not verified, behaviour
checked against bacpypes3, whose AnalogValueObject, BinaryValueObject and
MultiStateValueObject have none.  bacpro decided "commandable" from the
object type alone, so on such a point it:

* confirmed and reported "written at P8" while the device ignored the
  priority and replaced the value outright, for good;
* recorded P8 as a slot bacpro held, so the Relinquish it offered sent NULL
  and the device refused it (operational-problem): the override could not
  be taken back the way the console said it could.

Now the server reads the point's Priority_Array once before the first
write.  Where there is none it refuses until the caller confirms a direct
write, sends that write without a priority, records it as direct, and
refuses a relinquish before anything is sent.  Commandable points are
unchanged.

The device is bacpypes3, an independent stack: its own object state is the
evidence of what reached the device.
"""
from __future__ import annotations

import pytest
import testenv

from b3stack import B3Stack

INST = 431001


def _objects():
    from bacpypes3.local.analog import AnalogValueObject, AnalogValueObjectCmd
    from bacpypes3.local.binary import BinaryValueObject
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.multistate import MultiStateValueObject
    sf = [0, 0, 0, 0]
    return [
        DeviceObject(objectIdentifier=("device", INST), objectName="B3-NoPA",
                     vendorIdentifier=260, maxApduLengthAccepted=1476,
                     segmentationSupported="segmentedBoth"),
        MultiStateValueObject(objectIdentifier=("multi-state-value", 1),
                              objectName="Occupancy", presentValue=1, numberOfStates=2,
                              stateText=["Unocc", "Occ"], statusFlags=sf,
                              outOfService=False),
        AnalogValueObject(objectIdentifier=("analog-value", 2), objectName="Trim",
                          presentValue=5.0, statusFlags=sf, units="percent",
                          outOfService=False),
        BinaryValueObject(objectIdentifier=("binary-value", 3), objectName="Flag",
                          presentValue="inactive", statusFlags=sf, outOfService=False),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 4), objectName="Setpoint",
                             presentValue=21.0, statusFlags=sf, units="degreesCelsius",
                             outOfService=False, relinquishDefault=21.0),
    ]


@pytest.fixture
def dev(server):
    testenv.pytest_importorskip("bacpypes3")
    stack = B3Stack(_objects, INST).start()
    writes = []
    original = stack.app.do_WritePropertyRequest

    async def counting(apdu):
        writes.append(apdu)
        return await original(apdu)

    stack.app.do_WritePropertyRequest = counting
    stack.writes = writes
    server.ip_client.demo_target = False
    server.CACHE.clear()
    yield stack
    stack.stop()
    server.CACHE.clear()


def _target(dev, obj_type, instance, name):
    return {"address": f"127.0.0.1:{dev.port}", "object_type": obj_type,
            "instance": instance, "device_instance": INST,
            "point_name": name, "device_name": "B3-NoPA"}


NON_COMMANDABLE = [(19, 1, "multi-state-value,1", "Occupancy", 2, 1),
                   (2, 2, "analog-value,2", "Trim", 7.5, 5.0),
                   (5, 3, "binary-value,3", "Flag", True, "inactive")]


@pytest.mark.parametrize("obj_type,instance,objid,name,value,before", NON_COMMANDABLE)
def test_a_write_is_refused_until_a_direct_write_is_confirmed(api, dev, obj_type, instance,
                                                              objid, name, value, before):
    res = api.post("/api/write", json=dict(_target(dev, obj_type, instance, name),
                                           value=value, priority=8))
    body = res.get_json()
    assert res.status_code == 409, body
    assert body.get("no_priority_array") is True, body
    assert "priority array" in body["error"] and "Nothing was written" in body["error"], body
    assert dev.writes == [], "a WriteProperty reached the device before confirmation"
    assert str(dev.attr(objid, "presentValue")) == str(before)


@pytest.mark.parametrize("obj_type,instance,objid,name,value,before", NON_COMMANDABLE)
def test_a_confirmed_direct_write_is_sent_without_a_priority_and_recorded_as_direct(
        api, dev, obj_type, instance, objid, name, value, before):
    res = api.post("/api/write", json=dict(_target(dev, obj_type, instance, name),
                                           value=value, priority=8,
                                           confirm_no_priority_array=True))
    body = res.get_json()
    assert res.status_code == 200, body
    assert len(dev.writes) == 1
    assert dev.writes[0].priority is None, "the write named a priority the device ignores"
    got = dev.attr(objid, "presentValue")
    if obj_type == 5:
        assert str(got) == "active"
    else:
        assert float(got) == float(value)
    assert body["written"]["direct"] is True, body
    assert body["written"]["priorities"] == [], body
    assert body["audit"]["priority"] is None, body
    assert body["audit"].get("direct") is True, body


@pytest.mark.parametrize("obj_type,instance,objid,name,value,before", NON_COMMANDABLE)
def test_a_relinquish_is_refused_before_anything_is_sent(api, dev, obj_type, instance,
                                                          objid, name, value, before):
    api.post("/api/write", json=dict(_target(dev, obj_type, instance, name), value=value,
                                     priority=8, confirm_no_priority_array=True))
    sent = len(dev.writes)
    res = api.post("/api/write", json=dict(_target(dev, obj_type, instance, name),
                                           relinquish=True, priority=8))
    body = res.get_json()
    assert res.status_code == 409, body
    assert body.get("no_priority_array") is True, body
    assert "relinquish" in body["error"], body
    assert len(dev.writes) == sent, "a NULL was sent to a point with no priority array"


def test_the_priority_endpoint_and_the_point_list_say_not_commandable(api, dev):
    addr = f"127.0.0.1:{dev.port}"
    res = api.get(f"/api/priority?address={addr}&object_type=19&instance=1&device={INST}")
    body = res.get_json()
    assert res.status_code == 200, body
    assert body["commandable"] is False and body["priority_array"] is None, body
    rows = api.get(f"/api/device?address={addr}&instance={INST}").get_json()["objects"]
    row = {(o["type"], o["instance"]): o for o in rows}
    assert row[(19, 1)]["commandable"] is False, row[(19, 1)]
    assert row[(2, 4)]["commandable"] is True, row[(2, 4)]


def test_a_commandable_value_object_is_written_at_its_priority_as_before(api, dev):
    tgt = _target(dev, 2, 4, "Setpoint")
    res = api.post("/api/write", json=dict(tgt, value=22.5, priority=8))
    body = res.get_json()
    assert res.status_code == 200, body
    assert dev.writes[-1].priority == 8
    slot = dev.attr("analog-value,4", "priorityArray")[7]
    assert float(slot.real) == 22.5
    assert body["written"]["priorities"] == [8] and not body["written"].get("direct"), body
    res = api.post("/api/write", json=dict(tgt, relinquish=True, priority=8))
    assert res.status_code == 200, res.get_json()
    assert dev.attr("analog-value,4", "priorityArray")[7].null is not None
    assert float(dev.attr("analog-value,4", "presentValue")) == 21.0
