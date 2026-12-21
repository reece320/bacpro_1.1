"""Phase 3: every point type reads back as the device holds it.

The device is bacpypes3 (an independent stack) on loopback.  For each point
the API's row must carry the device's value, a display that does not
mislead, the device's units and the status its flags call for, and the
response must be strict JSON so the console can parse it:

* a small non-zero analog value is not displayed as zero;
* NaN and infinite REAL values are named, and never put a bare NaN token in
  the JSON (a browser's JSON.parse refuses it and the whole point list
  fails to load);
* each status flag, alone and combined, gives the status it should;
* a reverse-polarity Binary Input is shown as the device reports it (the
  device applies polarity, not bacpro);
* multi-state values with and without State_Text;
* a Multi-state Value is listed (bacpro's other interop tests skip it);
* every type in the default point list (AI, AO, AV, BI, BO, BV, MSI, MSO,
  MSV) is listed with the device's value, display, units and status.
"""
from __future__ import annotations

import importlib.util
import json

import pytest

import testenv
from b3stack import B3Stack

INST = 432200


def _objects():
    from bacpypes3.local.analog import (AnalogInputObject, AnalogOutputObject,
                                        AnalogValueObjectCmd)
    from bacpypes3.local.binary import (BinaryInputObject, BinaryOutputObject,
                                        BinaryValueObject)
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.multistate import (MultiStateInputObject, MultiStateOutputObject,
                                            MultiStateValueObject)

    from bacpypes3.basetypes import StatusFlags

    class FlaggedAI(AnalogInputObject):
        """bacpypes3 derives Status_Flags from Event_State, Reliability and
        Out_Of_Service and never sets overridden; this one serves the flags
        it is given (still encoded by bacpypes3)."""
        _flags = (0, 0, 0, 0)

        @property
        def statusFlags(self):
            return StatusFlags(list(self._flags))

        @statusFlags.setter
        def statusFlags(self, value):
            pass

    def ai(inst, name, pv, flags=(0, 0, 0, 0), units="noUnits", oos=False):
        obj = FlaggedAI(objectIdentifier=("analog-input", inst), objectName=name,
                        presentValue=pv, units=units, outOfService=oos)
        obj._flags = tuple(flags)
        return obj

    return [
        DeviceObject(objectIdentifier=("device", INST), objectName="B3-Accuracy",
                     vendorIdentifier=260, maxApduLengthAccepted=1476,
                     segmentationSupported="segmentedBoth"),
        ai(1, "Duct Static", 0.004, units="inchesOfWater"),
        ai(2, "Tiny Negative", -0.0001, units="pascals"),
        ai(3, "Failed Sensor", float("nan"), units="degreesCelsius"),
        ai(4, "Open Circuit", float("inf"), units="degreesCelsius"),
        ai(5, "Short Circuit", float("-inf"), units="degreesCelsius"),
        ai(6, "Big Total", 12345678.0, units="kilowattHours"),
        ai(7, "Ordinary", 21.456, units="degreesCelsius"),
        ai(10, "Alarm Only", 1.0, flags=(1, 0, 0, 0)),
        ai(11, "Fault Only", 1.0, flags=(0, 1, 0, 0)),
        ai(12, "Overridden Only", 1.0, flags=(0, 0, 1, 0)),
        ai(13, "OOS Only", 1.0, flags=(0, 0, 0, 1), oos=True),
        ai(14, "Alarm And Fault", 1.0, flags=(1, 1, 0, 0)),
        ai(15, "Alarm And OOS", 1.0, flags=(1, 0, 0, 1), oos=True),
        BinaryInputObject(objectIdentifier=("binary-input", 1), objectName="Reverse Proof",
                          presentValue="active", statusFlags=[0, 0, 0, 0],
                          outOfService=False, polarity="reverse"),
        MultiStateInputObject(objectIdentifier=("multi-state-input", 1), objectName="No Texts",
                              presentValue=2, numberOfStates=3, statusFlags=[0, 0, 0, 0],
                              outOfService=False),
        MultiStateValueObject(objectIdentifier=("multi-state-value", 1), objectName="Mode",
                              presentValue=3, numberOfStates=3,
                              stateText=["Auto", "Hand", "Off"], statusFlags=[0, 0, 0, 0],
                              outOfService=False),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 1), objectName="Commanded SP",
                             presentValue=20.0, statusFlags=[0, 0, 0, 0], units="degreesCelsius",
                             outOfService=False, relinquishDefault=20.0),
        AnalogOutputObject(objectIdentifier=("analog-output", 1), objectName="Valve",
                           presentValue=55.5, statusFlags=[0, 0, 0, 0], units="percent",
                           outOfService=False, relinquishDefault=0.0),
        BinaryOutputObject(objectIdentifier=("binary-output", 1), objectName="Pump",
                           presentValue="inactive", statusFlags=[0, 0, 0, 0],
                           outOfService=False, polarity="normal", relinquishDefault="inactive"),
        BinaryValueObject(objectIdentifier=("binary-value", 1), objectName="Occupancy",
                          presentValue="active", statusFlags=[0, 0, 0, 0], outOfService=False,
                          activeText="Occupied", inactiveText="Unoccupied"),
        MultiStateOutputObject(objectIdentifier=("multi-state-output", 1), objectName="Speed",
                               presentValue=1, numberOfStates=3,
                               stateText=["Low", "Medium", "High"], statusFlags=[0, 0, 0, 0],
                               outOfService=False, relinquishDefault=1),
    ]


