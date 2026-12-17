"""Integer, Large Analog and Positive Integer Value objects (45, 46, 48).

Safety, as 4dfb8a0 for AV/BV/MSV: the priority array is optional on these
types too.  A write "at P8" to one without it replaces the value for good, so
it needs the direct-write confirmation, and relinquish is refused.  Before,
the write went out and bacpro recorded slot 8 as held.

Writes: a whole number is sent exactly (text is never parsed through a
float); "1.5" for an integer and "-1" for a positive integer are refused
before anything is sent, and so is a write outside 32 bits (signed for
Integer Value, unsigned for Positive Integer Value).  bacpypes3 0.2.0, a
widely used stack, encodes an Integer outside signed 32 bits wrongly (2**40
goes out as 0), so a controller may not hold a wider value as sent.  A Large
Analog Value is a Double: 0.1 goes out as the Double 0.1.

Walk and display: the three types are walked by default (a settings file
from before 1.10 with the old default list gains them; any other list is
the operator's choice), Positive Integer Value can be enabled at all (the
type filter refused 48), and values are shown exactly.

Independent evidence: a bacpypes3 device holds the objects; the encodings
are compared with bacpypes3's own encoder.
"""
import importlib.util
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402

INST = 432450
BIG = 9007199254740993          # 2**53 + 1: not representable as a float


def _need_b3():
    if importlib.util.find_spec("bacpypes3") is None:
        testenv.pytest_skip("bacpypes3 is not installed")


def _objects():
    from bacpypes3.local.cmd import Commandable
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.object import Object as Local
    from bacpypes3.object import (IntegerValueObject, LargeAnalogValueObject,
                                  PositiveIntegerValueObject)

    class IV(Local, IntegerValueObject):
        pass

    class IVCmd(Commandable, IV):
        _required = ("priorityArray",)

    class PIV(Local, PositiveIntegerValueObject):
        pass

    class LAVCmd(Commandable, Local, LargeAnalogValueObject):
        _required = ("priorityArray",)

    sf = [0, 0, 0, 0]
    return [
        DeviceObject(objectIdentifier=("device", INST), objectName="B3-Values",
                     vendorIdentifier=260, maxApduLengthAccepted=1476,
                     segmentationSupported="segmentedBoth"),
        IVCmd(objectIdentifier=("integer-value", 1), objectName="Run Hours Offset",
              presentValue=-12, statusFlags=sf, units="hours", outOfService=False,
              relinquishDefault=-12),
        PIV(objectIdentifier=("positive-integer-value", 1), objectName="Pulse Count",
            presentValue=BIG, statusFlags=sf, units="noUnits", outOfService=False),
        LAVCmd(objectIdentifier=("large-analog-value", 1), objectName="Energy Total",
               presentValue=123456789.125, statusFlags=sf, units="kilowattHours",
               outOfService=False, relinquishDefault=123456789.125),
    ]


@pytest.fixture(scope="module")
def dev():
    _need_b3()
    from b3stack import B3Stack
    stack = B3Stack(_objects, INST).start()
    yield stack
    stack.stop()


@pytest.fixture
def api_dev(server, api, dev):
    server.ip_client.demo_target = False
    server.CACHE.clear()
    yield api
    server.CACHE.clear()


def _addr(dev):
    return f"127.0.0.1:{dev.port}"


def _point(dev, obj_type, name):
    return {"address": _addr(dev), "object_type": obj_type, "instance": 1,
            "device_instance": INST, "point_name": name, "device_name": "B3-Values"}


# ------------------------------------------------------------- settings
def test_the_three_types_are_walked_by_default(server):
    for t in (45, 46, 48):
        assert t in server.settings.POINT_TYPES
        assert t in server.settings.DEFAULT_ENABLED
    clean = server.settings.SPEC["enabled_types"][0]
    assert clean([0, 48, 45]) == [0, 45, 48]


