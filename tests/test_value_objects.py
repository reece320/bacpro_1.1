"""Integer, Large Analog and Positive Integer Value objects (45, 46, 48) and
their optional priority array.

Safety, as 4dfb8a0 for AV/BV/MSV: the priority array is optional on these
types too.  A write "at P8" to one without it replaces the value for good, so
it needs the direct-write confirmation, and relinquish is refused.  Before,
the write went out and bacpro recorded slot 8 as held.

Independent evidence: a bacpypes3 device holds the objects.
"""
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
    try:
        import bacpypes3  # noqa: F401
    except ImportError:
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


# ------------------------------------------------------- against a device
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
