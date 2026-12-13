"""Adapter self-test: is this USB to RS-485 converter working, and if not, why?

``diagnose()`` runs the checks an engineer would do by hand, in order, and
stops guessing as early as the evidence allows:

1. **Identified** -- which converter this is (NOVUS USB-i485, Carrier / ALC
   USB Link, FTDI, CP210x, CH34x, PL2303, ...), from its USB IDs.
2. **Driver** -- the operating system has a working driver and a serial port
   for it.  A converter with a missing or failed driver never appears as a
   port, so the USB bus itself is checked for those.
3. **Opens** -- the port can be opened (not missing, not busy, permitted).
4. **Baud rates** -- the driver accepts every MS/TP speed.
5. **Latency** -- receive buffering is short enough for MS/TP's 20 ms windows.
6. **Line** -- bacpro *listens* (it never transmits into a live trunk here)
   and reports what it hears: valid MS/TP frames and at which speed, bytes
   that do not decode (wrong speed, swapped wires, an unbiased line, or a
   network that is not MS/TP such as ALC's ARC156), or silence.
7. **Transmit** -- only on a silent line: a few idle-line octets are sent and
   the converter's echo, if it has one, is checked.  Octets that are not a
   frame preamble cannot disturb any MS/TP station.
8. **Token ring** -- when bacpro is already connected on this port, the live
   link is the final proof: other stations passing bacpro the token means
   transmit and receive both work end to end.

Each check is ``pass``, ``warn``, ``fail``, ``info`` or ``skip``, with the
reason and, where there is one, the fix.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from . import adapters, rs485
from .mstp import FrameReceiver, probe_baud

TX_TEST = b"\xff\xff\xff\xff"      # idle-line octets: never a 0x55 preamble
ARC156_HINT = ("If this is an Automated Logic ARC156 network, it runs ARCNET, which no "
               "USB-RS485 serial converter can read: connect to a controller's Local "
               "Access port with the USB Link, to an MS/TP network, or use BACnet/IP "
               "through the router.")


def _check(cid: str, title: str, status: str, detail: str, fix: Optional[str] = None,
           **extra) -> dict:
    record = {"id": cid, "title": title, "status": status, "detail": detail, "fix": fix}
    record.update(extra)
    return record


def _listen(ser, baud: int, seconds: float, clock: Callable) -> dict:
    """Listen at one speed without transmitting; summarise what was heard."""
    try:
        ser.baudrate = baud
        ser.reset_input_buffer()
    except Exception as exc:  # noqa: BLE001
        return {"baud": baud, "error": str(exc)}
    rx = FrameReceiver()
    frames = invalid = 0
    sources: set = set()
    masters: set = set()
    deadline = clock() + seconds
    while clock() < deadline:
        try:
            waiting = ser.in_waiting
            chunk = ser.read(waiting or 1)
        except Exception as exc:  # noqa: BLE001
            return {"baud": baud, "error": str(exc)}
        for kind, value in rx.feed(chunk or b"", clock()):
            if kind == "frame":
                frames += 1
                sources.add(value.src)
                if value.frame_type in (0, 1, 2):
                    masters.add(value.src)
            else:
                invalid += 1
    return {"baud": baud, "octets": rx.octets, "frames": frames, "invalid": invalid,
            "noise": rx.noise, "stations": sorted(sources), "masters": sorted(masters)}


def _silent_line_hints(entry: dict) -> list[str]:
    hints = ["no controller is powered or connected", "a broken or unconnected wire"]
    if entry.get("carrier_usb_l") or entry.get("family") == "cp210x":
        hints.append("the controller's Local Access port is disabled (some ALC controllers "
                     "disable it while their MS/TP port is connected; unplug MS/TP and cycle "
                     "power)")
        hints.append("a controller that waits to be polled: Connect anyway and bacpro will "
                     "poll it as sole master")
    else:
        hints.append("a trunk with no master running (Connect anyway: bacpro becomes sole "
                     "master and polls the controllers)")
    return hints


def diagnose(device: str, baud="auto", *, listen: float = 1.5, dwell: float = 0.6,
             transmit: bool = True, opener: Optional[Callable] = None,
             transport=None, entry: Optional[dict] = None,
             problems: Optional[list] = None, holder: Optional[str] = None,
             direction: str = "auto", clock: Optional[Callable] = None) -> dict:
    """Run the adapter checks on *device*; see the module docstring."""
    clock = clock or time.perf_counter
    opener = opener or rs485.open_port
    checks: list[dict] = []
    started = clock()

    # 1. identity ------------------------------------------------------------
    if entry is None:
        try:
            entry = rs485.port_info(device)
        except Exception:  # noqa: BLE001
            entry = None
    if problems is None:
        problems = adapters.driver_problems()
    if entry is None and transport is None:
        detail = f"{device} is not among the serial ports the operating system reports."
        fix = "Plug the converter in (try another USB socket) and press refresh."
        if problems:
            first = problems[0]
            detail += " " + first["message"]
            fix = first["fix"]
        checks.append(_check("identify", "Converter identified", "fail", detail, fix,
                             problems=problems))
        return _verdict(device, None, checks, started, clock)
    entry = dict(entry or (transport.adapter if transport is not None else {}))
    if transport is not None and not entry.get("adapter"):
        entry.update(transport.adapter or {})
    name = entry.get("adapter") or "Serial port"
    ids = ""
    if entry.get("vid") is not None:
        ids = f" (USB {entry['vid']:04X}:{entry['pid'] or 0:04X}"
        ids += f", serial {entry['serial_number']})" if entry.get("serial_number") else ")"
    detail = f"{name}{ids} on {device}."
    if entry.get("chip") and entry.get("chip") not in name:
        detail += f" Chip: {entry['chip']}."
    status = "pass" if entry.get("usb") or entry.get("vid") is not None else "info"
    if status == "info":
        detail += " A built-in serial port: it needs an external RS-485 converter."
    checks.append(_check("identify", "Converter identified", status, detail,
                         notes=list(entry.get("notes") or [])))

    # 2. driver ------------------------------------------------------------------
    if entry.get("problems"):
        checks.append(_check("driver", "Driver", "fail", entry["problems"][0],
                             entry["problems"][0]))
        return _verdict(device, entry, checks, started, clock)
    driver = entry.get("linux_driver") if __import__("sys").platform.startswith("linux") \
        else None
    checks.append(_check("driver", "Driver", "pass",
                         "The driver is loaded and the operating system created the port"
                         + (f" ({driver})." if driver else ".")))

    # live link: bacpro already owns this port ------------------------------------
    if transport is not None:
        return _live(device, entry, transport, checks, started, clock)

    # 3. open ----------------------------------------------------------------------
    if holder:
        checks.append(_check("open", "Port opens", "fail",
                             f"{device} is open in bacpro's {holder} connection.",
                             f"Disconnect {holder} first, or test the converter from there."))
        return _verdict(device, entry, checks, started, clock)
    first_baud = 38400
    if str(baud).lower() != "auto":
        first_baud = int(baud)
    try:
        ser, info = opener(device, first_baud, direction=direction)
    except rs485.PortOpenError as exc:
        checks.append(_check("open", "Port opens", "fail", str(exc), None, kind=exc.kind))
        return _verdict(device, entry, checks, started, clock)
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("open", "Port opens", "fail", f"Could not open {device}: {exc}"))
        return _verdict(device, entry, checks, started, clock)
    entry.update({k: v for k, v in (info or {}).items() if v is not None and k != "notes"})
    checks.append(_check("open", "Port opens", "pass",
                         f"{device} opened 8N1, exclusive, no flow control."))
    try:
        # 4. baud rates -----------------------------------------------------------
        refused = []
        for rate in rs485.MSTP_BAUD_RATES:
            try:
                ser.baudrate = rate
            except Exception:  # noqa: BLE001
                refused.append(rate)
        if refused:
            usable = [r for r in rs485.MSTP_BAUD_RATES if r not in refused]
            checks.append(_check(
                "baud", "MS/TP baud rates", "fail" if not usable else "warn",
                f"The driver refused {', '.join(map(str, refused))} baud.",
                "Use a converter whose chip supports every MS/TP speed (FTDI or Silicon "
                "Labs CP210x)."))
        else:
            checks.append(_check("baud", "MS/TP baud rates", "pass",
                                 "9600, 19200, 38400, 57600, 76800 and 115200 accepted."))

        # 5. latency ----------------------------------------------------------------
        checks.append(_latency_check(entry))

        # 6. line -------------------------------------------------------------------
        if str(baud).lower() == "auto":
            order = entry.get("probe_order") or rs485.MSTP_BAUD_RATES_PROBE
            probe = probe_baud(ser, candidates=order, dwell=dwell, clock=clock)
            results = probe["results"]
            best = next((r for r in results if r.get("baud") == probe["baud"]), None)
        else:
            results = [_listen(ser, int(baud), listen, clock)]
            best = results[0] if results[0].get("frames", 0) >= 2 else None
        heard = sum(r.get("octets", 0) for r in results)
        line = _line_check(entry, results, best, heard, str(baud).lower() == "auto")
        checks.append(line)

        # 7. transmit -------------------------------------------------------------------
        if not transmit:
            checks.append(_check("transmit", "Transmit", "skip", "Transmit test not requested."))
        elif heard:
            checks.append(_check(
                "transmit", "Transmit", "skip",
                "Skipped: the line is live, and bacpro only transmits on a live trunk after "
                "it has been admitted to the token ring. Connect to confirm transmission."))
        else:
            checks.append(_transmit_check(ser, entry, clock))
    finally:
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass
    return _verdict(device, entry, checks, started, clock)


def _latency_check(entry: dict) -> dict:
    latency = entry.get("latency_ms")
    if entry.get("ftdi"):
        if latency is None:
            return _check("latency", "Latency timer", "warn",
                          "The FTDI latency timer could not be read; it may still be at the "
                          "16 ms default.", rs485.latency_advice(16))
        if latency > rs485.GOOD_LATENCY_MS:
            return _check("latency", "Latency timer", "warn",
                          f"The FTDI latency timer is {latency} ms; MS/TP needs about 1 ms.",
                          rs485.latency_advice(latency))
        return _check("latency", "Latency timer", "pass",
                      f"FTDI latency timer {latency} ms"
                      + (f" ({entry.get('latency_source')})." if entry.get("latency_source")
                         else "."))
    typical = entry.get("typical_latency_ms")
    if typical is None:
        return _check("latency", "Latency timer", "info", "Receive buffering unknown.")
    status = "pass" if typical <= 4 else "warn"
    return _check("latency", "Latency timer", status,
                  f"{entry.get('chip') or 'This chip'} has no adjustable latency timer; it "
                  f"buffers about {typical} ms, which bacpro allows for.")


def _line_check(entry: dict, results: list, best: Optional[dict], heard: int,
                auto: bool) -> dict:
    errors = [r for r in results if r.get("error")]
    if errors and not heard:
        return _check("line", "RS-485 line", "fail",
                      f"Reading the port failed: {errors[0]['error']}",
                      "Unplug and replug the converter; if it repeats, the converter or its "
                      "driver is faulty.", results=results)
    if best:
        stations = best.get("stations") or []
        bad = best.get("invalid", 0)
        detail = (f"Valid MS/TP traffic at {best['baud']} baud: {best['frames']} frames from "
                  f"MAC {', '.join(map(str, stations))}.")
        if bad and bad > 0.05 * max(1, best["frames"]):
            return _check("line", "RS-485 line", "warn",
                          detail + f" {bad} corrupted frames were heard too.",
                          "Check termination (120 Ω at the two ends only), bias, shield "
                          "and the reference wire.", results=results, baud=best["baud"],
                          stations=stations)
        return _check("line", "RS-485 line", "pass", detail, results=results,
                      baud=best["baud"], stations=stations)
    if heard:
        speeds = "any MS/TP speed" if auto else f"{results[0].get('baud')} baud"
        detail = (f"{heard} bytes arrived but none decoded as an MS/TP frame at {speeds}.")
        fix = ("Swap the two data wires (D+/D−, A/B); check the line is biased; "
               + ("use Auto-detect to find the speed; " if not auto else "")
               + ARC156_HINT)
        return _check("line", "RS-485 line", "fail", detail, fix, results=results)
    hints = _silent_line_hints(entry)
    return _check("line", "RS-485 line", "warn",
                  "Nothing was heard on the line. The converter may be fine; possible causes: "
                  + "; ".join(hints) + ".",
                  "Check the wiring and that the controllers are powered, then test again.",
                  results=results)


def _transmit_check(ser, entry: dict, clock: Callable) -> dict:
    try:
        ser.baudrate = entry.get("default_baud") or 38400
        ser.reset_input_buffer()
    except Exception:  # noqa: BLE001
        pass
    control = getattr(ser, "bacpro_direction", None)
    began = clock()
    try:
        if control is not None:
            control.before_tx(ser)
        ser.write(TX_TEST)
        if control is not None and control.manual:
            control.after_tx(ser, clock() + 0.002, clock)
    except Exception as exc:  # noqa: BLE001
        return _check("transmit", "Transmit", "fail",
                      f"The driver accepted the port but writing to it failed ({exc}).",
                      "Replug the converter; if it repeats, the converter is faulty.")
    write_ms = (clock() - began) * 1000
    echo = b""
    deadline = clock() + 0.12
    while clock() < deadline and len(echo) < len(TX_TEST):
        try:
            echo += ser.read(len(TX_TEST) - len(echo)) or b""
        except Exception:  # noqa: BLE001
            break
    if echo == TX_TEST:
        return _check("transmit", "Transmit", "pass",
                      f"Sent {len(TX_TEST)} idle-line octets and the converter heard them "
                      "back: the transmit path works up to the RS-485 line.", echo=True,
                      write_ms=round(write_ms, 1))
    if echo:
        return _check("transmit", "Transmit", "warn",
                      "The converter's own transmission came back corrupted: a short, a "
                      "missing bias, or another driver fighting on the line.",
                      "Check the wiring for shorts and that only one end is terminated.",
                      echo=False, write_ms=round(write_ms, 1))
    return _check("transmit", "Transmit", "info",
                  f"Sent {len(TX_TEST)} idle-line octets (write completed in "
                  f"{write_ms:.0f} ms). No echo, which is normal for converters that switch "
                  "their receiver off while sending; a device answering bacpro is the "
                  "final proof (Connect).", echo=False, write_ms=round(write_ms, 1))


def _live(device: str, entry: dict, transport, checks: list, started: float,
          clock: Callable) -> dict:
    st = transport.status()
    checks.append(_check("open", "Port opens", "pass",
                         f"{device} is open in bacpro's MS/TP connection."))
    checks.append(_latency_check({**entry, **(transport.adapter or {})}))
    stats = st.get("stats") or {}
    if st.get("link") != "up":
        checks.append(_check("line", "RS-485 line", "fail", st.get("error") or "Link down.",
                             "Check the USB cable; bacpro reconnects by itself."))
    elif stats.get("frames_received"):
        frames = stats["frames_received"]
        errors = stats.get("crc_errors", 0) + stats.get("frame_aborts", 0)
        status = "warn" if frames > 50 and errors > 0.05 * frames else "pass"
        checks.append(_check(
            "line", "RS-485 line", status,
            f"{frames} valid frames at {st.get('baud')} baud, {errors} corrupted.",
            None if status == "pass" else "Check termination, bias, shield and reference."))
    else:
        checks.append(_line_check(entry, [{"baud": st.get("baud")}], None,
                                  st.get("octets_heard") or 0, False))
    if st.get("in_ring"):
        checks.append(_check(
            "link", "Token ring", "pass",
            ("bacpro is the sole master and is transmitting." if st.get("sole_master") else
             f"Admitted to the token ring with {len(st.get('masters') or [])} other "
             "master(s): transmit and receive confirmed by other stations.")))
    else:
        status = "fail" if st.get("conflict") or st.get("state") == "garbled-line" else "warn"
        checks.append(_check("link", "Token ring", status,
                             st.get("join_hint") or "Not admitted to the token ring yet."))
    for warning in st.get("warnings") or []:
        if not any(warning in (c.get("detail") or "") for c in checks):
            checks.append(_check("warning", "Warning", "warn", warning))
    return _verdict(device, entry, checks, started, clock)


def _verdict(device: str, entry: Optional[dict], checks: list, started: float,
             clock: Callable) -> dict:
    statuses = [c["status"] for c in checks]
    verdict = "fail" if "fail" in statuses else "warn" if "warn" in statuses else "pass"
    name = (entry or {}).get("adapter") or "The converter"
    failing = next((c for c in checks if c["status"] == verdict), None)
    by_id = {c["id"]: c for c in checks}
    if verdict == "pass":
        line = next((by_id[k] for k in ("link", "line") if k in by_id
                     and by_id[k]["status"] == "pass"), None)
        summary = f"{name} on {device} is working." + (f" {line['detail']}" if line else "")
    elif (verdict == "warn" and by_id.get("transmit", {}).get("status") == "pass"
          and by_id.get("line", {}).get("status") == "warn"
          and [c for c in checks if c["status"] == "warn"] == [by_id["line"]]):
        summary = (f"{name} on {device} works: it transmitted and heard its own signal. "
                   "But nothing was heard from any controller -- check the wiring and that "
                   "the controllers are powered.")
    else:
        summary = f"{name} on {device}: {failing['detail']}" if failing else name
    return {
        "device": device,
        "adapter": entry.get("adapter") if entry else None,
        "identity": {k: (entry or {}).get(k) for k in (
            "adapter", "chip", "family", "product", "vid", "pid", "serial_number",
            "latency_ms", "default_baud")} if entry else None,
        "verdict": verdict,
        "summary": summary,
        "fix": failing.get("fix") if failing and verdict != "pass" else None,
        "checks": checks,
        "elapsed_s": round(clock() - started, 2),
    }
