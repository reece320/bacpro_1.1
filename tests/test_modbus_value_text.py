"""What the register viewer shows for each decoded value.

A float register holding NaN or an infinity used to reach the browser as
JSON null (NaN is not JSON) and showed as an empty cell, so a failed sensor
looked like a register with nothing in it.  The read reply now carries the
text to show for every value.
"""
from __future__ import annotations

import pytest


@pytest.mark.parametrize("registers, fmt, text", [
    ([0x7FC0, 0x0000], "f32", "NaN"),
    ([0x7F80, 0x0000], "f32", "+Inf"),
    ([0xFF80, 0x0000], "f32", "-Inf"),
    ([0x0000, 0x7FC0], "f32s", "NaN"),
    ([0x7FF8, 0, 0, 0], "f64", "NaN"),
    ([0xFFF0, 0, 0, 0], "f64", "-Inf"),
    # A 32-bit float is shown with the fewest digits that name it exactly:
    # 0x42F6E979 is the float nearest 123.456 (123.45600128173828 in full).
    ([0x42F6, 0xE979], "f32", "123.456"),
    ([0x3DCC, 0xCCCD], "f32", "0.1"),
    ([0x4009, 0x21FB, 0x5444, 0x2D18], "f64", "3.141592653589793"),
    ([219], "u16", "219"),
    ([0xFFF4], "i16", "-12"),
    ([0x00DB], "hex", "0x00DB"),
])
def test_the_read_reply_carries_the_text_to_show(api, mconnected, registers, fmt, text):
    unit = mconnected.units[1]
    unit.holding[90:90 + len(registers)] = registers
    res = api.post("/api/modbus/read", json={"function": 3, "address": 90,
                                             "count": len(registers), "format": fmt})
    body = res.get_json()
    assert res.status_code == 200, body
    assert body["text"] == [text]


def test_a_nan_reading_scaled_is_still_nan(api, mconnected):
    unit = mconnected.units[1]
    unit.holding[94:96] = [0x7FC0, 0x0000]
    res = api.post("/api/modbus/read", json={"function": 3, "address": 94, "count": 2,
                                             "format": "f32", "scale": "10"})
    body = res.get_json()
    assert body["scaled_text"] == ["NaN"]


@pytest.mark.parametrize("value, text", [
    (3.4028234663852886e38, "3.4028235e+38"),   # rounding up to 9 digits overflows float32
    (-0.0, "-0"),
    (16777216.0, "16777216"),
])
def test_float32_text_at_the_edges(value, text):
    from modbus import codec as mc
    assert mc.value_text(value, "f32") == text
