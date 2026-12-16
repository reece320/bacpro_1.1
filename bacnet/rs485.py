"""USB / RS-485 serial adapters: discovery, low-latency open and diagnostics.

MS/TP is unforgiving about timing.  A master must answer a Poll For Master,
and start using a token, within Tusage_delay (15 ms) of the frame that asked
it to.  The poller gives up after Tusage_timeout (20 ms in most devices).

Every common USB to RS-485 converter is an FTDI part -- the NOVUS USB-i485
included -- and an FTDI chip holds received bytes for up to its *latency
timer* before handing them to the PC.  The factory default is 16 ms.  With
16 ms of buffering plus the operating system's own scheduling, a Reply To
Poll For Master routinely arrives after the poller has moved on, and the
laptop is never admitted to the token ring.  Every BACnet MS/TP tool that
works over USB sets that timer to 1 ms.

This module:

* identifies the adapter behind each serial port (chip, vendor, NOVUS
  USB-i485, whether its latency timer can be tuned);
* opens a port the way MS/TP and Modbus RTU need it: 8 data bits, exclusive,
  no flow control, short read timeout, and -- on Linux -- the FTDI latency
  timer dropped to 1 ms automatically;
* reads the effective latency timer (Linux sysfs, Windows registry) so the
  UI can tell the operator exactly what to change when it cannot be fixed
  from here;
* turns the operating system's open errors into sentences an engineer on a
  plant-room floor can act on.
"""
from __future__ import annotations

import errno
import os
import re
import sys
import threading
from typing import Optional

# USB vendor / product IDs of the adapters met in the field.
FTDI_VID = 0x0403
FTDI_CHIPS = {
    0x6001: "FT232R",
    0x6010: "FT2232",
    0x6011: "FT4232",
    0x6014: "FT232H",
    0x6015: "FT-X",
}
OTHER_CHIPS = {
    (0x10C4, 0xEA60): "Silicon Labs CP210x",
    (0x10C4, 0xEA70): "Silicon Labs CP2105",
    (0x1A86, 0x7523): "WCH CH340",
    (0x1A86, 0x5523): "WCH CH341",
    (0x1A86, 0x55D3): "WCH CH343",
    (0x1A86, 0x55D4): "WCH CH9102",
    (0x067B, 0x2303): "Prolific PL2303",
}

FTDI_DEFAULT_LATENCY_MS = 16
GOOD_LATENCY_MS = 2          # at or below this, MS/TP timing is comfortable

MSTP_BAUD_RATES = (9600, 19200, 38400, 57600, 76800, 115200)
# Probe order for "auto": the speeds BMS trunks most often run at first.
MSTP_BAUD_RATES_PROBE = (38400, 76800, 19200, 9600, 115200, 57600)


class PortOpenError(Exception):
    """A serial port could not be opened; ``str()`` is the operator message."""

    def __init__(self, message: str, kind: str = "error"):
        super().__init__(message)
        self.kind = kind            # not-found | busy | permission | error


# ---------------------------------------------------------------------------
# Adapter identification
# ---------------------------------------------------------------------------
def _text(*values) -> str:
    return " ".join(str(v) for v in values if v).lower()


def is_novus(manufacturer=None, product=None, description=None) -> bool:
    """Is this a NOVUS USB-i485 (or another NOVUS USB converter)?"""
    text = _text(manufacturer, product, description)
    return "novus" in text or "i485" in text


def chip_name(vid, pid) -> Optional[str]:
    if vid == FTDI_VID:
        return "FTDI " + FTDI_CHIPS.get(pid, "USB UART")
    return OTHER_CHIPS.get((vid, pid))


