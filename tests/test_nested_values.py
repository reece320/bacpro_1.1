"""Constructed values nested inside constructed values decode correctly.

Found while porting vigilant's decoder fuzz test (da67320): for an opening
tag inside a constructed value, decode_property_value did
``sub, pos = decode_property_value(...)``, but the function returns the value
alone.  A nested value -- a BACnetTimeStamp's ``[2] dateTime``, a
BACnetPriorityValue's ``[1] datetime`` or ``[0] constructed-value``, any
BACnetARRAY of SEQUENCEs -- raised TypeError (reported as "Malformed
ComplexACK", and in a ReadPropertyMultiple-ACK it sank every other value in the
same reply) or, when the inner value was a two-item list, was silently
unpacked into a wrong value and a wrong offset.

Evidence is independent: the frames are encoded by bacpypes3.  A truncated
constructed value is refused (ValueError), not returned as a shorter list that
looks complete.
"""
import pytest
import testenv

from bacnet import client as bc
from bacnet import encoding as enc

bp = testenv.pytest_importorskip("bacpypes3")

from bacpypes3.apdu import ReadPropertyACK, ReadPropertyMultipleACK  # noqa: E402
from bacpypes3.basetypes import (DateTime, ReadAccessResult,  # noqa: E402
                                 ReadAccessResultElement,
                                 ReadAccessResultElementChoice, TimeStamp)
from bacpypes3.constructeddata import Any, ArrayOf  # noqa: E402
from bacpypes3.primitivedata import Date, ObjectIdentifier, Real, Time  # noqa: E402

DATE = {"year": 2026, "month": 12, "day": 16, "weekday": 3}
TIME = {"hour": 14, "minute": 30, "second": 5, "hundredths": 0}


def _stamps():
    return ArrayOf(TimeStamp)([
        TimeStamp(datetime=DateTime(date=Date((126, 12, 16, 3)), time=Time((14, 30, 5, 0)))),
        TimeStamp(sequenceNumber=7),
        TimeStamp(time=Time((8, 1, 2, 3))),
    ])


def _rp_ack(value, prop="event-time-stamps"):
    ack = ReadPropertyACK(objectIdentifier=ObjectIdentifier("analog-input,1"),
                          propertyIdentifier=prop, propertyValue=Any(value))
    ack.apduInvokeID = 5
    return bytes([0x30, 5, 0x0C]) + bytes(ack.encode().pduData)


def _expected_stamps(value):
    """[2] dateTime decodes to its two members, in order, and the two stamps
    after it are still there.  Those two are context-tagged primitives
    ([1] sequenceNumber, [0] time): without a per-property schema the decoder
    cannot know their type, so only their presence is checked here (see
    AUDIT_PROGRESS: context primitives in constructed values)."""
    assert isinstance(value, list) and len(value) == 3, value
    assert value[0] == [DATE, TIME], value[0]


def test_event_time_stamps_from_bacpypes3():
    result = bc.parse_complex_ack(_rp_ack(_stamps()))
    assert result["property"] == 130
    _expected_stamps(result["value"])


def test_a_nested_value_does_not_sink_an_rpm_reply():
    """One object's present value and another's event timestamps in one
    ReadPropertyMultiple-ACK: both come back."""
    pv = ReadAccessResultElement(
        propertyIdentifier="present-value",
        readResult=ReadAccessResultElementChoice(propertyValue=Any(Real(21.5))))
    stamps = ReadAccessResultElement(
        propertyIdentifier="event-time-stamps",
        readResult=ReadAccessResultElementChoice(propertyValue=Any(_stamps())))
    name = ReadAccessResultElement(
        propertyIdentifier="object-name",
        readResult=ReadAccessResultElementChoice(
            propertyValue=Any(bp.primitivedata.CharacterString("AI-1"))))
    ack = ReadPropertyMultipleACK(listOfReadAccessResults=[
        ReadAccessResult(objectIdentifier=ObjectIdentifier("analog-input,1"),
                         listOfResults=[pv, stamps, name]),
    ])
    ack.apduInvokeID = 9
    payload = bytes(ack.encode().pduData)
    entries = bc.parse_rpm_ack(payload)
    props = entries[0]["properties"]
    assert abs(props[85] - 21.5) < 1e-6, props
    _expected_stamps(props[130])
    assert props[77] == "AI-1", props          # the value after the nested one


def test_two_levels_of_nesting():
    """[3] { [0] { [1] { 1 } } 2 }: depth is followed all the way down."""
    data = (enc.ctx_opening(3) + enc.ctx_opening(0) + enc.ctx_opening(1)
            + enc.enc_unsigned(1) + enc.ctx_closing(1) + enc.ctx_closing(0)
            + enc.enc_unsigned(2) + enc.ctx_closing(3))
    assert enc.decode_property_value(data, 0) == [1, 2]


def test_a_truncated_constructed_value_is_refused():
    raw = _rp_ack(_stamps())
    for cut in (3, 6, 10):
        with pytest.raises(ValueError):
            bc.parse_complex_ack(raw[:-cut])


def test_flat_values_are_unchanged():
    """State_Text-like arrays and single wrapped values decode as before."""
    data = (enc.ctx_opening(3) + enc.enc_string("Off") + enc.enc_string("On")
            + enc.ctx_closing(3))
    assert enc.decode_property_value(data, 0) == ["Off", "On"]
    single = enc.ctx_opening(3) + enc.enc_real(1.5) + enc.ctx_closing(3)
    assert enc.decode_property_value(single, 0) == 1.5
    empty = enc.ctx_opening(3) + enc.ctx_closing(3)
    assert enc.decode_property_value(empty, 0) == []
