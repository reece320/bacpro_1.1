"""Minimal BACnet application/context tag encoder + decoder.

Implements just enough of ASHRAE 135 clause 20 to build Who-Is / I-Am,  [clause not verified]
ReadProperty and WriteProperty requests and to decode the replies.  No
external dependencies.

Two rules matter and are easy to get wrong:

* Context tags carrying an unsigned integer use the *minimum* number of
  octets (1..4).  A property identifier of 300 is ``0x19 0x01 0x2C``, not
  ``0x19 0x2C``.  Anything that truncates to one octet silently addresses
  the wrong property.
* ``read_tag`` returns the offset of the *value*, not of the next tag.  A
  caller that does ``data[offset]`` and then ``offset += length`` is only
  correct when ``length == 1``.
* An *application-tagged* BOOLEAN has no contents octet at all: the value is
  the tag's length/value/type field (clause 20.2.3), so TRUE is ``0x11`` and  [clause not verified]
  FALSE is ``0x10``.  ``read_tag`` therefore reports a length of 0 for it and
  ``decode_app`` takes the value from the tag octet.  Reading the next octet
  as the value turned every FALSE into TRUE and shifted the rest of the list.
* Tag numbers above 14 are carried in an extra octet after the initial one
  (clause 20.2.1.2); constructed values such as BACnetPropertyStates use them.  [clause not verified]
"""
from __future__ import annotations

import re
import struct

# ---------------------------------------------------------------------------
# Application tag numbers (ASHRAE 135 Table 20-2)
# ---------------------------------------------------------------------------
NULL = 0
BOOLEAN = 1
UNSIGNED = 2
SIGNED = 3
REAL = 4
DOUBLE = 5
OCTETSTRING = 6
CHARACTERSTRING = 7
BITSTRING = 8
ENUMERATED = 9
DATE = 10
TIME = 11
OBJECTIDENTIFIER = 12

# Context tag numbers used by the services we speak
CTX_OBJECT_ID = 0
CTX_PROPERTY_ID = 1
CTX_ARRAY_INDEX = 2
CTX_VALUE = 3
CTX_PRIORITY = 4


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------
def _initial(tag: int, context: bool, lvt: int) -> bytes:
    """Initial octet, plus the extended tag-number octet for tags above 14."""
    if not 0 <= tag <= 254:
        raise ValueError(f"tag number {tag} out of range 0-254")
    flag = 0x08 if context else 0
    if tag <= 14:
        return bytes([(tag << 4) | flag | lvt])
    return bytes([0xF0 | flag | lvt, tag])


def tag_header(tag: int, context: bool, length: int) -> bytes:
    """Encode a tag header for *length* octets of content (clause 20.2.1).  [clause not verified]"""
    if length <= 4:
        return _initial(tag, context, length)
    if length <= 253:
        return _initial(tag, context, 5) + bytes([length])
    if length <= 0xFFFF:
        return _initial(tag, context, 5) + bytes([254]) + struct.pack(">H", length)
    return _initial(tag, context, 5) + bytes([255]) + struct.pack(">I", length)


def _min_unsigned(value: int) -> bytes:
    """Minimum-octet big-endian unsigned (clause 20.2.4); never masked.  [clause not verified]"""
    value = int(value)
    if value < 0:
        raise ValueError("unsigned value cannot be negative")
    if value >= 1 << 64:
        raise ValueError(f"unsigned value {value} does not fit in 64 bits")
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def enc_null() -> bytes:
    return tag_header(NULL, False, 0)


def enc_bool(value: bool) -> bytes:
    """Application-tagged BOOLEAN: the value is the LVT field, no contents
    octet (clause 20.2.3).  TRUE is ``0x11``, FALSE is ``0x10``.  [clause not verified]"""
    return _initial(BOOLEAN, False, 1 if value else 0)


def ctx_bool(tag: int, value: bool) -> bytes:
    """Context-tagged BOOLEAN: one contents octet, unlike the application form."""
    return tag_header(tag, True, 1) + bytes([1 if value else 0])