def describe(info) -> dict:
    """Summarise one ``serial.tools.list_ports`` entry for the UI."""
    from .adapters import identify  # noqa: PLC0415

    vid = getattr(info, "vid", None)
    pid = getattr(info, "pid", None)
    manufacturer = getattr(info, "manufacturer", None) or ""
    product = getattr(info, "product", None) or ""
    description = getattr(info, "description", None) or ""
    device = getattr(info, "device", "") or ""
    ident = identify(vid, pid, manufacturer, product, description, device,
                     getattr(info, "serial_number", None))
    entry = {
        "device": device,
        "description": description if description and description != "n/a" else "",
        "hwid": getattr(info, "hwid", "") or "",
        "vid": vid,
        "pid": pid,
        "serial_number": getattr(info, "serial_number", None),
        "manufacturer": manufacturer,
        "product": product,
        **ident,
    }
    if entry["ftdi"]:
        latency, source = read_latency_ms(device)
        entry["latency_ms"] = latency
        entry["latency_source"] = source
    else:
        entry["latency_ms"] = None
        entry["latency_source"] = None
    entry["label"] = _label(entry)
    return entry


def _label(entry: dict) -> str:
    device = entry["device"]
    if entry.get("product") or entry.get("chip"):
        return f"{device} — {entry['adapter']}"
    if entry["description"]:
        return f"{device} — {entry['description']}"
    return device


def _rank(entry: dict) -> tuple:
    """Likely RS-485 converters first: NOVUS, FTDI, other USB, built-in."""
    if entry.get("product"):
        tier = 0
    elif entry["ftdi"]:
        tier = 1
    elif entry["usb"]:
        tier = 2
    else:
        tier = 3
    return (tier, entry["device"])


def list_ports() -> list[dict]:
    """Every serial port the OS reports, likely RS-485 converters first."""
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    entries = []
    for info in lp.comports():
        try:
            entries.append(describe(info))
        except Exception:  # noqa: BLE001 - one odd port must not hide the rest
            entries.append({"device": getattr(info, "device", ""), "description": "",
                            "hwid": "", "vid": None, "pid": None, "serial_number": None,
                            "manufacturer": "", "product": "", "chip": None,
                            "adapter": "Serial port", "usb": False, "novus": False,
                            "ftdi": False, "latency_adjustable": False,
                            "latency_ms": None, "latency_source": None,
                            "label": getattr(info, "device", "")})
    entries.sort(key=_rank)
    return entries


def port_info(device: str) -> Optional[dict]:
    """The ``list_ports`` entry for *device*, or None if the OS does not list it."""
    wanted = _canonical(device)
    for entry in list_ports():
        if _canonical(entry["device"]) == wanted:
            return entry
    return None


def find_port(serial_number=None, vid=None, pid=None, fallback=None) -> Optional[str]:
    """Locate an adapter again after it was unplugged and plugged back in.

    Linux may hand a re-plugged adapter a new name (ttyUSB0 -> ttyUSB1); the
    USB serial number does not change, so it is the reliable key.
    """
    if serial_number:
        for entry in list_ports():
            if entry.get("serial_number") == serial_number and \
                    (vid is None or entry.get("vid") == vid) and \
                    (pid is None or entry.get("pid") == pid):
                return entry["device"]
    if fallback:
        wanted = _canonical(fallback)
        for entry in list_ports():
            if _canonical(entry["device"]) == wanted:
                return entry["device"]
        if os.name != "nt" and os.path.exists(fallback):
            return fallback
    return None


def _canonical(device: str) -> str:
    device = str(device or "")
    if os.name == "nt":
        return device.upper().replace("\\\\.\\", "")
    try:
        return os.path.realpath(device)
    except OSError:
        return device


# ---------------------------------------------------------------------------
# FTDI latency timer
# ---------------------------------------------------------------------------
def _linux_sysfs_latency_path(device: str) -> Optional[str]:
    name = os.path.basename(os.path.realpath(device))
    path = f"/sys/bus/usb-serial/devices/{name}/latency_timer"
    return path if os.path.exists(path) else None


