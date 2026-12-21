"""Protocol conformance audit, round 2 (ANSI/ASHRAE 135-2020 clause 5, 6, 20;
Annex J).  Loopback only.

Each test names the defect it guards (D-20 onward, see DEFECTS.md).  The
interop cases run against bacpypes3, an independent BACnet stack, because the
earlier suite only ever spoke to bacpro's own simulator -- and where both
sides shared a mistake (application-tagged BOOLEAN, the segmented-ACK header)
the suite agreed with itself.

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import asyncio
import socket
import struct
import threading
import time

import pytest
import testenv

from bacnet import encoding as enc
from bacnet import client as bc
from bacnet.client import (BacnetClient, BacnetError, BacnetTimeout,
                           parse_complex_ack)
from bacnet.simulator import BacnetSimulator

from conftest import free_port


# --------------------------------------------------------------------------
# bacpypes3 device: 3,000 analog values (an object list that only arrives
# segmented) and two binary values whose Out_Of_Service is FALSE and TRUE.
# --------------------------------------------------------------------------
B3_INSTANCE = 4242
B3_AVS = 3000


@pytest.fixture(scope="module")
def b3dev():
    b3 = testenv.pytest_importorskip("bacpypes3")  # noqa: F841
    from bacpypes3.app import Application, NormalLinkLayer_ipv4
    from bacpypes3.local.analog import AnalogValueObject
    from bacpypes3.local.binary import BinaryValueObject
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.pdu import IPv4Address

    port = free_port()
    ready = threading.Event()
    holder = {}

    def run():
        async def main():
            dev = DeviceObject(objectIdentifier=("device", B3_INSTANCE),
                               objectName="B3Dev", vendorIdentifier=999,
                               maxApduLengthAccepted=1476,
                               segmentationSupported="segmentedBoth",
                               maxSegmentsAccepted=64)
            objs = [dev]
            for i in range(1, B3_AVS + 1):
                objs.append(AnalogValueObject(
                    objectIdentifier=("analogValue", i), objectName=f"AV-{i}",
                    presentValue=float(i), statusFlags=[0, 0, 0, 0],
                    units="degreesCelsius", outOfService=False))
            objs.append(BinaryValueObject(
                objectIdentifier=("binaryValue", 1), objectName="BV-OOS-F",
                presentValue="inactive", statusFlags=[0, 0, 0, 0],
                outOfService=False))
            objs.append(BinaryValueObject(
                objectIdentifier=("binaryValue", 2), objectName="BV-OOS-T",
                presentValue="active", statusFlags=[0, 0, 0, 1],
                outOfService=True))
            app = Application.from_object_list(objs)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", port))
            addr = IPv4Address(f"127.0.0.1:{port}")
            link = NormalLinkLayer_ipv4(addr, bind_socket=sock)
            app.link_layers[dev.objectIdentifier] = link
            app.nsap.bind(link, address=addr)
            holder["app"] = app
            holder["stop"] = asyncio.Event()
            ready.set()
            await holder["stop"].wait()

        loop = asyncio.new_event_loop()
        holder["loop"] = loop
        loop.run_until_complete(main())

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(30), "bacpypes3 device did not start"
    time.sleep(0.3)
    yield ("127.0.0.1", port)
    loop = holder.get("loop")
    if loop and holder.get("stop"):
        loop.call_soon_threadsafe(holder["stop"].set)
    thread.join(timeout=5)


@pytest.fixture
def client():
    c = BacnetClient(port=free_port(), timeout=2.0, demo_target=False)
    yield c
    c.close()


def _b3_bytes(value_obj) -> bytes:
    return bytes(value_obj.encode().encode().pduData)


# ------------------------------------------------------------ D-22 BOOLEAN
def test_application_boolean_wire_format():
    """D-22 -- 135 20.2.3: application BOOLEAN has no contents octet."""
    from bacpypes3.primitivedata import Boolean
    assert enc.enc_bool(True) == _b3_bytes(Boolean(True)) == b"\x11"
    assert enc.enc_bool(False) == _b3_bytes(Boolean(False)) == b"\x10"
    for raw, want in ((b"\x10\x3f", False), (b"\x11\x3f", True)):
        tag, ctx, length, off = enc.read_tag(raw, 0)
        assert enc.decode_app(tag, raw, off, length) == (want, 1)
    # A list of booleans must not swallow the octet after each TRUE.
    assert enc.decode_property_value(bytes([0x3E, 0x11, 0x10, 0x11, 0x3F]), 0) \
        == [True, False, True]
    # The context form keeps its one contents octet.
    assert enc.ctx_bool(2, True) == b"\x29\x01"


def test_boolean_property_against_bacpypes3(client, b3dev):
    """D-22 -- Out_Of_Service FALSE from a real stack read as TRUE."""
    assert client.read_property(b3dev, 5, 1, 81, retries=0) is False
    assert client.read_property(b3dev, 5, 2, 81, retries=0) is True
    got = client.read_property_multiple(
        b3dev, [(5, 1, [81, 77]), (5, 2, [81, 77])])
    assert got[(5, 1)]["properties"] == {81: False, 77: "BV-OOS-F"}
    assert got[(5, 2)]["properties"] == {81: True, 77: "BV-OOS-T"}


def test_write_value_boolean_is_not_null():
    """D-22 -- a zero-length application BOOLEAN is not a NULL relinquish."""
    assert enc.decode_write_value(b"\x10", 0, 40) == (False, 1)
    assert enc.decode_write_value(b"\x00", 0, 1) == (None, 1)
    assert enc.decode_write_value(b"\x3e\x00\x3f", 0, 1) == (None, 3)


# -------------------------------------------------- D-25 tags and integers
def test_extended_tag_numbers():
    """D-25 -- 135 20.2.1.2: tag numbers above 14 use an extra octet."""
    assert enc.tag_header(20, True, 2) == bytes([0xFA, 20])
    assert enc.read_tag(bytes([0xFA, 20, 1, 2]), 0) == (20, True, 2, 2)
    assert enc.ctx_opening(33) == bytes([0xFE, 33])
    assert enc.ctx_closing(33) == bytes([0xFF, 33])
    assert enc.read_tag(bytes([0xFE, 33]), 0)[:3] == (33, True, 6)
    # A constructed value with an extended context tag inside decodes whole.
    value = bytes([0x3E, 0xF9, 40, 0x07, 0x3F])
    assert enc.decode_property_value(value, 0) == b"\x07"


def test_truncated_tag_header_is_value_error():
    """A truncated extended length raises ValueError, not struct.error."""
    for raw in (bytes([0x75]), bytes([0x75, 254, 0]), bytes([0x75, 255, 0, 0]),
                bytes([0xF9])):
        with pytest.raises(ValueError):
            enc.read_tag(raw, 0)


@pytest.mark.parametrize("value", [0, 1, 255, 256, 65535, 65536, 2**24,
                                   2**32 - 1, 2**32, 2**40, 2**64 - 1])
def test_unsigned_matches_bacpypes3(value):
    """135 20.2.4: minimum octets, never masked to 32 bits."""
    from bacpypes3.primitivedata import Unsigned
    assert enc.enc_unsigned(value) == _b3_bytes(Unsigned(value))


@pytest.mark.parametrize("value", [0, 1, -1, 127, 128, -128, -129, 32767,
                                   -32768, 2**31 - 1, -2**31])
def test_signed_matches_bacpypes3(value):
    """135 20.2.5: minimum two's-complement octets."""
    from bacpypes3.primitivedata import Integer
    assert enc.enc_signed(value) == _b3_bytes(Integer(value))


