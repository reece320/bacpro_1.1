"""BACnet/IP interop with bacpypes3, both ways, on loopback.

bacpypes3 is an independent stack.  Each direction checks what one side
built against what the other decoded, so a mistake bacpro's encoder and
decoder share (they meet in its own simulator) cannot pass here.

A.  bacpro -> a bacpypes3 device, through bacpro's own API (scan, point
    list, write, readback, relinquish, errors).  The bacpypes3 objects'
    state is the evidence of what reached the device.
B.  a bacpypes3 client -> bacpro's simulator (the demo controllers, built
    on bacpro's encoder): Who-Is / I-Am, ReadProperty, ReadPropertyMultiple,
    WriteProperty at a priority and relinquish, errors.

Out of scope here, covered elsewhere: segmentation (test_conformance_audit),
MS/TP framing (test_mstp_conformance), the error-code table against bacpypes3's
enumeration (test_bacnet_audit).  A write refusal is not compared end to end:
bacpypes3 0.2.0's own WriteProperty handler raises a TypeError for a property
the object lacks and answers a generic operational-problem.  Integer, Positive Integer, Large
Analog and CharacterString Value objects are not shown in bacpro's point list
yet (a Section 5 item), so they are not compared.
"""
from __future__ import annotations

import time

import pytest
import testenv

from b3stack import B3Stack, client_stack

testenv.pytest_importorskip("bacpypes3")

B3_INST = 432100


def _device_objects():
    from bacpypes3.local.analog import (AnalogInputObject, AnalogOutputObject,
                                        AnalogValueObjectCmd)
    from bacpypes3.local.binary import (BinaryInputObject, BinaryOutputObject,
                                        BinaryValueObjectCmd)
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.multistate import (MultiStateInputObject,
                                            MultiStateOutputObject)
    sf = [0, 0, 0, 0]
    return [
        DeviceObject(objectIdentifier=("device", B3_INST), objectName="B3-Plant",
                     vendorIdentifier=260, modelName="b3-model", firmwareRevision="fw-9",
                     applicationSoftwareVersion="app-3", location="Lab bench",
                     maxApduLengthAccepted=1476, segmentationSupported="segmentedBoth"),
        AnalogInputObject(objectIdentifier=("analog-input", 1), objectName="Zone Temp",
                          presentValue=21.25, statusFlags=sf, units="degreesCelsius",
                          outOfService=False, description="zone sensor"),
        AnalogInputObject(objectIdentifier=("analog-input", 2), objectName="Flow",
                          presentValue=-315.5, statusFlags=sf, units="litersPerSecond",
                          outOfService=True),
        AnalogOutputObject(objectIdentifier=("analog-output", 1), objectName="Valve",
                           presentValue=40.0, statusFlags=sf, units="percent",
                           outOfService=False, relinquishDefault=40.0),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 1), objectName="Setpoint",
                             presentValue=21.0, statusFlags=sf, units="degreesCelsius",
                             outOfService=False, relinquishDefault=21.0),
        BinaryInputObject(objectIdentifier=("binary-input", 1), objectName="Fan Proof",
                          presentValue="active", statusFlags=sf, outOfService=False,
                          polarity="normal", activeText="Proven", inactiveText="No Flow"),
        BinaryOutputObject(objectIdentifier=("binary-output", 1), objectName="Fan Cmd",
                           presentValue="inactive", statusFlags=sf, outOfService=False,
                           polarity="normal", relinquishDefault="inactive",
                           activeText="Run", inactiveText="Stop"),
        BinaryValueObjectCmd(objectIdentifier=("binary-value", 1), objectName="Enable",
                             presentValue="active", statusFlags=sf, outOfService=False,
                             relinquishDefault="active"),
        MultiStateInputObject(objectIdentifier=("multi-state-input", 1), objectName="Stage",
                              presentValue=3, numberOfStates=4,
                              stateText=["Off", "Low", "Med", "High"], statusFlags=sf,
                              outOfService=False),
        MultiStateOutputObject(objectIdentifier=("multi-state-output", 1),
                               objectName="Damper Mode", presentValue=2, numberOfStates=3,
                               stateText=["Closed", "Min", "Open"], statusFlags=sf,
                               outOfService=False, relinquishDefault=2),
    ]


TYPE_NAMES = {0: "analog-input", 1: "analog-output", 2: "analog-value",
              3: "binary-input", 4: "binary-output", 5: "binary-value",
              13: "multi-state-input", 14: "multi-state-output", 19: "multi-state-value"}


# ===================================================================== A
@pytest.fixture(scope="module")
def b3dev():
    stack = B3Stack(_device_objects, B3_INST).start()
    yield stack
    stack.stop()


