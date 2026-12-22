"""N1: a CharacterString is decoded in the character set it says it uses.

Version 1.9.0 ignored the character-set octet and decoded every string as
UTF-8 (falling back to Latin-1), so a UCS-2 Object_Name came out as
"\\x00Z\\x00o..." garbage.

Character-set numbers (0 UTF-8, 1 IBM/Microsoft DBCS, 2 JIS X 0208, 3 UCS-4,
4 UCS-2, 5 ISO 8859-1) are taken from bacnet-stack's
BACNET_CHARACTER_STRING_ENCODING and bacpypes3's CharacterString, and agree
with Wireshark's bacapp dissector; 135 clause not verified here.

Independent evidence only:
  * bacpypes3 encodes the strings for sets 0, 3, 4 and 5;
  * tshark decodes the same octets and must show the same text, and for
    DBCS must read the same two-octet code page;
  * DBCS and JIS octets are produced with Python's own codecs (neither
    bacpypes3 nor Wireshark decodes them).
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet import client as bc  # noqa: E402
from bacnet import encoding as enc  # noqa: E402
import testenv  # noqa: E402

TEXT = "Zoné 温度 Ω"
LATIN = "Zoné °C ±5"


def _tagged(body: bytes) -> bytes:
    n = len(body)
    if n < 5:
        return bytes([0x70 | n]) + body
    if n < 254:
        return bytes([0x75, n]) + body
    return bytes([0x75, 254]) + struct.pack(">H", n) + body


def _decode(body: bytes):
    """bacpro's decoder on one application-tagged CharacterString."""
    data = _tagged(body)
    tag, context, length, offset = enc.read_tag(data, 0)
    assert tag == enc.CHARACTERSTRING and not context
    value, end = enc.decode_app(tag, data, offset, length)
    assert end == len(data)
    return value


# ---------------------------------------------------------------- bacpypes3
def _bacpypes3_octets(text: str, charset: int) -> bytes:
    from bacpypes3.primitivedata import CharacterString
    value = CharacterString(text)
    value._encoding = charset
    return bytes(value.encode().encode().pduData)


@pytest.mark.parametrize("charset,text", [(0, TEXT), (3, TEXT), (4, TEXT), (5, LATIN)])
def test_bacpypes3_strings_decode_exactly(charset, text):
    octets = _bacpypes3_octets(text, charset)
    tag, context, length, offset = enc.read_tag(octets, 0)
    value, _ = enc.decode_app(tag, octets, offset, length)
    assert value == text


@pytest.mark.parametrize("charset,text", [(3, TEXT), (4, TEXT), (5, LATIN)])
def test_context_tagged_string_uses_its_charset(charset, text):
    """A device that answers with a context tag (hint "string")."""
    octets = _bacpypes3_octets(text, charset)
    tag, context, length, offset = enc.read_tag(octets, 0)
    raw = octets[offset:offset + length]
    data = bytes([0x0D, len(raw)]) + raw if len(raw) >= 5 else bytes([0x08 | len(raw)]) + raw
    t, c, l, o = enc.read_tag(data, 0)
    assert c
    assert enc.decode_context(t, data, o, l, hint="string") == text


# ---------------------------------------------------------------- DBCS
@pytest.mark.parametrize("page,codec,text", [
    (932, "cp932", "温度センサ"),
    (936, "gbk", "温度传感器"),
    (949, "cp949", "온도 센서"),
    (950, "cp950", "溫度感測器"),
    (1252, "cp1252", "Zoné °C – €"),
])
def test_dbcs_reads_the_code_page(page, codec, text):
    """IBM/Microsoft DBCS: two octets of code page follow the set octet."""
    assert _decode(b"\x01" + page.to_bytes(2, "big") + text.encode(codec)) == text


def test_dbcs_unknown_code_page_keeps_ascii_and_marks_the_rest():
    value = _decode(b"\x01" + (65000 - 1).to_bytes(2, "big") + b"AHU-1 \x81\x82")
    assert value.startswith("AHU-1 ")
    assert "�" in value          # never guessed into a wrong letter


def test_dbcs_without_a_code_page_does_not_raise():
    assert isinstance(_decode(b"\x01\x03"), str)
    assert _decode(b"\x01") == ""