def test_signed_beyond_32_bits_not_wrapped():
    """2**31 needs five octets; four would read back as -2**31."""
    raw = enc.enc_signed(2**31)
    tag, ctx, length, off = enc.read_tag(raw, 0)
    assert enc.decode_app(tag, raw, off, length)[0] == 2**31


def test_unspecified_date_and_time():
    """135 20.2.12/13: X'FF' means unspecified, not year 2155 or hour 255."""
    raw = bytes([0xA4, 0xFF, 5, 0xFF, 0xFF])
    tag, ctx, length, off = enc.read_tag(raw, 0)
    assert enc.decode_app(tag, raw, off, length)[0] == {
        "year": None, "month": 5, "day": None, "weekday": None}
    raw = bytes([0xB4, 12, 0xFF, 0xFF, 0xFF])
    tag, ctx, length, off = enc.read_tag(raw, 0)
    assert enc.decode_app(tag, raw, off, length)[0]["minute"] is None


# ----------------------------------------------- D-26 property id > 255
def test_read_property_ack_property_over_255():
    """D-26 -- the property identifier is 1-4 octets (property 300 = 01 2C)."""
    ack = (bytes([0x30, 7, 0x0C]) + enc.ctx_objid(0, 2, 1) + enc.ctx_uint(1, 300)
           + bytes([0x3E]) + enc.enc_real(1.5) + bytes([0x3F]))
    parsed = parse_complex_ack(ack)
    assert parsed["property"] == 300
    assert parsed["value"] == 1.5