def enc_unsigned(value: int) -> bytes:
    body = _min_unsigned(value)
    return tag_header(UNSIGNED, False, len(body)) + body


def _min_signed(value: int) -> bytes:
    """Minimum-octet two's-complement (clause 20.2.5).  [clause not verified]"""
    value = int(value)
    for size in range(1, 9):
        try:
            return value.to_bytes(size, "big", signed=True)
        except OverflowError:
            continue
    raise ValueError(f"signed value {value} does not fit in 64 bits")


def enc_signed(value: int) -> bytes:
    body = _min_signed(value)
    return tag_header(SIGNED, False, len(body)) + body


def enc_real(value: float) -> bytes:
    return tag_header(REAL, False, 4) + struct.pack(">f", float(value))


def enc_double(value: float) -> bytes:
    return tag_header(DOUBLE, False, 8) + struct.pack(">d", float(value))


def enc_string(value: str) -> bytes:
    body = b"\x00" + str(value).encode("utf-8")
    return tag_header(CHARACTERSTRING, False, len(body)) + body


def enc_octets(value: bytes) -> bytes:
    return tag_header(OCTETSTRING, False, len(value)) + bytes(value)


def enc_enum(value: int) -> bytes:
    body = _min_unsigned(value)
    return tag_header(ENUMERATED, False, len(body)) + body


MAX_OBJECT_TYPE = 0x3FF             # 10 bits
MAX_INSTANCE = 0x3FFFFF             # 22 bits


def _objid_octets(obj_type: int, instance: int) -> bytes:
    """The four octets of an object identifier: 10 bits of type, 22 of instance.

    A number that does not fit is refused, never masked: 4194305 & 0x3FFFFF
    is instance 1, another object, and a write would land on it.
    """
    for name, number, top in (("object type", obj_type, MAX_OBJECT_TYPE),
                              ("object instance", instance, MAX_INSTANCE)):
        if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= top:
            raise ValueError(f"{name} must be a whole number 0-{top}, got {number!r}")
    return struct.pack(">I", (obj_type << 22) | instance)


def enc_objid(obj_type: int, instance: int) -> bytes:
    return tag_header(OBJECTIDENTIFIER, False, 4) + _objid_octets(obj_type, instance)


def enc_bitstring(bits) -> bytes:
    bits = list(bits)
    unused = (8 - len(bits) % 8) % 8
    value = 0
    for bit in bits:
        value = (value << 1) | (1 if bit else 0)
    value <<= unused
    nbytes = (len(bits) + 7) // 8
    body = bytes([unused]) + value.to_bytes(nbytes, "big")
    return tag_header(BITSTRING, False, len(body)) + body


# ---------------------------------------------------------------------------
# Context-tagged helpers
# ---------------------------------------------------------------------------
def ctx_objid(tag: int, obj_type: int, instance: int) -> bytes:
    return tag_header(tag, True, 4) + _objid_octets(obj_type, instance)


def ctx_uint(tag: int, value: int) -> bytes:
    """Context-tagged UNSIGNED using the minimum number of octets."""
    body = _min_unsigned(value)
    return tag_header(tag, True, len(body)) + body


def ctx_enum(tag: int, value: int) -> bytes:
    return ctx_uint(tag, value)


def ctx_real(tag: int, value: float) -> bytes:
    return tag_header(tag, True, 4) + struct.pack(">f", float(value))


def ctx_string(tag: int, value: str) -> bytes:
    body = b"\x00" + str(value).encode("utf-8")
    return tag_header(tag, True, len(body)) + body


def ctx_null(tag: int) -> bytes:
    return tag_header(tag, True, 0)


def ctx_opening(tag: int) -> bytes:
    """Opening tag: the low three bits are 6, never an extended length."""
    return _initial(tag, True, 6)


