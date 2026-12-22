"""Modbus scaling, bit extraction and the dry-run write plan (Section 5).

Scaling is arithmetic, not protocol, so the evidence is hand-worked values.
The rules under test come from the brief's priority order: a scaled write
must put exactly the register the operator meant, or nothing at all, and the
confirmation must show the registers that will go on the wire.
"""
from __future__ import annotations

import math

import pytest

from modbus import codec as mc


# ---------------------------------------------------------------- codec ----

@pytest.mark.parametrize("raw, scale, offset, expected", [
    (219, "0.1", "0", 21.9),          # 219 x 0.1 is 21.900000000000002 in floats
    (650, "0.1", "-40", 25.0),
    (-12, "0.5", "0", -6.0),
    (3, "0.01", "0", 0.03),
    (1, "1", "0", 1),
    (7, "10", "2", 72),
])
def test_a_scaled_reading_is_the_decimal_result(raw, scale, offset, expected):
    assert mc.scale_value(raw, scale, offset) == expected
    assert repr(mc.scale_value(raw, scale, offset)) == repr(expected)


@pytest.mark.parametrize("value, fmt, scale, offset, raw", [
    ("21.9", "u16", "0.1", "0", 219),
    ("25", "u16", "0.1", "-40", 650),
    ("-6", "i16", "0.5", "0", -12),
    ("0.03", "u16", "0.01", "0", 3),
    ("72", "u32", "10", "2", 7),
])
def test_a_scaled_write_inverts_exactly_for_integer_formats(value, fmt, scale, offset, raw):
    assert mc.unscale_value(value, fmt, scale, offset) == raw


@pytest.mark.parametrize("value, fmt, scale, why", [
    ("21.95", "u16", "0.1", "not a whole"),     # would need raw 219.5
    ("7000", "u16", "0.1", "outside"),          # raw 70000 does not fit
    ("-0.1", "u16", "0.1", "outside"),          # raw -1 is not unsigned
    ("nan", "u16", "0.1", "finite"),
])
def test_a_scaled_write_that_cannot_be_held_exactly_is_refused(value, fmt, scale, why):
    with pytest.raises(ValueError) as info:
        mc.encode_registers(value, fmt, scale=scale, offset="0")
    assert why in str(info.value)


def test_a_refused_scaled_write_names_the_nearest_values_it_could_send():
    with pytest.raises(ValueError) as info:
        mc.encode_registers("21.95", "u16", scale="0.1", offset="0")
    assert "21.9" in str(info.value) and "22" in str(info.value)


def test_a_scaled_float_write_divides():
    assert mc.encode_registers("50", "f32", scale="2", offset="10") == \
        mc.encode_registers(20.0, "f32")


@pytest.mark.parametrize("fmt, scale, offset", [
    ("u16", "0", "0"), ("u16", "nan", "0"), ("u16", "inf", "0"),
    ("u16", "1", "nan"), ("u16", "abc", "0"), ("hex", "0.1", "0"),
    ("bin", "1", "5"),
])
def test_scaling_that_makes_no_sense_is_refused(fmt, scale, offset):
    with pytest.raises(ValueError):
        mc.check_scaling(fmt, scale, offset)


def test_hex_and_binary_accept_the_identity_scaling():
    mc.check_scaling("hex", "1", "0")
    mc.check_scaling("bin", 1, 0)


@pytest.mark.parametrize("register, bit, expected", [
    (0x0001, 0, True), (0x0001, 1, False), (0x000A, 1, True), (0x000A, 2, False),
    (0x000A, 3, True), (0x8000, 15, True), (0x8000, 14, False), (0xFFFF, 7, True),
])
def test_bit_zero_is_the_least_significant_bit(register, bit, expected):
    assert mc.extract_bits([register], bit) == [expected]


@pytest.mark.parametrize("bit", [-1, 16, "x", 1.5, True])
def test_a_bit_outside_0_to_15_is_refused(bit):
    with pytest.raises(ValueError):
        mc.extract_bits([1], bit)


# ------------------------------------------------------------------ API ----

def test_a_read_shows_the_scaled_value_beside_the_raw_one(api, mconnected):
    unit = mconnected.units[1]
    unit.holding[30:32] = [219, 0xFFF4]
    res = api.post("/api/modbus/read", json={"function": 3, "address": 30, "count": 2,
                                             "format": "i16", "scale": "0.1",
                                             "offset": "0"})
    body = res.get_json()
    assert res.status_code == 200, body
    assert body["formatted"] == [219, -12]
    assert body["scaled"] == [21.9, -1.2]
    assert body["scale"] == "0.1" and body["offset"] == "0"


def test_an_unscaled_read_has_no_scaled_column(api, mconnected):
    res = api.post("/api/modbus/read", json={"function": 3, "address": 0, "count": 1})
    assert "scaled" not in res.get_json()


