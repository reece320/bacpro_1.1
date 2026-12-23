"""Modbus codec: RTU framing, TCP MBAP framing, function codes and
register data formats.

Deliberately dependency-free so the desktop build stays small.  The CRC and
frame layouts follow the Modbus Application Protocol Specification v1.1b3 and
the Modbus over Serial Line Specification v1.02.
"""
from __future__ import annotations

import math
import struct
from decimal import Decimal, InvalidOperation, localcontext

# ---------------------------------------------------------------------------
# Function codes
# ---------------------------------------------------------------------------
FC_READ_COILS = 0x01
FC_READ_DISCRETE_INPUTS = 0x02
FC_READ_HOLDING_REGISTERS = 0x03
FC_READ_INPUT_REGISTERS = 0x04
FC_WRITE_SINGLE_COIL = 0x05
FC_WRITE_SINGLE_REGISTER = 0x06
FC_WRITE_MULTIPLE_COILS = 0x0F
FC_WRITE_MULTIPLE_REGISTERS = 0x10
FC_READ_DEVICE_IDENTIFICATION = 0x2B

FUNCTION_NAMES = {
    FC_READ_COILS: "Read Coils",
    FC_READ_DISCRETE_INPUTS: "Read Discrete Inputs",
    FC_READ_HOLDING_REGISTERS: "Read Holding Registers",
    FC_READ_INPUT_REGISTERS: "Read Input Registers",
    FC_WRITE_SINGLE_COIL: "Write Single Coil",
    FC_WRITE_SINGLE_REGISTER: "Write Single Register",
    FC_WRITE_MULTIPLE_COILS: "Write Multiple Coils",
    FC_WRITE_MULTIPLE_REGISTERS: "Write Multiple Registers",
    FC_READ_DEVICE_IDENTIFICATION: "Read Device Identification",
}

EXCEPTION_CODES = {
    0x01: "illegal function",
    0x02: "illegal data address",
    0x03: "illegal data value",
    0x04: "slave device failure",
    0x05: "acknowledge",
    0x06: "slave device busy",
    0x08: "memory parity error",
    0x0A: "gateway path unavailable",
    0x0B: "gateway target failed to respond",
}

# Exception codes that mean the device, or the gateway in front of it, did
# not act on the request: illegal function, data address or data value,
# device busy, gateway path unavailable.  Any other code may follow an action
# taken: 0x04 a failure while acting, 0x05 accepted and still being carried
# out, 0x0B a gateway passed the request on and its target did not answer,
# and codes this table does not know.  Meanings as in the Modbus Application
# Protocol's exception code table; clause not verified.
NOT_ACTED_CODES = frozenset({0x01, 0x02, 0x03, 0x06, 0x0A})

MAX_READ_REGISTERS = 125
MAX_READ_BITS = 2000
MAX_WRITE_REGISTERS = 123
MAX_WRITE_BITS = 1968


class ModbusError(Exception):
    """Transport or protocol failure."""

    def __init__(self, message: str, exception_code: int | None = None):
        super().__init__(message)
        self.exception_code = exception_code


class LinkLostError(ModbusError):
    """The serial converter failed (unplugged, driver fault): not worth a retry."""


class ModbusException(ModbusError):
    """The slave answered with a Modbus exception response."""

    def __init__(self, function: int, code: int):
        label = EXCEPTION_CODES.get(code, f"exception {code}")
        super().__init__(
            f"{FUNCTION_NAMES.get(function, f'function {function:#04x}')}: {label} "
            f"(code {code:#04x})", exception_code=code)
        self.function = function
        self.code = code


# ---------------------------------------------------------------------------
# CRC-16 / Modbus  (poly 0xA001 reflected, init 0xFFFF, no final XOR)
# ---------------------------------------------------------------------------
def _crc16_step(crc: int) -> int:
    """Eight shifts of the Modbus CRC register (polynomial 0xA001)."""
    for _ in range(8):
        crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


# One entry per octet: line detection checks a CRC at every offset of what it
# has heard, so the bit-by-bit loop was most of its work.
_CRC16_TABLE = [_crc16_step(i) for i in range(256)]


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    table = _CRC16_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc


def append_crc(pdu: bytes) -> bytes:
    crc = crc16(pdu)
    return pdu + bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def check_crc(frame: bytes) -> bool:
    if len(frame) < 4:
        return False
    body, crc_bytes = frame[:-2], frame[-2:]
    expected = crc16(body)
    return crc_bytes[0] == (expected & 0xFF) and crc_bytes[1] == (expected >> 8)


# ---------------------------------------------------------------------------
# RTU framing
# ---------------------------------------------------------------------------
def _check_unit(unit) -> int:
    unit = int(unit)
    if not 0 <= unit <= 255:
        raise ModbusError(f"unit id {unit} outside 0..255")
    return unit


def _check_span(address, count: int = 1) -> int:
    """A PDU address is 0..65535 and the block must not run past 65535.

    Masking with ``& 0xFFFF`` turned address 70000 into register 4464 -- a
    write to a register nobody asked for.  Refuse instead.
    """
    if isinstance(address, bool) or int(address) != address:
        raise ModbusError(f"address {address!r} is not an integer")
    address = int(address)
    if not 0 <= address <= 0xFFFF:
        raise ModbusError(f"address {address} outside 0..65535")
    if address + int(count) - 1 > 0xFFFF:
        raise ModbusError(f"{count} items from address {address} run past 65535")
    return address


def build_rtu(unit: int, pdu: bytes) -> bytes:
    return append_crc(bytes([_check_unit(unit)]) + pdu)


def parse_rtu(frame: bytes):
    """Return ``(unit, pdu)`` or raise ModbusError on a bad CRC."""
    if len(frame) < 5:
        raise ModbusError("RTU frame too short")
    if not check_crc(frame):
        raise ModbusError("RTU CRC mismatch")
    return frame[0], frame[1:-2]


# ---------------------------------------------------------------------------
# TCP MBAP framing
# ---------------------------------------------------------------------------
def build_mbap(transaction: int, unit: int, pdu: bytes) -> bytes:
    header = struct.pack(">HHHB", transaction & 0xFFFF, 0, len(pdu) + 1, _check_unit(unit))
    return header + pdu


def parse_mbap(frame: bytes):
    """Return ``(transaction, unit, pdu)`` or raise ModbusError."""
    if len(frame) < 8:
        raise ModbusError("MBAP frame too short")
    transaction, protocol, length, unit = struct.unpack(">HHHB", frame[:7])
    if protocol != 0:
        raise ModbusError(f"unexpected MBAP protocol id {protocol}")
    pdu = frame[7:7 + length - 1]
    if len(pdu) != length - 1:
        raise ModbusError("MBAP length does not match payload")
    return transaction, unit, pdu


# ---------------------------------------------------------------------------
# PDU builders
# ---------------------------------------------------------------------------
def build_read_request(function: int, address: int, count: int) -> bytes:
    if function in (FC_READ_COILS, FC_READ_DISCRETE_INPUTS):
        limit = MAX_READ_BITS
    elif function in (FC_READ_HOLDING_REGISTERS, FC_READ_INPUT_REGISTERS):
        limit = MAX_READ_REGISTERS
    else:
        raise ModbusError(f"not a read function: {function:#04x}")
    if not 1 <= count <= limit:
        raise ModbusError(f"quantity {count} outside 1..{limit}")
    return struct.pack(">BHH", function, _check_span(address, count), count)


def _check_register(value) -> int:
    """A raw register is an unsigned 16-bit word; never wrap a bigger value."""
    if isinstance(value, bool) or int(value) != value:
        raise ModbusError(f"register value {value!r} is not an integer")
    value = int(value)
    if not 0 <= value <= 0xFFFF:
        raise ModbusError(f"register value {value} outside 0..65535")
    return value


def build_write_single_coil(address: int, value: bool) -> bytes:
    return struct.pack(">BHH", FC_WRITE_SINGLE_COIL, _check_span(address),
                       0xFF00 if value else 0x0000)


def build_write_single_register(address: int, value: int) -> bytes:
    value = _check_register(value)
    return struct.pack(">BHH", FC_WRITE_SINGLE_REGISTER, _check_span(address), value)