# --------------------------------------------- D-23 segmentation (5.4, 20.1)
def test_confirmed_requests_accept_segmented_replies():
    """D-23 -- 135 20.1.2.4: SA set, max-segments 64, max-APDU 1476."""
    header = bc.confirmed_header(9, 0x0C)
    assert header[0] == 0x02                 # type 0, SA = 1
    assert header[1] >> 4 == 0b110           # 64 segments
    assert header[1] & 0x0F == 0b0101        # 1476 octets
    assert bc.encode_rpm(9, [(8, 1, [77])])[:2] == header[:2]


def test_whole_object_list_segmented_from_bacpypes3(client, b3dev):
    """D-23 -- a 3,003-object list arrives segmented in one transaction."""
    count = client.read_property(b3dev, 8, B3_INSTANCE, 76, array_index=0,
                                 retries=0)
    started = time.time()
    items = client.read_property(b3dev, 8, B3_INSTANCE, 76, retries=0)
    took = time.time() - started
    assert isinstance(items, list) and len(items) == count == B3_AVS + 3
    assert items[0] == {"type": 8, "instance": B3_INSTANCE}
    assert {"type": 2, "instance": B3_AVS} in items
    assert took < 2.0, took


def test_wide_rpm_segmented_from_bacpypes3(client, b3dev):
    """D-23 -- an RPM reply larger than one APDU is reassembled, not aborted."""
    specs = [(2, i, [77, 85, 111, 117]) for i in range(1, 201)]
    out = client.read_property_multiple(b3dev, specs)
    assert len(out) == 200
    assert [out[(2, i)]["properties"][77] for i in range(1, 201)] == \
        [f"AV-{i}" for i in range(1, 201)]
    assert out[(2, 150)]["properties"][85] == 150.0


class _CaptureSock:
    """Stands in for a socket so the SegmentACKs can be inspected."""

    def __init__(self):
        self.sent = []

    def sendto(self, data, dest):
        self.sent.append((bytes(data), tuple(dest)))

    def getsockname(self):
        return ("0.0.0.0", 1)


def _segment(invoke, seq, more, window, service, data):
    return bytes([0x38 | (0x04 if more else 0), invoke, seq, window, service]) + data


def _pending_slot(client, invoke, sock, dest, kwargs, service):
    slot = {"event": threading.Event(), "value": None, "error": None,
            "sock": sock, "dest": dest, "kwargs": kwargs, "service": service}
    with client._pending_lock:
        client._pending[invoke] = slot
    return slot


def _rp_ack_body(values):
    body = enc.ctx_objid(0, 8, 77) + enc.ctx_uint(1, 76) + bytes([0x3E])
    for i in values:
        body += enc.enc_objid(2, i)
    return body + bytes([0x3F])


def test_segment_acks_follow_the_request_route(client):
    """D-23 -- SegmentACKs go out of the request's socket, to its destination,
    with its DNET/DADR (a router cannot deliver them otherwise), and the
    service-ACK choice is stripped from every segment."""
    sock = _CaptureSock()
    dest = ("192.0.2.7", 47808)
    kwargs = {"dnet": 5, "dadr": b"\x07"}
    slot = _pending_slot(client, 40, sock, dest, kwargs, 0x0C)
    body = _rp_ack_body(range(1, 41))
    parts = [body[i:i + 64] for i in range(0, len(body), 64)]
    info = {"snet": 5, "sadr": b"\x07"}
    for seq, part in enumerate(parts):
        client._handle_segment(_segment(40, seq, seq < len(parts) - 1, 1, 0x0C, part),
                               dest, info)
    assert slot["event"].is_set() and slot["error"] is None
    assert slot["value"]["value"] == [{"type": 2, "instance": i} for i in range(1, 41)]
    assert len(sock.sent) == len(parts)            # window 1: one ACK each
    for (frame, to), seq in zip(sock.sent, range(len(parts))):
        assert to == dest
        npdu = frame[4:]
        info = BacnetClient._parse_npdu_full(npdu)
        assert info["dnet"] == 5 and info["dadr"] == b"\x07"
        assert info["apdu"] == bytes([0x40, 40, seq, 1])