def test_a_read_with_bad_scaling_is_refused_before_anything_is_sent(api, mconnected):
    before = mconnected.requests
    for scale, fmt in (("0", "u16"), ("0.1", "hex")):
        res = api.post("/api/modbus/read", json={"function": 3, "address": 0, "count": 1,
                                                 "format": fmt, "scale": scale})
        assert res.status_code == 400, res.get_json()
    assert mconnected.requests == before


def test_a_read_can_pick_one_bit_of_each_register(api, mconnected):
    unit = mconnected.units[1]
    unit.holding[40:43] = [0x000A, 0x0004, 0x8008]
    res = api.post("/api/modbus/read", json={"function": 3, "address": 40, "count": 3,
                                             "format": "u16", "bit": 3})
    body = res.get_json()
    assert res.status_code == 200, body
    assert body["bits"] == [True, False, True]
    assert body["bit"] == 3


def test_a_bit_read_needs_a_16_bit_format(api, mconnected):
    before = mconnected.requests
    res = api.post("/api/modbus/read", json={"function": 3, "address": 40, "count": 2,
                                             "format": "u32", "bit": 3})
    assert res.status_code == 400
    assert mconnected.requests == before


def test_a_scaled_write_puts_the_raw_register_on_the_wire(api, mconnected):
    unit = mconnected.units[1]
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 50,
                                              "value": "21.9", "format": "u16",
                                              "scale": "0.1", "offset": "0"})
    body = res.get_json()
    assert res.status_code == 200, body
    assert unit.holding[50] == 219
    assert body["values"] == [219]


def test_an_inexact_scaled_write_sends_nothing(api, mconnected):
    unit = mconnected.units[1]
    unit.holding[51] = 7
    before = mconnected.requests
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 51,
                                              "value": "21.95", "format": "u16",
                                              "scale": "0.1"})
    assert res.status_code == 400, res.get_json()
    assert mconnected.requests == before
    assert unit.holding[51] == 7


def test_a_dry_run_shows_the_registers_and_sends_nothing(api, mconnected):
    unit = mconnected.units[1]
    unit.holding[60:62] = [0, 0]
    before = mconnected.requests
    res = api.post("/api/modbus/write", json={"kind": "registers", "address": 60,
                                              "values": "123.456", "format": "f32",
                                              "dry_run": True})
    body = res.get_json()
    assert res.status_code == 200, body
    assert body["dry_run"] is True
    assert body["function"] == 16
    assert body["values"] == [0x42F6, 0xE979]
    assert body["hex"] == ["0x42F6", "0xE979"]
    assert body["first_address"] == 60 and body["last_address"] == 61
    assert mconnected.requests == before, "a dry run must not touch the wire"
    assert unit.holding[60:62] == [0, 0]


@pytest.mark.parametrize("kind, value, function", [
    ("coil", True, 5), ("coils", [True, False], 15), ("register", "7", 6),
])
def test_a_dry_run_names_the_function_code(api, mconnected, kind, value, function):
    key = "values" if kind == "coils" else "value"
    res = api.post("/api/modbus/write", json={"kind": kind, "address": 3, key: value,
                                              "dry_run": True})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["function"] == function


def test_a_write_whose_registers_differ_from_the_confirmed_plan_is_refused(api, mconnected):
    """The UI confirms the registers from a dry run, then sends them back as
    ``expect``.  If anything changed in between (a format or scale edited
    behind the dialog), nothing is written."""
    unit = mconnected.units[1]
    unit.holding[70] = 5
    before = mconnected.requests
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 70,
                                              "value": "21.9", "format": "u16",
                                              "scale": "0.1", "expect": [218]})
    assert res.status_code == 409, res.get_json()
    assert mconnected.requests == before
    assert unit.holding[70] == 5
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 70,
                                              "value": "21.9", "format": "u16",
                                              "scale": "0.1", "expect": [219]})
    assert res.status_code == 200, res.get_json()
    assert unit.holding[70] == 219


def test_the_audit_log_records_the_typed_value_format_and_scaling(api, mconnected):
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 80,
                                              "value": "21.9", "format": "u16",
                                              "scale": "0.1", "offset": "0"})
    assert res.status_code == 200, res.get_json()
    log = api.get("/api/audit").get_json()
    entries = log if isinstance(log, list) else log.get("entries", log.get("audit", []))
    entry = [e for e in entries if e.get("type") == "modbus-write"][0]  # newest first
    assert entry["values"] == [219]
    assert entry["typed"] == "21.9"
    assert entry["format"] == "u16"
    assert entry["scale"] == "0.1" and entry["offset"] == "0"


def test_scaled_values_are_finite():
    assert math.isfinite(mc.scale_value(0xFFFF, "1000", "0"))
