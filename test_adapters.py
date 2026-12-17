"""USB to RS-485 converter tests: identification, driver health, self-test.

* Every converter family met on site is identified from its USB IDs and
  descriptor strings: NOVUS USB-i485, Carrier / ALC USB Link (USB-L), FTDI
  and FTDI-based OEM units, Silicon Labs CP210x, WCH CH34x, Prolific PL2303,
  MaxLinear, Moxa, USB CDC, built-in ports, and counterfeit FTDI chips.
* Converters with a missing or failed driver -- which never appear as a
  serial port -- are found on the USB bus (a fake Linux sysfs tree; Windows
  Device Manager records) and explained with a fix.
* RTS direction control for converters without automatic direction: the
  transmitter is switched on for exactly one frame, and bacpro still joins
  a token ring that way.
* The adapter self-test reaches the right verdict, with the right reason, for
  a working Local Access link at 115200, a silent line with and without echo,
  an undecodable line, a missing port, a port held by Modbus RTU, and a live
  connection; the server's /api/mstp/check and /api/mstp/ports carry it.

Run:  PYTHONPATH=. python3 test_adapters.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import os
import tempfile
import threading
import time
import types

from bacnet import adapter_check, adapters, rs485
from bacnet.mstp import MstpClient, MstpTransport
from bacnet.mstp_sim import SimBus, SimPort, build_trunk

PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


def port(device, vid, pid, manufacturer="", product="", description="", serial="S1"):
    return types.SimpleNamespace(device=device, vid=vid, pid=pid, manufacturer=manufacturer,
                                 product=product, description=description, hwid="",
                                 serial_number=serial)


USB_L = port("COM4", 0x10C4, 0xEA60, "Automated Logic", "USB Link", "USB Link (COM4)", "AL42")


# ---------------------------------------------------------------------------
def test_identify():
    print("== identification ==")
    entry = rs485.describe(USB_L)
    check("Carrier / ALC USB Link recognised", entry["carrier_usb_l"]
          and entry["adapter"] == "Carrier / ALC USB Link (USB-L)", entry["adapter"])
    check("USB Link is a Silicon Labs CP210x", entry["family"] == "cp210x"
          and "Silicon Labs" in entry["chip"], entry["chip"])
    check("USB Link defaults to 115200 and probes it first",
          entry["default_baud"] == 115200 and entry["probe_order"][0] == 115200)
    check("USB Link polarity warning carried",
          any("polarity" in n for n in entry["notes"]), entry["notes"])
    generic = rs485.describe(port("/dev/ttyUSB0", 0x10C4, 0xEA60, "Silicon Labs",
                                  "CP2102 USB to UART Bridge Controller"))
    check("plain CP2102 labelled by chip, with the USB-L hint",
          not generic["carrier_usb_l"] and generic["adapter"].startswith("Silicon Labs")
          and any("USB Link" in n for n in generic["notes"]), generic)
    check("plain CP2102 still probes 115200 first", generic["probe_order"][0] == 115200)
    cases = [
        (port("COM3", 0x0403, 0x6001, "NOVUS", "USB-i485"), "NOVUS USB-i485", "ftdi"),
        (port("COM5", 0x0403, 0x6015, "FTDI", "FT231X USB UART"), "FTDI FT-X", "ftdi"),
        (port("COM6", 0x0856, 0xAC01, "B&B Electronics", "USOPTL4"), "B&B", "ftdi"),
        (port("COM7", 0x0C52, 0x2101, "Sealevel", "SeaLINK+485"), "Sealevel", "ftdi"),
        (port("/dev/ttyUSB1", 0x1A86, 0x7523, "", "USB Serial"), "WCH CH340", "ch34x"),
        (port("/dev/ttyACM0", 0x1A86, 0x55D3, "", "USB Single Serial"), "WCH CH343", "ch34x"),
        (port("COM8", 0x067B, 0x2303, "Prolific", "USB-Serial Controller"),
         "Prolific PL2303", "pl2303"),
        (port("COM9", 0x04E2, 0x1410, "Exar", "XR21V1410"), "MaxLinear", "exar"),
        (port("COM10", 0x110A, 0x1131, "Moxa", "UPort 1130"), "Moxa", "moxa"),
        (port("/dev/ttyACM1", 0x2E8A, 0x000A, "", "Board"), "USB CDC", "cdc-acm"),
        (port("/dev/ttyS0", None, None), "Built-in", "builtin"),
    ]
    for info, name, family in cases:
        entry = rs485.describe(info)
        check(f"{info.device}: {name} ({family})",
              name in entry["adapter"] and entry["family"] == family,
              (entry["adapter"], entry["family"]))
    fake = rs485.describe(port("COM11", 0x0403, 0x0000))
    check("counterfeit FTDI (PID 0000) flagged", fake["problems"]
          and "counterfeit" in fake["problems"][0], fake["problems"])
    check("PL2303 baud caveat noted", any("76800" in n for n in rs485.describe(
        port("COM8", 0x067B, 0x2303))["notes"]))
    check("CH34x latency budgeted (4 ms)",
          rs485.effective_latency(rs485.describe(port("x", 0x1A86, 0x7523))) == 0.004)
    check("CP210x latency budgeted (2 ms)", rs485.effective_latency(entry_cp := rs485.describe(
        USB_L)) == 0.002, entry_cp.get("typical_latency_ms"))
    ranked = sorted([rs485.describe(port("COM1", None, None)),
                     rs485.describe(port("COM2", 0x1A86, 0x7523)),
                     rs485.describe(USB_L)], key=rs485._rank)
    check("named products listed first", ranked[0]["carrier_usb_l"], [r["device"] for r in ranked])


# ---------------------------------------------------------------------------
def test_windows_driver_problems():
    print("== Windows: converters without a working driver ==")
    entries = [
        {"Name": "USB-SERIAL CH340", "PNPDeviceID": "USB\\VID_1A86&PID_7523\\5&1",
         "ConfigManagerErrorCode": 28},
        {"Name": "Prolific USB-to-Serial Comm Port",
         "PNPDeviceID": "USB\\VID_067B&PID_2303\\6&2", "ConfigManagerErrorCode": 10},
        {"Name": "USB Serial Converter", "PNPDeviceID": "USB\\VID_0403&PID_6001\\A1",
         "ConfigManagerErrorCode": 22},
        {"Name": "CP210x USB to UART Bridge (COM4)",
         "PNPDeviceID": "USB\\VID_10C4&PID_EA60\\0001", "ConfigManagerErrorCode": 0},
        {"Name": "USB Mouse", "PNPDeviceID": "USB\\VID_046D&PID_C077\\1",
         "ConfigManagerErrorCode": 28},
    ]
    problems = adapters.parse_windows_pnp(entries)
    check("three broken converters reported, working ones and mice ignored",
          len(problems) == 3, problems)
    ftdi_port = [{"Name": "USB Serial Port", "PNPDeviceID":
                  "FTDIBUS\\VID_0403+PID_6001+A50285BIA\\0000",
                  "ConfigManagerErrorCode": 28, "PNPClass": "Ports", "Service": None}]
    got = adapters.parse_windows_pnp(ftdi_port)
    check("FTDI's own COM-port node (FTDIBUS\\VID+PID) is understood",
          len(got) == 1 and got[0]["vid"] == 0x0403 and "FTDI VCP" in got[0]["fix"], got)
    healthy = [
        {"Name": "USB Serial Converter", "PNPDeviceID": "USB\\VID_0403&PID_6001\\A50285BI",
         "ConfigManagerErrorCode": 0, "PNPClass": "USB", "Service": "FTDIBUS"},
        {"Name": "USB Serial Port (COM5)",
         "PNPDeviceID": "FTDIBUS\\VID_0403+PID_6001+A50285BIA\\0000",
         "ConfigManagerErrorCode": 0, "PNPClass": "Ports", "Service": "FTSER2K"},
        {"Name": "Silicon Labs CP210x USB to UART Bridge (COM4)",
         "PNPDeviceID": "USB\\VID_10C4&PID_EA60\\0001", "ConfigManagerErrorCode": 0,
         "PNPClass": "Ports", "Service": "silabser"},
    ]
    check("working FTDI and CP210x converters: no problem",
          adapters.parse_windows_pnp(healthy) == [], adapters.parse_windows_pnp(healthy))
    no_vcp = healthy[:1] + healthy[2:]
    got = adapters.parse_windows_pnp(no_vcp)
    check("FTDI converter with \"Load VCP\" off: found, with the tick-box to set",
          len(got) == 1 and "Load VCP" in got[0]["fix"] and got[0]["vid"] == 0x0403, got)
    zadig = [{"Name": "USB-SERIAL CH340", "PNPDeviceID": "USB\\VID_1A86&PID_7523\\5&1",
              "ConfigManagerErrorCode": 0, "PNPClass": "USBDevice", "Service": "WinUSB"}]
    got = adapters.parse_windows_pnp(zadig)
    check("converter taken over by WinUSB (Zadig): explained",
          len(got) == 1 and "WinUSB" in got[0]["message"] and "CH341SER" in got[0]["fix"], got)
    by_code = {p["code"]: p for p in problems}
    check("code 28: no driver, install the WCH driver",
          "no driver" in by_code[28]["message"] and "CH341SER" in by_code[28]["fix"], by_code[28])
    check("code 10 on PL2303 explains the phased-out chip",
          "phased out" in by_code[10]["fix"], by_code[10])
    check("code 22: disabled, enable in Device Manager",
          "Enable" in by_code[22]["fix"], by_code[22])


def _sysfs_device(root, name, vid, pid, product="", driver=None, tty=None):
    dev = os.path.join(root, name)
    os.makedirs(dev)
    for key, value in (("idVendor", f"{vid:04x}"), ("idProduct", f"{pid:04x}"),
                       ("product", product), ("manufacturer", "")):
        with open(os.path.join(dev, key), "w", encoding="ascii") as handle:
            handle.write(value)
    intf = os.path.join(dev, f"{name}:1.0")
    os.makedirs(intf)
    if driver:
        target = os.path.join(root, "_drivers", driver)
        os.makedirs(target, exist_ok=True)
        os.symlink(target, os.path.join(intf, "driver"))
    if tty:
        os.makedirs(os.path.join(intf, tty))


def test_linux_driver_problems():
    print("== Linux: converters without a serial port ==")
    if os.name == "nt":
        print("  SKIP  sysfs symlinks need a POSIX filesystem")
        return
    with tempfile.TemporaryDirectory() as root:
        _sysfs_device(root, "1-1", 0x0403, 0x6001, "FT232R", driver="ftdi_sio", tty="ttyUSB0")
        _sysfs_device(root, "1-2", 0x1A86, 0x7523, "USB Serial", driver="usbfs")
        _sysfs_device(root, "1-3", 0x10C4, 0xEA60, "USB Link")
        _sysfs_device(root, "1-4", 0x0403, 0x0000, "")
        _sysfs_device(root, "1-5", 0x046D, 0xC077, "Mouse")
        problems = adapters.scan_linux_usb(root, brltty=True)
        names = sorted(p["adapter"] for p in problems)
        check("working FTDI and the mouse are not reported", len(problems) == 3, names)
        msgs = {p["adapter"]: p for p in problems}
        ch = msgs.get("WCH CH340", {})
        check("CH340 grabbed by brltty explained", "brltty" in ch.get("message", "")
              and "apt remove brltty" in ch.get("fix", ""), ch)
        usb_l = msgs.get("Carrier / ALC USB Link (USB-L)", {})
        check("unbound USB Link: modprobe cp210x", "modprobe cp210x" in usb_l.get("fix", ""),
              usb_l)
        fake = [p for p in problems if p["pid"] == 0]
        check("counterfeit FTDI explained", fake and "counterfeit" in fake[0]["message"], fake)


# ---------------------------------------------------------------------------
class RtsSimPort(SimPort):
    """A SimPort behind a converter that transmits only while RTS is asserted."""

    def __init__(self, bus, name, tx_level=True):
        super().__init__(bus, name=name)
        bus._ports.append(self)
        self.tx_level = tx_level
        self.events = []                # ("rts", level) and ("write", level), in order
        self._rts = not tx_level
        self.dropped = 0
        self.rts_log = []

    @property
    def rts(self):
        return self._rts

    @rts.setter
    def rts(self, level):
        self._rts = level
        self.events.append(("rts", level))

    def released_between_frames(self):
        """Whether the line was released between every two frames written.

        Read from the recorded order of RTS changes and writes, not from the
        RTS level at one moment: the ring keeps passing the token while a check
        runs, so a single sample can land inside a frame."""
        events = list(self.events)
        writes = [i for i, (kind, _) in enumerate(events) if kind == "write"]
        gaps = 0
        for first, second in zip(writes, writes[1:]):
            if ("rts", not self.tx_level) not in events[first + 1:second]:
                return False, f"frame {gaps + 1} of {len(writes)} not released"
            gaps += 1
        return gaps >= 3, f"{gaps} gaps between {len(writes)} frames"

    def write(self, data):
        self.rts_log.append(self.rts)
        self.events.append(("write", self.rts))
        if self.rts != self.tx_level:
            self.dropped += 1           # transmitter off: nothing reaches the line
            return len(data)
        return super().write(data)


def test_direction_control():
    print("== RTS direction control ==")
    control = rs485.DirectionControl("rts")
    fake = types.SimpleNamespace(rts=None, flush=lambda: None)
    control.method = "manual"
    control.before_tx(fake)
    check("RTS asserted for transmission", fake.rts is True)
    control.after_tx(fake, time.perf_counter() + 0.002)
    check("RTS released after the frame", fake.rts is False)
    inverted = rs485.DirectionControl("rts-inverted")
    check("inverted mode transmits on RTS low", inverted.tx_level is False)
    try:
        rs485.DirectionControl("dtr")
        check("unknown mode refused", False)
    except rs485.PortOpenError:
        check("unknown mode refused", True)

    bus, devices = build_trunk(macs=(3,))
    sim = RtsSimPort(bus, "bacpro")
    sim.bacpro_direction = rs485.DirectionControl("rts")
    sim.bacpro_direction.method = "manual"
    transport = MstpTransport(sim, mac=1, baud=bus.baud)
    transport.start()
    try:
        check("joins the ring through an RTS-switched converter",
              transport.wait_for_ring(15.0), transport.status()["join_hint"])
        check("read through it",
              MstpClient(transport).read_property(3, 8, 1001, 77) == "AHU-1")
        check("every frame sent with the transmitter on", sim.dropped == 0
              and all(sim.rts_log), sim.dropped)
        check("line released between frames", *sim.released_between_frames())
        check("no bus collisions", bus.collisions == 0, bus.collisions)
    finally:
        transport.stop()
        for device in devices:
            device.stop()

    opened = {}

    class Factory:
        def open(self):
            opened.update(vars(self))

        def reset_input_buffer(self):
            pass

    ser, info = rs485.open_port("/dev/ttyTEST9", 38400, serial_factory=Factory,
                                direction="rts")
    check("open_port sets up direction control", info["direction"]["mode"] == "rts"
          and getattr(ser, "bacpro_direction", None) is not None, info["direction"])
    check("RTS-switched converter: transmitter held off from the moment of open",
          opened.get("rts") is False, opened.get("rts"))
    opened.clear()
    rs485.open_port("/dev/ttyTEST9", 38400, serial_factory=Factory, direction="auto")
    check("automatic-direction converter: pyserial's own RTS/DTR left alone "
          "(some converters draw power from them)", "rts" not in opened, opened)


def test_driver_errors():
    print("== driver and unplug errors, in words ==")

    class SerialException(Exception):
        pass

    def win(text):
        return SerialException(text)

    cases = [
        (win("Cannot configure port, something went wrong. Original message: "
             "OSError(22, 'The parameter is incorrect.', None, 87)"), "baud",
         "refused 76800 baud"),
        (win("could not open port 'COM5': OSError(31, 'A device attached to the system "
             "is not functioning.', None, 31)"), "driver", "counterfeit"),
        (win("could not open port 'COM5': OSError(22, 'The semaphore timeout period has "
             "expired.', None, 121)"), "driver", "semaphore timeout"),
        (win("could not open port 'COM5': PermissionError(13, 'Access is denied.', None, 5)"),
         "busy", "in use by another program"),
        (win("could not open port 'COM5': FileNotFoundError(2, 'The system cannot find the "
             "file specified.', None, 2)"), "not-found", "was not found"),
    ]
    for exc, kind, words in cases:
        err = rs485.explain_open_error("COM5", exc, 76800)
        check(f"open error -> {kind}: \"{words}\"", err.kind == kind and words in str(err),
              f"{err.kind}: {err}")

    runtime = [
        win("ClearCommError failed (PermissionError(13, 'The device does not recognize the "
            "command.', None, 22))"),
        win("ReadFile failed (OSError(995, 'The I/O operation has been aborted because of "
            "either a thread exit or an application request.', None, 995))"),
        win("device reports readiness to read but returned no data (device disconnected or "
            "multiple access on port?)"),
        OSError(5, "Input/output error"),
    ]
    for exc in runtime:
        text = rs485.explain_io_error("COM5", exc)
        check(f"unplug explained: {str(exc)[:40]}...",
              ("unplugged" in text or "no longer recognises" in text)
              and "reconnects automatically" in text, text)
    text = rs485.explain_io_error("COM5", win("WriteFile failed (OSError(22, 'The semaphore "
                                               "timeout period has expired.', None, 121))"))
    check("semaphore timeout at run time: unplug for five seconds", "five seconds" in text, text)
    text = rs485.explain_io_error("COM5", type("SerialTimeoutException", (Exception,), {})(
        "Write timeout"))
    check("write timeout: the driver has stalled", "stalled" in text, text)

    class Refusing:
        def open(self):
            raise ValueError("Invalid baud rate: 76800")

    try:
        rs485.open_port("/dev/ttyTEST9", 76800, serial_factory=Refusing)
        check("a refused baud rate is explained", False)
    except rs485.PortOpenError as err:
        check("a refused baud rate is explained", err.kind == "baud" and "76800" in str(err),
              err)


# ---------------------------------------------------------------------------
def _usb_l_entry():
    entry = rs485.describe(USB_L)
    return entry


def _opener(bus, echo=False):
    def opener(device, baud, **kwargs):
        sim = bus.port(echo=echo, name="test")
        sim.baudrate = baud
        return sim, {"device": device, "latency_ms": None}
    return opener


def test_self_test():
    print("== adapter self-test ==")
    entry = _usb_l_entry()
    bus, devices = build_trunk(macs=(2,), baud=115200)
    time.sleep(1.0)
    try:
        report = adapter_check.diagnose("COM4", "auto", opener=_opener(bus), entry=entry,
                                        problems=[])
        line = next(c for c in report["checks"] if c["id"] == "line")
        check("USB Link on a 115200 Local Access link: working", report["verdict"] == "pass"
              and line.get("baud") == 115200, report["summary"])
        check("verdict names the converter", "Carrier / ALC USB Link" in report["summary"])
        check("no transmission into a live line", next(
            c for c in report["checks"] if c["id"] == "transmit")["status"] == "skip")
        check("bus untouched", bus.collisions == 0)
    finally:
        for device in devices:
            device.stop()

    quiet = SimBus(baud=38400)
    report = adapter_check.diagnose("COM4", "auto", opener=_opener(quiet, echo=True),
                                    entry=entry, problems=[], dwell=0.3)
    tx = next(c for c in report["checks"] if c["id"] == "transmit")
    check("silent line, echoing converter: transmit verified", tx["status"] == "pass"
          and tx.get("echo") is True, tx)
    check("summary: converter works, nothing heard", "works" in report["summary"]
          and "nothing was heard" in report["summary"].lower(), report["summary"])
    report = adapter_check.diagnose("COM4", 38400, opener=_opener(quiet), entry=entry,
                                    problems=[], listen=0.4)
    tx = next(c for c in report["checks"] if c["id"] == "transmit")
    check("silent line, no echo: reported as normal", tx["status"] == "info", tx)
    line = next(c for c in report["checks"] if c["id"] == "line")
    check("silent line hints mention the Local Access port",
          "Local Access" in line["detail"], line["detail"])

    stop = threading.Event()

    def noise():
        while not stop.is_set():
            quiet.inject(bytes([0x13, 0x99, 0xAA, 0x01]))
            time.sleep(0.01)

    thread = threading.Thread(target=noise, daemon=True)
    thread.start()
    try:
        report = adapter_check.diagnose("COM4", "auto", opener=_opener(quiet), entry=entry,
                                        problems=[], dwell=0.3)
    finally:
        stop.set()
        thread.join()
    check("undecodable line: fail, swap wires / ARC156", report["verdict"] == "fail"
          and "ARC156" in (report["fix"] or ""), (report["summary"], report["fix"]))

    report = adapter_check.diagnose(
        "COM9", "auto", entry=None, problems=[{
            "message": "WCH CH340 is plugged in but Windows says it has no driver installed.",
            "fix": "Install the WCH CH341SER driver."}])
    check("missing port explained by the driver problem", report["verdict"] == "fail"
          and "no driver" in report["summary"] and "CH341SER" in report["fix"], report)

    report = adapter_check.diagnose("COM4", "auto", entry=entry, problems=[],
                                    holder="Modbus RTU")
    check("port held by Modbus RTU explained", report["verdict"] == "fail"
          and "Modbus RTU" in report["summary"], report["summary"])

    def refused(device, baud, **kwargs):
        raise rs485.PortOpenError("COM4 is in use by another program.", kind="busy")

    report = adapter_check.diagnose("COM4", "auto", entry=entry, problems=[], opener=refused)
    check("busy port explained", report["verdict"] == "fail"
          and "in use by another program" in report["summary"], report["summary"])

    fake = rs485.describe(port("COM11", 0x0403, 0x0000))
    report = adapter_check.diagnose("COM11", "auto", entry=fake, problems=[])
    check("counterfeit FTDI fails at the driver step", report["checks"][-1]["id"] == "driver"
          and report["verdict"] == "fail", report["checks"][-1])

    ftdi = rs485.describe(port("COM3", 0x0403, 0x6001, "NOVUS", "USB-i485"))
    ftdi["latency_ms"] = 16
    report = adapter_check.diagnose("COM3", 38400, opener=lambda d, b, **k: (
        SimBus().port(name="t"), {"latency_ms": 16}), entry=ftdi, problems=[], listen=0.2)
    latency = next(c for c in report["checks"] if c["id"] == "latency")
    check("16 ms FTDI latency timer flagged with the fix", latency["status"] == "warn"
          and latency["fix"], latency)

    bus, devices = build_trunk(macs=(3,))
    transport = MstpTransport(bus.port(name="bacpro"), mac=1, baud=bus.baud,
                              adapter=dict(entry, device="COM4"))
    transport.start()
    try:
        transport.wait_for_ring(15.0)
        report = adapter_check.diagnose("COM4", transport=transport, entry=entry, problems=[])
        link = next(c for c in report["checks"] if c["id"] == "link")
        check("live connection: ring membership proves TX and RX", report["verdict"] == "pass"
              and link["status"] == "pass", report["summary"])
    finally:
        transport.stop()
        for device in devices:
            device.stop()


def test_server():
    print("== server: /api/mstp/ports and /api/mstp/check ==")
    import server

    client = server.app.test_client()
    real = (rs485.list_ports, rs485.open_port, adapters.driver_problems)
    bus, devices = build_trunk(macs=(2,), baud=115200)
    time.sleep(1.0)
    problem = {"adapter": "WCH CH340", "message": "WCH CH340 has no driver.",
               "fix": "Install the WCH driver."}
    rs485.list_ports = lambda: [rs485.describe(USB_L)]
    adapters.driver_problems = lambda max_age=10: [problem]

    def fake_open(device, baud, **kwargs):
        sim = bus.port(name="bacpro")
        sim.baudrate = baud
        ident = rs485.describe(USB_L)
        ident.update(device=device, latency_ms=None, warnings=[],
                     direction={"mode": kwargs.get("direction", "auto"), "method": "converter"})
        return sim, ident

    rs485.open_port = fake_open
    try:
        data = client.get("/api/mstp/ports").get_json()
        check("ports list the USB Link with its profile", data["ports"][0]["carrier_usb_l"]
              and data["ports"][0]["default_baud"] == 115200, data["ports"][0])
        check("ports carry converters with driver problems", data["problems"] == [problem])
        check("ports list direction modes", data["directions"] == list(rs485.DIRECTIONS))

        res = client.post("/api/mstp/check", json={"port": "COM4", "baud": "auto"})
        report = res.get_json()
        check("check: USB Link working at 115200", res.status_code == 200
              and report["verdict"] == "pass" and "115200" in report["summary"], report)
        check("check releases its claim", rs485.holder("COM4") is None)

        bad = client.post("/api/mstp/check", json={"port": "COM4", "direction": "dtr"})
        check("check: bad direction refused", bad.status_code == 400)
        bad = client.post("/api/mstp/connect", json={"port": "COM4", "direction": "dtr"})
        check("connect: bad direction refused", bad.status_code == 400)

        rs485.claim("COM4", "Modbus RTU")
        report = client.post("/api/mstp/check", json={"port": "COM4"}).get_json()
        check("check: port held by Modbus RTU", report["verdict"] == "fail"
              and "Modbus RTU" in report["summary"], report["summary"])
        rs485.release("COM4", "Modbus RTU")

        res = client.post("/api/mstp/connect", json={"port": "COM4", "baud": "auto",
                                                     "mac": 1, "join_wait": 15})
        body = res.get_json()
        check("connect auto-detects 115200 on the USB Link", res.status_code == 200
              and body["baud"] == 115200 and body["in_ring"], body.get("status", {}).get(
                  "join_hint"))
        check("USB Link probe started at 115200",
              body["auto_baud"]["results"][0]["baud"] == 115200, body["auto_baud"])
        report = client.post("/api/mstp/check", json={"port": "COM4"}).get_json()
        check("check on the live connection passes on ring membership",
              report["verdict"] == "pass"
              and any(c["id"] == "link" and c["status"] == "pass" for c in report["checks"]),
              report["summary"])
        found = client.get("/api/discover?transport=mstp&timeout=2").get_json()
        check("ALC-style Local Access controller discovered",
              [d.get("mac") for d in found.get("devices") or []] == [2], found)
    finally:
        client.post("/api/mstp/disconnect")
        rs485.list_ports, rs485.open_port, adapters.driver_problems = real
        for device in devices:
            device.stop()


def main():
    started = time.perf_counter()
    test_identify()
    test_windows_driver_problems()
    test_linux_driver_problems()
    test_direction_control()
    test_driver_errors()
    test_self_test()
    test_server()
    print(f"\n{PASS} passed, {FAIL} failed  ({time.perf_counter() - started:.1f}s)")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