def read_latency_ms(device: str):
    """Return ``(milliseconds, source)``; ``(None, None)`` when unknown."""
    try:
        if sys.platform.startswith("linux"):
            path = _linux_sysfs_latency_path(device)
            if path:
                with open(path, "r", encoding="ascii") as handle:
                    return int(handle.read().strip()), "sysfs"
        elif os.name == "nt":
            value = _windows_ftdi_latency(device)
            if value is not None:
                return value, "registry"
    except Exception:  # noqa: BLE001 - diagnostics must never break an open
        pass
    return None, None


def _windows_ftdi_latency(device: str) -> Optional[int]:
    """Read ``LatencyTimer`` for the FTDI port named *device* (e.g. COM5).

    The FTDI VCP driver stores it per device under
    ``HKLM\\SYSTEM\\CurrentControlSet\\Enum\\FTDIBUS\\<id>\\<n>\\Device Parameters``
    next to ``PortName``.  Reading needs no administrator rights.
    """
    import winreg  # noqa: PLC0415 - Windows only

    wanted = str(device).upper().replace("\\\\.\\", "")
    root = r"SYSTEM\CurrentControlSet\Enum\FTDIBUS"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as base:
        index = 0
        while True:
            try:
                dev_id = winreg.EnumKey(base, index)
            except OSError:
                return None
            index += 1
            try:
                with winreg.OpenKey(base, dev_id) as dev_key:
                    sub = 0
                    while True:
                        try:
                            instance = winreg.EnumKey(dev_key, sub)
                        except OSError:
                            break
                        sub += 1
                        try:
                            with winreg.OpenKey(dev_key,
                                                instance + r"\Device Parameters") as params:
                                port = str(winreg.QueryValueEx(params, "PortName")[0]).upper()
                                if port != wanted:
                                    continue
                                return int(winreg.QueryValueEx(params, "LatencyTimer")[0])
                        except OSError:
                            continue
            except OSError:
                continue


def _try_low_latency(ser, device: str, ftdi: bool = True) -> list[str]:
    """Ask for a 1 ms FTDI latency timer; return what was done, for the log."""
    done = []
    if not sys.platform.startswith("linux"):
        return done
    # ASYNC_LOW_LATENCY is a user-settable serial flag; ftdi_sio maps it to a
    # 1 ms latency timer, and on other USB serial drivers it asks the tty
    # layer to hand bytes over at once.  No root needed.
    try:
        ser.set_low_latency_mode(True)
        done.append("ASYNC_LOW_LATENCY")
    except Exception:  # noqa: BLE001 - not every driver supports it
        pass
    if not ftdi:
        return done
    path = _linux_sysfs_latency_path(device)
    if path:
        try:
            with open(path, "w", encoding="ascii") as handle:
                handle.write("1")
            done.append("sysfs latency_timer=1")
        except OSError:
            pass            # root-only on most systems; the flag above suffices
    return done


def latency_advice(entry_or_latency, platform: Optional[str] = None) -> Optional[str]:
    """Operator instructions when an FTDI latency timer is still too long."""
    latency = entry_or_latency
    if isinstance(entry_or_latency, dict):
        latency = entry_or_latency.get("latency_ms")
    if latency is None or latency <= GOOD_LATENCY_MS:
        return None
    platform = platform or sys.platform
    if platform.startswith("win"):
        return (f"The USB adapter's latency timer is {latency} ms. MS/TP needs 1 ms or "
                "the laptop may never be admitted to the token ring. Fix: Device "
                "Manager → Ports (COM & LPT) → USB Serial Port → Properties "
                "→ Port Settings → Advanced → Latency Timer (msec) = 1, then "
                "OK and reconnect.")
    if platform.startswith("linux"):
        return (f"The USB adapter's latency timer is {latency} ms and could not be "
                "lowered automatically. Run: echo 1 | sudo tee "
                "/sys/bus/usb-serial/devices/ttyUSB0/latency_timer (use your port "
                "name), or add a udev rule: ACTION==\"add\", SUBSYSTEM==\"usb-serial\", "
                "DRIVER==\"ftdi_sio\", ATTR{latency_timer}=\"1\".")
    return (f"The USB adapter's latency timer is {latency} ms; set it to 1 ms in the "
            "FTDI driver settings for reliable MS/TP.")