def ctx_closing(tag: int) -> bytes:
    """Closing tag: the low three bits are 7, never an extended length."""
    return _initial(tag, True, 7)


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------
def read_tag(data: bytes, offset: int):
    """Parse one tag header.

    Returns ``(tag_number, is_context, length, value_offset)`` where
    ``value_offset`` is the index of the first content octet.  Opening and
    closing tags report length 6 and 7.  An application-tagged BOOLEAN reports
    length 0 because it has no contents octet; its value is the LVT field of
    the initial octet, which ``decode_app`` reads.
    """
    end = len(data)
    if offset >= end:
        raise ValueError("tag header past end of buffer")
    initial = data[offset]
    offset += 1
    tag = initial >> 4
    context = bool(initial & 0x08)
    length = initial & 0x07
    if tag == 0x0F:                                   # extended tag number
        if offset >= end:
            raise ValueError("extended tag number past end of buffer")
        tag = data[offset]
        offset += 1
    if not context and tag == BOOLEAN:
        return tag, context, 0, offset
    if length == 5:
        if offset >= end:
            raise ValueError("extended length past end of buffer")
        ext = data[offset]
        offset += 1
        if ext == 254:
            if offset + 2 > end:
                raise ValueError("extended length past end of buffer")
            length = struct.unpack(">H", data[offset:offset + 2])[0]
            offset += 2
        elif ext == 255:
            if offset + 4 > end:
                raise ValueError("extended length past end of buffer")
            length = struct.unpack(">I", data[offset:offset + 4])[0]
            offset += 4
        else:
            length = ext
    return tag, context, length, offset


# Character sets of a CharacterString's first octet.  Numbers as in
# bacnet-stack (BACNET_CHARACTER_STRING_ENCODING), bacpypes3 and Wireshark's
# bacapp dissector; 135 clause not verified here.
CHARSET_UTF8 = 0          # ISO 10646 UTF-8 (formerly ANSI X3.4)
CHARSET_DBCS = 1          # IBM/Microsoft DBCS: 2-octet code page, then text
CHARSET_JIS = 2           # JIS X 0208
CHARSET_UCS4 = 3          # ISO 10646 UCS-4, big-endian
CHARSET_UCS2 = 4          # ISO 10646 UCS-2, big-endian
CHARSET_ISO8859_1 = 5     # ISO 8859-1

CHARSET_NAMES = {
    CHARSET_UTF8: "UTF-8", CHARSET_DBCS: "IBM/Microsoft DBCS",
    CHARSET_JIS: "JIS X 0208", CHARSET_UCS4: "UCS-4", CHARSET_UCS2: "UCS-2",
    CHARSET_ISO8859_1: "ISO 8859-1",
}


def _dbcs_text(body: bytes) -> str:
    if len(body) < 2:
        return body.decode("ascii", "replace") if body else ""
    page = int.from_bytes(body[:2], "big")
    text = body[2:]
    try:
        return text.decode(f"cp{page}")
    except (LookupError, UnicodeDecodeError):
        pass
    # An unknown or mis-declared code page: keep the ASCII, mark the rest.
    # Guessing another code page would show a wrong name that looks right.
    return text.decode("ascii", "replace")


def _jis_text(body: bytes) -> str:
    if b"\x1b" in body:                      # ISO-2022-JP escape sequences
        try:
            return body.decode("iso2022_jp")
        except UnicodeDecodeError:
            pass
    if body and all(0x21 <= b <= 0x7E for b in body) and len(body) % 2 == 0:
        # Raw JIS X 0208 row/cell pairs: EUC-JP is the same pairs with the
        # high bit set.
        try:
            return bytes(b | 0x80 for b in body).decode("euc_jp")
        except UnicodeDecodeError:
            pass
    for codec in ("euc_jp", "cp932"):        # 8-bit forms seen in the field
        try:
            return body.decode(codec)
        except UnicodeDecodeError:
            continue
    return body.decode("ascii", "replace")


