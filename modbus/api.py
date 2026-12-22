"""Modbus section of the bacpro API.

Kept in its own module so the BACnet server file stays readable.  The routes are
registered with :func:`register`, which the server calls once at import time.
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import logging
import time

from flask import jsonify, request

from modbus import codec as mc
from modbus.master import RTU_DATA_BITS_ERROR, ModbusMaster, RtuTransport, TcpTransport
from modbus.slave import ModbusTcpSlave

STATE = {
    "master": None,
    "transport": None,
    "kind": None,
    "target": None,
    "unit": 1,
    "connected": False,
    "error": None,
    "simulator": None,
    "sim_config": None,
}

SIM_DEFAULT_PORT = 5020
MAX_SCAN_UNITS = 247


_AUDIT_FN = None
# Returns the "Network load" setting (gentle, balanced or fast); server.py
# passes it in.  The unit sweep's width follows it.
_PACE_FN = None


def _audit(entry: dict):
    """Hand the entry to the shared audit log, if one was supplied."""
    if _AUDIT_FN is None:
        return
    try:
        _AUDIT_FN(entry)
    except Exception:  # noqa: BLE001 - never block the write; never lose it silently
        logging.getLogger(__name__).exception(
            "the command log did not take this entry: %s", json.dumps(entry, default=str))


def _loopback_host(raw) -> str:
    """The simulator's bind address: IPv4 loopback only.

    A simulator listening on 0.0.0.0 or the plant-network address would put
    a fake Modbus device on the site network, where a BMS head end or another
    engineer's tool could poll it and write to it."""
    host = str(raw if raw is not None else "").strip() or "127.0.0.1"
    if host.lower() == "localhost":
        return "127.0.0.1"
    try:
        loopback = ipaddress.ip_address(host)
        ok = loopback.version == 4 and loopback.is_loopback
    except ValueError:
        ok = False
    if not ok:
        raise BadRequest(f"The simulator listens on loopback only (127.0.0.1); "
                         f"{host!r} is not an IPv4 loopback address. Nothing was started.")
    return host


READ_BACK = "Read the value back before writing again."


def _write_failure_text(exc: Exception, sent: bool, applied: bool) -> str:
    """What a failed write means for the plant, in the operator's words.

    A write is sent once.  Whether the device may have acted on it decides
    what the operator does next: write again, or read the value back first.
    """
    text = str(exc).strip()
    if "may have applied" in text.lower():
        return text                       # the transport already said so
    text = text.rstrip(". ")
    if isinstance(exc, mc.ModbusException):
        if not applied:
            return f"{text}. The device refused the write: nothing was written."
        if exc.code == 0x05:
            return (f"{text}. The device accepted the write and is still carrying "
                    f"it out. {READ_BACK}")
        if exc.code == 0x04:
            return (f"{text}. The device failed while acting on the write: it may "
                    f"have applied it, or part of it. {READ_BACK}")
        if exc.code == 0x0B:
            return (f"{text}. The gateway passed the write on and its target did "
                    f"not answer: the target may have applied it. {READ_BACK}")
        return f"{text}. The device may have applied the write. {READ_BACK}"
    if not sent:
        if text.lower().endswith("nothing was sent"):
            text = text[:-len("nothing was sent")].rstrip(". ")
        return f"{text}. Nothing was sent, so nothing was written."
    return (f"{text}. The write was sent once and not confirmed: the device may "
            f"have applied it. {READ_BACK}")


def _status_payload() -> dict:
    master = STATE["master"]
    payload = {
        "connected": bool(STATE["connected"] and master),
        "kind": STATE["kind"],
        "target": STATE["target"],
        "unit": STATE["unit"],
        "error": STATE["error"],
    }
    if master:
        payload["transport"] = master.transport.describe()
    sim = STATE["simulator"]
    payload["simulator"] = sim.describe() if sim else None
    return payload


def _disconnect():
    master = STATE["master"]
    if master:
        try:
            master.close()
        except Exception:  # noqa: BLE001
            pass
    STATE.update({"master": None, "transport": None, "connected": False})


def _require_master():
    master = STATE["master"]
    if not master:
        raise RuntimeError("not connected to a Modbus device")
    return master


def _int(body, key, default):
    try:
        return int(body.get(key, default))
    except (TypeError, ValueError):
        return default