# ---------------------------------------------------------------------------
# Opening a port
# ---------------------------------------------------------------------------
# Ports currently opened by bacpro, so MS/TP and Modbus RTU cannot fight over
# one adapter.  On Windows the OS refuses a second open anyway; on Linux and
# macOS it would succeed and both readers would steal each other's bytes.
_CLAIMS: dict[str, str] = {}
_CLAIMS_LOCK = threading.Lock()


def claim(device: str, owner: str) -> None:
    key = _canonical(device)
    with _CLAIMS_LOCK:
        holder = _CLAIMS.get(key)
        if holder and holder != owner:
            raise PortOpenError(
                f"{device} is already open in bacpro's {holder} connection. "
                f"Disconnect {holder} first: one RS-485 adapter can only run one "
                "protocol at a time.", kind="busy")
        _CLAIMS[key] = owner


def release(device: str, owner: str) -> None:
    key = _canonical(device)
    with _CLAIMS_LOCK:
        if _CLAIMS.get(key) == owner:
            _CLAIMS.pop(key, None)


def holder(device: str) -> Optional[str]:
    with _CLAIMS_LOCK:
        return _CLAIMS.get(_canonical(device))


def _winerror(exc: Exception) -> Optional[int]:
    """The Windows error number inside a pyserial exception, if any.

    pyserial wraps ``ctypes.WinError()`` in its message, e.g.
    ``could not open port 'COM5': OSError(22, 'The semaphore timeout period
    has expired.', None, 121)``.
    """
    code = getattr(exc, "winerror", None)
    if isinstance(code, int):
        return code
    match = re.search(r"Error\(\d+, '[^']*', None, (\d+)\)", str(exc))
    return int(match.group(1)) if match else None


# Windows errors a USB serial driver reports, and what each means on site.
_WINDOWS_DRIVER_ERRORS = {
    31: ("the converter's driver reports the device is not working (Device Manager "
         "shows a yellow mark). This is common with counterfeit Prolific and FTDI chips "
         "and old drivers: unplug it, plug it into another USB socket, and if it "
         "persists reinstall the driver or use another converter."),
    121: ("the converter stopped answering its driver (\"semaphore timeout\"). Unplug "
          "it for five seconds and plug it back in; avoid unpowered hubs and long USB "
          "extension leads."),
    1167: ("the converter is no longer connected. Plug it back in; bacpro reconnects "
           "automatically."),
    22: ("the converter's driver no longer recognises it -- it was unplugged or reset. "
         "Plug it back in; bacpro reconnects automatically."),
    995: ("the converter was unplugged or its driver restarted. Plug it back in; "
          "bacpro reconnects automatically."),
}


