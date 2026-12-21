"""BACnet MS/TP tests: the wire format, the master node, and the server path.

* Frame codec against the worked examples of ASHRAE 135 Annex G (header CRC
  and data CRC, including every intermediate register value), and the frame
  layout of clause 9.3 (Length counts data octets only; header-only frames
  carry no data CRC).
* The receive state machine fed the way a USB adapter delivers octets: split
  anywhere, with noise, corrupted CRCs, aborted frames and COBS frames.
* The master node state machine on a simulated multi-drop RS-485 trunk with
  real octet timing, against simulated controllers that follow clause 9:
  joining a running token ring, an adapter that echoes, a 16 ms USB latency
  timer, Reply Postponed, a MAC clash, an empty trunk, a wrong baud rate, an
  unplugged adapter and a Max_Master that excludes bacpro.  The bus counts
  collisions; bacpro must never cause one.
* The server's /api/mstp endpoints end to end: connect with baud
  auto-detection, discover, load points, write, disconnect.

Run:  PYTHONPATH=. python3 test_mstp.py

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import time
import types

from bacnet import rs485
from bacnet.client import BacnetError
from bacnet.constants import PROPERTIES
from bacnet.mstp import (
    FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY,
    FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL, FRAME_TOKEN, FrameReceiver,
    MstpClient, MstpTransport, _crc_data_step, _crc_header_step,
    build_frame, crc16, crc_data, crc_header, encode_npdu, mstp_apdu, parse_frame,
    parse_npdu, probe_baud,
)
from bacnet.mstp_sim import (MstpDevice, SimBus, build_loopback, build_trunk,
                             sim_devices)

PASS = 0
FAIL = 0
PV = PROPERTIES["present-value"]
NAME = PROPERTIES["object-name"]


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


def wait_until(predicate, timeout, step=0.05):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def bacpro(bus, mac=1, **kwargs):
    latency = kwargs.pop("latency", 0.0)
    port = bus.port(echo=kwargs.pop("echo", False), latency=latency, name="bacpro")
    kwargs.setdefault("latency", latency)
    if "baud" in kwargs:
        port.baudrate = kwargs["baud"]
    kwargs.setdefault("baud", bus.baud)
    transport = MstpTransport(port, mac=mac, **kwargs)
    transport.start()
    return transport


def stop_all(transport, devices):
    if transport is not None:
        transport.stop()
    for device in devices:
        device.stop()


# ---------------------------------------------------------------------------
# 1. Frame codec (clause 9.3, Annex G)
# ---------------------------------------------------------------------------
def test_codec():
    print("== frame codec: Annex G vectors ==")
    # Annex G.1: a Token from station 0x05 to station 0x10.
    token = build_frame(FRAME_TOKEN, 0x10, 0x05)
    check("Token frame matches Annex G (55 FF 00 10 05 00 00 8C)",
          token == bytes.fromhex("55ff00100500008c"), token.hex())
    crc = 0xFF
    steps = []
    for octet in (0x00, 0x10, 0x05, 0x00, 0x00):
        crc = _crc_header_step(octet, crc)
        steps.append(crc)
    check("header CRC register steps 55 C2 BC 95 73", steps == [0x55, 0xC2, 0xBC, 0x95, 0x73],
          [hex(s) for s in steps])
    check("header CRC transmitted complemented (0x8C)",
          crc_header(bytes([0x00, 0x10, 0x05, 0x00, 0x00])) == 0x8C)
    check("receiver residue over header + CRC is 0x55",
          _crc_header_step(0x8C, crc) == 0x55, hex(_crc_header_step(0x8C, crc)))

    # Annex G.2: data CRC over 01 22 30.
    crc = 0xFFFF
    steps = []
    for octet in (0x01, 0x22, 0x30):
        crc = _crc_data_step(octet, crc)
        steps.append(crc)
    check("data CRC register steps 1E0E EB70 42EF", steps == [0x1E0E, 0xEB70, 0x42EF],
          [hex(s) for s in steps])
    check("data CRC transmitted complemented (0xBD10)", crc_data(b"\x01\x22\x30") == 0xBD10)
    check("crc16 alias", crc16(b"\x01\x22\x30") == 0xBD10)
    crc = _crc_data_step(0x10, crc)
    check("residue after first CRC octet 0x0F3A", crc == 0x0F3A, hex(crc))
    crc = _crc_data_step(0xBD, crc)
    check("receiver residue over data + CRC is 0xF0B8", crc == 0xF0B8, hex(crc))

    data = build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 0x10, 0x05, b"\x01\x22\x30")
    check("Length counts the data octets only", data[5:7] == b"\x00\x03", data.hex())
    check("data CRC sent least significant octet first", data[-2:] == b"\x10\xbd", data.hex())
    check("data frame total length 8 + 3 + 2", len(data) == 13, len(data))
    pfm = build_frame(FRAME_POLL_FOR_MASTER, 0x20, 0x05)
    check("header-only frame has no data CRC", len(pfm) == 8, pfm.hex())
    try:
        build_frame(FRAME_DATA_EXPECTING_REPLY, 3, 1, bytes(502))
        check("data field over 501 octets refused", False)
    except ValueError:
        check("data field over 501 octets refused", True)

    frame = parse_frame(data)
    check("parse_frame round trip",
          frame is not None and (frame.frame_type, frame.dest, frame.src, frame.data)
          == (FRAME_DATA_NOT_EXPECTING_REPLY, 0x10, 0x05, b"\x01\x22\x30"), frame)
    corrupt = bytearray(data)
    corrupt[9] ^= 0x01
    check("corrupted data rejected", parse_frame(bytes(corrupt)) is None)


def test_receiver():
    print("== receive state machine ==")
    a = build_frame(FRAME_TOKEN, 5, 3)
    b = build_frame(FRAME_DATA_EXPECTING_REPLY, 3, 5, bytes(range(40)))
    c = build_frame(FRAME_REPLY_TO_POLL, 1, 9)

    rx = FrameReceiver(this_station=1)
    events = []
    for index, octet in enumerate(a + b + c):
        events += rx.feed(bytes([octet]), index * 0.0003)
    frames = [v for k, v in events if k == "frame"]
    check("octet-at-a-time delivery decodes every frame", len(frames) == 3, events)
    check("frame contents intact",
          frames and frames[1].data == bytes(range(40)) and frames[1].src == 5, frames)

    rx = FrameReceiver(this_station=1)
    events = rx.feed(b"\x00\x13\x55\x55\x55" + a + b"\x55\x00" + c, 0.0)
    frames = [v for k, v in events if k == "frame"]
    check("noise and repeated preambles are skipped", len(frames) == 2, events)
    check("noise octets counted", rx.noise >= 4, rx.noise)

    bad_header = bytearray(a)
    bad_header[6] ^= 0xFF
    rx = FrameReceiver()
    events = rx.feed(bytes(bad_header) + c, 0.0)
    check("bad header CRC reported then next frame decoded",
          ("invalid", "header CRC") in events and events[-1][0] == "frame", events)

    bad_data = bytearray(b)
    bad_data[12] ^= 0x40
    rx = FrameReceiver()
    events = rx.feed(bytes(bad_data) + c, 0.0)
    check("bad data CRC reported then next frame decoded",
          ("invalid", "data CRC") in events and events[-1][0] == "frame", events)

    rx = FrameReceiver()
    rx.feed(b[:12], 0.0)
    events = rx.poll(0.2)
    check("silence mid-frame aborts it (Tframe_abort)", events == [("invalid", "frame abort")],
          events)
    events = rx.feed(c, 0.3)
    check("receiver recovers after an abort", [k for k, _ in events] == ["frame"], events)

    cobs_header = bytes([0x20, 3, 5, 0x00, 0x04])
    cobs = b"\x55\xff" + cobs_header + bytes([crc_header(cobs_header)]) + b"\x01\x02\x03\x04\xaa\xbb"
    rx = FrameReceiver()
    events = rx.feed(cobs + c, 0.0)
    check("COBS (extended) frame consumed whole, next frame decoded",
          [k for k, _ in events] == ["frame", "frame"] and events[0][1].frame_type == 0x20, events)

    rx = FrameReceiver(this_station=3)
    rx.feed(a + c, 0.0)
    check("own octets attributed by source address", rx.own_octets == len(a), rx.own_octets)
    check("foreign octets attributed by source address", rx.foreign_octets == len(c),
          rx.foreign_octets)


def test_npdu():
    print("== NPDU / APDU helpers ==")
    npdu = encode_npdu(b"\x10\x08", expecting_reply=False)
    check("local NPDU: version 1, control 0", npdu == b"\x01\x00\x10\x08", npdu.hex())
    check("expecting-reply bit 0x04", encode_npdu(b"\x00", expecting_reply=True)[1] == 0x04)
    routed = bytes([0x01, 0x2C, 0x00, 0x05, 0x01, 0x0A, 0x00, 0x07, 0x01, 0x22, 0xFE,
                    0x10, 0x08])
    info = parse_npdu(routed)
    check("DNET/DADR, SNET/SADR and hop count parsed in clause 6 order",
          info and info["dnet"] == 5 and info["dadr"] == b"\x0a" and info["snet"] == 7
          and info["sadr"] == b"\x22" and info["apdu"] == b"\x10\x08", info)
    request = bytes([0x02, 0x75, 0x01, 0x0C])     # confirmed, segmented reply OK, 1476
    out = mstp_apdu(request)
    check("confirmed request rewritten for MS/TP (480, no segmented reply)",
          out[0] & 0x02 == 0 and out[1] & 0x0F == 0x03 and out[2:] == request[2:], out.hex())


# ---------------------------------------------------------------------------
# 2. Master node on a simulated trunk
# ---------------------------------------------------------------------------
def test_join_ring():
    print("== join a running token ring ==")
    bus, devices = build_trunk(macs=(3, 5, 9))
    transport = None
    try:
        check("simulated ring forms", wait_until(
            lambda: all(d.transport.in_ring() for d in devices), 10.0))
        transport = bacpro(bus, mac=1)
        joined = transport.wait_for_ring(15.0)
        check("bacpro admitted to the token ring", joined, transport.status()["join_hint"])
        found = transport.who_is(timeout=2.0)
        check("Who-Is finds the three controllers",
              sorted(i["mac"] for i in found) == [3, 5, 9], found)
        check("I-Am max APDU 480, no segmentation",
              all(i.get("max_apdu") == 480 and i.get("segmentation") == 3 for i in found), found)
        client = MstpClient(transport)
        check("ReadProperty object-name", client.read_property(3, 8, 1001, NAME) == "AHU-1")
        rpm = client.read_property_multiple(
            5, [(8, 2002, [NAME, PROPERTIES["vendor-name"]])])
        check("ReadPropertyMultiple", rpm.get((8, 2002), {}).get("properties", {}).get(NAME)
              == "VAV-2-14", rpm)
        check("WriteProperty acknowledged",
              client.write_property(3, 1, 101, PV, 42.5, priority=8) is True)
        check("written value reads back", abs(client.read_property(3, 1, 101, PV) - 42.5) < 0.01)
        prio = client.read_property(3, 1, 101, PROPERTIES["priority-array"])
        check("priority array", isinstance(prio, list) and len(prio) == 16, prio)
        client.write_property(3, 1, 101, PV, None, priority=8)
        check("relinquish", abs(client.read_property(3, 1, 101, PV) - 42.5) > 0.01)
        try:
            client.read_property(3, 1, 999, PV)
            check("unknown object raises a BACnet error", False)
        except BacnetError as exc:
            check("unknown object raises a BACnet error", "unknown" in str(exc).lower(), exc)
        st = transport.status()
        check("status reports the masters", st["masters"] == [3, 5, 9], st["masters"])
        check("token received and passed", st["stats"]["tokens"] > 0
              and st["stats"]["tokens_passed"] > 0, st["stats"])
        check("no CRC errors", st["stats"]["crc_errors"] == 0, st["stats"])
        check("no bus collisions", bus.collisions == 0, bus.collisions)
    finally:
        stop_all(transport, devices)


def test_adapter_quirks():
    print("== echoing adapter with a 16 ms latency timer ==")
    bus, devices = build_trunk(macs=(3, 5))
    transport = None
    try:
        wait_until(lambda: all(d.transport.in_ring() for d in devices), 10.0)
        transport = bacpro(bus, mac=1, echo=True, latency=0.016)
        check("joins despite echo and latency", transport.wait_for_ring(15.0),
              transport.status()["join_hint"])
        client = MstpClient(transport)
        values = [client.read_property(5, 8, 2002, NAME) for _ in range(5)]
        check("reads succeed", values == ["VAV-2-14"] * 5, values)
        st = transport.status()
        check("echo detected and filtered", st["echo"] is True and st["stats"]["echoes"] > 0,
              (st["echo"], st["stats"]["echoes"]))
        check("own echo not mistaken for a MAC clash", st["conflict"] is None, st["conflict"])
        check("usage timeout stretched for the latency", st["usage_timeout_ms"] > 40,
              st["usage_timeout_ms"])
        check("no bus collisions", bus.collisions == 0, bus.collisions)
    finally:
        stop_all(transport, devices)


def test_postponed():
    print("== Reply Postponed ==")
    bus, devices = build_trunk(macs=(3, 5), postpone=True, reply_delay=0.05)
    transport = None
    try:
        wait_until(lambda: all(d.transport.in_ring() for d in devices), 10.0)
        transport = bacpro(bus, mac=1)
        transport.wait_for_ring(15.0)
        client = MstpClient(transport)
        values = [client.read_property(3, 8, 1001, NAME) for _ in range(4)]
        check("postponed replies delivered", values == ["AHU-1"] * 4, values)
        check("Reply Postponed frames seen", transport.stats["postponed"] > 0,
              transport.stats["postponed"])
        check("no bus collisions", bus.collisions == 0, bus.collisions)
    finally:
        stop_all(transport, devices)


def test_mac_conflict():
    print("== MAC address already in use ==")
    bus, devices = build_trunk(macs=(3, 5))
    transport = None
    try:
        wait_until(lambda: all(d.transport.in_ring() for d in devices), 10.0)
        before = bus.collisions
        transport = bacpro(bus, mac=5)
        check("clash detected", wait_until(lambda: transport.conflict is not None, 10.0))
        st = transport.status()
        check("state mac-conflict", st["state"] == "mac-conflict", st["state"])
        check("bacpro never transmitted", st["stats"]["frames_sent"] == 0,
              st["stats"]["frames_sent"])
        check("a free MAC is suggested", st["suggested_mac"] not in (None, 3, 5),
              st["suggested_mac"])
        check("collision-free", bus.collisions == before, bus.collisions)
        try:
            MstpClient(transport).read_property(3, 8, 1001, NAME)
            check("requests refused with the reason", False)
        except BacnetError as exc:
            check("requests refused with the reason", "already used" in str(exc), exc)
        check("the trunk keeps running", devices[0].transport.in_ring())
    finally:
        stop_all(transport, devices)


def test_empty_trunk_and_late_device():
    print("== empty trunk, then a controller powers up ==")
    bus = SimBus()
    transport = bacpro(bus, mac=1)
    devices = []
    try:
        check("sole master on an empty trunk", transport.wait_for_ring(10.0)
              and transport.sole_master)
        check("Who-Is on an empty trunk returns nothing", transport.who_is(timeout=0.5) == [])
        devices.append(MstpDevice(bus, 40, sim_devices()[1]).start())
        found = []
        deadline = time.perf_counter() + 12.0
        while time.perf_counter() < deadline and not found:
            found = transport.who_is(timeout=1.0)
        check("late controller found", [i["mac"] for i in found] == [40], found)
        check("ring now includes it", wait_until(
            lambda: not transport.sole_master and transport.ns == 40, 5.0),
            (transport.sole_master, transport.ns))
        check("read from it", MstpClient(transport).read_property(40, 8, 2002, NAME)
              == "VAV-2-14")
    finally:
        stop_all(transport, devices)


def test_wrong_baud():
    print("== wrong baud rate ==")
    bus, devices = build_trunk(macs=(3, 5))
    transport = None
    try:
        wait_until(lambda: all(d.transport.in_ring() for d in devices), 10.0)
        transport = bacpro(bus, mac=1, baud=19200)        # the trunk runs at 38400
        time.sleep(3.5)
        st = transport.status()
        check("nothing transmitted into an unreadable line", st["stats"]["frames_sent"] == 0,
              st["stats"]["frames_sent"])
        check("state garbled-line", st["state"] == "garbled-line", st["state"])
        check("warning names the baud rate", any("baud" in w for w in st["warnings"]),
              st["warnings"])
        check("join hint names the baud rate", "baud rate" in (st["join_hint"] or ""),
              st["join_hint"])
        check("trunk undisturbed", devices[0].transport.in_ring() and bus.collisions == 0,
              bus.collisions)
        transport.stop()
        transport = None
        port = bus.port(name="probe")
        port.baudrate = 9600
        result = probe_baud(port, dwell=0.5)
        check("probe_baud finds 38400", result["baud"] == 38400, result)
        check("probe_baud lists the stations", 3 in next(
            r for r in result["results"] if r["baud"] == 38400)["stations"], result)
    finally:
        stop_all(transport, devices)

    print("== wrong baud on a trunk that powers up later ==")
    bus = SimBus()
    transport = bacpro(bus, mac=1, baud=19200)
    devices = []
    try:
        transport.wait_for_ring(10.0)
        devices = [MstpDevice(bus, mac, dev).start()
                   for mac, dev in zip((3, 5), sim_devices())]
        check("controllers still form their ring", wait_until(
            lambda: devices[0].transport.in_ring() and devices[0].transport.ns == 5, 20.0),
            devices[0].transport.status()["state"])
        wait_until(lambda: transport.status()["state"] == "garbled-line", 10.0)
        sent = transport.stats["frames_sent"]
        time.sleep(1.0)
        check("bacpro falls silent", transport.stats["frames_sent"] == sent,
              (sent, transport.stats["frames_sent"]))
    finally:
        stop_all(transport, devices)


def test_unplug():
    print("== adapter unplugged and plugged back in ==")
    bus, devices = build_trunk(macs=(3,))
    ports = []

    def reopen():
        port = bus.port(name="bacpro")
        ports.append(port)
        return port

    first = bus.port(name="bacpro")
    ports.append(first)
    # An FTDI converter still at its 16 ms latency timer when first plugged in.
    transport = MstpTransport(first, mac=1, baud=bus.baud, reopen=reopen,
                              adapter={"device": "/dev/ttyUSB0", "ftdi": True})
    usage_before = transport.t_usage_timeout
    transport.start()
    client = MstpClient(transport)
    try:
        transport.wait_for_ring(15.0)
        check("read before unplug", client.read_property(3, 8, 1001, NAME) == "AHU-1")
        reopen_port = []
        transport._reopen = lambda: reopen_port.pop() if reopen_port else None
        first.unplug()
        check("link loss noticed", wait_until(lambda: transport.link_state != "up", 3.0),
              transport.link_state)
        st = transport.status()
        check("status explains the unplug, in words",
              "stopped responding" in (st["error"] or "") and "unplugged" in st["error"]
              and "reconnects automatically" in st["error"], st["error"])
        try:
            client.read_property(3, 8, 1001, NAME, timeout=1.0)
            check("requests fail fast while unplugged", False)
        except BacnetError as exc:
            check("requests fail fast while unplugged", "Send failed" in str(exc), exc)
        # ...and replugged after its latency timer was set to 1 ms.
        reopen_port.append((bus.port(name="bacpro"),
                            {"device": "/dev/ttyUSB0", "ftdi": True, "latency_ms": 1}))
        check("link restored on replug", wait_until(lambda: transport.link_state == "up", 4.0))
        check("rejoins the ring", transport.wait_for_ring(15.0))
        check("read after replug", client.read_property(3, 8, 1001, NAME) == "AHU-1")
        check("reconnect counted", transport.stats["reconnects"] == 1, transport.stats)
        check("timing follows the replugged converter's 1 ms latency timer",
              transport.t_usage_timeout < usage_before - 0.02,
              (usage_before, transport.t_usage_timeout))
    finally:
        stop_all(transport, devices)


def test_max_master_hint():
    print("== Max_Master below bacpro's MAC ==")
    bus, devices = build_trunk(macs=(3, 5), max_master=32)
    transport = None
    try:
        wait_until(lambda: all(d.transport.in_ring() for d in devices), 10.0)
        transport = bacpro(bus, mac=50)
        check("not admitted (never polled)", not transport.wait_for_ring(5.0))
        hint = transport.status()["join_hint"] or ""
        check("hint explains Max_Master and suggests MAC 4", "Max_Master" in hint
              and "MAC 4" in hint, hint)
        check("collision-free", bus.collisions == 0, bus.collisions)
    finally:
        stop_all(transport, devices)


def test_rpm_refused_and_loopback():
    print("== ReadPropertyMultiple refused; legacy loopback helper ==")
    bus, devices = build_trunk(macs=(3,), refuse_rpm=True)
    transport = None
    try:
        wait_until(lambda: devices[0].transport.in_ring(), 10.0)
        transport = bacpro(bus, mac=1)
        transport.wait_for_ring(15.0)
        try:
            MstpClient(transport).read_property_multiple(3, [(8, 1001, [NAME])])
            check("RPM refusal surfaces as a BACnet error", False)
        except BacnetError as exc:
            check("RPM refusal surfaces as a BACnet error",
                  "reject" in str(exc).lower() or "unrecognized" in str(exc).lower(), exc)
    finally:
        stop_all(transport, devices)

    transport, device = build_loopback(mac=1, slave_mac=2)
    try:
        transport.wait_for_ring(10.0)
        check("build_loopback still serves reads",
              MstpClient(transport).read_property(2, 8, 1001, NAME) == "AHU-1")
    finally:
        transport.stop()
        device.stop()


# ---------------------------------------------------------------------------
# 3. The USB adapter layer
# ---------------------------------------------------------------------------
def test_rs485():
    print("== USB RS-485 adapter layer ==")
    info = types.SimpleNamespace(device="/dev/ttyUSB7", description="USB-i485",
                                 hwid="USB VID:PID=0403:6001", vid=0x0403, pid=0x6001,
                                 serial_number="NV1", manufacturer="NOVUS", product="USB-i485")
    entry = rs485.describe(info)
    check("NOVUS USB-i485 recognised", entry["novus"] and entry["adapter"] == "NOVUS USB-i485",
          entry)
    check("FTDI chip recognised", entry["ftdi"] and "FTDI" in (entry["chip"] or ""), entry)
    generic = rs485.describe(types.SimpleNamespace(
        device="COM9", description="USB Serial Port", hwid="", vid=0x0403, pid=0x6001,
        serial_number="X", manufacturer="FTDI", product="FT232R USB UART"))
    check("a plain FTDI cable is labelled by its chip", not generic["novus"]
          and generic["adapter"].startswith("FTDI"), generic)

    win = rs485.latency_advice(16, platform="win32")
    check("Windows latency advice points to Device Manager",
          "Device Manager" in win and "Latency Timer" in win, win)
    lin = rs485.latency_advice(16, platform="linux")
    check("Linux latency advice gives sysfs and udev fixes",
          "latency_timer" in lin and "udev" in lin, lin)
    check("no advice at 1 ms", rs485.latency_advice(1, platform="win32") is None)
    check("unknown FTDI latency budgets the 16 ms default",
          rs485.effective_latency({"ftdi": True, "latency_ms": None}) == 0.016)

    check("missing port explained",
          rs485.explain_open_error("COM7", FileNotFoundError(2, "could not open port")).kind
          == "not-found")
    busy = rs485.explain_open_error("COM7", PermissionError(13, "Access is denied."))
    check("busy / denied port explained", busy.kind in ("busy", "permission"), busy)

    rs485.claim("/dev/ttyTEST0", "MS/TP")
    try:
        rs485.claim("/dev/ttyTEST0", "Modbus RTU")
        check("one adapter cannot run MS/TP and Modbus at once", False)
    except rs485.PortOpenError as exc:
        check("one adapter cannot run MS/TP and Modbus at once", exc.kind == "busy", exc)
    rs485.release("/dev/ttyTEST0", "MS/TP")
    check("claim released", rs485.holder("/dev/ttyTEST0") is None)

    opened = {}

    class FakeSerial:
        def open(self):
            opened.update(vars(self))

        def reset_input_buffer(self):
            pass

    ser, details = rs485.open_port("/dev/ttyTEST1", 38400, serial_factory=FakeSerial)
    check("port opened 8N1 without flow control, exclusive",
          opened.get("baudrate") == 38400 and opened.get("parity") == "N"
          and opened.get("bytesize") == 8 and opened.get("stopbits") == 1
          and opened.get("rtscts") is False and opened.get("exclusive") is True, opened)
    check("open_port reports the adapter", "adapter" in details and "warnings" in details,
          details)


# ---------------------------------------------------------------------------
# 4. Server: /api/mstp end to end
# ---------------------------------------------------------------------------
def test_server():
    print("== server over MS/TP ==")
    import server

    bus, devices = build_trunk(macs=(3, 5, 9))
    wait_until(lambda: all(d.transport.in_ring() for d in devices), 10.0)
    real_open = rs485.open_port

    def fake_open(device, baudrate, **kwargs):
        port = bus.port(name="bacpro")
        port.baudrate = baudrate
        return port, {"device": device, "adapter": "NOVUS USB-i485", "novus": True,
                      "ftdi": True, "latency_ms": 1, "latency_source": "test",
                      "warnings": [], "serial_number": "NV1", "vid": 0x0403, "pid": 0x6001}

    rs485.open_port = fake_open
    client = server.app.test_client()
    try:
        bad = client.post("/api/mstp/connect", json={"port": "/dev/ttyUSB0", "mac": 128})
        check("MAC above 127 refused", bad.status_code == 400, bad.get_json())
        bad = client.post("/api/mstp/connect",
                          json={"port": "/dev/ttyUSB0", "mac": 40, "max_master": 30})
        check("Max_Master below own MAC refused", bad.status_code == 400, bad.get_json())
        bad = client.post("/api/mstp/connect", json={"port": "/dev/ttyUSB0", "baud": 12345})
        check("non-MS/TP baud refused", bad.status_code == 400, bad.get_json())

        rs485.claim("/dev/ttyUSB0", "Modbus RTU")
        busy = client.post("/api/mstp/connect", json={"port": "/dev/ttyUSB0"})
        check("port held by Modbus RTU refused", busy.status_code == 409, busy.get_json())
        rs485.release("/dev/ttyUSB0", "Modbus RTU")

        res = client.post("/api/mstp/connect",
                          json={"port": "/dev/ttyUSB0", "baud": "auto", "mac": 1,
                                "join_wait": 15})
        body = res.get_json()
        check("connect with baud auto-detection", res.status_code == 200
              and body.get("baud") == 38400, body)
        check("connect reports the ring joined", body.get("in_ring") is True,
              (body.get("status") or {}).get("join_hint"))
        check("port claimed for MS/TP", rs485.holder("/dev/ttyUSB0") == "MS/TP")

        status = client.get("/api/status").get_json()["mstp"]
        check("/api/status carries the link status", status["connected"]
              and status["status"]["adapter"] == "NOVUS USB-i485", status)

        res = client.get("/api/discover?transport=mstp&timeout=2")
        found = res.get_json().get("devices") or []
        check("discover over MS/TP", sorted(d.get("mac") for d in found) == [3, 5, 9],
              res.get_json())
        check("device summary uses MS/TP limits",
              all(d.get("max_apdu_from_iam") == 480 for d in found), found)

        res = client.get("/api/device?address=mstp:5&instance=2002&refresh=1")
        objects = res.get_json().get("objects") or []
        check("points load over MS/TP", res.status_code == 200 and len(objects) > 3,
              res.get_json())

        res = client.post("/api/write", json={"address": "mstp:3", "object_type": 1,
                                              "instance": 101, "value": 55.5, "priority": 8,
                                              "device_instance": 1001})
        check("write over MS/TP", res.status_code == 200 and res.get_json().get("ok"),
              res.get_json())
        res = client.post("/api/read", json={"address": "mstp:3", "object_type": 1,
                                             "instance": 101, "device_instance": 1001})
        check("read back over MS/TP", abs(res.get_json().get("value", 0) - 55.5) < 0.01,
              res.get_json())
        check("no bus collisions", bus.collisions == 0, bus.collisions)
    finally:
        client.post("/api/mstp/disconnect")
        rs485.open_port = real_open
        for device in devices:
            device.stop()
    check("disconnect releases the port", rs485.holder("/dev/ttyUSB0") is None)


def test_routed():
    """Devices behind a BACnet router on the trunk (ALC Local Access, ARC156)."""
    print("== devices behind a router on the trunk ==")
    import copy

    import server
    from bacnet.mstp import encode_npdu as npdu, parse_npdu
    from bacnet.mstp_sim import MstpRouter, sim_devices

    raw = npdu(b"\x10\x08", False, dnet=0xFFFF, dadr=b"", snet=5, sadr=b"\x10")
    parsed = parse_npdu(raw)
    check("NPDU: DNET, then SNET, then hop count (clause 6.2.2)",
          raw[1] == 0x28 and parsed["dnet"] == 0xFFFF and parsed["snet"] == 5
          and parsed["sadr"] == b"\x10" and parsed["apdu"] == b"\x10\x08", raw.hex())

    bus, devices = build_trunk(macs=(3,))
    templates = sim_devices()
    remote = {}
    for index, sadr in enumerate((0x10, 0x22)):
        device = copy.deepcopy(templates[(index + 1) % len(templates)])
        device["instance"] = 50000 + index
        device["name"] = f"ARC156-{index}"
        remote[sadr] = device
    router = MstpRouter(bus, 7, 5, remote).start()
    wait_until(lambda: router.transport.in_ring() and devices[0].transport.in_ring(), 10.0)
    real_open = rs485.open_port

    def fake_open(device, baudrate, **kwargs):
        port = bus.port(name="bacpro")
        port.baudrate = baudrate
        return port, {"device": device, "adapter": "Carrier / ALC USB Link (USB-L)",
                      "carrier_usb_l": True, "family": "cp210x", "latency_ms": None,
                      "typical_latency_ms": 2, "warnings": [], "vid": 0x10C4, "pid": 0xEA60}

    rs485.open_port = fake_open
    client = server.app.test_client()
    try:
        res = client.post("/api/mstp/connect", json={"port": "COM4", "baud": 38400,
                                                     "mac": 1, "join_wait": 15})
        check("connected", res.status_code == 200 and res.get_json().get("in_ring"),
              res.get_json())
        transport = server.MSTP["transport"]

        local = transport.who_is(timeout=1.0, global_broadcast=False)
        check("a local Who-Is stays on the trunk",
              sorted(d["device_instance"] for d in local) == [devices[0].instance],
              [d["device_instance"] for d in local])

        found = (client.get("/api/discover?transport=mstp&timeout=2").get_json() or {})
        rows = {d["instance"]: d for d in found.get("devices") or []}
        check("scan finds the trunk's controller and both routed devices",
              sorted(rows) == sorted([devices[0].instance, 50000, 50001]), sorted(rows))
        routed = rows.get(50000) or {}
        check("routed device listed with its network, through the router's MAC",
              routed.get("network") == 5 and routed.get("via_router")
              and routed.get("mac") == 7 and routed.get("remote_mac") not in (None, ""),
              routed)
        check("routed device identified (Device object read through the router)",
              routed.get("name") == "ARC156-0", routed.get("name"))

        res = client.get("/api/device?address=mstp:7&instance=50001&refresh=1")
        objects = (res.get_json() or {}).get("objects") or []
        check("points of a routed device load", res.status_code == 200 and len(objects) > 3,
              res.get_json())
        point = next((o for o in objects if o.get("type") == 2), None)
        if point:
            res = client.post("/api/write", json={
                "address": "mstp:7", "object_type": 2, "instance": point["instance"],
                "value": 21.5, "priority": 8, "device_instance": 50001})
            check("write to a routed device", res.status_code == 200
                  and res.get_json().get("ok"), res.get_json())
            value = client.post("/api/read", json={
                "address": "mstp:7", "object_type": 2, "instance": point["instance"],
                "device_instance": 50001}).get_json().get("value")
            check("read back from a routed device", value is not None
                  and abs(float(value) - 21.5) < 0.01, value)
            check("the write reached only the device it named",
                  router.app.remote[b"\x22"].write_log
                  and not router.app.remote[b"\x10"].write_log,
                  (router.app.remote[b"\x22"].write_log, router.app.remote[b"\x10"].write_log))
        else:
            check("routed device has an analog value to write", False, objects[:3])

        ranged = transport.who_is(timeout=1.0, ranges=[(50001, 50001)])
        check("a ranged Who-Is reaches only the devices asked for",
              [d["device_instance"] for d in ranged] == [50001],
              [d["device_instance"] for d in ranged])
        status = transport.status()
        router_row = next((s for s in status["stations"] if s["mac"] == 7), {})
        check("station list marks the router and its network",
              router_row.get("router") and router_row.get("networks") == [5], router_row)
        check("router station not mistaken for a routed device",
              router_row.get("device_instance") is None, router_row)
        check("routed replies were postponed and still delivered",
              status["stats"]["postponed"] >= 1 and status["stats"]["timeouts"] == 0,
              status["stats"])
        check("no bus collisions", bus.collisions == 0, bus.collisions)
    finally:
        client.post("/api/mstp/disconnect")
        rs485.open_port = real_open
        router.stop()
        for device in devices:
            device.stop()


def test_auto_mac():
    """Auto MAC: listen, map the ring, take the address polled soonest."""
    print("== auto MAC ==")
    import server
    from bacnet.mstp import choose_mac

    ring = {"sources": {1, 2, 3}, "next": {1: 2, 2: 3, 3: 1}, "rotation": 0.01,
            "ended": 100.0, "polls": {}}
    pick = choose_mac(ring)
    check("no sweep under way: the address the next sweep starts with",
          pick["mac"] == 4 and pick["after_master"] == 3, pick)
    sweeping = dict(ring, polls={3: [(40, 99.90), (41, 99.93), (42, 99.96)]})
    pick = choose_mac(sweeping, ready_in=0.3)
    check("sweep under way: the address it reaches just after bacpro can answer",
          50 <= pick["mac"] <= 56 and pick["expected_join_s"] < 1.0, pick)
    pick = choose_mac(dict(ring, sources={1, 2, 3, 4}))
    check("an address a slave answered from is never chosen", pick["mac"] == 5, pick)
    pick = choose_mac({"sources": {3, 5, 9}, "next": {3: 5, 5: 9, 9: 3}, "rotation": 0.01,
                       "ended": 1.0})
    check("small gap preferred", pick["mac"] == 4, pick)
    four = {"sources": {2, 3, 7, 12}, "next": {2: 3, 3: 7, 7: 12, 12: 2},
            "rotation": 0.07, "ended": 10.0, "polls": {}}
    pick = choose_mac(four)
    check("a gap between masters beats the one after the highest master "
          "(no 3 s successor search holding the token)",
          pick["mac"] == 4 and pick["successor_search_s"] < 0.2, pick)
    # bacnet-stack sweeps its whole gap in one token hold: a survey hears
    # nothing but master 12 polling, 150 ms a poll, and no token at all.
    polls = {12: [(d, 7.0 + (d - 99) * 0.15) for d in range(99, 119)]}
    pick = choose_mac({"sources": {12}, "next": {}, "masters": [12], "rotation": None,
                       "ended": 7.0 + 19 * 0.15 + 0.05, "polls": polls}, ready_in=0.45)
    check("sweep in one token hold, no token heard: join just ahead of the sweep",
          120 <= pick["mac"] <= 125 and pick["expected_join_s"] < 1.0, pick)
    pick = choose_mac({"sources": set(), "next": {}})
    check("silent line: bacpro will start the ring", pick["mac"] == 1, pick)
    full = choose_mac({"sources": set(range(0, 128)), "next": {1: 2}}, max_master=127)
    check("no free address reported", full["mac"] is None, full)
    pick = choose_mac(dict(ring, sources={1, 2, 3}), max_master=3)
    check("never above Max Master", pick["mac"] is None or pick["mac"] <= 3, pick)

    bus, devices = build_trunk(macs=(1, 2, 3))
    time.sleep(3.0)                     # an established ring, mid-cycle
    real_open = rs485.open_port

    def fake_open(device, baudrate, **kwargs):
        port = bus.port(name="bacpro")
        port.baudrate = baudrate
        return port, {"device": device, "adapter": "test", "latency_ms": 1, "warnings": []}

    rs485.open_port = fake_open
    client = server.app.test_client()
    try:
        started = time.perf_counter()
        body = client.post("/api/mstp/connect", json={"port": "X", "baud": 38400,
                                                      "mac": "auto", "join_wait": 20}
                           ).get_json() or {}
        elapsed = time.perf_counter() - started
        check("auto MAC: a free address chosen", body.get("mac") not in (None, 1, 2, 3)
              and (body.get("mac_choice") or {}).get("reason"), body.get("mac_choice"))
        check(f"auto MAC: joined an established ring in {elapsed:.1f} s",
              body.get("in_ring") and elapsed < 5.0,
              (body.get("status") or {}).get("join_hint"))
        check("auto MAC: no collisions, no MAC clash", bus.collisions == 0
              and not (body.get("status") or {}).get("conflict"), bus.collisions)
    finally:
        client.post("/api/mstp/disconnect")
        rs485.open_port = real_open
        for device in devices:
            device.stop()


def main():
    started = time.perf_counter()
    test_codec()
    test_receiver()
    test_npdu()
    test_rs485()
    test_join_ring()
    test_adapter_quirks()
    test_postponed()
    test_mac_conflict()
    test_empty_trunk_and_late_device()
    test_wrong_baud()
    test_unplug()
    test_max_master_hint()
    test_rpm_refused_and_loopback()
    test_server()
    test_routed()
    test_auto_mac()
    print(f"\n{PASS} passed, {FAIL} failed  ({time.perf_counter() - started:.1f}s)")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
