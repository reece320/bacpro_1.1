"""Which USB to RS-485 converter is this, and is its driver working?

Every converter met on a BMS job is a USB UART chip behind an RS-485
transceiver.  The chip decides almost everything that matters to bacpro:

* the driver the operating system needs (and whether it ships one);
* how long the chip holds received bytes before the PC sees them -- MS/TP
  gives a station 20 ms to answer, so a chip that buffers for 16 ms (an FTDI
  part at its default latency timer) is the classic reason a laptop never
  joins a token ring;
* which baud rates it can really generate.

On top of the chip sit a few products with a profile of their own: the
NOVUS USB-i485 (FTDI), and the Carrier / Automated Logic USB Link "USB-L"
(Silicon Labs CP210x), whose usual job is the 115.2 kbps Local Access port of
an ALC or Carrier controller.

:func:`identify` classifies one port.  :func:`driver_problems` looks past the
serial-port list at the USB bus itself, because a converter whose driver is
missing or failed never shows up as a serial port at all -- which is exactly
when an operator needs to be told why.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Optional

# ---------------------------------------------------------------------------
# Chip families
# ---------------------------------------------------------------------------
# typical_latency_ms: receive buffering to budget for when it cannot be read.
FAMILIES = {
    "ftdi": {
        "chip": "FTDI", "linux_driver": "ftdi_sio", "typical_latency_ms": 16,
        "latency_adjustable": True,
        "windows_driver": "the FTDI VCP driver (Windows Update, or ftdichip.com)",
        "mac_driver": "built in (AppleUSBFTDI)",
    },
    "cp210x": {
        "chip": "Silicon Labs CP210x", "linux_driver": "cp210x", "typical_latency_ms": 2,
        "latency_adjustable": False,
        "windows_driver": "the Silicon Labs CP210x VCP driver (installed with Carrier i-Vu / "
                          "ALC WebCTRL, by Windows Update, or from silabs.com)",
        "mac_driver": "built in on macOS 10.15 and later",
    },
    "ch34x": {
        "chip": "WCH CH34x", "linux_driver": "ch341", "typical_latency_ms": 4,
        "latency_adjustable": False,
        "windows_driver": "the WCH CH341SER driver (Windows Update, or wch-ic.com)",
        "mac_driver": "built in on macOS 11 and later",
    },
    "pl2303": {
        "chip": "Prolific PL2303", "linux_driver": "pl2303", "typical_latency_ms": 2,
        "latency_adjustable": False,
        "windows_driver": "the Prolific PL2303 driver (Windows Update, or prolific.com.tw)",
        "mac_driver": "the Prolific macOS driver",
    },
    "exar": {
        "chip": "MaxLinear / Exar XR21V14xx", "linux_driver": "xr_serial",
        "typical_latency_ms": 1, "latency_adjustable": False,
        "windows_driver": "the MaxLinear XR21V14xx driver", "mac_driver": "the MaxLinear driver",
    },
    "moxa": {
        "chip": "Moxa UPort", "linux_driver": "mxuport", "typical_latency_ms": 2,
        "latency_adjustable": False,
        "windows_driver": "the Moxa UPort driver (moxa.com)", "mac_driver": "the Moxa driver",
    },
    "cdc-acm": {
        "chip": "USB CDC serial", "linux_driver": "cdc_acm", "typical_latency_ms": 1,
        "latency_adjustable": False,
        "windows_driver": "built in (usbser.sys)", "mac_driver": "built in",
    },
    "builtin": {
        "chip": None, "linux_driver": None, "typical_latency_ms": 0,
        "latency_adjustable": False, "windows_driver": "built in", "mac_driver": "built in",
    },
}

FTDI_VID = 0x0403
# Vendors that ship FTDI silicon under their own vendor ID.
FTDI_OEM_VIDS = {
    0x0856: "B&B Electronics / Advantech",
    0x0C52: "Sealevel",
    0x1B91: "Elsner",
}
FTDI_PIDS = {
    0x6001: "FT232R", 0x6010: "FT2232", 0x6011: "FT4232", 0x6014: "FT232H",
    0x6015: "FT-X (FT230X / FT231X)", 0x6048: "FT4232HA",
}
CHIP_IDS = {
    (0x10C4, 0xEA60): ("cp210x", "CP2102 / CP2104"),
    (0x10C4, 0xEA63): ("cp210x", "CP210x"),
    (0x10C4, 0xEA70): ("cp210x", "CP2105"),
    (0x10C4, 0xEA71): ("cp210x", "CP2108"),
    (0x10C4, 0xEA7A): ("cp210x", "CP2102N"),
    (0x1A86, 0x7523): ("ch34x", "CH340"),
    (0x1A86, 0x7522): ("ch34x", "CH340K"),
    (0x1A86, 0x5523): ("ch34x", "CH341"),
    (0x1A86, 0x55D2): ("ch34x", "CH342"),
    (0x1A86, 0x55D3): ("ch34x", "CH343"),
    (0x1A86, 0x55D4): ("ch34x", "CH9102"),
    (0x1A86, 0x55D5): ("ch34x", "CH9101"),
    (0x067B, 0x2303): ("pl2303", "PL2303"),
    (0x067B, 0x23A3): ("pl2303", "PL2303GC"),
    (0x067B, 0x23B3): ("pl2303", "PL2303GB"),
    (0x067B, 0x23C3): ("pl2303", "PL2303GT"),
    (0x067B, 0x23D3): ("pl2303", "PL2303GL"),
    (0x0557, 0x2008): ("pl2303", "PL2303 (ATEN UC232A)"),
    (0x04E2, 0x1410): ("exar", "XR21V1410"),
    (0x04E2, 0x1411): ("exar", "XR21B1411"),
    (0x04E2, 0x1412): ("exar", "XR21V1412"),
    (0x04E2, 0x1414): ("exar", "XR21V1414"),
    (0x04D8, 0x00DF): ("cdc-acm", "Microchip MCP2200"),
}
VENDOR_FAMILIES = {0x10C4: "cp210x", 0x1A86: "ch34x", 0x067B: "pl2303", 0x04E2: "exar",
                   0x110A: "moxa"}
CONVERTER_VIDS = {FTDI_VID, *FTDI_OEM_VIDS, *VENDOR_FAMILIES}

# ---------------------------------------------------------------------------
# Products with a profile of their own
# ---------------------------------------------------------------------------
_NOVUS = re.compile(r"novus|\bi485\b|usb-i485", re.I)
_CARRIER_USB_L = re.compile(
    r"usb[\s_-]?link|\busb-l\b|automated\s*logic|\balc\b|carrier|\bi-vu\b", re.I)

PRODUCTS = {
    "novus-usb-i485": {
        "name": "NOVUS USB-i485",
        "notes": ["Automatic direction control in 2-wire mode: no RTS setting needed."],
    },
    "carrier-usb-l": {
        "name": "Carrier / ALC USB Link (USB-L)",
        "default_baud": 115200,
        "notes": [
            "The USB Link is made for the 115.2 kbps Local Access port of Automated Logic "
            "and Carrier controllers; bacpro tries 115200 baud first.",
            "Carrier warns that reversed polarity on a laptop earthed through its charger "
            "can damage the USB Link and the controller: run on battery or use a USB "
            "isolator if unsure of the wiring.",
        ],
    },
}


def _text(*values) -> str:
    return " ".join(str(v) for v in values if v and str(v).lower() != "n/a")


def identify(vid=None, pid=None, manufacturer=None, product=None, description=None,
             device: str = "", serial_number=None) -> dict:
    """Classify one serial port.  Pure: no I/O, so it is cheap and testable."""
    text = _text(manufacturer, product, description)
    family = None
    chip = None
    oem = None
    if vid == FTDI_VID or vid in FTDI_OEM_VIDS:
        family = "ftdi"
        chip = "FTDI " + FTDI_PIDS.get(pid, "USB UART")
        oem = FTDI_OEM_VIDS.get(vid)
    elif (vid, pid) in CHIP_IDS:
        family, model = CHIP_IDS[(vid, pid)]
        vendor = {"cp210x": "Silicon Labs", "ch34x": "WCH", "pl2303": "Prolific",
                  "exar": "MaxLinear"}.get(family)
        chip = f"{vendor} {model}" if vendor else model
    elif vid in VENDOR_FAMILIES:
        family = VENDOR_FAMILIES[vid]
        chip = FAMILIES[family]["chip"]
    elif vid is not None:
        name = os.path.basename(device or "")
        family = "cdc-acm" if ("ACM" in name or "usbmodem" in name
                               or "usb serial device" in text.lower()) else None
        chip = FAMILIES["cdc-acm"]["chip"] if family else None
    else:
        family = "builtin"

    product_id = None
    if _NOVUS.search(text):
        product_id = "novus-usb-i485"
    elif _CARRIER_USB_L.search(text):
        product_id = "carrier-usb-l"

    info = FAMILIES.get(family or "", {})
    notes = list(PRODUCTS.get(product_id, {}).get("notes", []))
    problems = []
    if family == "ftdi" and pid == 0x0000:
        problems.append(
            "This FTDI chip reports product ID 0000: it is a counterfeit FT232R that an FTDI "
            "driver update has disabled. Replace the converter (or restore PID 6001 with "
            "FTDI's FT_PROG utility).")
    if family == "cp210x" and product_id is None:
        notes.append("Silicon Labs CP210x is the chip inside the Carrier / ALC USB Link "
                     "(USB-L); for an ALC Local Access port use 115200 baud.")
    if family == "pl2303":
        notes.append("Older PL2303 chips round non-standard speeds such as 76800 to a "
                     "standard rate; if 76800 will not decode, use another converter.")
    if family == "ch34x":
        notes.append("CH34x converters buffer received bytes for a few milliseconds; "
                     "fine for MS/TP up to 76800, marginal on busy 115200 trunks.")
    if family == "moxa":
        notes.append("Set the Moxa port to RS-485 2-wire in the Moxa driver's port settings.")

    if product_id:
        adapter = PRODUCTS[product_id]["name"]
    elif oem:
        adapter = f"{oem} ({chip})"
    elif chip:
        adapter = chip
    elif vid is not None:
        adapter = "USB serial"
    else:
        adapter = "Built-in serial port"

    probe = None
    default_baud = PRODUCTS.get(product_id, {}).get("default_baud")
    if default_baud or family == "cp210x":
        first = default_baud or 115200
        probe = (first,) + tuple(b for b in (38400, 76800, 19200, 9600, 115200, 57600)
                                 if b != first)
    return {
        "family": family,
        "chip": chip,
        "product": product_id,
        "adapter": adapter,
        "usb": vid is not None,
        "novus": product_id == "novus-usb-i485",
        "carrier_usb_l": product_id == "carrier-usb-l",
        "ftdi": family == "ftdi",
        "latency_adjustable": bool(info.get("latency_adjustable")),
        "typical_latency_ms": info.get("typical_latency_ms"),
        "linux_driver": info.get("linux_driver"),
        "windows_driver": info.get("windows_driver"),
        "default_baud": default_baud,
        "probe_order": probe,
        "notes": notes,
        "problems": problems,
    }


# ---------------------------------------------------------------------------
# Converters the OS sees on USB but that have no working serial port
# ---------------------------------------------------------------------------
WINDOWS_CODES = {
    1: "is not configured correctly",
    3: "has a damaged driver or too little memory",
    10: "cannot start",
    18: "needs its driver reinstalled",
    19: "has a damaged registry entry",
    22: "is disabled in Device Manager",
    24: "is not present or not working",
    28: "has no driver installed",
    31: "has a driver Windows cannot load",
    37: "has a driver that failed to initialise",
    39: "has a missing or corrupted driver",
    43: "was stopped after it reported a problem (USB fault or power)",
    48: "has a driver that Windows blocks",
    52: "has an unsigned driver",
}


def _vid_pid_from_id(pnp_id: str):
    # USB\VID_0403&PID_6001\A50285BI, and the FTDI driver's own COM port
    # node FTDIBUS\VID_0403+PID_6001+A50285BIA\0000.
    match = re.search(r"VID_([0-9A-F]{4})[&+]PID_([0-9A-F]{4})", pnp_id or "", re.I)
    if not match:
        return None, None
    return int(match.group(1), 16), int(match.group(2), 16)


def _family_driver_hint(family: Optional[str]) -> str:
    info = FAMILIES.get(family or "", {})
    return info.get("windows_driver") or "the converter manufacturer's driver"


# Drivers that take a converter over for direct USB access: the chip then has
# no COM port at all (Zadig is the usual way this happens).
_RAW_USB_SERVICES = {"winusb": "WinUSB", "libusbk": "libusbK", "libusb0": "libusb-win32",
                     "ftd2xx": "FTDI D2XX"}


def parse_windows_pnp(entries: list) -> list[dict]:
    """Problems among ``Win32_PnPEntity`` records (as PowerShell's JSON gives them)."""
    problems = []
    reported = set()
    groups: dict = {}
    for entry in entries or []:
        pnp_id = str(entry.get("PNPDeviceID") or entry.get("DeviceID") or "")
        if not pnp_id.upper().startswith(("USB\\", "FTDIBUS\\")):
            continue
        vid, pid = _vid_pid_from_id(pnp_id)
        if vid not in CONVERTER_VIDS:
            continue
        groups.setdefault((vid, pid), []).append(entry)
        code = int(entry.get("ConfigManagerErrorCode") or 0)
        if code == 0:
            continue
        reported.add((vid, pid))
        ident = identify(vid, pid, description=entry.get("Name"))
        name = entry.get("Name") or ident["adapter"]
        meaning = WINDOWS_CODES.get(code, f"reports error code {code}")
        if code in (28, 1, 18, 31, 39):
            fix = f"Install {_family_driver_hint(ident['family'])}, then unplug and replug it."
        elif code == 22:
            fix = "Right-click it in Device Manager and choose Enable device."
        elif code == 10 and ident["family"] == "pl2303":
            fix = ("Current Prolific drivers refuse older and counterfeit PL2303 chips "
                   "(\"PL2303HXA phased out\"). Use a converter with an FTDI or Silicon Labs "
                   "chip, or install the older Prolific driver this chip supports.")
        elif code == 43:
            fix = "Try another USB socket or cable, avoid unpowered hubs, then replug."
        else:
            fix = "Open Device Manager, update or reinstall its driver, then replug it."
        problems.append({
            "adapter": ident["adapter"], "family": ident["family"], "vid": vid, "pid": pid,
            "name": name, "code": code,
            "message": f"{name} is plugged in but Windows says it {meaning} "
                       f"(Device Manager code {code}), so it has no COM port.",
            "fix": fix,
        })

    # Working as far as Device Manager is concerned, yet no COM port: the
    # FTDI driver with "Load VCP" unticked, or a chip handed to WinUSB /
    # libusb by Zadig or another vendor's tool.  Only judged when the query
    # returned device classes.
    for (vid, pid), members in groups.items():
        if (vid, pid) in reported or not any("PNPClass" in m for m in members):
            continue
        if any(str(m.get("PNPClass") or "").lower() == "ports"
               or "(COM" in str(m.get("Name") or "").upper() for m in members):
            continue
        ident = identify(vid, pid, description=members[0].get("Name"))
        name = members[0].get("Name") or ident["adapter"]
        services = {str(m.get("Service") or "").lower() for m in members}
        raw = next((_RAW_USB_SERVICES[x] for x in services if x in _RAW_USB_SERVICES), None)
        if raw and raw != "FTDI D2XX":
            message = (f"{name} is plugged in but bound to the {raw} driver, so it has no "
                       "COM port (this is what Zadig and some firmware tools do).")
            fix = (f"Device Manager → {name} → Update driver → Browse → Let me pick → "
                   f"choose the {ident['adapter']} serial (COM port) driver, or uninstall "
                   f"the device with \"delete the driver\" ticked and replug it so "
                   f"{_family_driver_hint(ident['family'])} is used.")
        elif ident["family"] == "ftdi":
            message = (f"{name} is plugged in and working, but the FTDI driver is set not "
                       "to create a COM port for it (\"Load VCP\" is off).")
            fix = ("Device Manager → Universal Serial Bus controllers → USB Serial "
                   "Converter → Properties → Advanced → tick \"Load VCP\", OK, then unplug "
                   "and replug the converter.")
        else:
            message = f"{name} is plugged in but Windows has created no COM port for it."
            fix = f"Reinstall {_family_driver_hint(ident['family'])}, then replug it."
        problems.append({"adapter": ident["adapter"], "family": ident["family"],
                         "vid": vid, "pid": pid, "name": name, "code": 0,
                         "message": message, "fix": fix})
    return problems


def _windows_pnp_entries() -> list:
    script = ("Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPDeviceID -match "
              "'^(USB|FTDIBUS)\\\\VID_' } | Select-Object Name,PNPDeviceID,"
              "ConfigManagerErrorCode,Service,PNPClass | ConvertTo-Json -Compress")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=8, creationflags=flags)
    out = (done.stdout or "").strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def _read(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return None


def scan_linux_usb(root: str = "/sys/bus/usb/devices", brltty: Optional[bool] = None) -> list:
    """Problems with USB serial converters on Linux, read from sysfs."""
    problems = []
    if brltty is None:
        brltty = bool(shutil.which("brltty") or os.path.exists("/usr/bin/brltty"))
    for dev in sorted(glob.glob(os.path.join(root, "*"))):
        vid_text = _read(os.path.join(dev, "idVendor"))
        pid_text = _read(os.path.join(dev, "idProduct"))
        if not vid_text or not pid_text:
            continue
        try:
            vid, pid = int(vid_text, 16), int(pid_text, 16)
        except ValueError:
            continue
        if vid not in CONVERTER_VIDS:
            continue
        ident = identify(vid, pid, _read(os.path.join(dev, "manufacturer")),
                         _read(os.path.join(dev, "product")))
        base = os.path.basename(dev)
        interfaces = glob.glob(os.path.join(dev, base + ":*"))
        drivers = []
        ttys = []
        for intf in interfaces:
            link = os.path.join(intf, "driver")
            if os.path.exists(link):
                drivers.append(os.path.basename(os.path.realpath(link)))
            ttys += [os.path.basename(p) for p in glob.glob(os.path.join(intf, "tty*"))
                     if os.path.basename(p) != "tty"]
            ttys += [os.path.basename(p) for p in glob.glob(os.path.join(intf, "tty", "tty*"))]
        if ttys:
            continue
        name = ident["adapter"]
        expected = ident["linux_driver"] or "a USB serial driver"
        record = {"adapter": name, "family": ident["family"], "vid": vid, "pid": pid,
                  "name": name, "drivers": drivers}
        if ident["problems"]:
            record.update(message=f"{name} is plugged in but has no serial port. "
                                  + ident["problems"][0], fix=ident["problems"][0])
        elif "usbfs" in drivers or "brltty" in drivers or (brltty and ident["family"] == "ch34x"):
            record.update(
                message=f"{name} is plugged in but another program has taken it "
                        "(usually brltty, the braille-display service, which grabs CH340 "
                        "and some other converters).",
                fix="Remove brltty (sudo apt remove brltty) or disable its udev rules, "
                    "then replug the converter.")
        elif not drivers:
            record.update(
                message=f"{name} is plugged in but Linux has not bound a driver to it, so "
                        "there is no /dev/ttyUSB port.",
                fix=f"Load the driver (sudo modprobe {expected}) and replug; if the module "
                    "does not exist, install your distribution's extra kernel modules.")
        else:
            record.update(
                message=f"{name} is bound to {', '.join(drivers)} but no serial port was "
                        "created.",
                fix="Replug the converter; check dmesg for USB errors.")
        problems.append(record)
    return problems


_CACHE: dict = {"at": 0.0, "value": None}


def driver_problems(max_age: float = 10.0) -> list[dict]:
    """Converters attached over USB that cannot be used, with the reason and the fix."""
    now = time.monotonic()
    if _CACHE["value"] is not None and now - _CACHE["at"] < max_age:
        return _CACHE["value"]
    try:
        if sys.platform.startswith("linux"):
            value = scan_linux_usb()
        elif os.name == "nt":
            value = parse_windows_pnp(_windows_pnp_entries())
        else:
            value = []
    except Exception:  # noqa: BLE001 - a diagnostic must never break the port list
        value = []
    _CACHE.update(at=now, value=value)
    return value