def decode_character_string(raw: bytes) -> str:
    """Decode a CharacterString's contents (character-set octet first).

    Never raises: an unknown set, a short UCS-2 or UCS-4 string or an invalid
    code point decodes with U+FFFD in place of what could not be read, so a
    name the console cannot read is visibly marked rather than guessed."""
    if not raw:
        return ""
    charset, body = raw[0], bytes(raw[1:])
    if charset == CHARSET_UCS2:
        return body.decode("utf_16_be", "replace")
    if charset == CHARSET_UCS4:
        return body.decode("utf_32_be", "replace")
    if charset == CHARSET_ISO8859_1:
        return body.decode("latin-1")
    if charset == CHARSET_DBCS:
        return _dbcs_text(body)
    if charset == CHARSET_JIS:
        return _jis_text(body)
    # UTF-8, and any set this console does not know.  A device that labels
    # Windows text as UTF-8 is common; Latin-1 shows its accents (bacpypes3
    # does the same).
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        if charset == CHARSET_UTF8:
            return body.decode("latin-1")
        return body.decode("utf-8", "replace")


# Application types whose contents are always this many octets (135 clause
# 20.2: REAL 4, Double 8, Date 4, Time 4, BACnetObjectIdentifier 4 -- the
# widths bacpypes3 and Wireshark also enforce; sub-clause numbers not
# verified here).
_FIXED_WIDTH = {REAL: 4, DOUBLE: 8, DATE: 4, TIME: 4, OBJECTIDENTIFIER: 4}


def decode_app(tag: int, data: bytes, offset: int, length: int):
    """Decode an application-tagged value, return (python_value, new_offset)."""
    if tag == NULL:
        return None, offset
    if tag == BOOLEAN:
        # No contents octet (clause 20.2.3): the value is the LVT field of the  [clause not verified]
        # initial octet, which for tag 1 always sits just before ``offset``.
        return bool(data[offset - 1] & 0x07), offset
    # Every other type carries *length* contents octets.  A frame cut short
    # must not decode as a shorter (smaller, wrong) number, and a fixed-width
    # type whose tag gives another length is not that type: either way the
    # read fails as malformed rather than showing a value that looks right.
    if offset + length > len(data):
        raise ValueError(f"application tag {tag} needs {length} octets, "
                         f"{max(0, len(data) - offset)} left")
    width = _FIXED_WIDTH.get(tag)
    if width is not None and length != width:
        raise ValueError(f"application tag {tag} must be {width} octets, not {length}")
    if tag == UNSIGNED:
        return int.from_bytes(data[offset:offset + length], "big"), offset + length
    if tag == SIGNED:
        return int.from_bytes(data[offset:offset + length], "big", signed=True), offset + length
    if tag == REAL:
        return struct.unpack(">f", data[offset:offset + 4])[0], offset + 4
    if tag == DOUBLE:
        return struct.unpack(">d", data[offset:offset + 8])[0], offset + 8
    if tag == OCTETSTRING:
        return data[offset:offset + length], offset + length
    if tag == CHARACTERSTRING:
        return decode_character_string(data[offset:offset + length]), offset + length
    if tag == BITSTRING:
        if length == 0:                  # no unused-bits octet: not a BitString
            raise ValueError("BitString without its unused-bits octet")
        unused = data[offset]
        nbytes = max(0, length - 1)
        value = int.from_bytes(data[offset + 1:offset + 1 + nbytes], "big")
        nbits = max(0, nbytes * 8 - unused)
        bits = [(value >> (nbytes * 8 - 1 - i)) & 1 for i in range(nbits)]
        return bits, offset + length
    if tag == ENUMERATED:
        return int.from_bytes(data[offset:offset + length], "big"), offset + length
    if tag == DATE:
        # X'FF' in any octet means "unspecified" (clause 20.2.12); it is not  [clause not verified]
        # the year 2155 or month 255.
        year, month, day, weekday = data[offset:offset + 4]
        return {"year": None if year == 0xFF else 1900 + year,
                "month": None if month == 0xFF else month,
                "day": None if day == 0xFF else day,
                "weekday": None if weekday == 0xFF else weekday}, offset + 4
    if tag == TIME:
        hour, minute, second, hundredths = data[offset:offset + 4]
        return {"hour": None if hour == 0xFF else hour,
                "minute": None if minute == 0xFF else minute,
                "second": None if second == 0xFF else second,
                "hundredths": None if hundredths == 0xFF else hundredths}, offset + 4
    if tag == OBJECTIDENTIFIER:
        value = struct.unpack(">I", data[offset:offset + 4])[0]
        return {"type": value >> 22, "instance": value & 0x3FFFFF}, offset + 4
    return data[offset:offset + length], offset + length