class BadRequest(ValueError):
    """Input the operator must correct; answered with HTTP 400."""


def _strict_int(raw, what: str, low: int, high: int) -> int:
    """An integer in [low, high] or BadRequest -- never a silent clamp or mask."""
    if isinstance(raw, bool):
        raise BadRequest(f"{what} must be a number")
    try:
        if isinstance(raw, float):
            if not raw.is_integer():
                raise ValueError
            value = int(raw)
        else:
            value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        raise BadRequest(f"{what} must be a whole number, got {raw!r}") from None
    if not low <= value <= high:
        raise BadRequest(f"{what} must be {low}-{high}, got {value}")
    return value


TCP_DIRECT_UNIT = 0xFF


def _check_unit(raw, tcp: bool):
    """A unit id, validated (MB-SL 2.2, MB-TCP 4.4.1).  [clause not verified]

    0 is the broadcast address: every slave on the line acts on it and none
    answers, so a broadcast write cannot be confirmed and is refused here.
    248-255 are reserved on a serial line; on Modbus/TCP 255 is the value the
    standard tells a client to use for a device addressed by its IP alone,
    and some TCP devices answer nothing else.  Values are never masked.
    """
    if str(raw).strip() == "0":
        raise BadRequest("unit 0 is the Modbus broadcast address: every device on "
                         "the line would act on it and none can confirm. Use the "
                         "unit id of one device (1-247, or 255 for a Modbus/TCP "
                         "device addressed directly).")
    if tcp and str(raw).strip() == str(TCP_DIRECT_UNIT):
        return TCP_DIRECT_UNIT
    try:
        return _strict_int(raw, "unit id", 1, 247)
    except BadRequest:
        if tcp:
            raise BadRequest(f"unit id must be 1-247, or 255 for a Modbus/TCP device "
                             f"addressed directly; got {raw!r}") from None
        raise


def _unit_arg(body):
    """Per-request unit id, validated against the connected transport."""
    raw = body.get("unit")
    if raw in (None, ""):
        return None
    return _check_unit(raw, STATE.get("kind") == "tcp")


def _direction(body) -> str:
    """How the converter's transmitter is switched (bacnet.rs485.DIRECTIONS)."""
    from bacnet import rs485
    value = str(body.get("direction", "auto") or "auto").strip().lower()
    if value not in rs485.DIRECTIONS:
        raise BadRequest(f"direction must be one of {', '.join(rs485.DIRECTIONS)}")
    return value


MAX_DETECT_UNITS = 10


def _unit_list(raw) -> list[int]:
    """'1', '1,5', '1-3' -> unit ids, each 1-247.  Refused, never dropped:
    a unit the operator typed and bacpro silently ignored would read as
    'no answer from that unit'."""
    text = ",".join(str(x) for x in raw) if isinstance(raw, list) else str(raw)
    units: list[int] = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part[1:]:
            lo, hi = part.split("-", 1)
            lo = _strict_int(lo, "unit id", 1, 247)
            hi = _strict_int(hi, "unit id", 1, 247)
            if hi < lo:
                raise BadRequest(f"unit range {part} runs backwards")
            if hi - lo + 1 > MAX_DETECT_UNITS:
                raise BadRequest(f"give at most {MAX_DETECT_UNITS} unit ids to look for")
            units.extend(range(lo, hi + 1))
        else:
            units.append(_check_unit(part, tcp=False))
    units = list(dict.fromkeys(units))
    if not units:
        raise BadRequest("give the unit id (1-247) of a device on the line")
    if len(units) > MAX_DETECT_UNITS:
        raise BadRequest(f"give at most {MAX_DETECT_UNITS} unit ids to look for")
    return units


def _bad(exc):
    return jsonify({"error": str(exc)}), 400


def _tokens(raw):
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        raw = [raw]
    out = []
    for item in raw:
        if isinstance(item, str):
            out.extend(t for t in item.replace(",", " ").split() if t)
        else:
            out.append(item)
    return out


WRITE_FUNCTIONS = {"coil": mc.FC_WRITE_SINGLE_COIL, "coils": mc.FC_WRITE_MULTIPLE_COILS,
                   "register": mc.FC_WRITE_SINGLE_REGISTER,
                   "registers": mc.FC_WRITE_MULTIPLE_REGISTERS}


