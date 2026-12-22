"""Modbus register data types: what a register block is shown as, and what
a write puts in the registers.

Independent evidence: pymodbus' own register conversion (16/32/64-bit
integers and IEEE-754 floats, both word orders) and byte vectors worked
out by hand for the byte-swapped orders, which pymodbus does not offer.
"""
from __future__ import annotations


def test_a_read_in_an_unknown_format_is_refused_before_anything_is_sent(api, mconnected):
    """A misspelt format ("f23", "U16") used to be decoded as a signed 32-bit
    word-swapped value: registers 1, 2 showed as 131073, a number the device
    never held.  The read is refused and nothing goes on the wire."""
    before = mconnected.requests
    for fmt in ("f23", "U16"):
        res = api.post("/api/modbus/read", json={
            "function": 3, "address": 0, "count": 2, "format": fmt})
        body = res.get_json()
        assert res.status_code == 400, (fmt, body)
        assert "format" in body["error"], body
    assert mconnected.requests == before, "nothing may be sent for a refused read"


import importlib.util  # noqa: E402
import random  # noqa: E402

import pytest  # noqa: E402

import testenv  # noqa: E402
from modbus import codec as mc  # noqa: E402

# Natural order and word swap: pymodbus converts these itself.
PYMODBUS = {
    "u32": ("UINT32", "big"), "i32": ("INT32", "big"), "f32": ("FLOAT32", "big"),
    "u32s": ("UINT32", "little"), "i32s": ("INT32", "little"), "f32s": ("FLOAT32", "little"),
    "u64": ("UINT64", "big"), "i64": ("INT64", "big"), "f64": ("FLOAT64", "big"),
    "u64s": ("UINT64", "little"), "i64s": ("INT64", "little"), "f64s": ("FLOAT64", "little"),
}


def _samples(fmt, rng):
    low, high = mc.RANGES.get(fmt, (None, None))
    if fmt[0] == "f":
        values = [0.0, 1.0, -1.0, 123.456, -0.004, 1e-30, 3.0e38]
        if "64" in fmt:
            values += [1.7e308, 2.0 ** -1022, 9007199254740993.0]
        values += [rng.uniform(-1e6, 1e6) for _ in range(50)]
        return values
    return [low, high, 0, 1, -1 if low < 0 else 2] + [rng.randint(low, high) for _ in range(50)]


@pytest.mark.parametrize("fmt", sorted(PYMODBUS))
def test_natural_and_word_swapped_orders_agree_with_pymodbus(fmt):
    if importlib.util.find_spec("pymodbus") is None:
        testenv.pytest_skip("pymodbus not installed")
    from pymodbus.client import ModbusTcpClient as C
    dtype, order = PYMODBUS[fmt]
    dt = getattr(C.DATATYPE, dtype)
    rng = random.Random(fmt)
    for value in _samples(fmt, rng):
        theirs = C.convert_to_registers(value, dt, word_order=order)
        ours = mc.encode_registers(value, fmt)
        if fmt[0] == "f" and "32" in fmt:
            # Both round to single precision; compare the registers.
            assert ours == theirs, (fmt, value)
        else:
            assert ours == theirs, (fmt, value, ours, theirs)
        back = mc.format_registers(theirs, fmt)[0]
        expect = C.convert_from_registers(theirs, dt, word_order=order)
        assert back == expect or (back != back and expect != expect), (fmt, value)


# Byte vectors worked out by hand: the value's bytes in natural order, then
# each order's registers.  pymodbus has no byte-swapped orders.
VECTORS = [
    # (format family, value, natural-order bytes)
    ("f32", 123.456, "42F6E979"),
    ("u32", 0x01020304, "01020304"),
    ("i32", -2, "FFFFFFFE"),
    ("f64", 1.0, "3FF0000000000000"),
    ("u64", 0x0102030405060708, "0102030405060708"),
    ("i64", -2, "FFFFFFFFFFFFFFFE"),
]
ORDERS = {
    # suffix: how the natural bytes AB CD EF GH land in the registers
    "": lambda b: b,
    "s": lambda b: [b[i:i + 2] for i in range(0, len(b), 2)][::-1],
    "b": lambda b: [b[i + 1:i + 2] + b[i:i + 1] for i in range(0, len(b), 2)],
    "r": lambda b: [b[i + 1:i + 2] + b[i:i + 1] for i in range(0, len(b), 2)][::-1],
}


def _registers(words):
    if isinstance(words, (bytes, bytearray)):
        words = [words[i:i + 2] for i in range(0, len(words), 2)]
    return [int.from_bytes(w, "big") for w in words]


@pytest.mark.parametrize("family, value, natural", VECTORS)
@pytest.mark.parametrize("order", ["", "s", "b", "r"])
def test_every_byte_order_matches_the_hand_worked_vector(family, value, natural, order):
    fmt = family + order
    expect = _registers(ORDERS[order](bytes.fromhex(natural)))
    assert mc.encode_registers(value, fmt) == expect, fmt
    back = mc.format_registers(expect, fmt)[0]
    assert back == pytest.approx(value, rel=1e-6) if family == "f32" else back == value


def test_the_labels_name_the_byte_order():
    assert mc.FORMAT_LABELS["f32b"] == "Float 32 (BADC)"
    assert mc.FORMAT_LABELS["i32r"] == "Signed 32 (DCBA)"
    assert mc.FORMAT_LABELS["u64s"] == "Unsigned 64 (GHEFCDAB)"
    assert mc.FORMAT_LABELS["f64r"] == "Float 64 (HGFEDCBA)"
    # The names that existed before keep their meaning and labels.
    assert mc.FORMAT_LABELS["f32s"] == "Float 32 (CDAB)"
    assert mc.FORMAT_LABELS["u32"] == "Unsigned 32"


def test_64_bit_ranges_are_exact_and_nothing_is_wrapped():
    assert mc.encode_registers("18446744073709551615", "u64") == [0xFFFF] * 4
    assert mc.encode_registers("-9223372036854775808", "i64") == [0x8000, 0, 0, 0]
    for value, fmt in [("18446744073709551616", "u64"), ("-1", "u64"),
                       ("9223372036854775808", "i64"), (float("nan"), "f64"),
                       (float("inf"), "f64"), (3.5e38, "f32b"), (1.5, "i64")]:
        with pytest.raises(ValueError):
            mc.encode_registers(value, fmt)


def test_a_64_bit_float_reads_and_writes_through_the_api(api, mconnected):
    unit = mconnected.units[1]
    unit.holding[10:14] = _registers(ORDERS["r"](bytes.fromhex("400921FB54442D18")))
    res = api.post("/api/modbus/read", json={"function": 3, "address": 10, "count": 4,
                                             "format": "f64r"})
    body = res.get_json()
    assert res.status_code == 200, body
    assert body["formatted"] == [pytest.approx(3.141592653589793, rel=0, abs=0)]
    assert body["format_label"] == "Float 64 (HGFEDCBA)"
    res = api.post("/api/modbus/write", json={"kind": "registers", "address": 20,
                                              "values": "-2", "format": "i64b"})
    assert res.status_code == 200, res.get_json()
    assert unit.holding[20:24] == [0xFFFF, 0xFFFF, 0xFFFF, 0xFEFF]
    assert res.get_json()["values"] == [0xFFFF, 0xFFFF, 0xFFFF, 0xFEFF]
