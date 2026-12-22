"""Find the baud rate, parity and stop bits of a Modbus RTU line.

The slowest part of commissioning Modbus RTU on site is guessing the line
settings: a meter left at 9600 8E1, a VFD at 19200 8N2.  This module finds
them, safely:

1. **Listen first.**  If another master (a BMS controller, a PLC) is already
   polling the trunk, bacpro must not talk at all -- two masters corrupt each
   other's frames.  It listens at each common speed and parity for valid
   RTU frames (CRC checked), which gives the settings *and* the unit IDs that
   master polls, without sending a single octet.
2. **Probe only an idle line.**  When nothing is heard, it reads one holding
   register from the unit(s) asked for, at each common setting in turn,
   most common first.  Any CRC-valid answer -- data or a Modbus exception --
   proves the settings: an exception still means the slave decoded the
   request.

Stop bits cannot be heard: a receiver set to one stop bit also reads two.
Listening therefore reports 1; probing tries 8N2 for devices that insist.
Even and odd parity cannot always be told apart by listening either (the
operating system does not report parity errors to pyserial); listening
reports even, the Modbus default, and says so.
"""
from __future__ import annotations

import time

from . import codec as mc

# Settings met in the field, most common first.  (baud, parity, stop bits)
PROBE_ORDER = (
    (9600, "N", 1), (19200, "N", 1), (9600, "E", 1), (19200, "E", 1),
    (38400, "N", 1), (115200, "N", 1), (9600, "N", 2), (4800, "N", 1),
    (57600, "N", 1), (38400, "E", 1), (115200, "E", 1), (9600, "O", 1),
    (19200, "O", 1), (19200, "N", 2), (2400, "N", 1), (4800, "E", 1),
)
LISTEN_BAUDS = (9600, 19200, 38400, 115200, 4800, 57600, 2400)

# Request PDUs a master sends, by function code: total RTU frame length.
_REQUEST_LENGTH = {1: 8, 2: 8, 3: 8, 4: 8, 5: 8, 6: 8}


def _frames(buf: bytes):
    """CRC-valid read/write requests and replies found anywhere in *buf*.

    Returns ``[(unit, function, kind)]``.  A frame boundary cannot be trusted
    in a capture taken at an unknown speed, so every offset is tried; the
    16-bit CRC plus the unit and function checks make a false match about
    one in a few million per offset.
    """
    found = []
    n = len(buf)
    i = 0
    while i + 5 <= n:
        unit, function = buf[i], buf[i + 1]
        if not 1 <= unit <= 247:
            i += 1
            continue
        lengths = []
        if function in _REQUEST_LENGTH:
            lengths.append(("request", _REQUEST_LENGTH[function]))
        if function in (1, 2, 3, 4) and i + 2 < n:
            lengths.append(("reply", 5 + buf[i + 2]))
        if function in (5, 6):
            lengths.append(("reply", 8))
        if function & 0x80 and (function & 0x7F) in (1, 2, 3, 4, 5, 6, 15, 16):
            lengths.append(("exception", 5))
        matched = None
        for kind, length in lengths:
            if i + length <= n and mc.crc16(bytes(buf[i:i + length])) == 0:
                matched = (kind, length)
                break
        if matched:
            found.append((unit, function & 0x7F, matched[0]))
            i += matched[1]
        else:
            i += 1
    return found


def _set(ser, baud: int, parity: str, stopbits: int):
    ser.baudrate = baud
    ser.parity = parity
    ser.stopbits = stopbits
    try:
        ser.reset_input_buffer()
    except Exception:  # noqa: BLE001
        pass


def _capture(ser, seconds: float, clock=time.monotonic) -> bytes:
    deadline = clock() + seconds
    buf = bytearray()
    while clock() < deadline:
        waiting = 0
        try:
            waiting = ser.in_waiting
        except Exception:  # noqa: BLE001
            pass
        chunk = ser.read(waiting or 1)
        if chunk:
            buf.extend(chunk)
    return bytes(buf)


def listen(ser, seconds: float = 0.6, bauds=LISTEN_BAUDS) -> dict | None:
    """Find the line settings from another master's traffic.

    Returns ``{"baudrate", "parity", "stopbits", "units", "frames",
    "parity_certain"}``, ``{"idle": True}`` when the line is silent, or
    ``None`` when octets are heard but no setting decodes them.
    """
    _set(ser, bauds[0], "N", 1)
    first = _capture(ser, seconds)
    if not first:
        return {"idle": True}
    best = None
    for baud in bauds:
        scores = {}
        for parity in ("N", "E"):
            _set(ser, baud, parity, 1)
            data = first if (baud, parity) == (bauds[0], "N") else _capture(ser, seconds)
            frames = _frames(data)
            if frames:
                scores[parity] = frames
        if not scores:
            continue
        parity = max(scores, key=lambda p: len(scores[p]))
        frames = scores[parity]
        certain = True
        if parity == "E":
            # Odd parity reads the same octets on most drivers; see whether
            # it decodes as well, and say so if it cannot be told apart.
            _set(ser, baud, "O", 1)
            odd = _frames(_capture(ser, seconds))
            certain = len(odd) == 0
            if len(odd) > len(frames):
                parity, frames = "O", odd
        best = {"baudrate": baud, "parity": parity, "stopbits": 1,
                "units": sorted({u for u, _f, _k in frames}),
                "frames": len(frames), "parity_certain": certain}
        break
    return best