def explain_open_error(device: str, exc: Exception, baud: Optional[int] = None) -> PortOpenError:
    """Turn an OS / pyserial open failure into an actionable sentence."""
    text = str(exc)
    low = text.lower()
    code = getattr(exc, "errno", None)
    inner = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(inner, int) and code is None:
        code = inner
    win = _winerror(exc)

    if win == 87 or "cannot configure port" in low or "invalid baud" in low \
            or ("invalid argument" in low and "baud" in low):
        speed = f"{baud} baud" if baud else "these line settings"
        return PortOpenError(
            f"The driver for {device} refused {speed}. Some converters (older PL2303 and "
            "CH340 chips, some built-in ports) cannot generate every MS/TP or Modbus "
            "speed: choose another baud rate, or use an FTDI or Silicon Labs based "
            "converter.", kind="baud")
    if win in _WINDOWS_DRIVER_ERRORS and win not in (22, 995, 1167):
        return PortOpenError(f"{device}: {_WINDOWS_DRIVER_ERRORS[win]}", kind="driver")

    if (isinstance(exc, FileNotFoundError) or code == errno.ENOENT
            or "no such file" in low or "cannot find the file" in low
            or "filenotfounderror" in low):
        return PortOpenError(
            f"{device} was not found. Check the USB-i485 is plugged in, then refresh "
            "the port list (the port name can change when the adapter moves to "
            "another USB socket).", kind="not-found")
    if ("exclusively lock" in low or code in (errno.EBUSY, errno.EAGAIN)
            or "resource busy" in low or "being used by another" in low):
        return PortOpenError(
            f"{device} is in use by another program (a BMS tool, a terminal, or "
            "another bacpro window). Close it and connect again.", kind="busy")
    if isinstance(exc, PermissionError) or code == errno.EACCES or "access is denied" in low \
            or "permission denied" in low:
        if os.name == "nt" or win is not None:
            return PortOpenError(
                f"{device} is in use by another program, or was not released after "
                "the adapter was unplugged. Close any other serial tool; if none is "
                "open, unplug the converter, wait five seconds and plug it back in.",
                kind="busy")
        return PortOpenError(
            f"Permission denied opening {device}. Add your user to the serial group "
            "and log in again: sudo usermod -aG dialout $USER (Arch: uucp).",
            kind="permission")
    return PortOpenError(f"Could not open {device}: {text}")


def explain_io_error(device: str, exc: Exception, reconnects: bool = True) -> str:
    """A read / write failure on an open port, in words an engineer can act on.

    Unplugging a converter shows up very differently per platform: on Linux
    as ``[Errno 5] Input/output error`` or pyserial's "device reports
    readiness to read but returned no data", on Windows as
    ``ClearCommError failed (PermissionError(13, 'The device does not
    recognize the command.', None, 22))`` and friends.  *reconnects* says
    whether the caller reopens the port by itself once it is back.
    """
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    win = _winerror(exc)
    code = getattr(exc, "errno", None)
    if win in _WINDOWS_DRIVER_ERRORS:
        reason = _WINDOWS_DRIVER_ERRORS[win]
    elif "write timeout" in low or exc.__class__.__name__ == "SerialTimeoutException":
        reason = ("it would not accept data (write timeout), so its driver has stalled. "
                  "Unplug it for five seconds and plug it back in.")
    elif code in (errno.EIO, errno.ENXIO, errno.ENODEV, errno.EBADF) or \
            "returned no data" in low or "input/output error" in low or \
            "no such device" in low or "bad file descriptor" in low or \
            win in (5, 6) or "access is denied" in low:
        reason = ("it was unplugged or lost power (or another program took the port). "
                  "Plug it back in; bacpro reconnects automatically.")
    else:
        reason = f"{text}. Check the USB cable."
    if not reconnects:
        reason = reason.replace("; bacpro reconnects automatically.", ", then connect again.")
        reason = reason.replace("Plug it back in; bacpro reconnects automatically.",
                                "Plug it back in, then connect again.")
    return f"The RS-485 converter on {device} stopped responding: {reason}"


DIRECTIONS = ("auto", "rts", "rts-inverted")


