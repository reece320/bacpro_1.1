"""bacpro's Modbus CRC and register data types against pymodbus.

pymodbus is an independent implementation: its RTU framer computes the
CRC-16 and its client converts registers to and from 16/32-bit integers
and IEEE-754 floats, in either word order.  bacpro's codec must agree with
it on every value tried, and the CRC on every frame tried.  The fixed
vector 01 03 00 00 00 01 -> CRC 84 0A (test_modbus_audit) is checked here
against pymodbus as well, so it no longer rests on a citation alone.
"""
from __future__ import annotations

import random
import struct

import pytest
import testenv

testenv.pytest_importorskip("pymodbus")

from modbus import codec as mc  # noqa: E402


def _pymodbus_crc(frame: bytes) -> bytes:
    """The two CRC octets in wire order, as pymodbus' RTU framer appends them
    (compute_CRC returns them as one big-endian 16-bit number)."""
    from pymodbus.framer import FramerRTU
    return struct.pack(">H", FramerRTU.compute_CRC(frame))


def test_crc_vector_agrees_with_pymodbus():
    frame = bytes.fromhex("010300000001")
    assert _pymodbus_crc(frame) == bytes.fromhex("840a")
    assert mc.append_crc(frame)[-2:] == bytes.fromhex("840a")


def test_crc_agrees_with_pymodbus_on_random_frames():
    rng = random.Random(20261217)
    for _ in range(2000):
        frame = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 254)))
        assert mc.append_crc(frame)[-2:] == _pymodbus_crc(frame), frame.hex()


def test_a_frame_pymodbus_signs_is_accepted_and_a_flipped_bit_is_not():
    rng = random.Random(7)
    for _ in range(300):
        body = bytes([rng.randrange(1, 248), 3]) + bytes(rng.randrange(256) for _ in range(6))
        frame = body + _pymodbus_crc(body)
        assert mc.parse_rtu(frame) == (body[0], body[1:])
        bad = bytearray(frame)
        bad[rng.randrange(len(bad))] ^= 1 << rng.randrange(8)
        with pytest.raises(mc.ModbusError):
            mc.parse_rtu(bytes(bad))


# bacpro format -> (pymodbus data type, word order)
TYPES = {
    "u16": ("UINT16", "big"), "i16": ("INT16", "big"),
    "u32": ("UINT32", "big"), "i32": ("INT32", "big"), "f32": ("FLOAT32", "big"),
    "u32s": ("UINT32", "little"), "i32s": ("INT32", "little"), "f32s": ("FLOAT32", "little"),
}
EDGES = {
    "u16": [0, 1, 65535], "i16": [-32768, -1, 0, 32767],
    "u32": [0, 65536, 4294967295], "i32": [-2147483648, -1, 0, 2147483647],
    "u32s": [0, 65536, 4294967295], "i32s": [-2147483648, -1, 0, 2147483647],
    "f32": [0.0, -0.0, 21.5, -1.0, 1e-38, 3.4e38], "f32s": [0.0, 21.5, -1.0, 3.4e38],
}


def _values(fmt, rng):
    if fmt.startswith("f"):
        floats = [struct.unpack(">f", struct.pack(">f", rng.uniform(-1e6, 1e6)))[0]
                  for _ in range(200)]
        return EDGES[fmt] + floats
    bits = 16 if fmt.endswith("16") else 32
    signed = fmt.startswith("i")
    low, high = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, (1 << bits) - 1)
    return EDGES[fmt] + [rng.randint(low, high) for _ in range(200)]


@pytest.mark.parametrize("fmt", sorted(TYPES))
def test_register_types_agree_with_pymodbus(fmt):
    from pymodbus.client.mixin import ModbusClientMixin as M
    dtype, order = TYPES[fmt]
    dtype = getattr(M.DATATYPE, dtype)
    rng = random.Random(fmt)
    for value in _values(fmt, rng):
        theirs = M.convert_to_registers(value, dtype, word_order=order)
        assert mc.encode_registers(value, fmt) == list(theirs), (fmt, value)
        ours = mc.format_registers(list(theirs), fmt)[0]
        back = M.convert_from_registers(list(theirs), dtype, word_order=order)
        if fmt.startswith("f"):
            assert ours == pytest.approx(back, rel=1e-6, abs=0) or ours == back, (fmt, value)
        else:
            assert ours == back == value, (fmt, value, ours, back)