def test_an_old_settings_file_with_the_old_default_gains_the_new_types(tmp_path, server):
    import json
    import settings as S
    path = tmp_path / "settings.json"
    old = [0, 1, 2, 3, 4, 5, 13, 14, 19]
    keep = S.snapshot()
    try:
        path.write_text(json.dumps({"version": 2, "enabled_types": old}))
        S.configure(str(path))
        assert S.get("enabled_types") == old + [45, 46, 48]
        # A list the operator chose is kept as it is.
        path.write_text(json.dumps({"version": 2, "enabled_types": [0, 1, 2]}))
        S.configure(str(path))
        assert S.get("enabled_types") == [0, 1, 2]
        # Version 3 is never touched: the operator may have turned them off.
        path.write_text(json.dumps({"version": 3, "enabled_types": old}))
        S.configure(str(path))
        assert S.get("enabled_types") == old
    finally:
        S.configure(os.path.join(testenv.DATA_DIR, "settings.json"))
        S.update(**keep)


# ------------------------------------------------------------- encoding
@pytest.mark.parametrize("obj_type,value,why", [
    (45, "1.5", "whole number"), (45, "1e3", "whole number"), (45, True, "whole number"),
    (45, "", "whole number"), (45, "abc", "whole number"),
    (45, str(-2 ** 31 - 1), "-2147483648"), (45, str(2 ** 31), "2147483647"),
    (48, "-1", "negative"), (48, str(2 ** 32), "4294967295"), (48, str(BIG), "4294967295"),
    (48, "2.5", "whole number"),
    (46, "nan", "finite"), (46, "inf", "finite"), (46, "x", "number"), (46, True, "number"),
])
def test_values_that_must_not_be_written_are_refused(obj_type, value, why):
    from bacnet.encoding import encode_write_value, write_value_problem
    problem = write_value_problem(obj_type, value)
    assert problem and why in problem, (obj_type, value, problem)
    with pytest.raises(ValueError):
        encode_write_value(obj_type, value)


@pytest.mark.parametrize("obj_type,value,b3", [
    (45, "-12", ("Integer", -12)),
    (45, "5.0", ("Integer", 5)),
    (45, str(-2 ** 31), ("Integer", -2 ** 31)),
    (45, str(2 ** 31 - 1), ("Integer", 2 ** 31 - 1)),
    (45, 7, ("Integer", 7)),
    (48, str(2 ** 32 - 1), ("Unsigned", 2 ** 32 - 1)),
    (48, "0", ("Unsigned", 0)),
    (46, "0.1", ("Double", 0.1)),
    (46, 123456789.125, ("Double", 123456789.125)),
    (46, "-1e300", ("Double", -1e300)),
])
def test_the_encoding_matches_bacpypes3(obj_type, value, b3):
    _need_b3()
    from bacpypes3 import primitivedata
    from bacnet.encoding import encode_write_value
    cls, number = getattr(primitivedata, b3[0]), b3[1]
    expect = b"\x3e" + bytes(cls(number).encode().encode().pduData) + b"\x3f"
    assert encode_write_value(obj_type, value) == expect


# ------------------------------------------------------- against a device
def test_the_point_list_shows_the_device_values_exactly(api_dev, dev):
    data = api_dev.get(f"/api/device?address={_addr(dev)}&instance={INST}").get_json()
    rows = {(o["type"], o["instance"]): o for o in data["objects"]}
    iv, piv, lav = rows[(45, 1)], rows[(48, 1)], rows[(46, 1)]
    assert iv["name"] == "Run Hours Offset" and iv["present_value"] == -12
    assert iv["present_value_display"] == "-12"
    assert piv["present_value"] == BIG and piv["present_value_display"] == str(BIG)
    assert lav["present_value"] == 123456789.125
    assert iv["units_id"] == int(dev.attr("integer-value,1", "units"))


def test_the_priority_array_decides_commandable_or_direct(api_dev, dev):
    def prio(t):
        return api_dev.get(f"/api/priority?address={_addr(dev)}&object_type={t}"
                           f"&instance=1&device={INST}").get_json()
    assert prio(45)["commandable"] is True
    assert prio(46)["commandable"] is True
    assert prio(48)["commandable"] is False