@pytest.fixture(scope="module")
def dev():
    if importlib.util.find_spec("bacpypes3") is None:
        testenv.pytest_skip("bacpypes3 not installed")
    stack = B3Stack(_objects, INST).start()
    yield stack
    stack.stop()


@pytest.fixture(scope="module")
def loaded(dev, server):
    api = server.app.test_client()
    server.ip_client.demo_target = False
    server.CACHE.clear()
    res = api.get(f"/api/device?address=127.0.0.1:{dev.port}&instance={INST}&refresh=1")
    body = res.get_data(as_text=True)
    rows = {}
    data = None
    try:
        data = json.loads(body, parse_constant=_refuse)
    except ValueError as exc:
        data = {"strict_json_error": str(exc), **json.loads(body)}
    for o in data.get("objects", []):
        rows[(o["type"], o["instance"])] = o
    yield {"status": res.status_code, "data": data, "rows": rows}
    server.CACHE.clear()


def _refuse(token):
    raise ValueError(f"not JSON: bare {token} token")


def test_the_point_list_is_strict_json(loaded):
    assert loaded["status"] == 200
    assert "strict_json_error" not in loaded["data"], loaded["data"].get("strict_json_error")


@pytest.mark.parametrize("inst, shown", [(1, "0.004"), (2, "-0.0001")])
def test_a_small_value_is_not_displayed_as_zero(loaded, inst, shown):
    row = loaded["rows"][(0, inst)]
    assert row["present_value"] == pytest.approx(float(shown), rel=1e-3)
    assert float(row["present_value_display"]) != 0.0, row["present_value_display"]
    assert row["present_value_display"] == shown


@pytest.mark.parametrize("inst, shown", [(3, "NaN"), (4, "+Inf"), (5, "-Inf")])
def test_nan_and_infinity_are_named(loaded, inst, shown):
    row = loaded["rows"][(0, inst)]
    assert row["present_value_display"] == shown
    assert row["present_value"] is None or isinstance(row["present_value"], str)


def test_ordinary_and_large_values(loaded):
    assert loaded["rows"][(0, 6)]["present_value"] == pytest.approx(12345678.0)
    assert loaded["rows"][(0, 6)]["present_value_display"] == "12345678.00"
    # REAL is single precision: 21.456 arrives as 21.4559993...
    assert loaded["rows"][(0, 7)]["present_value"] == pytest.approx(21.456, abs=1e-5)
    assert loaded["rows"][(0, 7)]["present_value_display"] == "21.46"


def test_units_are_the_devices(loaded, dev):
    for inst in (1, 2, 3, 6, 7):
        row = loaded["rows"][(0, inst)]
        assert row["units_id"] == int(dev.attr(f"analog-input,{inst}", "units")), inst


@pytest.mark.parametrize("inst, status", [
    (10, "Alarm"), (11, "Fault"), (12, "Overridden"), (13, "Out of Service"),
    (14, "Fault"), (15, "Alarm"), (7, "Normal")])
def test_each_status_flag_gives_its_status(loaded, inst, status):
    row = loaded["rows"][(0, inst)]
    assert row["status"] == status, (inst, row["status_flags"], row["status"])


