"""MS/TP over RS-485 tests using an in-memory loopback bus.

Exercises the real data-link layer: CRC-16 framing, token passing,
Poll-For-Master, Who-Is, ReadProperty and WriteProperty to a slave.

Run:  PYTHONPATH=. python3 test_mstp.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import time

from bacnet.constants import PROPERTIES
from bacnet.mstp import (
    crc16,
    crc_header,
    crc_data,
    build_frame,
    parse_frame,
    FRAME_DATA_EXPECTING_REPLY,
)
from bacnet.mstp_sim import build_loopback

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


def test_framing():
    print("== frame codec ==")
    payload = bytes([0x01, 0x02, 0x03, 0x04])
    frame = build_frame(FRAME_DATA_EXPECTING_REPLY, 5, 1, payload)
    check("preamble 55 FF", frame[:2] == b"\x55\xff", frame[:2])
    check("frame type byte", frame[2] == FRAME_DATA_EXPECTING_REPLY, frame[2])
    check("length = data + 2", frame[5:7] == (len(payload) + 2).to_bytes(2, "big"), frame[5:7])
    parsed = parse_frame(frame)
    check("round-trip type", parsed[0] == FRAME_DATA_EXPECTING_REPLY, parsed[0])
    check("round-trip dest/src", (parsed[1], parsed[2]) == (5, 1), parsed[1:3])
    check("round-trip payload", parsed[3] == payload, parsed[3])
    check("consumed == frame length", parsed[4] == len(frame), parsed[4])

    corrupt = bytearray(frame)
    corrupt[-1] ^= 0xFF
    check("corrupt frame flagged", parse_frame(bytes(corrupt))[0] in ("bad-crc", "bad-length"))

    # Reference values from bacnet-stack src/bacnet/datalink/crc.c
    check("header CRC (BACnet std)", crc_header(bytes([0x00, 0x10, 0x05, 0x00, 0x02])) == 0x73,
          hex(crc_header(bytes([0x00, 0x10, 0x05, 0x00, 0x02]))))
    check("data CRC (BACnet std)", crc_data(bytes([0x01, 0x22, 0x30])) == 0xBD10,
          hex(crc_data(bytes([0x01, 0x22, 0x30]))))
    check("data CRC alias", crc16(bytes([0x01, 0x22, 0x30])) == 0xBD10)


def test_loopback():
    print("== master/slave loopback ==")
    transport, slave = build_loopback(mac=1, slave_mac=2, max_master=127)
    transport.start()
    slave.start()
    time.sleep(0.3)
    try:
        found = transport.who_is(timeout=2.0)
        macs = sorted({iam["mac"] for iam in found})
        check("slave answers Who-Is over MS/TP", macs == [2], macs)
        check("slave reports its three devices", len(found) == 3, len(found))
        if not found:
            return
        iam = found[0]
        check("I-Am carries device instance", iam["device_instance"] > 0, iam)

        from bacnet.mstp import MstpClient
        client = MstpClient(transport)

        name = client.read_property(2, 8, iam["device_instance"], PROPERTIES["object-name"])
        check("ReadProperty object-name over MS/TP", isinstance(name, str) and bool(name), name)

        pv = client.read_property(2, 1, 101, PROPERTIES["present-value"])
        check("ReadProperty present-value over MS/TP", isinstance(pv, (int, float)), pv)

        rpm = client.read_property_multiple(
            2, [(8, iam["device_instance"],
                 [PROPERTIES["object-name"], PROPERTIES["vendor-name"]])])
        entry = rpm.get((8, iam["device_instance"]), {})
        check("ReadPropertyMultiple over MS/TP",
              entry.get("properties", {}).get(PROPERTIES["object-name"]) == name, entry)

        ok = client.write_property(2, 1, 101, PROPERTIES["present-value"], 42.5, priority=8)
        check("WriteProperty over MS/TP acknowledged", ok is True, ok)
        pv2 = client.read_property(2, 1, 101, PROPERTIES["present-value"])
        check("value applied over MS/TP", abs(pv2 - 42.5) < 0.01, pv2)

        prio = client.read_property(2, 1, 101, PROPERTIES["priority-array"])
        check("priority array readable over MS/TP",
              isinstance(prio, list) and len(prio) == 16, prio)

        client.write_property(2, 1, 101, PROPERTIES["present-value"], None, priority=8)
        pv3 = client.read_property(2, 1, 101, PROPERTIES["present-value"])
        check("relinquish over MS/TP", abs(pv3 - 42.5) > 0.01, pv3)

        stats = transport.status()["stats"]
        print("   stats:", stats)
        check("token traffic observed", stats["tokens"] > 0, stats)
        check("no CRC errors", stats["crc_errors"] == 0, stats["crc_errors"])
        check("frames received", stats["frames_received"] > 0, stats["frames_received"])
    finally:
        slave.stop()
        transport.stop()


class ScriptNode:
    """A scripted MS/TP master on the far end of a FakeSerial pair."""

    def __init__(self, serial, mac, on_frame):
        import threading
        self.serial, self.mac, self.on_frame = serial, mac, on_frame
        self.buffer = b""
        self.seen = []
        self.running = True
        threading.Thread(target=self.loop, daemon=True).start()

    def send(self, ftype, dest, data=b"", src=None):
        self.serial.write(build_frame(ftype, dest, self.mac if src is None else src, data))

    def loop(self):
        while self.running:
            n = self.serial.in_waiting
            if not n:
                time.sleep(0.002)
                continue
            self.buffer += self.serial.read(n)
            while True:
                parsed = parse_frame(self.buffer)
                if not parsed:
                    break
                ftype, dest, src, data, used = parsed
                self.buffer = self.buffer[used:]
                if isinstance(ftype, int):
                    self.seen.append((ftype, dest, src))
                    self.on_frame(self, ftype, dest, src, data)


def test_live_bus_safety():
    from bacnet.mstp import (MstpTransport, MstpClient, FRAME_TOKEN,
                             FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL,
                             FRAME_REPLY_POSTPONED, FRAME_DATA_NOT_EXPECTING_REPLY,
                             npdu_to_apdu, apdu_to_npdu)
    from bacnet.mstp_sim import make_bus
    import threading
    print("== live-bus safety ==")

    # 1. An active ring (10 <-> 20) that never polls us: we must stay silent.
    ours, far = make_bus()
    node = ScriptNode(far, 10, lambda *a: None)
    stop = threading.Event()

    def ring():
        while not stop.is_set():
            node.send(FRAME_TOKEN, 20, src=10)
            time.sleep(0.015)
            node.send(FRAME_TOKEN, 10, src=20)
            time.sleep(0.015)
    threading.Thread(target=ring, daemon=True).start()
    t = MstpTransport(ours, mac=5, listen_time=0.3)
    t.start()
    time.sleep(1.6)
    check("never transmits on a live ring it was not polled into",
          t.stats["frames_sent"] == 0 and not node.seen, (t.stats, node.seen[:3]))
    check("learns the masters on the trunk", {10, 20} <= set(t.status()["masters_seen"]),
          t.status()["masters_seen"])
    # The ring polls our MAC: now we may answer.
    node.send(FRAME_POLL_FOR_MASTER, 5, src=20)
    time.sleep(0.2)
    check("answers Poll-For-Master once joined",
          (FRAME_REPLY_TO_POLL, 20, 5) in node.seen, node.seen[-3:])
    stop.set(); t.stop(); node.running = False

    # 2. Duplicate MAC during the listen phase: refuse to join.
    ours, far = make_bus()
    node = ScriptNode(far, 7, lambda *a: None)
    t = MstpTransport(ours, mac=7, listen_time=0.5)
    t.start()
    time.sleep(0.1)
    node.send(FRAME_TOKEN, 9, src=7)
    time.sleep(1.2)
    check("duplicate MAC detected", bool(t.fault) and "already used" in t.fault, t.fault)
    check("nothing sent with a duplicate MAC", t.stats["frames_sent"] == 0, t.stats)
    try:
        t.request(b"\x10\x08", 0xFF, expecting_reply=False, timeout=0.5)
        refused = False
    except Exception:
        refused = True
    check("requests refused while faulted", refused)
    t.stop(); node.running = False

    # 3. Reply-Postponed: the token is released immediately and the late reply
    #    (sent when the device next holds the token) is still delivered.
    ours, far = make_bus()
    pending = {}
    holds = []

    def device(node, ftype, dest, src, data):
        if dest != node.mac:
            return
        if ftype == FRAME_POLL_FOR_MASTER:
            node.send(FRAME_REPLY_TO_POLL, src)
        elif ftype == 5:   # DATA_EXPECTING_REPLY
            apdu = npdu_to_apdu(data)
            pending["invoke"] = apdu[2]
            pending["at"] = time.time()
            node.send(FRAME_REPLY_POSTPONED, src)
        elif ftype == FRAME_TOKEN:
            if "at" in pending:
                holds.append(time.time() - pending.pop("at"))
            if "invoke" in pending:
                ack = bytes([0x30, pending.pop("invoke"), 0x0C]) + bytes.fromhex(
                    "0c00400065194d3e7503004f4b3f")
                node.send(FRAME_DATA_NOT_EXPECTING_REPLY, src, apdu_to_npdu(ack))
            node.send(FRAME_TOKEN, src)
    node = ScriptNode(far, 2, device)
    t = MstpTransport(ours, mac=1, max_master=4, listen_time=0.1)
    t.start()
    t.wait_joined(2)
    value = None
    try:
        value = MstpClient(t).read_property(2, 0, 101, 77, timeout=2.0, retries=0,
                                            device=12345)
    except Exception as exc:  # noqa: BLE001
        value = exc
    check("late reply after Reply-Postponed is delivered", value == "OK", value)
    check("token released right after Reply-Postponed",
          bool(holds) and max(holds) < 0.25, holds)
    t.stop(); node.running = False

    # 4. Echoing adapter: our own frames come back; no fault, still works.
    import queue
    from bacnet.mstp_sim import FakeSerial, MstpSlaveSim
    a_to_b, b_to_a = queue.Queue(), queue.Queue()

    class Echo(FakeSerial):
        def write(self, data):
            self.rx.put(bytes(data))
            return super().write(data)
    ours, far = Echo(b_to_a, a_to_b), FakeSerial(a_to_b, b_to_a)
    slave = MstpSlaveSim(far, mac=2, master_mac=1)
    slave.start()
    t = MstpTransport(ours, mac=1, listen_time=0.1)
    t.start()
    t.wait_joined(2)
    try:
        name = MstpClient(t).read_property(2, 1, 101, PROPERTIES["object-name"])
    except Exception as exc:  # noqa: BLE001
        name = exc
    check("echoing adapter is not taken for a duplicate MAC",
          t.fault is None and isinstance(name, str), (t.fault, name))
    check("echoes recognised", t.stats["echoes"] > 0, t.stats)
    t.stop(); slave.stop()

    # 5. Next master far away (gap > 32 addresses): the token is still passed.
    ours, far = make_bus()

    def master60(node, ftype, dest, src, data):
        if dest != node.mac:
            return
        if ftype == FRAME_POLL_FOR_MASTER:
            node.send(FRAME_REPLY_TO_POLL, src)
        elif ftype == FRAME_TOKEN:
            node.send(FRAME_TOKEN, src)
    node = ScriptNode(far, 60, master60)
    t = MstpTransport(ours, mac=1, max_master=127, listen_time=0.1)
    t.start()
    deadline = time.time() + 12
    while time.time() < deadline and t.status()["next_station"] != 60:
        time.sleep(0.05)
    check("finds a successor 59 addresses away", t.status()["next_station"] == 60,
          t.status())
    time.sleep(0.3)
    tokens_to_60 = sum(1 for f in node.seen if f[0] == FRAME_TOKEN)
    check("token circulates with the far master", tokens_to_60 > 3, tokens_to_60)
    t.stop(); node.running = False

    # 6. Configuration guards.
    try:
        MstpTransport(ours, mac=90, max_master=40)
        bad = False
    except ValueError:
        bad = True
    check("MAC above Max Master refused", bad)


def test_who_is_range_encoding():
    print("== MS/TP Who-Is range ==")
    from bacnet.mstp import MstpTransport
    sent = {}

    class Grab(MstpTransport):
        def request(self, apdu, dest, expecting_reply=True, timeout=3.0):
            sent["apdu"] = apdu
            return b""
    t = Grab(None, mac=1)
    t.who_is(low=1000, high=1000, timeout=0)
    check("range limits are context Unsigned (16.10.1)",
          sent["apdu"] == bytes.fromhex("1008 0a03e8 1a03e8".replace(" ", "")), sent["apdu"].hex())


def main():
    test_framing()
    test_loopback()
    test_live_bus_safety()
    test_who_is_range_encoding()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