def _scaling(body, fmt):
    """(scale, offset) from a request, checked against *fmt*."""
    try:
        return mc.check_scaling(fmt, body.get("scale", 1), body.get("offset", 0))
    except ValueError as exc:
        raise BadRequest(str(exc)) from None


def _plan_write(kind, fmt, body, address):
    """Validate a write completely before anything goes on the wire.

    Returns ``(kind, values)`` where values are coil booleans or raw 16-bit
    registers.  A register value is in engineering units when the body has a
    scale or offset; see codec.unscale_value for the exactness rule.  Raises BadRequest for anything that does not fit: a value
    outside the data type, too many items (MB-AP 6.11 / 6.12), or a block  [clause not verified]
    that runs past address 65535.
    """
    if kind in ("coil", "coils"):
        raw = [body.get("value")] if kind == "coil" else _tokens(body.get("values"))
        if not raw or raw == [None]:
            raise BadRequest("no coil values supplied")
        values = []
        for item in raw:
            text = str(item).strip().lower()
            if isinstance(item, bool) or text in ("1", "0", "true", "false", "on", "off"):
                values.append(item if isinstance(item, bool) else text in ("1", "true", "on"))
            else:
                raise BadRequest(f"coil value {item!r} must be on/off, true/false or 1/0")
        if len(values) > mc.MAX_WRITE_BITS:
            raise BadRequest(f"at most {mc.MAX_WRITE_BITS} coils per write")
    elif kind in ("register", "registers"):
        if fmt not in mc.FORMATS:
            raise BadRequest(f"unknown format {fmt}")
        scale, offset = _scaling(body, fmt)
        raw = [body.get("value")] if kind == "register" else _tokens(body.get("values"))
        if not raw or raw == [None] or raw == [""]:
            raise BadRequest("no register values supplied")
        values = []
        for item in raw:
            try:
                values.extend(mc.encode_registers(item, fmt, scale, offset))
            except (TypeError, ValueError, OverflowError) as exc:
                raise BadRequest(f"value {item!r}: {exc}") from None
        if kind == "register" and len(values) != 1:
            raise BadRequest("single-register writes need a 16-bit format")
        if len(values) > mc.MAX_WRITE_REGISTERS:
            raise BadRequest(f"at most {mc.MAX_WRITE_REGISTERS} registers per write")
    else:
        raise BadRequest(f"unknown write kind {kind}")
    if address + len(values) - 1 > 65535:
        raise BadRequest("the block runs past address 65535")
    return kind, values


def _sweep_width() -> int:
    """Connections a unit sweep may hold, from the "Network load" setting.
    A setting that cannot be read means Balanced, never unlimited (the rule
    the BACnet client follows)."""
    pace = "balanced"
    if _PACE_FN is not None:
        try:
            pace = _PACE_FN() or pace
        except Exception:  # noqa: BLE001 - a broken setting never widens the sweep
            pace = "balanced"
    return ModbusMaster.sweep_connections(pace)