@pytest.fixture
def api_b3(server, api, b3dev):
    server.ip_client.demo_target = False
    server.CACHE.clear()
    yield api
    server.CACHE.clear()


def _addr(dev):
    return f"127.0.0.1:{dev.port}"


def _scan(api, target):
    job = api.post("/api/scan/start", json={"transport": "ip", "targets": target,
                                            "timeout": 2}).get_json()
    deadline = time.time() + 20
    status = {}
    while time.time() < deadline:
        status = api.get(f"/api/scan/status?id={job['id']}").get_json()
        if status["phase"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    return status


def test_a_device_ip_scan_identifies_the_bacpypes3_device(api_b3, b3dev):
    status = _scan(api_b3, _addr(b3dev))
    assert status["phase"] == "done", status
    rows = [d for d in status["devices"] if d["instance"] == B3_INST]
    assert len(rows) == 1, status["devices"]
    row = rows[0]
    dev = b3dev.obj(f"device,{B3_INST}")
    assert row["name"] == str(dev.objectName) == "B3-Plant"
    assert row["vendor_id"] == int(dev.vendorIdentifier) == 260
    assert row["model"] == str(dev.modelName)
    assert row["firmware"] == str(dev.firmwareRevision)
    assert row["software"] == str(dev.applicationSoftwareVersion)
    assert row["max_apdu"] == int(dev.maxApduLengthAccepted) == 1476
    assert row["segmentation"] == "Segmented Both"
    assert row["protocol_revision"] == int(dev.protocolRevision)
    assert row["port"] == b3dev.port


def test_the_point_list_matches_what_the_bacpypes3_device_holds(api_b3, b3dev):
    data = api_b3.get(f"/api/device?address={_addr(b3dev)}&instance={B3_INST}").get_json()
    rows = {(o["type"], o["instance"]): o for o in data["objects"]}
    for obj_type, name in TYPE_NAMES.items():
        if obj_type == 19:
            continue
        objid = f"{name},1"
        obj = b3dev.obj(objid)
        row = rows.get((obj_type, 1))
        assert row is not None, f"{objid} missing from the point list"
        assert row["name"] == str(obj.objectName), objid
        flags = [int(b) for b in obj.statusFlags]
        assert row["status_flags"] == flags, (objid, row["status_flags"], flags)
        pv = obj.presentValue
        if obj_type in (3, 4, 5):
            assert row["present_value"] == (1 if str(pv) == "active" else 0), objid
        elif obj_type in (13, 14):
            assert row["present_value"] == int(pv), objid
            texts = [str(t) for t in obj.stateText]
            assert row["state_text"] == texts, objid
            assert row["present_value_display"] == texts[int(pv) - 1], objid
        else:
            assert row["present_value"] == pytest.approx(float(pv)), objid
            assert row["units_id"] == int(obj.units), objid
    # Out_Of_Service TRUE reaches the status column.
    assert rows[(0, 2)]["status_flags"][3] == 1
    assert rows[(0, 2)]["present_value"] == pytest.approx(-315.5)


def test_binary_state_texts_match_the_device(api_b3, b3dev):
    for obj_type, objid in ((3, "binary-input,1"), (4, "binary-output,1")):
        res = api_b3.get(f"/api/binary_texts?address={_addr(b3dev)}&object_type={obj_type}"
                         f"&instance=1&device={B3_INST}").get_json()
        obj = b3dev.obj(objid)
        assert res == {"active_text": str(obj.activeText),
                       "inactive_text": str(obj.inactiveText)}, (objid, res)


WRITES = [(1, "analog-output,1", 55.5, "Valve"),
          (2, "analog-value,1", 22.5, "Setpoint"),
          (4, "binary-output,1", True, "Fan Cmd"),
          (5, "binary-value,1", False, "Enable"),
          (14, "multi-state-output,1", 3, "Damper Mode")]


def _slot(obj, priority):
    """The value bacpypes3 holds at *priority* (None when the slot is NULL)."""
    pv = obj.priorityArray[priority - 1]
    for attr in ("real", "enumerated", "unsigned", "boolean", "integer"):
        value = getattr(pv, attr, None)
        if value is not None:
            return value
    return None


@pytest.mark.parametrize("obj_type,objid,value,name", WRITES)
def test_a_write_lands_in_the_slot_and_the_readback_matches(api_b3, b3dev, obj_type, objid,
                                                            value, name):
    target = {"address": _addr(b3dev), "object_type": obj_type, "instance": 1,
              "device_instance": B3_INST, "point_name": name, "device_name": "B3-Plant"}
    before = b3dev.attr(objid, "presentValue")
    res = api_b3.post("/api/write", json=dict(target, value=value, priority=8))
    body = res.get_json()
    assert res.status_code == 200, body
    obj = b3dev.obj(objid)
    held = _slot(obj, 8)
    if obj_type in (4, 5):
        assert str(held) == ("active" if value else "inactive"), held
        assert str(obj.presentValue) == ("active" if value else "inactive")
        assert body["present_value"] == (1 if value else 0)
    else:
        assert float(held) == float(value), held
        assert float(obj.presentValue) == float(value)
        assert body["present_value"] == pytest.approx(float(value))
    pa = api_b3.get(f"/api/priority?address={_addr(b3dev)}&object_type={obj_type}"
                    f"&instance=1&device={B3_INST}").get_json()["priority_array"]
    assert [i + 1 for i, v in enumerate(pa) if v is not None] == [8], pa
    res = api_b3.post("/api/write", json=dict(target, relinquish=True, priority=8))
    assert res.status_code == 200, res.get_json()
    obj = b3dev.obj(objid)
    assert _slot(obj, 8) is None
    assert str(obj.presentValue) == str(before)


def test_an_object_the_device_does_not_have_is_named_as_such(api_b3, b3dev):
    res = api_b3.post("/api/read", json={"address": _addr(b3dev), "object_type": 2,
                                         "instance": 99, "device_instance": B3_INST})
    body = res.get_json()
    assert res.status_code == 502 and "unknown-object" in body["error"], body


# ===================================================================== B
@pytest.fixture(scope="module")
def sim():
    from bacnet.simulator import BacnetSimulator
    from conftest import free_port
    s = BacnetSimulator(port=free_port())
    for device in s.devices.values():
        for point in device["points"]:
            point["jitter"] = 0.0          # a fixed value to compare against
    s.start()
    time.sleep(0.15)
    yield s
    s.stop()


@pytest.fixture(scope="module")
def b3cli():
    stack = client_stack()
    yield stack
    stack.stop()


def _sim_point(sim, inst, obj_type, instance):
    for p in sim.devices[inst]["points"]:
        if p["type"] == obj_type and p["instance"] == instance:
            return p
    raise KeyError((inst, obj_type, instance))


def test_bacpypes3_who_is_finds_every_simulated_controller(sim, b3cli):
    # bacpypes3 settles a Who-Is sent to one address on the first I-Am, and
    # the simulator's controllers share one address: ask for each by range.
    for inst, device in sim.devices.items():
        iams = b3cli.who_is(f"127.0.0.1:{sim.port}", low=inst, high=inst, timeout=1)
        assert [int(i.iAmDeviceIdentifier[1]) for i in iams] == [inst], (inst, iams)
        iam = iams[0]
        assert int(iam.vendorID) == device["vendor_id"]
        assert int(iam.maxAPDULengthAccepted) == sim.max_apdu
        assert str(iam.segmentationSupported) == "no-segmentation"


def test_bacpypes3_reads_the_device_object(sim, b3cli):
    addr = f"127.0.0.1:{sim.port}"
    dev = sim.devices[1001]
    oid = "device,1001"
    assert str(b3cli.read(addr, oid, "object-name")) == dev["name"]
    assert int(b3cli.read(addr, oid, "vendor-identifier")) == dev["vendor_id"]
    assert str(b3cli.read(addr, oid, "model-name")) == dev["model"]
    assert str(b3cli.read(addr, oid, "firmware-revision")) == dev["firmware"]
    count = int(b3cli.read(addr, oid, "object-list", array_index=0))
    items = b3cli.read(addr, oid, "object-list")
    assert len(items) == count == len(dev["points"]) + 1
    assert (8, 1001) in [(int(t), int(i)) for t, i in items]


@pytest.mark.parametrize("obj_type", sorted(TYPE_NAMES))
def test_bacpypes3_decodes_every_point_type_from_the_simulator(sim, b3cli, obj_type):
    addr = f"127.0.0.1:{sim.port}"
    points = [p for p in sim.devices[1001]["points"] if p["type"] == obj_type]
    assert points, obj_type
    for p in points:
        objid = f"{TYPE_NAMES[obj_type]},{p['instance']}"
        assert str(b3cli.read(addr, objid, "object-name")) == p["name"], objid
        pv = b3cli.read(addr, objid, "present-value")
        if obj_type in (3, 4, 5):
            assert int(pv) == int(p["pv"]), (objid, pv)
        elif obj_type in (13, 14, 19):
            assert int(pv) == int(p["pv"]), (objid, pv)
            texts = b3cli.read(addr, objid, "state-text")
            assert [str(t) for t in texts] == p["states"], objid
            assert int(b3cli.read(addr, objid, "number-of-states")) == len(p["states"])
        else:
            assert float(pv) == pytest.approx(float(p["pv"]), abs=1e-4), (objid, pv)
            assert int(b3cli.read(addr, objid, "units")) == p["units"], objid
        flags = [int(b) for b in b3cli.read(addr, objid, "status-flags")]
        assert flags == (p["flags"] or [0, 0, 0, 0]), (objid, flags)


def test_bacpypes3_read_property_multiple_matches_single_reads(sim, b3cli):
    addr = f"127.0.0.1:{sim.port}"
    got = b3cli.rpm(addr, ["analog-input,101", ["object-name", "present-value", "units"],
                           "multi-state-value,101", ["present-value", "number-of-states"]])
    values = {(str(oid), str(prop)): value for oid, prop, _index, value in got}
    p_ai = _sim_point(sim, 1001, 0, 101)
    p_msv = _sim_point(sim, 1001, 19, 101)
    assert str(values[("analog-input,101", "object-name")]) == p_ai["name"]
    assert float(values[("analog-input,101", "present-value")]) == \
        pytest.approx(p_ai["pv"], abs=1e-4)
    assert int(values[("analog-input,101", "units")]) == p_ai["units"]
    assert int(values[("multi-state-value,101", "present-value")]) == p_msv["pv"]
    assert int(values[("multi-state-value,101", "number-of-states")]) == len(p_msv["states"])


def test_bacpypes3_read_property_multiple_of_list_values(sim, b3cli):
    """A list in an RPM result sits directly inside [4]: no inner [3]."""
    addr = f"127.0.0.1:{sim.port}"
    got = b3cli.rpm(addr, ["multi-state-value,101", ["state-text"],
                           "analog-value,101", ["priority-array"],
                           "device,1001", ["object-list"]])
    values = {(str(oid), str(prop)): value for oid, prop, _index, value in got}
    assert not any(isinstance(v, BaseException) for v in values.values()), values
    p_msv = _sim_point(sim, 1001, 19, 101)
    assert [str(t) for t in values[("multi-state-value,101", "state-text")]] == p_msv["states"]
    assert len(values[("analog-value,101", "priority-array")]) == 16
    assert len(values[("device,1001", "object-list")]) == len(sim.devices[1001]["points"]) + 1


def test_bacpypes3_writes_at_a_priority_and_relinquishes(sim, b3cli):
    from bacpypes3.primitivedata import Null, Real
    addr = f"127.0.0.1:{sim.port}"
    point = _sim_point(sim, 1001, 2, 101)
    result = b3cli.write(addr, "analog-value,101", "present-value", Real(19.5), priority=8)
    assert not isinstance(result, Exception), result
    assert point["prio"][7] == pytest.approx(19.5)
    assert float(b3cli.read(addr, "analog-value,101", "present-value")) == pytest.approx(19.5)
    pa = b3cli.read(addr, "analog-value,101", "priority-array")
    assert float(pa[7].real) == pytest.approx(19.5)
    assert all(pa[i].null is not None for i in range(16) if i != 7)
    result = b3cli.write(addr, "analog-value,101", "present-value", Null(()), priority=8)
    assert not isinstance(result, Exception), result
    assert point["prio"][7] is None


def test_bacpypes3_sees_an_unknown_object_error(sim, b3cli):
    err = b3cli.read(f"127.0.0.1:{sim.port}", "analog-value,9999", "present-value")
    assert isinstance(err, BaseException), err
    assert "unknown-object" in str(err), err


@pytest.mark.parametrize("objid,value,attr,expect", [
    ("binary-output,101", "active", "enumerated", 1),
    ("multi-state-output,101", 3, "unsigned", 3),
])
def test_bacpypes3_sees_each_slot_in_the_datatype_of_the_present_value(sim, b3cli, objid,
                                                                      value, attr, expect):
    """A commanded binary point holds ENUMERATED, a multi-state one Unsigned, in
    its priority array and its Present_Value (as the object's PV is typed)."""
    from bacpypes3.primitivedata import Null
    addr = f"127.0.0.1:{sim.port}"
    result = b3cli.write(addr, objid, "present-value", value, priority=8)
    assert not isinstance(result, BaseException), result
    try:
        pa = b3cli.read(addr, objid, "priority-array")
        assert not isinstance(pa, BaseException), pa
        assert getattr(pa[7], attr) == expect, (pa[7], attr)
        one = b3cli.read(addr, objid, "priority-array", array_index=8)
        assert getattr(one, attr) == expect, one
        pv = b3cli.read(addr, objid, "present-value")
        assert not isinstance(pv, BaseException), pv
        assert int(pv) == expect
    finally:
        b3cli.write(addr, objid, "present-value", Null(()), priority=8)