def probe(transport, units=(1,), order=PROBE_ORDER, timeout: float = 0.25,
          progress=None, attempts: int = 1) -> dict | None:
    """Try each setting on an idle line until a unit answers.

    *transport* is an open :class:`modbus.master.RtuTransport`; its settings
    are changed in place and left at the ones found.

    A slave that frames on the 3.5-character silence, as the RTU
    specification asks (embedded slaves do), discards the garbage a
    wrong-speed probe makes and answers the first request at its own
    setting.  A slave that frames by length alone, never by silence
    (pymodbus's server is one), can be left out of step by any garbled
    frame -- line noise or a probe -- and is not something a master can fix.
    """
    pdu = bytes([mc.FC_READ_HOLDING_REGISTERS, 0, 0, 0, 1])
    tried = 0
    for baud, parity, stopbits in order:
        transport.reconfigure(baud, parity, stopbits)
        for _attempt in range(max(1, attempts)):
            for unit in units:
                tried += 1
                if progress:
                    progress(baud, parity, stopbits, unit)
                adu = mc.build_rtu(unit, pdu)
                try:
                    raw = transport.exchange(adu, timeout=timeout)
                    got_unit, response = mc.parse_rtu(raw)
                except mc.ModbusError:
                    continue
                if got_unit != unit:
                    continue
                return {"baudrate": baud, "parity": parity, "stopbits": stopbits,
                        "unit": unit, "tried": tried,
                        "answer": "exception" if response and response[0] & 0x80
                        else "data"}
    return None


def find_line_settings(port: str, units=(1,), listen_seconds: float = 0.6,
                       timeout: float = 0.25, direction: str = "auto",
                       serial_factory=None, order=PROBE_ORDER,
                       allow_probe: bool = True) -> dict:
    """Listen, then probe if the line is idle.  Always returns a dict."""
    from .master import RtuTransport

    started = time.monotonic()
    transport = RtuTransport(port, baudrate=order[0][0], parity=order[0][1],
                             stopbits=order[0][2], timeout=timeout,
                             serial_factory=serial_factory, direction=direction)
    try:
        heard = listen(transport._serial, listen_seconds)
        if heard and not heard.get("idle"):
            note = None
            if not heard["parity_certain"]:
                note = ("Even and odd parity read the same here; even is the Modbus "
                        "default. If the device does not answer, try odd.")
            return {"found": True, "method": "listened", **heard, "note": note,
                    "message": (f"Another master is polling this line at "
                                f"{heard['baudrate']} 8{heard['parity']}1 "
                                f"(units {', '.join(map(str, heard['units'])) or '?'}). "
                                "bacpro did not transmit: two masters on one trunk "
                                "corrupt each other's frames."),
                    "elapsed_s": round(time.monotonic() - started, 1)}
        if heard is None:
            return {"found": False, "method": "listened",
                    "message": ("Octets are on the line but none decode as Modbus RTU at "
                                "any common speed: another protocol (BACnet MS/TP?), "
                                "swapped A/B wires, or noise. bacpro did not transmit."),
                    "elapsed_s": round(time.monotonic() - started, 1)}
        if not allow_probe:
            return {"found": False, "method": "listened", "idle": True,
                    "message": "The line is silent.",
                    "elapsed_s": round(time.monotonic() - started, 1)}
        found = probe(transport, units, order, timeout)
        elapsed = round(time.monotonic() - started, 1)
        names = ", ".join(map(str, units))
        if found:
            answer = (" (it answered with a Modbus exception: the settings are right, "
                      "register 0 just is not readable)" if found["answer"] == "exception"
                      else "")
            return {"found": True, "method": "probed", **found, "elapsed_s": elapsed,
                    "message": (f"Unit {found['unit']} answered at {found['baudrate']} "
                                f"8{found['parity']}{found['stopbits']}{answer}.")}
        return {"found": False, "method": "probed", "elapsed_s": elapsed,
                "tried": len(order) * len(units),
                "message": (f"No answer from unit {names} at any of {len(order)} common "
                            "settings. Check the unit ID, the A/B wiring (swap them and "
                            "try again), termination, and that the device is powered.")}
    finally:
        transport.close()