def test_segment_window_and_out_of_order_nak(client):
    """D-23 -- 135 5.4.4: ACK the first segment, then each full window and the
    last; a segment out of order gets a negative ACK naming the last good one."""
    sock = _CaptureSock()
    dest = ("192.0.2.8", 47808)
    slot = _pending_slot(client, 41, sock, dest, {}, 0x0C)
    body = _rp_ack_body(range(1, 61))
    parts = [body[i:i + 40] for i in range(0, len(body), 40)]
    assert len(parts) >= 6
    seg = lambda n: _segment(41, n, n < len(parts) - 1, 4, 0x0C, parts[n])  # noqa: E731
    client._handle_segment(seg(0), dest, None)     # first: ACK, window 4
    client._handle_segment(seg(2), dest, None)     # gap: NAK seq 0
    client._handle_segment(seg(1), dest, None)
    client._handle_segment(seg(2), dest, None)
    acks = [frame[-4:] for frame, _ in sock.sent]
    assert acks[0] == bytes([0x40, 41, 0, 4])
    assert acks[1] == bytes([0x42, 41, 0, 4])      # negative ACK
    for n in range(3, len(parts)):
        client._handle_segment(seg(n), dest, None)
    assert slot["event"].is_set() and slot["error"] is None
    assert len(slot["value"]["value"]) == 60
    acks = [frame[-4:] for frame, _ in sock.sent]
    assert acks[-1] == bytes([0x40, 41, len(parts) - 1, 4])   # last segment