# Hints map a BACnet property datatype to how a context-tagged primitive
# should be interpreted when a device answers with context tags.
_HINT_DECODERS = {
    "real": lambda raw: struct.unpack(">f", raw[:4].ljust(4, b"\x00"))[0],
    "double": lambda raw: struct.unpack(">d", raw[:8].ljust(8, b"\x00"))[0],
    "unsigned": lambda raw: int.from_bytes(raw, "big"),
    "enum": lambda raw: int.from_bytes(raw, "big"),
    "signed": lambda raw: int.from_bytes(raw, "big", signed=True),
    "bool": lambda raw: bool(raw[0]) if raw else False,
    "string": lambda raw: decode_character_string(raw),
    "objid": lambda raw: {"type": int.from_bytes(raw[:4], "big") >> 22,
                          "instance": int.from_bytes(raw[:4], "big") & 0x3FFFFF},
}


def decode_context(tag: int, data: bytes, offset: int, length: int, hint=None):
    """Decode the content of a context-tagged primitive."""
    raw = data[offset:offset + length]
    if length == 0:
        return None
    decoder = _HINT_DECODERS.get(hint)
    if decoder is not None:
        try:
            return decoder(raw)
        except Exception:
            return raw
    if length == 4:
        # Ambiguous; a 4-octet context primitive is almost always a REAL.
        try:
            return struct.unpack(">f", raw)[0]
        except Exception:
            return raw
    return raw


def _malformed_is_value_error(decode):
    """Backstop: a malformed value raises ValueError, never IndexError or
    struct.error (see bacnet.client for the same wrapper on the parsers)."""
    import functools

    @functools.wraps(decode)
    def wrapper(*args, **kwargs):
        try:
            return decode(*args, **kwargs)
        except (IndexError, struct.error) as exc:
            raise ValueError(f"malformed value: {exc}") from exc
    return wrapper


@_malformed_is_value_error
def decode_property_value(data: bytes, offset: int, hint=None):
    """Decode a property value: a single primitive or a constructed list.

    A constructed value may hold constructed values (a BACnetTimeStamp's
    ``[2] dateTime``, a BACnetARRAY of SEQUENCEs): they are decoded to any
    depth.  A constructed value with no closing tag -- a truncated frame --
    raises ValueError rather than coming back as a shorter list that looks
    complete.
    """
    return _decode_value(data, offset, hint)[0]


def _decode_value(data: bytes, offset: int, hint=None):
    """Decode one value at *offset*; return ``(value, next_offset)``."""
    tag, context, length, voff = read_tag(data, offset)

    if context and length == 6:                       # opening tag
        items = []
        pos = voff
        while True:
            if pos >= len(data):
                raise ValueError("constructed value has no closing tag")
            _t, c, l, p = read_tag(data, pos)
            if c and l == 7:                          # its closing tag
                pos = p
                break
            value, pos = _decode_value(data, pos, hint)
            items.append(value)
        # A single value is wrapped in an opening/closing pair by most stacks
        # (``[3] &Type``); unwrap it so callers see a scalar, not a 1-list.
        if len(items) == 1:
            return items[0], pos
        return items, pos

    if context and length == 7:                       # stray closing tag
        return [], voff

    if context:
        if voff + length > len(data):
            raise ValueError("context value runs past the end of the data")
        return decode_context(tag, data, voff, length, hint), voff + length

    return decode_app(tag, data, voff, length)