class DirectionControl:
    """Drive the RS-485 transmitter for converters without automatic direction.

    Nearly every converter switches its driver on by itself while the PC
    sends (the NOVUS USB-i485, the Carrier USB Link and most others do).  A
    few -- bare transceiver boards, some industrial units with a DIP switch
    set to "RTS control" -- transmit only while RTS is asserted.  For those,
    bacpro asserts RTS for exactly the time the frame is on the wire.  Linux
    drivers that support it do this in the kernel; elsewhere bacpro toggles
    RTS itself, timed from the baud rate.
    """

    def __init__(self, mode: str = "auto"):
        mode = (mode or "auto").lower()
        if mode not in DIRECTIONS:
            raise PortOpenError(f"Direction control must be one of {', '.join(DIRECTIONS)}")
        self.mode = mode
        self.method = "converter" if mode == "auto" else "manual"
        self.tx_level = mode == "rts"

    @property
    def manual(self) -> bool:
        return self.method == "manual"

    def setup(self, ser) -> None:
        if self.mode == "auto":
            return
        if sys.platform.startswith("linux"):
            try:
                import serial.rs485  # noqa: PLC0415
                ser.rs485_mode = serial.rs485.RS485Settings(
                    rts_level_for_tx=self.tx_level, rts_level_for_rx=not self.tx_level)
                self.method = "kernel"
                return
            except Exception:  # noqa: BLE001 - USB serial drivers rarely support it
                try:
                    ser.rs485_mode = None
                except Exception:  # noqa: BLE001
                    pass
        self.method = "manual"
        try:
            ser.rts = not self.tx_level       # receive
        except Exception:  # noqa: BLE001
            pass

    def before_tx(self, ser) -> None:
        if self.manual:
            ser.rts = self.tx_level

    def after_tx(self, ser, on_wire_until: float, clock=None) -> None:
        if not self.manual:
            return
        import time as _time  # noqa: PLC0415
        clock = clock or _time.perf_counter
        if os.name != "nt":
            try:
                ser.flush()             # tcdrain: the driver's buffer is empty
            except Exception:  # noqa: BLE001
                pass
        wait = on_wire_until - clock()
        if wait > 0:
            _time.sleep(wait)
        ser.rts = not self.tx_level

    def describe(self) -> dict:
        return {"mode": self.mode, "method": self.method}