# ---------------------------------------------------------------- JIS X 0208
def _raw_jis(text: str) -> bytes:
    """JIS X 0208 row/cell octets: EUC-JP with the high bit cleared."""
    return bytes(b & 0x7F for b in text.encode("euc_jp"))


def test_jis_x0208_raw_pairs():
    assert _decode(b"\x02" + _raw_jis("温度設定")) == "温度設定"


def test_jis_x0208_iso2022_escapes():
    assert _decode(b"\x02" + "温度 AHU".encode("iso2022_jp")) == "温度 AHU"


def test_jis_x0208_odd_length_does_not_raise():
    assert isinstance(_decode(b"\x02" + _raw_jis("温度") + b"\x21"), str)


# ---------------------------------------------------------------- the rest
def test_ucs2_odd_length_does_not_raise():
    value = _decode(b"\x04\x00A\x00")
    assert value.startswith("A")


def test_ucs4_bad_code_point_does_not_raise():
    value = _decode(b"\x03" + b"\x00\x00\x00A" + b"\x7f\xff\xff\xff")
    assert value.startswith("A")


@pytest.mark.parametrize("charset", [6, 9, 0x80, 0xFF])
def test_unknown_charset_never_fails(charset):
    value = _decode(bytes([charset]) + b"AHU-1")
    assert isinstance(value, str)
    assert "AHU-1" in value


def test_empty_strings():
    assert _decode(b"") == ""
    assert _decode(b"\x00") == ""
    assert _decode(b"\x04") == ""


def test_utf8_label_with_latin1_octets_is_still_readable():
    """Kept from 1.9.0 and matched by bacpypes3: a device that labels
    Windows text as UTF-8 still shows its accented letters."""
    assert _decode(b"\x00Zon\xe9") == "Zoné"


# ---------------------------------------------------------------- tshark
def _pcap(apdus):
    def checksum(b):
        if len(b) % 2:
            b += b"\0"
        s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
        s = (s >> 16) + (s & 0xFFFF)
        s += s >> 16
        return ~s & 0xFFFF

    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for i, apdu in enumerate(apdus):
        npdu = b"\x01\x00"
        bvlc = b"\x81\x0a" + struct.pack("!H", 4 + len(npdu) + len(apdu))
        payload = bvlc + npdu + apdu
        udp = struct.pack("!HHHH", 47808, 47808, 8 + len(payload), 0) + payload
        ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), i, 0, 64, 17, 0,
                         bytes([127, 0, 0, 1]), bytes([127, 0, 0, 1]))
        ip = ip[:10] + struct.pack("!H", checksum(ip)) + ip[12:]
        frame = b"\0" * 12 + b"\x08\x00" + ip + udp
        out += struct.pack("<IIII", i, 0, len(frame), len(frame)) + frame
    return out


def _rp_ack(body: bytes, invoke: int) -> bytes:
    return (bytes([0x30, invoke, 0x0C, 0x0C]) + struct.pack(">I", (8 << 22) | 1)
            + bytes([0x19, 77, 0x3E]) + _tagged(body) + bytes([0x3F]))


def test_tshark_reads_the_same_text_and_code_page():
    if not shutil.which("tshark"):
        testenv.pytest_skip("tshark not installed")
    bodies = [
        b"\x00" + TEXT.encode("utf-8"),
        b"\x03" + TEXT.encode("utf_32be"),
        b"\x04" + TEXT.encode("utf_16be"),
        b"\x05" + LATIN.encode("latin-1"),
        b"\x01" + (932).to_bytes(2, "big") + "温度".encode("cp932"),
    ]
    apdus = [_rp_ack(b, i + 1) for i, b in enumerate(bodies)]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "charsets.pcap")
        with open(path, "wb") as fh:
            fh.write(_pcap(apdus))
        out = subprocess.run(
            ["tshark", "-r", path, "-d", "udp.port==47808,bvlc", "-T", "fields",
             "-E", "separator=|", "-e", "bacapp.string_character_set",
             "-e", "bacapp.code_page", "-e", "bacapp.object_name"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=True)
    rows = [line.split("|") for line in out.stdout.splitlines() if line.strip()]
    assert len(rows) == len(apdus), out.stdout
    for apdu, (charset, page, name) in zip(apdus, rows):
        ours = bc.parse_complex_ack(apdu)["value"]
        if charset == "1":
            assert page == "932"          # tshark does not decode the text
            assert ours == "温度"
        else:
            assert ours == name, (charset, ours, name)