def register(app, audit=None, pace=None):
    global _AUDIT_FN, _PACE_FN
    if audit is not None:
        _AUDIT_FN = audit
    if pace is not None:
        _PACE_FN = pace
    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------
    @app.route("/api/modbus/ports")
    def api_modbus_ports():
        if importlib.util.find_spec("serial") is None:
            return jsonify({"ports": [], "error": "pyserial not installed"})
        from bacnet import rs485
        ports = [{"device": p["device"], "label": p.get("label") or p["device"],
                  "description": p.get("description") or "",
                  "hwid": p.get("hwid") or "", "adapter": p.get("adapter"),
                  "novus": bool(p.get("novus")), "latency_ms": p.get("latency_ms"),
                  "in_use_by": rs485.holder(p["device"])}
                 for p in rs485.list_ports()]
        return jsonify({"ports": ports})

    @app.route("/api/modbus/status")
    def api_modbus_status():
        return jsonify(_status_payload())

    @app.route("/api/modbus/connect", methods=["POST"])
    def api_modbus_connect():
        body = request.get_json(silent=True) or {}
        mode = str(body.get("mode", "tcp")).lower()
        try:
            unit = _check_unit(body.get("unit", 1), mode != "rtu")
            timeout = float(body.get("timeout", 2.0) or 2.0)
            if not 0.05 <= timeout <= 30:
                raise BadRequest("timeout must be 0.05-30 s")
            port_raw = body.get("port", 502)
            port = _strict_int(502 if port_raw in (None, "") else port_raw,
                               "port", 1, 65535)
            baudrate = _strict_int(body.get("baudrate", 9600), "baud rate", 300, 921600)
            stopbits = _strict_int(body.get("stopbits", 1), "stop bits", 1, 2)
            bytesize = _strict_int(body.get("bytesize", 8), "data bits", 1, 99)
            if bytesize != 8:
                raise BadRequest(RTU_DATA_BITS_ERROR)
            parity = str(body.get("parity", "N")).upper()[:1] or "N"
            if parity not in ("N", "E", "O"):
                raise BadRequest("parity must be N, E or O")
            direction = _direction(body)
        except (BadRequest, TypeError, ValueError) as exc:
            return _bad(exc if isinstance(exc, BadRequest) else
                        BadRequest("timeout must be a number of seconds"))

        _disconnect()
        transport = None
        try:
            if mode == "rtu":
                port = str(body.get("serial_port", "")).strip()
                if not port:
                    return jsonify({"error": "serial port is required"}), 400
                transport = RtuTransport(
                    port,
                    baudrate=baudrate,
                    parity=parity,
                    stopbits=stopbits,
                    bytesize=bytesize,
                    timeout=timeout,
                    direction=direction,
                )
                target = (f"{port} @ {transport.baudrate} "
                          f"{transport.bytesize}{transport.parity}{transport.stopbits}")
                kind = "rtu"
            else:
                host = str(body.get("host", "127.0.0.1")).strip() or "127.0.0.1"
                transport = TcpTransport(host, port, timeout=timeout)
                transport._connect()      # fail fast on a bad host/port
                target = f"{host}:{port}"
                kind = "tcp"
        except Exception as exc:  # noqa: BLE001
            # Release the port: a serial port left open by a failed connect
            # makes every retry fail with "access denied" on Windows.
            if transport is not None:
                try:
                    transport.close()
                except Exception:  # noqa: BLE001
                    pass
            STATE["error"] = str(exc)
            return jsonify({"error": f"could not open connection: {exc}"}), 502

        master = ModbusMaster(transport, unit=unit, timeout=timeout)
        STATE.update({"master": master, "transport": transport, "kind": kind,
                      "target": target, "unit": unit, "connected": True,
                      "error": None})
        _audit({"type": "modbus-connect", "target": target, "unit": unit,
                "time": time.time()})
        return jsonify(_status_payload())

    @app.route("/api/modbus/detect", methods=["POST"])
    def api_modbus_detect():
        """Find the baud rate / parity / stop bits of an RTU line
        (friendly-bohr 5d09943).  Listens first; transmits only on a line
        that is silent, and then only Read Holding Registers 0."""
        from modbus.linefind import find_line_settings

        body = request.get_json(silent=True) or {}
        port = str(body.get("serial_port", "")).strip()
        if not port:
            return jsonify({"error": "serial port is required"}), 400
        transport = STATE.get("transport")
        if STATE.get("connected") and getattr(transport, "kind", None) == "rtu" \
                and getattr(transport, "port", None) == port:
            return jsonify({"error": "Disconnect first: finding the line settings needs "
                                     "the port to itself."}), 409
        try:
            units = _unit_list(body.get("units", body.get("unit", 1)))
            try:
                timeout = float(body.get("timeout", 0.25) or 0.25)
            except (TypeError, ValueError):
                raise BadRequest("timeout must be a number of seconds") from None
            if not 0.05 <= timeout <= 2.0:
                raise BadRequest("timeout must be 0.05-2 s")
            direction = _direction(body)
        except BadRequest as exc:
            return _bad(exc)
        try:
            result = find_line_settings(
                port, units=units, timeout=timeout, direction=direction,
                allow_probe=bool(body.get("probe", True)))
        except Exception as exc:  # noqa: BLE001 - PortOpenError and friends
            return jsonify({"error": str(exc)}), 502
        _audit({"type": "modbus-detect", "target": port, "result": result.get("message"),
                "time": time.time()})
        return jsonify(result)

    @app.route("/api/modbus/disconnect", methods=["POST"])
    def api_modbus_disconnect():
        _disconnect()
        return jsonify({"connected": False})

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    @app.route("/api/modbus/scan", methods=["POST"])
    def api_modbus_scan():
        body = request.get_json(silent=True) or {}
        try:
            master = _require_master()
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 409

        try:
            start = _strict_int(body.get("start", 1), "first unit id", 1, 247)
            end = _strict_int(body.get("end", 247), "last unit id", 1, 247)
            if end < start:
                raise BadRequest("the last unit id is below the first")
            function = _strict_int(body.get("function", mc.FC_READ_HOLDING_REGISTERS),
                                   "probe function", 1, 4)
            address = _strict_int(body.get("address", 0), "probe address", 0, 65535)
            limit = (mc.MAX_READ_BITS if function in (mc.FC_READ_COILS,
                                                      mc.FC_READ_DISCRETE_INPUTS)
                     else mc.MAX_READ_REGISTERS)
            count = _strict_int(body.get("count", 1), "probe count", 1, limit)
            if address + count - 1 > 65535:
                raise BadRequest("the probe block runs past address 65535")
            try:
                timeout = float(body.get("timeout", 0.4) or 0.4)
            except (TypeError, ValueError):
                raise BadRequest("timeout must be a number of seconds") from None
            if not 0.05 <= timeout <= 5.0:
                raise BadRequest("scan timeout must be 0.05-5 s")
        except BadRequest as exc:
            return _bad(exc)
        if end - start + 1 > MAX_SCAN_UNITS:
            return jsonify({"error": "range too large"}), 400

        started = time.perf_counter()
        width = _sweep_width()
        try:
            results = master.scan(units=range(start, end + 1), function=function,
                                  address=address, count=count, timeout=timeout,
                                  workers=width)
        except mc.LinkLostError as exc:
            return jsonify({"error": str(exc)}), 502
        online = [r for r in results if r.get("online")]
        # Answered, but with a frame that failed its check twice: there, yet
        # not heard.  Counting these as silent told the technician nothing
        # answered.
        garbled = [r for r in results
                   if not r.get("online") and r.get("status") == "garbled"]
        return jsonify({
            "start": start,
            "end": end,
            "scanned": len(results),
            "online": online,
            "garbled": garbled,
            "offline_count": len(results) - len(online) - len(garbled),
            "elapsed": round(time.perf_counter() - started, 2),
            # TCP connections the sweep held at once ("Network load").  A
            # serial sweep asks one unit at a time on the one port.
            "connections": width if master.transport.kind == "tcp" else 1,
        })

    # ------------------------------------------------------------------
    # Register access
    # ------------------------------------------------------------------
    @app.route("/api/modbus/read", methods=["POST"])
    def api_modbus_read():
        body = request.get_json(silent=True) or {}
        try:
            master = _require_master()
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 409

        function = _int(body, "function", mc.FC_READ_HOLDING_REGISTERS)
        try:
            address = _strict_int(body.get("address", 0), "address", 0, 65535)
            count = _strict_int(body.get("count", 10), "count", 0, 65535)
            unit = _unit_arg(body)
        except BadRequest as exc:
            return _bad(exc)
        fmt = str(body.get("format", "u16"))
        if function not in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS,
                            mc.FC_READ_HOLDING_REGISTERS, mc.FC_READ_INPUT_REGISTERS):
            return jsonify({"error": "unsupported function code"}), 400
        if fmt not in mc.FORMATS:
            # Checked before the read: a misspelt format used to be decoded
            # as signed 32-bit word-swapped and shown as if it were a value.
            return jsonify({"error": f"unknown format {fmt!r}; one of "
                                     + ", ".join(mc.FORMATS)}), 400
        bits_wanted = function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS)
        scale = offset = bit = None
        try:
            if not bits_wanted:
                scale, offset = _scaling(body, fmt)
                if body.get("bit") not in (None, ""):
                    bit = _strict_int(body.get("bit"), "bit", 0, 15)
                    if mc.format_width(fmt) != 1:
                        raise BadRequest("a bit is picked from one 16-bit register: "
                                         "choose a 16-bit format")
        except BadRequest as exc:
            return _bad(exc)
        if not 0 <= address <= 65535:
            return jsonify({"error": "address must be 0-65535"}), 400
        limit = mc.MAX_READ_BITS if function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS) else mc.MAX_READ_REGISTERS
        if not 1 <= count <= limit:
            return jsonify({"error": f"count must be 1-{limit}"}), 400
        if address + count - 1 > 65535:
            return jsonify({"error": "the block runs past address 65535"}), 400

        started = time.perf_counter()
        try:
            values = master.read(function, address, count, unit=unit)
        except mc.ModbusException as exc:
            return jsonify({"error": str(exc), "exception": True,
                            "code": exc.code, "function": function}), 502
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 502

        bits = function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS)
        rows = []
        for i, value in enumerate(values):
            row = {"address": address + i, "raw": value}
            if bits:
                row["value"] = bool(value)
            else:
                row["value"] = value
                row["hex"] = f"0x{value:04X}"
            rows.append(row)
        payload = {
            "function": function,
            "function_name": mc.FUNCTION_NAMES.get(function, str(function)),
            "address": address,
            "count": len(values),
            "values": values,
            "rows": rows,
            "unit": unit if unit is not None else master.unit,
            "ms": round((time.perf_counter() - started) * 1000),
            "format": fmt,
        }
        if not bits:
            payload["formatted"] = mc.format_registers(values, fmt)
            payload["text"] = [mc.value_text(v, fmt) for v in payload["formatted"]]
            payload["format_label"] = mc.FORMAT_LABELS.get(fmt, fmt)
            if not (scale == 1 and offset == 0):
                payload["scaled"] = [mc.scale_value(v, scale, offset)
                                     for v in payload["formatted"]]
                payload["scaled_text"] = [mc.value_text(v, "scaled")
                                          for v in payload["scaled"]]
                payload["scale"] = mc.decimal_text(scale)
                payload["offset"] = mc.decimal_text(offset)
            if bit is not None:
                payload["bit"] = bit
                payload["bits"] = mc.extract_bits(values, bit)
        return jsonify(payload)

    @app.route("/api/modbus/write", methods=["POST"])
    def api_modbus_write():
        body = request.get_json(silent=True) or {}
        try:
            master = _require_master()
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 409

        kind = str(body.get("kind", "register")).lower()
        fmt = str(body.get("format", "u16"))
        try:
            unit = _unit_arg(body)
            address = _strict_int(body.get("address", 0), "address", 0, 65535)
            plan = _plan_write(kind, fmt, body, address)
        except BadRequest as exc:
            return _bad(exc)
        planned = [int(v) for v in plan[1]]
        registers = plan[0] in ("register", "registers")
        if body.get("dry_run"):
            # What would go on the wire, for the confirmation: nothing is sent.
            return jsonify({
                "dry_run": True, "kind": plan[0], "function": WRITE_FUNCTIONS[plan[0]],
                "address": address, "first_address": address,
                "last_address": address + len(planned) - 1,
                "values": planned,
                "hex": [f"0x{v:04X}" for v in planned] if registers else None,
                "unit": unit if unit is not None else master.unit,
            })
        expect = body.get("expect")
        if expect is not None:
            try:
                expected = [int(v) for v in expect]
            except (TypeError, ValueError):
                return _bad(BadRequest("expect must be a list of the confirmed values"))
            if expected != planned:
                # The format, scale or value changed after the operator saw
                # the confirmation: send nothing.
                return jsonify({"error": "the values to send are not the ones you "
                                         "confirmed; nothing was written",
                                "planned": planned, "confirmed": expected}), 409

        entry = {"type": "modbus-write", "target": STATE["target"], "kind": kind,
                 "address": address, "values": planned,
                 "unit": unit if unit is not None else master.unit, "time": time.time(),
                 "outcome": "pending"}
        if registers:
            typed = body.get("value") if kind == "register" else body.get("values")
            typed = ", ".join(str(t) for t in typed) if isinstance(typed, list) else str(typed)
            scale, offset = _scaling(body, fmt)
            entry.update({"typed": typed, "format": fmt,
                          "scale": mc.decimal_text(scale), "offset": mc.decimal_text(offset)})
            # The CSV "value" column: what the operator typed, and how it was encoded.
            entry["value"] = f"{typed} ({mc.FORMAT_LABELS.get(fmt, fmt)}" + (
                "" if scale == 1 and offset == 0 else
                f", x{mc.decimal_text(scale)} {'+' if offset >= 0 else '-'} "
                f"{mc.decimal_text(abs(offset))}") + ")"

        try:
            if plan[0] == "coil":
                master.write_coil(address, plan[1][0], unit=unit)
            elif plan[0] == "coils":
                master.write_coils(address, plan[1], unit=unit)
            elif plan[0] == "register":
                master.write_register(address, plan[1][0], unit=unit)
            else:
                master.write_registers(address, plan[1], unit=unit)
            written = [int(v) for v in plan[1]]
        except Exception as exc:  # noqa: BLE001
            # Logged like a failed BACnet write, so the command log is the
            # whole record of what was tried on site, not only what worked.
            sent = getattr(exc, "sent", True) is not False
            applied = bool(getattr(exc, "may_have_applied", sent))
            message = _write_failure_text(exc, sent, applied)
            entry.update({"outcome": "failed", "error": message,
                          "may_have_applied": applied})
            _audit(entry)
            reply = {"error": message, "sent": sent, "may_have_applied": applied}
            if isinstance(exc, mc.ModbusException):
                reply.update({"exception": True, "code": exc.code})
            return jsonify(reply), 502

        entry.update({"outcome": "ok", "values": written})
        _audit(entry)
        return jsonify({"ok": True, "address": address, "values": written,
                        "unit": unit if unit is not None else master.unit})

    # ------------------------------------------------------------------
    # Built-in slave simulator
    # ------------------------------------------------------------------
    @app.route("/api/modbus/sim/start", methods=["POST"])
    def api_modbus_sim_start():
        body = request.get_json(silent=True) or {}
        try:
            host = _loopback_host(body.get("host"))
            units = [_strict_int(u, "unit id", 1, 247)
                     for u in _tokens(body.get("units") or [1, 2, 3])][:32] or [1]
            port = _strict_int(body.get("port", SIM_DEFAULT_PORT), "port", 1, 65535)
        except BadRequest as exc:
            return _bad(exc)

        sim = STATE["simulator"]
        if sim and sim.running:
            return jsonify({"error": "simulator already running",
                            "simulator": sim.describe()}), 409
        try:
            sim = ModbusTcpSlave(host=host, port=port, units=units)
            sim.start()
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"could not start simulator: {exc}"}), 502
        STATE["simulator"] = sim
        STATE["sim_config"] = {"host": host, "port": port, "units": units}
        return jsonify({"simulator": sim.describe()})

    @app.route("/api/modbus/sim/stop", methods=["POST"])
    def api_modbus_sim_stop():
        sim = STATE["simulator"]
        if sim:
            try:
                sim.stop()
            except Exception:  # noqa: BLE001
                pass
        STATE["simulator"] = None
        return jsonify({"simulator": None})

    @app.route("/api/modbus/traffic")
    def api_modbus_traffic():
        """The last transactions as raw hex, newest last."""
        master = STATE["master"]
        if not master:
            return jsonify({"traffic": [], "connected": False})
        limit = max(1, min(200, _int(request.args, "limit", 60)))
        return jsonify({"traffic": master.recent_traffic(limit),
                        "connected": bool(STATE["connected"])})

    @app.route("/api/modbus/traffic/clear", methods=["POST"])
    def api_modbus_traffic_clear():
        master = STATE["master"]
        if master:
            master.clear_traffic()
        return jsonify({"ok": True})

    @app.route("/api/modbus/sim/status")
    def api_modbus_sim_status():
        sim = STATE["simulator"]
        return jsonify({"simulator": sim.describe() if sim else None,
                        "config": STATE["sim_config"]})

    @app.route("/api/modbus/sim/registers")
    def api_modbus_sim_registers():
        """Peek straight into the simulator image (no protocol round trip)."""
        sim = STATE["simulator"]
        if not sim:
            return jsonify({"error": "simulator not running"}), 409
        unit = _int(request.args, "unit", 1)
        start = max(0, _int(request.args, "start", 0))
        count = max(1, min(125, _int(request.args, "count", 20)))
        data = sim.units.get(unit)
        if not data:
            return jsonify({"error": f"unit {unit} not simulated"}), 404
        return jsonify({"unit": unit, "start": start,
                        "holding": data.holding[start:start + count],
                        "coils": data.coils[start:start + count],
                        "writes": sim.writes[-20:]})

    return app