def decode_write_value(data: bytes, offset: int, obj_type: int):
    """Decode the ``propertyValue`` of a WriteProperty.

    Two encodings are seen in the field and both are accepted:

    * constructed: ``3E`` (opening tag 3) + application tag + ``3F``
    * primitive:   context tag 3 carrying the raw content

    Returns ``(value, next_offset)``.  Binary objects are ENUMERATED 0/1,
    analog objects REAL, multi-state UNSIGNED, and a zero-length value is a
    NULL (relinquish).
    """
    if obj_type in (0, 1, 2):
        hint = "real"
    elif obj_type in (3, 4, 5):
        hint = "bool"
    elif obj_type in (13, 14, 19):
        hint = "unsigned"
    else:
        hint = None

    def _coerce(val):
        if val is None:
            return None
        if obj_type in (3, 4, 5):
            return bool(val)
        if obj_type in (13, 14, 19):
            return int(val)
        if obj_type in (0, 1, 2):
            return float(val)
        return val

    tag, context, length, voff = read_tag(data, offset)

    if context and length == 6:                       # opening tag 3
        pos = voff
        t, c, l, p = read_tag(data, pos)
        if c and l == 7:                              # empty -> NULL
            return None, p
        if c:
            value = decode_context(t, data, p, l, hint)
            nxt = p + l
        else:
            value, nxt = decode_app(t, data, p, l)
        if nxt < len(data):
            t2, c2, l2, p2 = read_tag(data, nxt)
            if c2 and l2 == 7:
                nxt = p2
        return _coerce(value), nxt

    if length == 0 and (context or tag == NULL):
        return None, voff

    if context:
        return _coerce(decode_context(tag, data, voff, length, hint)), voff + length

    value, nxt = decode_app(tag, data, voff, length)
    return _coerce(value), nxt


BINARY_TRUE = ("1", "true", "on", "active")
BINARY_FALSE = ("0", "false", "off", "inactive")
REAL_MAX = 3.4028234663852886e38          # largest finite IEEE-754 single

# What bacpro writes to an Integer Value (45) or Positive Integer Value (48).
# The application encoding itself has no fixed width, but bacpypes3 0.2.0, a
# widely used stack, encodes an Integer outside signed 32 bits wrongly (2**40
# goes out as 0), and many controllers hold these values in 32 bits.  A wider
# value might not be stored as sent, so it is refused before anything is
# sent.  Reads of any width are shown as the device sends them.
INTEGER_WRITE_RANGE = (-2 ** 31, 2 ** 31 - 1)
UNSIGNED_WRITE_RANGE = (0, 2 ** 32 - 1)
_WHOLE = re.compile(r"\s*([+-]?\d+)(?:\.0*)?\s*")