def test_a_value_object_without_a_priority_array_needs_the_direct_write_confirmation(
        server, api_dev, dev):
    """Safety (as 4dfb8a0 for AV/BV/MSV): the priority array is optional on
    these types too.  A write "at P8" to one without it replaces the value
    for good, so it needs the direct-write confirmation, and relinquish is
    refused.  Before, the write went out and bacpro recorded slot 8 as held."""
    target = _point(dev, 48, "Pulse Count")
    before = int(dev.attr("positive-integer-value,1", "presentValue"))
    sent = []
    real = server.ip_client.write_property

    def spy(*args, **kwargs):
        sent.append(args)
        return real(*args, **kwargs)
    server.ip_client.write_property = spy
    try:
        res = api_dev.post("/api/write", json=dict(target, value="7", priority=8))
        assert res.status_code == 409, res.get_json()
        assert res.get_json()["no_priority_array"] is True
        res = api_dev.post("/api/write", json=dict(target, relinquish=True, priority=8))
        assert res.status_code == 409, res.get_json()
    finally:
        server.ip_client.write_property = real
    assert not sent
    assert int(dev.attr("positive-integer-value,1", "presentValue")) == before


def test_an_integer_value_write_lands_in_the_slot_and_relinquishes(api_dev, dev):
    target = _point(dev, 45, "Run Hours Offset")
    res = api_dev.post("/api/write", json=dict(target, value="-40", priority=8))
    assert res.status_code == 200, res.get_json()
    pa = dev.attr("integer-value,1", "priorityArray")
    assert int(pa[7].integer) == -40
    assert int(dev.attr("integer-value,1", "presentValue")) == -40
    res = api_dev.post("/api/write", json=dict(target, relinquish=True, priority=8))
    assert res.status_code == 200, res.get_json()
    assert int(dev.attr("integer-value,1", "presentValue")) == -12


def test_a_positive_integer_value_write_is_direct_and_exact(api_dev, dev):
    target = _point(dev, 48, "Pulse Count")
    value = 2 ** 32 - 1
    res = api_dev.post("/api/write", json=dict(target, value=str(value),
                                               confirm_no_priority_array=True))
    assert res.status_code == 200, res.get_json()
    assert int(dev.attr("positive-integer-value,1", "presentValue")) == value
    assert res.get_json()["present_value"] == value
    dev.set_attr("positive-integer-value,1", "presentValue", BIG)


def test_a_large_analog_value_write_is_a_double(api_dev, dev):
    target = _point(dev, 46, "Energy Total")
    res = api_dev.post("/api/write", json=dict(target, value="0.1", priority=8))
    assert res.status_code == 200, res.get_json()
    assert float(dev.attr("large-analog-value,1", "presentValue")) == 0.1
    res = api_dev.post("/api/write", json=dict(target, relinquish=True, priority=8))
    assert res.status_code == 200, res.get_json()
    assert float(dev.attr("large-analog-value,1", "presentValue")) == 123456789.125


@pytest.mark.parametrize("obj_type,value", [(45, "1.5"), (48, "-1"), (46, "nan"),
                                             (48, str(2 ** 32)), (45, str(2 ** 31))])
def test_a_refused_value_sends_nothing(server, api_dev, dev, obj_type, value):
    names = {45: "integer-value,1", 46: "large-analog-value,1", 48: "positive-integer-value,1"}
    before = dev.attr(names[obj_type], "presentValue")
    sent = []
    real = server.ip_client.write_property

    def spy(*args, **kwargs):
        sent.append(args)
        return real(*args, **kwargs)
    server.ip_client.write_property = spy
    try:
        res = api_dev.post("/api/write", json=dict(_point(dev, obj_type, "x"), value=value,
                                                    priority=8,
                                                    confirm_no_priority_array=True))
    finally:
        server.ip_client.write_property = real
    assert res.status_code == 400, res.get_json()
    assert not sent
    assert dev.attr(names[obj_type], "presentValue") == before
