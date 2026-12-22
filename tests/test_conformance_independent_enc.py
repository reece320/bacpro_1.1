"""ENC-6 and ENC-7 checked against bacpypes3, a BACnet stack bacpro shares no
code with.

Each test either feeds bacpro bytes that bacpypes3 encoded, or has bacpypes3
decode bytes that bacpro encoded.  A misreading of the tag rules that bacpro's
encoder and decoder share would pass bacpro's own round trip; it cannot pass
both of these.  Clause not verified.
"""
import pytest
import testenv  # first: a private data folder for this run

from bacnet import client as bc
from bacnet import encoding as enc

testenv.pytest_importorskip("bacpypes3")

from bacpypes3.apdu import (APDU, ReadPropertyACK,  # noqa: E402
                            ReadPropertyMultipleRequest)
from bacpypes3.constructeddata import Any  # noqa: E402
from bacpypes3.pdu import PDU  # noqa: E402
from bacpypes3.primitivedata import (ClosingTag, ContextTag, Date,  # noqa: E402
                                     ObjectIdentifier, OpeningTag, Real,
                                     TagList, Time)


def _tags(*tags) -> bytes:
    """The wire octets bacpypes3 writes for these tags."""
    return bytes(TagList(list(tags)).encode().pduData)


def _value(value_obj) -> bytes:
    """The wire octets bacpypes3 writes for one application-tagged value."""
    return bytes(value_obj.encode().encode().pduData)


def _read_property_ack(prop: int, invoke: int = 7) -> bytes:
    """A whole ReadProperty ComplexACK APDU, as bacpypes3 sends it."""
    ack = ReadPropertyACK(objectIdentifier=ObjectIdentifier("analog-value,1"),
                          propertyIdentifier=prop,
                          propertyValue=Any(Real(1.5)))
    ack.apduInvokeID = invoke
    apdu = ack.encode()
    apdu.apduSeg = False
    apdu.apduMor = False
    return bytes(apdu.encode().pduData)


# ------------------------------------------------- ENC-6 extended tag numbers
def test_extended_context_tag_from_bacpypes3():
    """A context tag above 14 takes a second octet that holds the number."""
    raw = _tags(ContextTag(20, b"\x01\x02"))
    assert raw == bytes([0xFA, 20, 1, 2])       # what bacpypes3 wrote
    assert enc.read_tag(raw, 0) == (20, True, 2, 2)
    assert enc.tag_header(20, True, 2) + b"\x01\x02" == raw


def test_extended_opening_and_closing_tags_from_bacpypes3():
    raw = _tags(OpeningTag(33), ClosingTag(33))
    assert raw == bytes([0xFE, 33, 0xFF, 33])
    assert enc.read_tag(raw, 0)[:3] == (33, True, 6)
    assert enc.read_tag(raw, 2)[:3] == (33, True, 7)
    assert enc.ctx_opening(33) + enc.ctx_closing(33) == raw


def test_value_holding_an_extended_context_tag_from_bacpypes3():
    """A constructed property value with context tag 40 inside decodes whole,
    not cut short at the extended-tag octet."""
    raw = _tags(OpeningTag(3), ContextTag(40, b"\x07"), ClosingTag(3))
    assert raw == bytes([0x3E, 0xF9, 40, 0x07, 0x3F])
    assert enc.decode_property_value(raw, 0) == b"\x07"


# ---------------------------------------- ENC-6 property identifiers above 255
@pytest.mark.parametrize("prop", [300, 70000, 4194303])
def test_read_property_ack_from_bacpypes3_keeps_a_wide_property(prop):
    """bacpypes3 writes the property identifier in two or three octets; bacpro
    must not read only the first one."""
    parsed = bc.parse_complex_ack(_read_property_ack(prop))
    assert parsed["property"] == prop
    assert (parsed["object_type"], parsed["object_instance"]) == (2, 1)
    assert parsed["value"] == 1.5


@pytest.mark.parametrize("prop", [300, 70000, 4194303])
def test_bacpypes3_reads_bacpro_request_for_a_wide_property(prop):
    """The other direction: bacpypes3 decodes the request bacpro sends."""
    apdu = APDU.decode(PDU(bc.encode_rpm(9, [(2, 1, [prop])])))
    request = ReadPropertyMultipleRequest.decode(apdu)
    spec = request.listOfReadAccessSpecifications[0]
    assert tuple(spec.objectIdentifier) == (2, 1)
    assert int(spec.listOfPropertyReferences[0].propertyIdentifier) == prop


# ----------------------------------------- ENC-7 unspecified date and time
def test_unspecified_date_octets_from_bacpypes3():
    """X'FF' is unspecified: not the year 2155, month 255 or day 255."""
    raw = _value(Date((255, 5, 255, 255)))
    assert raw == bytes([0xA4, 0xFF, 5, 0xFF, 0xFF])
    tag, ctx, length, off = enc.read_tag(raw, 0)
    assert enc.decode_app(tag, raw, off, length)[0] == {
        "year": None, "month": 5, "day": None, "weekday": None}


def test_specified_date_from_bacpypes3():
    """The same decoder still gives a full date its year (1900 + octet)."""
    raw = _value(Date((124, 5, 21, 2)))
    tag, ctx, length, off = enc.read_tag(raw, 0)
    assert enc.decode_app(tag, raw, off, length)[0] == {
        "year": 2024, "month": 5, "day": 21, "weekday": 2}


def test_unspecified_time_octets_from_bacpypes3():
    raw = _value(Time((12, 255, 255, 255)))
    assert raw == bytes([0xB4, 12, 0xFF, 0xFF, 0xFF])
    tag, ctx, length, off = enc.read_tag(raw, 0)
    assert enc.decode_app(tag, raw, off, length)[0] == {
        "hour": 12, "minute": None, "second": None, "hundredths": None}