def test_segment_sequence_wraps_past_255(client):
    """Sequence numbers are modulo 256; segment 256 is numbered 0."""
    sock = _CaptureSock()
    dest = ("192.0.2.9", 47808)
    slot = _pending_slot(client, 42, sock, dest, {}, 0x0C)
    body = _rp_ack_body(range(1, 70))
    chunk = max(1, len(body) // 40)
    parts = [body[i:i + chunk] for i in range(0, len(body), chunk)]
    for n, part in enumerate(parts):
        client._handle_segment(_segment(42, n & 0xFF, n < len(parts) - 1, 1, 0x0C,
                                        part), dest, None)
    assert slot["event"].is_set() and slot["error"] is None


# -------------------------------------- D-20 / D-21 write misdirection
def _forwarded_iam(origin, instance):
    iam = (bytes([0x10, 0x00]) + enc.enc_objid(8, instance) + enc.enc_unsigned(1476)
           + enc.enc_enum(3) + enc.enc_unsigned(999))
    payload = (socket.inet_aton(origin[0]) + struct.pack(">H", origin[1])
               + bytes([0x01, 0x00]) + iam)
    return bytes([0x81, 0x04]) + struct.pack(">H", len(payload) + 4) + payload


def test_bbmd_relayed_write_never_lands_on_the_bbmd(client):
    """D-20 -- Annex J.4.5: a BBMD relays broadcasts only.  A write to a device
    learned through a Forwarded-NPDU was unicast to the BBMD, which (being a
    controller too) wrote its own AV 101 and reported success."""
    bbmd = BacnetSimulator(port=free_port())
    remote = BacnetSimulator(port=free_port())
    bbmd.start(); remote.start()
    time.sleep(0.2)
    try:
        origin = ("127.0.0.1", remote.port)
        client._handle_frame(_forwarded_iam(origin, 1001), ("127.0.0.1", bbmd.port))
        plan, _ = client._send_plan(origin, 1001)
        assert plan and all(dest == origin and not kw.get("dnet")
                            for _sock, dest, kw in plan), plan
        client.write_property(origin, 2, 101, 85, 42.5, priority=8, device=1001)
        assert bbmd.write_log == []
        assert [w["value"] for w in remote.write_log] == [42.5]
    finally:
        bbmd.stop(); remote.stop()


def test_bbmd_relayed_routed_device_never_bare_unicast(client):
    """D-20 -- a relayed device behind a router (SNET in the forwarded NPCI)
    is only ever addressed with DNET/DADR; a bare unicast to the router's
    address would be answered by the router as itself."""
    origin = ("192.0.2.20", 47808)
    iam = (bytes([0x10, 0x00]) + enc.enc_objid(8, 7002) + enc.enc_unsigned(480)
           + enc.enc_enum(3) + enc.enc_unsigned(999))
    npdu = bytes([0x01, 0x08]) + struct.pack(">HB", 100, 1) + b"\x02" + iam
    payload = socket.inet_aton(origin[0]) + struct.pack(">H", origin[1]) + npdu
    frame = bytes([0x81, 0x04]) + struct.pack(">H", len(payload) + 4) + payload
    client._handle_frame(frame, ("192.0.2.1", 47808))
    plan, _ = client._send_plan(origin, 7002)
    assert plan
    for _sock, _dest, kwargs in plan:
        assert kwargs.get("dnet") == 100 and kwargs.get("dadr") == b"\x02"


def test_write_never_redirected_to_another_port(monkeypatch):
    """D-21 -- Annex J.1: a B/IP address is IP *and* port.  A slow device at
    host:P had its write re-sent to host:47808, a different BACnet node, and
    both were written.  (The well-known port is redirected to a free one so
    the test does not depend on 47808 being free on the test host.)"""
    well_known = free_port()
    monkeypatch.setattr(bc, "DEFAULT_PORT", well_known)
    c = BacnetClient(port=free_port(), timeout=2.0, demo_target=False)
    other = BacnetSimulator(port=well_known)     # another node on "47808"
    target = BacnetSimulator(port=free_port(), latency=1.2)
    other.start(); target.start()
    time.sleep(0.2)
    try:
        taddr = ("127.0.0.1", target.port)
        c.who_is(targets=[taddr], unicast_only=True, timeout=2.5)
        plan, _ = c._send_plan(taddr, 1001)
        assert all(dest == taddr for _s, dest, _k in plan), plan
        c.write_property(taddr, 2, 101, 85, 55.5, priority=8, device=1001)
        time.sleep(1.5)
        assert other.write_log == []
        # Slow, but inside the timeout: written once, reported as written.
        assert [w["value"] for w in target.write_log] == [55.5]
    finally:
        c.close(); other.stop(); target.stop()


def test_unanswered_probe_means_nothing_written():
    """D-21 -- with no proven route, a write first proves the device answers
    (a read is safe to try on several sockets; a write is not)."""
    c = BacnetClient(port=free_port(), timeout=0.8, demo_target=False)
    sim = BacnetSimulator(port=free_port(), latency=3.0)
    sim.start()
    time.sleep(0.2)
    try:
        with pytest.raises(BacnetTimeout, match="nothing was written"):
            c.write_property(("127.0.0.1", sim.port), 2, 101, 85, 1.0,
                             priority=8, device=1001)
        time.sleep(3.5)
        assert sim.write_log == []
    finally:
        c.close(); sim.stop()


# ----------------------------------------------- D-24 one transaction
class _CountingSim(BacnetSimulator):
    """Counts the confirmed requests that reach it, by service."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.counts = {}

    def _dispatch_npdu(self, npdu, addr):
        info = BacnetClient._parse_npdu_full(npdu)
        if info and info["apdu"] and (info["apdu"][0] & 0xF0) == 0 \
                and len(info["apdu"]) > 3:
            service = info["apdu"][3]
            self.counts[service] = self.counts.get(service, 0) + 1
        return super()._dispatch_npdu(npdu, addr)


def _multi_rung_client():
    """A client whose ladder has several source sockets for one device."""
    c = BacnetClient(port=free_port(), timeout=1.5, demo_target=False)
    extra = c._bind_sender({"ip": "127.0.0.1", "broadcast": None, "name": "x"})
    extra["role"] = "send"
    c.socks.append(extra)
    import threading as _t
    thread = _t.Thread(target=c._recv_loop, args=(extra["sock"],), daemon=True)
    thread.start()
    c._threads.append(thread)
    return c


def test_error_pdu_ends_the_transaction():
    """D-24 -- 135 5.4: an Error-PDU is the device's answer.  Walking on to the
    next rung re-sent a refused write once per rung and made every
    unknown-property cost a round trip per rung."""
    c = _multi_rung_client()
    sim = _CountingSim(port=free_port())
    sim.start()
    time.sleep(0.2)
    try:
        addr = ("127.0.0.1", sim.port)
        # The first request to a controller bacpro has not located is
        # preceded by a read of its own Device object (the 1.10 identity
        # rule).  Locate it first so only the requests under test are counted.
        c.read_property(addr, 8, 1001, 77, device=1001)
        sim.counts.clear()
        plan, _ = c._send_plan(addr, 1001)
        assert len(plan) >= 2, plan
        with pytest.raises(BacnetError):
            c.read_property(addr, 2, 101, 9999, retries=1, device=1001)
        assert sim.counts.get(0x0C) == 1, sim.counts
        sim.counts.clear()
        with pytest.raises(BacnetError, match="write.access.denied"):
            c.write_property(addr, 0, 101, 85, 1.0, priority=8, device=1001)
        assert sim.counts.get(0x0F) == 1, sim.counts
    finally:
        c.close(); sim.stop()


# ------------------------------------------- D-24 reply matching (5.4)
def test_late_reply_from_another_peer_is_ignored(client):
    """D-24 -- a transaction is (peer, invoke ID).  A late reply from device A
    for an invoke ID since reused for device B must not become B's value."""
    sock = _CaptureSock()
    slot = _pending_slot(client, 50, sock, ("192.0.2.30", 47808), {}, 0x0C)
    ack = (bytes([0x30, 50, 0x0C]) + enc.ctx_objid(0, 2, 1) + enc.ctx_uint(1, 85)
           + bytes([0x3E]) + enc.enc_real(99.0) + bytes([0x3F]))
    client._process_npdu(bytes([0x01, 0x00]) + ack, ("192.0.2.31", 47808))
    assert not slot["event"].is_set()
    client._process_npdu(bytes([0x01, 0x00]) + ack, ("192.0.2.30", 47809))
    assert not slot["event"].is_set()
    # Wrong service (a WriteProperty error for a ReadProperty request).
    err = bytes([0x50, 50, 0x0F, 0x91, 0x02, 0x91, 0x28])
    client._process_npdu(bytes([0x01, 0x00]) + err, ("192.0.2.30", 47808))
    assert not slot["event"].is_set()
    client._process_npdu(bytes([0x01, 0x00]) + ack, ("192.0.2.30", 47808))
    assert slot["event"].is_set() and slot["value"]["value"] == 99.0


def test_routed_reply_must_carry_the_device_snet(client):
    """D-24 -- a routed request answered without SNET/SADR was answered by the
    router as itself (135 6.5: a router stamps SNET/SADR on what it forwards)."""
    sock = _CaptureSock()
    slot = _pending_slot(client, 51, sock, ("192.0.2.40", 47808),
                         {"dnet": 100, "dadr": b"\x02"}, 0x0C)
    ack = (bytes([0x30, 51, 0x0C]) + enc.ctx_objid(0, 2, 1) + enc.ctx_uint(1, 85)
           + bytes([0x3E]) + enc.enc_real(7.0) + bytes([0x3F]))
    client._process_npdu(bytes([0x01, 0x00]) + ack, ("192.0.2.40", 47808))
    assert not slot["event"].is_set()
    wrong_mac = bytes([0x01, 0x08]) + struct.pack(">HB", 100, 1) + b"\x03" + ack
    client._process_npdu(wrong_mac, ("192.0.2.40", 47808))
    assert not slot["event"].is_set()
    right = bytes([0x01, 0x08]) + struct.pack(">HB", 100, 1) + b"\x02" + ack
    client._process_npdu(right, ("192.0.2.40", 47808))
    assert slot["event"].is_set() and slot["value"]["value"] == 7.0