def test_reverse_polarity_binary_input_is_shown_as_the_device_reports_it(loaded):
    row = loaded["rows"][(3, 1)]
    assert row["present_value"] == 1
    assert row["present_value_display"] == "On"


def test_multistate_with_and_without_state_text(loaded):
    # Number_Of_States 3 but no State_Text: the number is shown, and no list
    # of empty texts is passed on as if the device had named its states.
    msi = loaded["rows"][(13, 1)]
    assert msi["present_value"] == 2 and msi["present_value_display"] == "2"
    assert not msi["state_text"]
    msv = loaded["rows"][(19, 1)]
    assert msv["present_value"] == 3 and msv["present_value_display"] == "Off"
    assert msv["state_text"] == ["Auto", "Hand", "Off"]


@pytest.mark.parametrize("key, value, shown, units_id", [
    ((0, 7), 21.456, "21.46", 62),            # AI, degreesCelsius
    ((1, 1), 55.5, "55.50", 98),              # AO, percent
    ((2, 1), 20.0, "20.00", 62),              # AV (commandable)
    ((3, 1), 1, "On", None),                  # BI
    ((4, 1), 0, "Off", None),                 # BO
    ((5, 1), 1, "On (Occupied)", None),       # BV with Active_Text
    ((13, 1), 2, "2", None),                  # MSI without State_Text
    ((14, 1), 1, "Low", None),                # MSO
    ((19, 1), 3, "Off", None),                # MSV
])
def test_every_default_point_type_reads_back_as_the_device_holds_it(loaded, key, value,
                                                                    shown, units_id):
    row = loaded["rows"].get(key)
    assert row is not None, f"{key} not listed"
    assert row["present_value"] == pytest.approx(value, abs=1e-4)
    assert row["present_value_display"] == shown
    assert row["status"] == "Normal"
    if units_id is not None:
        assert row["units_id"] == units_id


def test_the_table_shows_the_devices_binary_texts(loaded):
    """Phase 5 item 7: the point list carries Active_Text and Inactive_Text
    as the device has them, and the display (which the table and the CSV
    use) names the state in the device's words next to On/Off.  A point
    without texts keeps the plain word and carries no texts."""
    bv = loaded["rows"][(5, 1)]
    assert bv["binary_text"] == {"active": "Occupied", "inactive": "Unoccupied"}, bv
    assert bv["present_value_display"] == "On (Occupied)"
    bo = loaded["rows"][(4, 1)]
    assert not bo.get("binary_text"), bo
    assert bo["present_value_display"] == "Off"
    # Never passed on as State_Text: the console builds multi-state editors
    # and writes from that list.
    assert not bv.get("state_text")


def test_binary_texts_are_the_devices(loaded, dev, server):
    """The drawer reads the device's own texts when it opens
    (/api/binary_texts), so they must come through as the device has them,
    and a point without texts gets none."""
    api = server.app.test_client()
    base = f"/api/binary_texts?address=127.0.0.1:{dev.port}&device={INST}"
    got = api.get(f"{base}&object_type=5&instance=1").get_json()
    assert got == {"active_text": "Occupied", "inactive_text": "Unoccupied"}, got
    got = api.get(f"{base}&object_type=4&instance=1").get_json()
    assert got == {}, got


def test_a_write_reply_and_the_cache_keep_the_devices_binary_words(loaded, dev, server):
    """After a write the reply and the cached row (which the next poll
    reuses) still name the state in the device's words.  Last in the file:
    it changes the device, and puts the value back."""
    api = server.app.test_client()
    addr = f"127.0.0.1:{dev.port}"
    target = {"address": addr, "object_type": 5, "instance": 1, "device_instance": INST,
              "point_name": "Occupancy", "device_name": "B3-Accuracy",
              "priority": 8, "confirm_no_priority_array": True}
    try:
        res = api.post("/api/write", json=dict(target, value=False))
        body = res.get_json()
        assert res.status_code == 200, body
        assert body["present_value"] == 0, body
        assert body["present_value_display"] == "Off (Unoccupied)", body
        cached = server.CACHE.get(server._dev_key(addr, INST)) or {}
        row = next(o for o in cached.get("objects", [])
                   if o["type"] == 5 and o["instance"] == 1)
        assert row["present_value_display"] == "Off (Unoccupied)", row
    finally:
        api.post("/api/write", json=dict(target, value=True))
