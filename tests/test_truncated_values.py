"""A value cut short, or with a length that cannot be right, is refused.

decode_app sliced ``data[offset:offset + length]`` without checking that the
octets were there, so a truncated Unsigned whose tag said 4 octets but carried
2 decoded as a smaller, wrong number.  REAL, Double, Date, Time and
ObjectIdentifier read a fixed width whatever their tag said, so a wrong length
put every later value out of step.  Each case now raises ValueError, which a
read reports as malformed: a failed read, never a wrong value.

The decoders, fed malformed frames, raise only ValueError (vigilant's fuzz
rule, tests/test_security.py), so callers can catch one exception type.

Byte vectors are written out by hand from the tag layout (an application tag
octet is tag number << 4 | length); the valid twins are checked against
bacpypes3 so the vectors themselves are known good.
"""
import pytest
import testenv

from bacnet import client as bc
from bacnet import encoding as enc

bp = testenv.pytest_importorskip("bacpypes3")


def _bp_octets(value) -> bytes:
    return bytes(value.encode().encode().pduData)


@pytest.mark.parametrize("good, cut", [
    (bytes([0x23, 0x01, 0x86, 0xA0]), 2),          # Unsigned 100000
    (bytes([0x33, 0xFE, 0x79, 0x60]), 1),          # Signed -100000
    (bytes([0x44, 0x41, 0xAC, 0x00, 0x00]), 1),          # Real 21.5
    (bytes([0x55, 0x08, 0x40, 0x35, 0x80, 0, 0, 0, 0, 0]), 3),   # Double 21.5
    (bytes([0x75, 0x05, 0x00, 0x41, 0x48, 0x55, 0x31]), 2),      # "AHU1"
    (bytes([0x92, 0x01, 0x02]), 1),                       # Enumerated 258
    (bytes([0xA4, 0x7E, 0x0C, 0x10, 0x03]), 1),           # Date
    (bytes([0xB4, 0x0E, 0x1E, 0x05, 0x00]), 1),           # Time
    (bytes([0xC4, 0x00, 0x00, 0x03, 0xE9]), 1),           # ObjectIdentifier (0, 1001)
])
def test_a_truncated_value_is_refused(good, cut):
    value, end = enc.decode_app(good[0] >> 4, good, 1 + (good[0] & 7 == 5), _len(good))
    assert end == len(good)
    with pytest.raises(ValueError):
        enc.decode_app(good[0] >> 4, good[:-cut], 1 + (good[0] & 7 == 5), _len(good))


def _len(octets):
    return octets[1] if octets[0] & 7 == 5 else octets[0] & 7


def test_the_vectors_are_what_bacpypes3_encodes():
    from bacpypes3.primitivedata import (CharacterString, Double, Enumerated,
                                         Integer, Real, Unsigned)
    assert _bp_octets(Unsigned(100000)) == bytes([0x23, 0x01, 0x86, 0xA0])
    assert _bp_octets(Integer(-100000)) == bytes([0x33, 0xFE, 0x79, 0x60])
    assert _bp_octets(Real(21.5)) == bytes([0x44, 0x41, 0xAC, 0x00, 0x00])
    assert _bp_octets(Double(21.5)) == bytes([0x55, 0x08, 0x40, 0x35, 0x80, 0, 0, 0, 0, 0])
    assert _bp_octets(CharacterString("AHU1")) == bytes([0x75, 0x05, 0x00, 0x41, 0x48, 0x55, 0x31])
    assert _bp_octets(Enumerated(258)) == bytes([0x92, 0x01, 0x02])


@pytest.mark.parametrize("octets", [
    bytes([0x42, 0x41, 0xAC]),                    # Real with length 2
    bytes([0x45, 0x05, 0x41, 0xAC, 0, 0, 0]),     # Real with length 5
    bytes([0x54, 0x40, 0x35, 0x80, 0x00]),        # Double with length 4
    bytes([0xA3, 0x7E, 0x0C, 0x10]),              # Date with length 3
    bytes([0xB2, 0x0E, 0x1E]),                    # Time with length 2
    bytes([0xC3, 0x00, 0x03, 0xE9]),              # ObjectIdentifier with length 3
])
def test_a_fixed_width_type_with_another_length_is_refused(octets):
    with pytest.raises(ValueError):
        enc.decode_app(octets[0] >> 4, octets, 1 + (octets[0] & 7 == 5), _len(octets))


def test_a_truncated_value_inside_a_read_reply_is_not_a_value():
    """ReadProperty-ACK of Present_Value = Unsigned 100000, cut by 2 octets."""
    ack = (bytes([0x30, 0x05, 0x0C]) + enc.ctx_objid(0, 2, 1) + bytes([0x19, 0x55])
           + enc.ctx_opening(3) + bytes([0x23, 0x01, 0x86, 0xA0]) + enc.ctx_closing(3))
    assert bc.parse_complex_ack(ack)["value"] == 100000
    with pytest.raises(ValueError):
        bc.parse_complex_ack(ack[:-3])        # closing tag and two value octets gone