def build_write_multiple_coils(address: int, values) -> bytes:
    values = [bool(v) for v in values]
    if not 1 <= len(values) <= MAX_WRITE_BITS:
        raise ModbusError("coil quantity out of range")
    nbytes = (len(values) + 7) // 8
    packed = bytearray(nbytes)
    for i, bit in enumerate(values):
        if bit:
            packed[i // 8] |= 1 << (i % 8)
    return (struct.pack(">BHHB", FC_WRITE_MULTIPLE_COILS,
                        _check_span(address, len(values)), len(values), nbytes)
            + bytes(packed))


def build_write_multiple_registers(address: int, values) -> bytes:
    values = [_check_register(v) for v in values]
    if not 1 <= len(values) <= MAX_WRITE_REGISTERS:
        raise ModbusError("register quantity out of range")
    body = b"".join(struct.pack(">H", v) for v in values)
    return (struct.pack(">BHHB", FC_WRITE_MULTIPLE_REGISTERS,
                        _check_span(address, len(values)), len(values), len(body))
            + body)


# ---------------------------------------------------------------------------
# PDU parsers
# ---------------------------------------------------------------------------
def parse_response(pdu: bytes):
    """Parse a response PDU into a Python result.

    Raises :class:`ModbusException` for an exception response.
    """
    if not pdu:
        raise ModbusError("empty PDU")
    function = pdu[0]
    if function & 0x80:
        code = pdu[1] if len(pdu) > 1 else 0
        raise ModbusException(function & 0x7F, code)

    if function in (FC_READ_COILS, FC_READ_DISCRETE_INPUTS):
        if len(pdu) < 2:
            raise ModbusError("truncated bit response")
        nbytes = pdu[1]
        data = pdu[2:2 + nbytes]
        if len(data) != nbytes:
            raise ModbusError("bit response length mismatch")
        bits = []
        for i in range(nbytes * 8):
            bits.append(bool(data[i // 8] & (1 << (i % 8))))
        return bits

    if function in (FC_READ_HOLDING_REGISTERS, FC_READ_INPUT_REGISTERS):
        if len(pdu) < 2:
            raise ModbusError("truncated register response")
        nbytes = pdu[1]
        data = pdu[2:2 + nbytes]
        if len(data) != nbytes or nbytes % 2:
            raise ModbusError("register response length mismatch")
        return list(struct.unpack(f">{nbytes // 2}H", data))

    if function in (FC_WRITE_SINGLE_COIL, FC_WRITE_SINGLE_REGISTER,
                    FC_WRITE_MULTIPLE_COILS, FC_WRITE_MULTIPLE_REGISTERS):
        if len(pdu) < 5:
            raise ModbusError("truncated write response")
        address, value = struct.unpack(">HH", pdu[1:5])
        return {"address": address, "value": value}

    raise ModbusError(f"unexpected function code {function:#04x}")


# ---------------------------------------------------------------------------
# Read Device Identification (function 43 / MEI 14)
# ---------------------------------------------------------------------------
MEI_READ_DEVICE_ID = 0x0E

DEVICE_ID_OBJECTS = {
    0x00: "VendorName",
    0x01: "ProductCode",
    0x02: "MajorMinorRevision",
    0x03: "VendorUrl",
    0x04: "ProductName",
    0x05: "ModelName",
    0x06: "UserApplicationName",
}


def build_device_id_request(read_code: int = 1, object_id: int = 0,
                            mei: int = MEI_READ_DEVICE_ID) -> bytes:
    """Build a Read Device Identification request PDU.

    ``read_code`` 1 asks for the basic identification triplet (vendor, product
    code, revision); 2 adds the regular set; 3 adds extended objects; 4 asks
    for one specific object id.
    """
    return struct.pack(">BBBB", FC_READ_DEVICE_IDENTIFICATION, mei,
                       int(read_code) & 0xFF, int(object_id) & 0xFF)


def parse_device_id_response(pdu: bytes) -> dict:
    """Decode a Read Device Identification response PDU.

    Returns ``{"conformity", "more", "next_object", "objects": {id: str}}``.
    """
    if not pdu or pdu[0] != FC_READ_DEVICE_IDENTIFICATION:
        raise ModbusError("not a device identification response")
    if len(pdu) < 7:
        raise ModbusError("truncated device identification response")
    if pdu[1] != MEI_READ_DEVICE_ID:
        raise ModbusError(f"unexpected MEI type {pdu[1]:#04x}")
    conformity, more, next_object, count = pdu[3], pdu[4], pdu[5], pdu[6]
    objects: dict[int, str] = {}
    pos = 7
    for _ in range(count):
        if pos + 2 > len(pdu):
            raise ModbusError("truncated device identification object")
        obj_id, length = pdu[pos], pdu[pos + 1]
        pos += 2
        if pos + length > len(pdu):
            raise ModbusError("device identification object length mismatch")
        raw = pdu[pos:pos + length]
        pos += length
        try:
            objects[obj_id] = raw.decode("utf-8", "replace").strip("\x00").strip()
        except Exception:  # noqa: BLE001
            objects[obj_id] = raw.hex()
    return {
        "conformity": conformity,
        "more": bool(more),
        "next_object": next_object,
        "objects": objects,
        "named": {DEVICE_ID_OBJECTS.get(k, f"Object{k}"): v for k, v in objects.items()},
    }


# ---------------------------------------------------------------------------
# Register data formats
# ---------------------------------------------------------------------------
# Multi-register formats are <kind><bits><order>: kind u (unsigned), i
# (signed) or f (IEEE-754 float); bits 32 or 64; order "" for the value's
# bytes in natural order (ABCD, ABCDEFGH), "s" for the registers in reverse
# order (word swap: CDAB, GHEFCDAB), "b" for the bytes swapped inside each
# register (BADC, BADCFEHG) and "r" for both (DCBA, HGFEDCBA).  The names
# that existed before v1.10 keep their meaning.
_KINDS = {"u": "Unsigned", "i": "Signed", "f": "Float"}
_ORDERS = {"": ("ABCD", "ABCDEFGH"), "s": ("CDAB", "GHEFCDAB"),
           "b": ("BADC", "BADCFEHG"), "r": ("DCBA", "HGFEDCBA")}
_WIDE = tuple(f"{kind}{bits}{order}" for bits in (32, 64) for order in ("", "s", "b", "r")
              for kind in ("u", "i", "f"))

FORMATS = ("u16", "i16", "hex", "bin") + _WIDE

FORMAT_LABELS = {
    "u16": "Unsigned 16",
    "i16": "Signed 16",
    "hex": "Hex",
    "bin": "Binary",
}
for _fmt in _WIDE:
    _bits = 32 if "32" in _fmt else 64
    _order = _fmt[len(_fmt[0]) + 2:]
    FORMAT_LABELS[_fmt] = (f"{_KINDS[_fmt[0]]} {_bits} "
                           f"({_ORDERS[_order][0 if _bits == 32 else 1]})")
# The pre-v1.10 labels, unchanged ("Unsigned 32" was always ABCD).
FORMAT_LABELS.update({"u32": "Unsigned 32", "i32": "Signed 32"})


def format_width(fmt: str) -> int:
    """Registers one value of *fmt* takes: 1, 2 or 4."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}")
    if fmt in ("u16", "i16", "hex", "bin"):
        return 1
    return 2 if "32" in fmt else 4


def _wide_spec(fmt: str):
    """(struct code, word reverse?, byte swap?) for a multi-register format."""
    kind, bits, order = fmt[0], (32 if "32" in fmt else 64), fmt[3:]
    code = {("u", 32): ">I", ("i", 32): ">i", ("f", 32): ">f",
            ("u", 64): ">Q", ("i", 64): ">q", ("f", 64): ">d"}[(kind, bits)]
    return code, order in ("s", "r"), order in ("b", "r")


def _swap_bytes(data: bytes) -> bytes:
    out = bytearray(data)
    out[0::2], out[1::2] = data[1::2], data[0::2]
    return bytes(out)


def _registers_to_bytes(registers, fmt: str) -> bytes:
    """The value's bytes in natural (big-endian) order from its registers."""
    _code, reverse, swap = _wide_spec(fmt)
    words = list(registers)[::-1] if reverse else list(registers)
    data = struct.pack(f">{len(words)}H", *words)
    return _swap_bytes(data) if swap else data


def _bytes_to_registers(data: bytes, fmt: str) -> list[int]:
    _code, reverse, swap = _wide_spec(fmt)
    if swap:
        data = _swap_bytes(data)
    words = list(struct.unpack(f">{len(data) // 2}H", data))
    return words[::-1] if reverse else words


def format_registers(registers, fmt: str = "u16"):
    """Render a list of 16-bit registers in *fmt*.

    Returns a list of values; 32-bit formats consume two registers at a time.
    Raises ValueError for a format it does not know: a misspelt one used to
    fall through to the signed 32-bit word-swapped branch and show a number
    the device never held.
    """
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}")
    registers = [int(r) & 0xFFFF for r in registers]
    if fmt in ("u16", "i16", "hex", "bin"):
        out = []
        for r in registers:
            if fmt == "u16":
                out.append(r)
            elif fmt == "i16":
                out.append(struct.unpack(">h", struct.pack(">H", r))[0])
            elif fmt == "hex":
                out.append(f"0x{r:04X}")
            else:
                out.append(f"{r:016b}")
        return out

    width = format_width(fmt)
    code = _wide_spec(fmt)[0]
    out = []
    for i in range(0, len(registers) - width + 1, width):
        raw = _registers_to_bytes(registers[i:i + width], fmt)
        out.append(struct.unpack(code, raw)[0])
    return out


RANGES = {
    "u16": (0, 0xFFFF), "hex": (0, 0xFFFF), "bin": (0, 0xFFFF),
    "i16": (-0x8000, 0x7FFF),
}
for _fmt in _WIDE:
    if _fmt[0] == "u":
        RANGES[_fmt] = (0, (1 << (32 if "32" in _fmt else 64)) - 1)
    elif _fmt[0] == "i":
        _half = 1 << (31 if "32" in _fmt else 63)
        RANGES[_fmt] = (-_half, _half - 1)
F32_MAX = 3.4028234663852886e38
F64_MAX = 1.7976931348623157e308


def parse_value(value, fmt: str = "u16"):
    """Turn operator input into a number that fits *fmt*, or raise ValueError.

    Integers accept decimal, 0x hex and 0b binary text.  Nothing is wrapped
    or truncated: 70000 is not a u16, 1.5 is not an integer, -1 is not
    unsigned.
    """
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt}")
    if isinstance(value, bool):
        raise ValueError("a register value cannot be true/false")
    if fmt[0] == "f":
        number = float(value)
        limit = F32_MAX if "32" in fmt else F64_MAX
        if number != number or abs(number) > limit:
            raise ValueError(f"{value!r} does not fit a {32 if '32' in fmt else 64}-bit float")
        return number
    if isinstance(value, str):
        text = value.strip()
        number = int(text, 0) if text.lower().startswith(("0x", "0b", "-0x")) \
            else int(text) if text.lstrip("+-").isdigit() else None
        if number is None:
            raise ValueError(f"{value!r} is not an integer")
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{value!r} is not an integer")
        number = int(value)
    else:
        number = int(value)
    low, high = RANGES[fmt]
    if not low <= number <= high:
        raise ValueError(f"{number} is outside {low}..{high} for {FORMAT_LABELS[fmt]}")
    return number


def value_text(value, fmt: str = "u16") -> str:
    """The text the register viewer shows for one decoded value.

    NaN and the infinities are named ("NaN", "+Inf", "-Inf"): they are not
    JSON, and sent as numbers they arrived as null and showed as nothing.  A
    32-bit float is written with the fewest digits that name it exactly, so
    0x42F6E979 reads 123.456 rather than 123.45600128173828.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "+Inf" if value > 0 else "-Inf"
        if fmt.startswith("f32"):
            for digits in range(1, 10):
                text = f"{value:.{digits}g}"
                try:
                    same = struct.unpack(">f", struct.pack(">f", float(text)))[0] == value
                except OverflowError:       # rounded past the largest float32
                    continue
                if same:
                    return _plain(text)
        return repr(value)
    return str(value)


def _plain(text: str) -> str:
    """'1e+02' -> '100', '1.5e-05' kept: only drop an exponent that hides digits."""
    if "e" in text:
        number = float(text)
        if 1e-4 <= abs(number) < 1e16:
            return repr(number) if number != int(number) else str(int(number))
    return text


# ------------------------------------------------------------- scaling ----
# Engineering value = raw x scale + offset.  Worked in decimal so that 219 at
# scale 0.1 reads 21.9, not 21.900000000000002, and so that a write can be
# checked for an exact inverse before anything is sent.

def _decimal(value, what: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{what} cannot be true/false")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{what} {value!r} is not a number") from None
    if not number.is_finite():
        raise ValueError(f"{what} {value!r} must be a finite number")
    return number


def check_scaling(fmt: str, scale=1, offset=0) -> tuple[Decimal, Decimal]:
    """Return (scale, offset) as decimals, or raise ValueError.

    A zero scale has no inverse, and hex and binary show the raw register, so
    only the identity (1, 0) is accepted for them.
    """
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}")
    s = _decimal(scale, "scale")
    o = _decimal(offset, "offset")
    if s == 0:
        raise ValueError("scale cannot be zero")
    if fmt in ("hex", "bin") and (s != 1 or o != 0):
        raise ValueError("hex and binary show the raw register: scaling does not apply")
    return s, o


def is_identity(scale, offset) -> bool:
    return Decimal(str(scale)) == 1 and Decimal(str(offset)) == 0


def decimal_text(number: Decimal) -> str:
    """'0.1', '-40', '10': never an exponent the operator did not type."""
    return format(number, "f")


def scale_value(raw, scale=1, offset=0):
    """raw x scale + offset.

    An integer stays an integer when scale and offset are whole numbers;
    otherwise the result is the float nearest the exact decimal answer.
    NaN and infinities pass through unchanged.
    """
    s = _decimal(scale, "scale")
    o = _decimal(offset, "offset")
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return raw
        exact = Decimal(repr(raw))
    else:
        exact = Decimal(int(raw))
    with localcontext() as ctx:
        ctx.prec = 60
        result = exact * s + o
    if not isinstance(raw, float) and s == s.to_integral_value() and o == o.to_integral_value():
        return int(result)
    return float(result)


def unscale_value(value, fmt: str, scale=1, offset=0):
    """The raw number to send so that the device reads back *value*.

    For integer formats the inverse must be exact: a value between two steps
    is refused, naming the two nearest values that can be sent, rather than
    rounded to one the operator did not type.  The result is range-checked
    like any other write.
    """
    s, o = check_scaling(fmt, scale, offset)
    if s == 1 and o == 0:
        return parse_value(value, fmt)
    number = _decimal(value, "value")
    with localcontext() as ctx:
        ctx.prec = 60
        raw = (number - o) / s
        if fmt[0] == "f":
            return parse_value(float(raw), fmt)
        whole = raw.to_integral_value()
        if raw != whole:
            low = raw.to_integral_value(rounding="ROUND_FLOOR")
            high = low + 1
            near = sorted((low * s + o, high * s + o))
            raise ValueError(
                f"{value} is not a whole number of steps of {decimal_text(s)}"
                + (f" from {decimal_text(o)}" if o else "")
                + f": the nearest values that can be sent are {decimal_text(near[0])}"
                f" and {decimal_text(near[1])}")
    return parse_value(int(whole), fmt)


def extract_bits(registers, bit) -> list[bool]:
    """Bit *bit* of each 16-bit register; bit 0 is the least significant."""
    if isinstance(bit, bool) or not isinstance(bit, int) or not 0 <= bit <= 15:
        raise ValueError(f"bit must be 0-15, not {bit!r}")
    return [bool((int(r) >> bit) & 1) for r in registers]


def encode_registers(value, fmt: str = "u16", scale=1, offset=0) -> list[int]:
    """Turn one Python value into the 16-bit registers needed to hold it.

    *value* is in engineering units when a scale or offset is given.
    Raises ValueError when the value does not fit the format.
    """
    number = unscale_value(value, fmt, scale, offset)
    if fmt in ("u16", "hex", "bin"):
        return [number]
    if fmt == "i16":
        return [struct.unpack(">H", struct.pack(">h", number))[0]]
    return _bytes_to_registers(struct.pack(_wide_spec(fmt)[0], number), fmt)


def registers_to_int(registers) -> int:
    value = 0
    for r in registers:
        value = (value << 16) | (int(r) & 0xFFFF)
    return value