def open_port(device: str, baudrate: int, *, parity: str = "N", stopbits: int = 1,
              bytesize: int = 8, timeout: float = 0.004, write_timeout: float = 2.0,
              low_latency: bool = True, serial_factory=None, direction: str = "auto"):
    """Open *device* for RS-485 use.  Returns ``(serial, info)``.

    ``info`` carries the adapter identification, the effective latency timer
    and any warning the operator should see.  The returned serial object
    carries ``bacpro_direction``, the :class:`DirectionControl` the
    transports call around every write.  Raises :class:`PortOpenError`.
    """
    control = DirectionControl(direction)
    if not device:
        raise PortOpenError("Select a serial port first.", kind="not-found")
    if serial_factory is None:
        try:
            import serial  # noqa: PLC0415
        except ImportError as exc:
            raise PortOpenError("pyserial is not installed (pip install pyserial).") from exc
        serial_factory = serial.Serial

    try:
        ser = serial_factory()
        ser.port = device
        ser.baudrate = int(baudrate)
        ser.bytesize = int(bytesize)
        ser.parity = str(parity or "N").upper()[:1]
        ser.stopbits = int(stopbits) if float(stopbits).is_integer() else float(stopbits)
        ser.timeout = timeout
        ser.write_timeout = write_timeout
        ser.xonxoff = False
        ser.rtscts = False
        ser.dsrdtr = False
        if control.mode != "auto":
            # pyserial asserts RTS when it opens a port.  On an RTS-switched
            # converter that turns the transmitter on and jams the trunk
            # until the first frame; set the receive level before open().
            try:
                ser.rts = not control.tx_level
            except Exception:  # noqa: BLE001
                pass
        try:
            # flock() on POSIX; COM ports on Windows are always exclusive.
            ser.exclusive = True
        except (AttributeError, ValueError):
            pass
        ser.open()
    except PortOpenError:
        raise
    except ValueError as exc:
        if "baud" in str(exc).lower():
            raise explain_open_error(device, exc, baudrate) from exc
        raise PortOpenError(f"{device}: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - SerialException, OSError, ...
        raise explain_open_error(device, exc, baudrate) from exc

    try:
        control.setup(ser)
    except Exception:  # noqa: BLE001
        pass
    try:
        ser.bacpro_direction = control
    except Exception:  # noqa: BLE001
        pass

    entry = None
    try:
        entry = port_info(device)
    except Exception:  # noqa: BLE001
        entry = None
    ftdi = bool(entry and entry.get("ftdi"))

    usb = bool(entry and entry.get("usb"))
    actions = _try_low_latency(ser, device, ftdi) if (low_latency and (ftdi or usb)) else []
    latency, source = read_latency_ms(device) if ftdi else (None, None)
    if ftdi and latency is None and actions:
        latency, source = 1, "low-latency flag"

    try:
        ser.reset_input_buffer()
    except Exception:  # noqa: BLE001
        pass

    entry = entry or {}
    info = {
        "device": device,
        "adapter": entry.get("adapter") or "Serial port",
        "family": entry.get("family"),
        "product": entry.get("product"),
        "novus": bool(entry.get("novus")),
        "carrier_usb_l": bool(entry.get("carrier_usb_l")),
        "ftdi": ftdi,
        "chip": entry.get("chip"),
        "serial_number": entry.get("serial_number"),
        "vid": entry.get("vid"),
        "pid": entry.get("pid"),
        "typical_latency_ms": entry.get("typical_latency_ms"),
        "default_baud": entry.get("default_baud"),
        "probe_order": entry.get("probe_order"),
        "notes": list(entry.get("notes") or []),
        "latency_ms": latency,
        "latency_source": source,
        "latency_actions": actions,
        "direction": control.describe(),
        "warnings": list(entry.get("problems") or []),
    }
    advice = latency_advice(latency) if ftdi else None
    if advice:
        info["warnings"].append(advice)
    if control.mode != "auto" and control.method == "manual":
        info["notes"].append(
            "RTS direction control is timed by bacpro from the baud rate. If replies are "
            "garbled at high speed, set the converter to automatic direction control.")
    return ser, info


def effective_latency(info: Optional[dict]) -> float:
    """Seconds of receive buffering to budget for on this adapter."""
    if not info:
        return FTDI_DEFAULT_LATENCY_MS / 1000.0
    latency = info.get("latency_ms")
    if latency is None:
        # Unknown: an FTDI part is assumed to be at its 16 ms default; other
        # chips buffer for their family's typical few milliseconds.
        if info.get("ftdi"):
            return FTDI_DEFAULT_LATENCY_MS / 1000.0
        typical = info.get("typical_latency_ms")
        if typical is not None:
            return float(typical) / 1000.0
        return 0.004 if info.get("vid") is not None else 0.001
    return max(0.0, float(latency)) / 1000.0


# ---------------------------------------------------------------------------
# Scheduling hints for the MS/TP thread
# ---------------------------------------------------------------------------
class RealtimeHints:
    """Tighten the OS scheduler while an MS/TP link is open.

    * Windows: 1 ms system timer resolution (``timeBeginPeriod``) and a
      higher priority for the MS/TP thread, so a 20 ms protocol window is not
      lost to a 15.6 ms scheduler tick.
    * Everywhere: a 1 ms GIL switch interval, so the web server's threads
      cannot hold the interpreter for 5 ms while a token is waiting.
    """

    def __init__(self):
        self._previous_switch = None
        self._timer = False

    def enter(self):
        try:
            self._previous_switch = sys.getswitchinterval()
            sys.setswitchinterval(min(self._previous_switch, 0.001))
        except Exception:  # noqa: BLE001
            self._previous_switch = None
        if os.name == "nt":
            try:
                import ctypes  # noqa: PLC0415
                ctypes.windll.winmm.timeBeginPeriod(1)
                self._timer = True
                kernel32 = ctypes.windll.kernel32
                kernel32.SetThreadPriority(kernel32.GetCurrentThread(), 2)  # HIGHEST
            except Exception:  # noqa: BLE001
                pass
        return self

    def exit(self):
        if self._previous_switch is not None:
            try:
                sys.setswitchinterval(self._previous_switch)
            except Exception:  # noqa: BLE001
                pass
            self._previous_switch = None
        if self._timer:
            try:
                import ctypes  # noqa: PLC0415
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:  # noqa: BLE001
                pass
            self._timer = False