def whole_number(value):
    """*value* as an int, or None when it is not a whole number.

    Exact: text is parsed as text, never through a float, so a large count
    keeps every digit.  "5" and "5.0" are 5; "1.5", "1e3" and True are not
    whole numbers."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        match = _WHOLE.fullmatch(value)
        return int(match.group(1)) if match else None
    return None


def write_value_problem(obj_type: int, value, state_text=None):
    """Why *value* must not be written as this object's Present_Value, or None.

    The encoder used to send whatever it was given: NaN or infinity to an
    analog output, state 0 to a multi-state object, and any unrecognised text
    ("maybe", "open") to a binary object as Inactive.  A controller may accept
    any of those and do something nobody intended with it.  ``None`` (a
    relinquish) is always acceptable.
    """
    import math
    if value is None:
        return None
    if obj_type in (0, 1, 2, 24, 54, 46):             # REAL (Double for LAV)
        if isinstance(value, bool):
            return "analog values must be a number, not true/false"
        try:
            number = float(str(value).strip()) if isinstance(value, str) else float(value)
        except (TypeError, ValueError):
            return f"analog values must be a number, got {value!r}"
        if not math.isfinite(number):
            return "analog values must be a finite number (no NaN or infinity)"
        if obj_type != 46 and abs(number) > REAL_MAX:
            return "value is outside the range of a BACnet REAL"
        return None
    if obj_type in (3, 4, 5):                          # ENUMERATED 0/1
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and value in (0, 1):
            return None
        text = str(value).strip().lower()
        if text in BINARY_TRUE or text in BINARY_FALSE:
            return None
        return f"binary values must be active/inactive (1/0), got {value!r}"
    if obj_type in (13, 14, 19):                       # Unsigned state 1..N
        if isinstance(value, bool):
            return "multi-state values are state numbers starting at 1"
        if isinstance(value, str) and state_text:
            # A state whose label was not read is None: it matches nothing.
            if value.strip().lower() in (s.strip().lower() for s in state_text if s):
                return None
        try:
            number = float(str(value).strip()) if isinstance(value, str) else float(value)
        except (TypeError, ValueError):
            return f"multi-state values are state numbers starting at 1, got {value!r}"
        if not math.isfinite(number) or number != int(number) or number < 1:
            return "multi-state values are state numbers starting at 1"
        if state_text and number > len(state_text):
            return f"state {int(number)} is beyond the {len(state_text)} states of this point"
        return None
    if obj_type in (45, 48):                           # INTEGER / Unsigned
        number = whole_number(value)
        if number is None:
            return f"integer values must be a whole number, got {value!r}"
        if obj_type == 48 and number < 0:
            return "positive integer values cannot be negative"
        low, high = INTEGER_WRITE_RANGE if obj_type == 45 else UNSIGNED_WRITE_RANGE
        if not low <= number <= high:
            name = "Integer Value" if obj_type == 45 else "Positive Integer Value"
            return (f"{name} writes are limited to {low}..{high} (32 bits): a "
                    "controller may not hold a wider value as sent")
        return None
    return None


def encode_write_value(obj_type: int, value, state_text=None) -> bytes:
    """Encode a WriteProperty ``propertyValue``.

    ASHRAE 135 defines the value as ``[3] ABSTRACT-SYNTAX.&Type``.  The form
    every major stack emits -- and what bacpypes3 produces -- is the
    constructed encoding: opening tag 3, the application-tagged value, then
    closing tag 3.  Analog objects carry a REAL, binary objects an ENUMERATED
    0/1, multi-state an UNSIGNED, and ``None`` a NULL (relinquish).

    A value :func:`write_value_problem` refuses raises ValueError before
    anything is encoded, whichever data link and caller it came from.
    """
    problem = write_value_problem(obj_type, value, state_text)
    if problem:
        raise ValueError(problem)
    if value is None:
        body = enc_null()
    elif obj_type in (0, 1, 2):                      # analog in/out/value
        body = enc_real(float(value))
    elif obj_type in (3, 4, 5):                      # binary in/out/value
        if isinstance(value, str):
            value = value.strip().lower() in BINARY_TRUE
        body = enc_enum(1 if value else 0)
    elif obj_type in (24, 54):                       # pulse converter, lighting output
        body = enc_real(float(value))
    elif obj_type == 45:                             # integer value: INTEGER
        body = enc_signed(whole_number(value))
    elif obj_type == 46:                             # large analog value: Double
        body = enc_double(float(value))
    elif obj_type == 48:                             # positive integer value
        body = enc_unsigned(whole_number(value))
    elif obj_type == 40:                             # characterstring value
        body = enc_string(str(value))
    elif obj_type in (13, 14, 19):                   # multi-state
        if isinstance(value, str) and state_text:
            for index, label in enumerate(state_text, start=1):
                if label and label.strip().lower() == value.strip().lower():
                    return ctx_opening(CTX_VALUE) + enc_unsigned(index) + ctx_closing(CTX_VALUE)
        body = enc_unsigned(int(float(value)))
    elif isinstance(value, bool):
        body = enc_enum(1 if value else 0)
    elif isinstance(value, int):
        body = enc_unsigned(value)
    elif isinstance(value, float):
        body = enc_real(value)
    else:
        body = enc_string(str(value))
    return ctx_opening(CTX_VALUE) + body + ctx_closing(CTX_VALUE)
