"""MS/TP conformance tests (ASHRAE 135-2020 clause 9).

Each test pins one rule of the data link that the original implementation
broke.  Byte vectors come from the bacnet-stack reference unit tests and the
worked token example quoted below; the clause numbers in this file are not
verified against the standard (clause not verified).

The data link under test is the one adopted from friendly-bohr (a receive
state machine fed octet chunks, ``FrameReceiver``).  The tests written for the
old tuple decoder were rewritten to assert the same behaviour through the new
receiver: see the commit that adopted the stack.

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import queue
import threading
import time

import pytest
import testenv

from bacnet import mstp
from bacnet.client import BacnetTimeout
from bacnet.mstp import (
    BROADCAST_MAC, FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY,
    FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL, FRAME_TOKEN, MstpClient,
    FrameReceiver, MstpTransport, apdu_to_npdu,
    build_frame, npdu_to_apdu,
)
from bacnet.mstp_sim import FakeSerial, MstpSlaveSim, make_bus, make_trunk


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _frames(trunk, writer_index=None):
    """Decode the trunk log into ``(time, writer, type, dest, src, data)``."""
    out = []
    receivers = {}
    for at, writer, chunk in list(trunk.log):
        if writer_index is not None and writer != writer_index:
            continue
        receiver = receivers.setdefault(writer, FrameReceiver())
        for kind, frame in receiver.feed(chunk, at):
            if kind == "frame":
                out.append((at, writer, frame.frame_type, frame.dest, frame.src,
                            frame.data))
    return out


def _decode(stream: bytes):
    """Every receive event for *stream*: ``("frame", (type, dest, src, data))``
    or ``("invalid", reason)``."""
    out = []
    for kind, value in FrameReceiver().feed(bytes(stream), 0.0):
        if kind == "frame":
            value = (value.frame_type, value.dest, value.src, value.data)
        out.append((kind, value))
    return out


class _Capture:
    """A serial port that records what is written and never answers."""

    baudrate = 38400

    def __init__(self):
        self.written = []
        self.in_waiting = 0

    def read(self, size=1):
        return b""

    def write(self, data):
        self.written.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def close(self):
        pass


class _EchoSerial(FakeSerial):
    """An RS-485 adapter that hears its own transmissions."""

    def write(self, data):
        self.rx.put(bytes(data))
        return super().write(data)


def _ring(trunk_serials, macs, stop, period=0.02):
    """Two foreign masters passing the token between themselves forever."""
    a, b = trunk_serials
    ma, mb = macs

    def run():
        turn = 0
        while not stop.is_set():
            port, src, dest = (a, ma, mb) if turn % 2 == 0 else (b, mb, ma)
            port.write(build_frame(FRAME_TOKEN, dest, src))
            turn += 1
            time.sleep(period)
            # drain so queues do not grow
            a.read(a.in_waiting)
            b.read(b.in_waiting)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------------------
# Frame codec (clause 9.3, Annex G)
# ---------------------------------------------------------------------------
def test_token_frame_matches_standard_vector():
    """A Token from 0x05 to 0x10 is exactly 55 FF 00 10 05 00 00 8C."""
    assert build_frame(FRAME_TOKEN, 0x10, 0x05) == bytes.fromhex("55FF001005" "0000" "8C")


def test_length_counts_data_only_and_crc_is_lsb_first():
    data = bytes([0x01, 0x22, 0x30])
    frame = build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data)
    assert frame[5:7] == b"\x00\x03"
    assert frame[8:11] == data
    assert frame[11:13] == bytes([0x10, 0xBD])   # CRC 0xBD10, LSB first
    assert len(frame) == 13


def test_zero_length_frames_have_no_data_crc():
    for frame_type in (FRAME_TOKEN, FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL,
                       mstp.FRAME_REPLY_POSTPONED):
        frame = build_frame(frame_type, 3, 4)
        assert len(frame) == 8
        assert frame[5:7] == b"\x00\x00"


def test_back_to_back_frames_parse_independently():
    """Old framing read the next frame's preamble as a data CRC."""
    stream = (build_frame(FRAME_TOKEN, 2, 1)
              + build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2, b"\x01\x00\x10\x08")
              + build_frame(FRAME_POLL_FOR_MASTER, 3, 1))
    assert _decode(stream) == [
        ("frame", (FRAME_TOKEN, 2, 1, b"")),
        ("frame", (FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2, b"\x01\x00\x10\x08")),
        ("frame", (FRAME_POLL_FOR_MASTER, 3, 1, b""))]


def test_bad_header_crc_resynchronises():
    good = build_frame(FRAME_TOKEN, 2, 1)
    bad = bytearray(build_frame(FRAME_TOKEN, 9, 1))
    bad[7] ^= 0x01
    stream = bytes(bad) + good
    events = _decode(stream)
    assert events[0] == ("invalid", "header CRC")
    assert events[-1] == ("frame", (FRAME_TOKEN, 2, 1, b""))
    assert [e for e in events if e[0] == "frame"] == [("frame", (FRAME_TOKEN, 2, 1, b""))]


def test_oversize_frame_skipped_whole():
    header = bytes([0x05, 0x02, 0x01, 0x02, 0x00])          # Length 512
    oversize = b"\x55\xff" + header + bytes([mstp.crc_header(header)])
    oversize += bytes(512) + b"\x00\x00"
    stream = oversize + build_frame(FRAME_TOKEN, 2, 1)
    receiver = FrameReceiver()
    events = [(kind, value) for kind, value in receiver.feed(oversize, 0.0)]
    assert [kind for kind, _ in events] == ["invalid"], events
    assert not receiver.busy, "the whole oversize frame was consumed"
    assert _decode(stream)[-1] == ("frame", (FRAME_TOKEN, 2, 1, b""))


def _long_frame(length: int, data: bytes) -> bytes:
    header = bytes([FRAME_DATA_EXPECTING_REPLY, 0x02, 0x01, length >> 8, length & 0xFF])
    crc = mstp.crc_data(data)
    return (b"\x55\xff" + header + bytes([mstp.crc_header(header)]) + data
            + bytes([crc & 0xFF, crc >> 8]))


def test_standard_frame_longer_than_501_octets_is_refused_even_with_a_good_crc():
    """A standard (non-COBS) frame carries at most 501 data octets; a longer
    one is not delivered, whatever its CRC."""
    frame = _long_frame(512, bytes(512))
    events = _decode(frame + build_frame(FRAME_TOKEN, 2, 1))
    assert events == [("invalid", "frame too long"),
                      ("frame", (FRAME_TOKEN, 2, 1, b""))], events


def test_frame_too_long_to_receive_is_skipped_not_searched_for_frames():
    """A header announcing more data than we can hold: the data octets are
    skipped (bacnet-stack's SKIP_DATA state), so a token-shaped run of octets
    inside them is never mistaken for a real Token."""
    fake = build_frame(FRAME_TOKEN, 9, 8)
    data = bytes(100) + fake + bytes(3000 - 100 - len(fake))
    events = _decode(_long_frame(3000, data) + build_frame(FRAME_TOKEN, 2, 1))
    assert events == [("invalid", "frame too long"),
                      ("frame", (FRAME_TOKEN, 2, 1, b""))], events


def test_skipping_a_long_frame_still_stops_at_frame_abort():
    receiver = FrameReceiver()
    header = bytes([FRAME_DATA_EXPECTING_REPLY, 0x02, 0x01, 0x0B, 0xB8])
    receiver.feed(b"\x55\xff" + header + bytes([mstp.crc_header(header)]) + bytes(10), 0.0)
    assert receiver.busy
    assert receiver.poll(mstp.T_FRAME_ABORT + 0.05) == [("invalid", "frame abort")]
    events = receiver.feed(build_frame(FRAME_TOKEN, 2, 1), mstp.T_FRAME_ABORT + 0.06)
    assert [(k, v.frame_type) for k, v in events if k == "frame"] == [("frame", FRAME_TOKEN)]


def test_build_frame_refuses_more_than_501_octets():
    build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, bytes(501))
    with pytest.raises(mstp.MstpError):
        build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, bytes(502))


def test_frame_abort_discards_half_frame():
    receiver = FrameReceiver()
    frame = build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2, b"\x01\x00\x10\x08")
    assert receiver.feed(frame[:9], 0.0) == []
    assert receiver.busy
    # Silence longer than Tframe_abort: the half frame is dropped ...
    assert receiver.poll(mstp.T_FRAME_ABORT + 0.05) == [("invalid", "frame abort")]
    assert not receiver.busy
    # ... and the next frame is read on its own, not glued to the old one.
    events = receiver.feed(build_frame(FRAME_TOKEN, 1, 2), mstp.T_FRAME_ABORT + 0.06)
    assert [(k, v.frame_type, v.dest, v.src) for k, v in events] == [
        ("frame", FRAME_TOKEN, 1, 2)]


# ---------------------------------------------------------------------------
# NPDU / APDU on MS/TP
# ---------------------------------------------------------------------------
def test_confirmed_request_npdu_sets_expecting_reply():
    assert apdu_to_npdu(b"\x00\x03\x01\x0c", expecting_reply=True)[:2] == b"\x01\x04"
    assert apdu_to_npdu(b"\x10\x08")[:2] == b"\x01\x00"


def test_mstp_client_header_advertises_480_and_no_segmentation():
    # A real transport on a port that never answers: only its request() is
    # replaced, so the client's route and invoke-ID calls are the real ones.
    # (A bare stand-in with request() alone made every call fail on
    # route_for before anything was sent, and this test checked nothing.)
    sent = []
    transport = MstpTransport(_Capture(), mac=1)

    def request(apdu, dest, expecting_reply=True, timeout=3.0, **route):
        sent.append(apdu)
        raise mstp.MstpReplyLost("captured")

    transport.request = request
    client = MstpClient(transport)
    with pytest.raises(BacnetTimeout):
        client.read_property(2, 0, 1, 85, retries=0)
    with pytest.raises(BacnetTimeout):
        client.read_property_multiple(2, [(0, 1, [85])])
    with pytest.raises(BacnetTimeout):
        client.write_property(2, 1, 1, 85, 1.0, priority=8)
    assert len(sent) == 3, sent
    for apdu in sent:
        assert apdu[0] == 0x00, "SA must be clear: the MS/TP client cannot reassemble"
        assert apdu[1] == 0x03, "max-APDU code 3 = 480 octets"


def test_ranged_who_is_uses_unsigned_limits():
    transport = MstpTransport(_Capture(), mac=1)
    captured = []

    def send(apdu, dest, token_wait=None, **route):
        captured.append((apdu, dest, route))
        return time.perf_counter()

    transport.send = send
    transport._running = True
    transport.who_is(1000, 2000, timeout=0)
    apdu, dest, route = captured[0]
    assert dest == BROADCAST_MAC
    assert apdu == bytes.fromhex("1008" "0A03E8" "1A07D0")
    # Independent oracle: bacpypes3 decodes the same limits.
    bacpypes3 = testenv.pytest_importorskip("bacpypes3.apdu")
    pdu = bacpypes3.UnconfirmedRequestPDU()
    pdu.apduType = 1
    pdu.apduService = 8
    pdu.pduData = bytearray(apdu[2:])
    decoded = bacpypes3.WhoIsRequest.decode(pdu)
    assert (decoded.deviceInstanceRangeLowLimit,
            decoded.deviceInstanceRangeHighLimit) == (1000, 2000)


# ---------------------------------------------------------------------------
# Master node behaviour (clause 9.5.6)
# ---------------------------------------------------------------------------
def _heard(transport, raw: bytes):
    """Hand *raw* octets to the transport as if read from its serial port."""
    transport._on_rx(raw, transport._clock())


def test_frames_for_other_nodes_are_not_answered():
    port = _Capture()
    transport = MstpTransport(port, mac=1, listen_time=0)
    request = apdu_to_npdu(bytes([0x00, 0x03, 0x07, 0x0C]) + b"\x0c\x00\x00\x00\x01\x19\x55", True)
    _heard(transport, build_frame(FRAME_DATA_EXPECTING_REPLY, 5, 9, request))
    _heard(transport, build_frame(FRAME_POLL_FOR_MASTER, 5, 9))
    _heard(transport, build_frame(FRAME_TOKEN, 5, 9))
    assert port.written == []


def test_confirmed_request_to_us_is_rejected_at_once():
    port = _Capture()
    transport = MstpTransport(port, mac=1, listen_time=0)
    request = apdu_to_npdu(bytes([0x00, 0x03, 0x07, 0x0C]) + b"\x0c\x00\x00\x00\x01\x19\x55", True)
    _heard(transport, build_frame(FRAME_DATA_EXPECTING_REPLY, 1, 9, request))
    assert len(port.written) == 1
    ((kind, (frame_type, dest, src, data)),) = _decode(port.written[0])
    assert (frame_type, dest, src) == (FRAME_DATA_NOT_EXPECTING_REPLY, 9, 1)
    assert npdu_to_apdu(data) == bytes([0x60, 0x07, 9])   # Reject, unrecognized-service


def test_reply_must_come_from_the_node_asked():
    transport = MstpTransport(_Capture(), mac=1, listen_time=0)
    pending = mstp._Pending(2, 5)
    transport._pending[(2, 5)] = pending
    simple_ack = bytes([0x20, 0x05, 0x0F])
    npdu = apdu_to_npdu(simple_ack)
    _heard(transport, build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 1, 3, npdu))   # wrong node
    _heard(transport, build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 7, 2, npdu))   # not to us
    assert not pending.event.is_set()
    _heard(transport, build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2, npdu))
    assert pending.event.is_set()
    assert pending.response == simple_ack


def test_never_generates_a_token_while_others_pass_it():
    """A node not yet polled into the ring must stay silent.  The old code
    took the token whenever *it* had not seen one addressed to it for 0.6 s,
    creating a second token on any working trunk."""
    trunk, (ours, a, b) = make_trunk(3)
    transport = MstpTransport(ours, mac=1, max_master=127)
    stop = threading.Event()
    _ring((a, b), (3, 4), stop)
    transport.start()
    try:
        time.sleep(1.6)
    finally:
        stop.set()
        transport.stop()
    assert transport.stats["tokens_generated"] == 0
    assert _frames(trunk, writer_index=0) == [], "bacpro transmitted on a busy trunk"


def test_answers_poll_for_master_and_joins_ring():
    """bacpro answers Poll For Master once it has listened (a MAC clash is
    caught before it transmits), then uses the token it is passed."""
    trunk, (ours, other) = make_trunk(2)
    transport = MstpTransport(ours, mac=1, max_master=127, listen_time=0.3)
    transport.start()
    try:
        other.write(build_frame(FRAME_POLL_FOR_MASTER, 1, 0))
        time.sleep(0.1)
        assert _frames(trunk, writer_index=0) == [], "answered while still listening"
        time.sleep(0.3)
        other.write(build_frame(FRAME_POLL_FOR_MASTER, 1, 0))
        time.sleep(0.1)
        replies = [f for f in _frames(trunk, writer_index=0) if f[2] == FRAME_REPLY_TO_POLL]
        assert replies and replies[0][3] == 0
        other.write(build_frame(FRAME_TOKEN, 1, 0))
        time.sleep(0.15)
        assert transport.stats["tokens"] >= 1
    finally:
        transport.stop()


def test_lost_token_is_regenerated_after_silence():
    trunk, (ours, peer) = make_trunk(2)
    slave = MstpSlaveSim(peer, mac=2, master_mac=1)
    slave.start()
    transport = MstpTransport(ours, mac=1, max_master=127)
    started = time.monotonic()
    transport.start()
    try:
        deadline = started + 3
        while slave.tokens == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert transport.stats["tokens_generated"] == 1
        first = _frames(trunk, writer_index=0)[0]
        # Tno_token + Tslot * TS, and not before
        assert first[0] - started >= mstp.T_NO_TOKEN
        assert first[2] == FRAME_POLL_FOR_MASTER and first[3] == 2
    finally:
        slave.stop()
        transport.stop()


def test_token_released_after_reply_timeout():
    """A silent device must not make us sit on the token for seconds."""
    trunk, (ours, peer) = make_trunk(2)
    slave = MstpSlaveSim(peer, mac=2, master_mac=1)
    slave.silent = True
    slave.start()
    transport = MstpTransport(ours, mac=1, max_master=127)
    transport.start()
    try:
        time.sleep(0.8)
        client = MstpClient(transport)
        with pytest.raises(Exception):
            client.read_property(2, 8, 1001, 77, timeout=1.0, retries=0)
        frames = _frames(trunk, writer_index=0)
        der = [i for i, f in enumerate(frames) if f[2] == FRAME_DATA_EXPECTING_REPLY]
        assert der, "request never sent"
        sent_at = frames[der[0]][0]
        after = frames[der[0] + 1]
        assert after[2] == FRAME_TOKEN
        assert after[0] - sent_at < mstp.T_REPLY_TIMEOUT + 0.15
    finally:
        slave.stop()
        transport.stop()


def test_reply_postponed_answer_is_delivered():
    trunk, (ours, peer) = make_trunk(2)
    slave = MstpSlaveSim(peer, mac=2, master_mac=1, postpone=True)
    slave.start()
    transport = MstpTransport(ours, mac=1, max_master=127)
    transport.start()
    try:
        time.sleep(0.8)
        client = MstpClient(transport)
        value = client.read_property(2, 1, 101, 85, retries=0)
        assert isinstance(value, float)
        assert transport.stats["postponed"] >= 1
        assert transport.stats["timeouts"] == 0
    finally:
        slave.stop()
        transport.stop()


def test_adapter_echo_does_not_confuse_the_master():
    a_to_b, b_to_a = queue.Queue(), queue.Queue()
    ours = _EchoSerial(b_to_a, a_to_b)
    peer = FakeSerial(a_to_b, b_to_a)
    slave = MstpSlaveSim(peer, mac=2, master_mac=1)
    slave.start()
    transport = MstpTransport(ours, mac=1, max_master=127)
    transport.start()
    try:
        time.sleep(0.8)
        client = MstpClient(transport)
        assert isinstance(client.read_property(2, 1, 101, 85), float)
        assert transport.stats["crc_errors"] == 0
    finally:
        slave.stop()
        transport.stop()


def test_sole_master_still_sends_requests():
    port_a, _port_b = make_bus()
    transport = MstpTransport(port_a, mac=1, max_master=4)
    transport.start()
    try:
        deadline = time.monotonic() + 3
        while not transport.status()["sole_master"] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert transport.status()["sole_master"]
        # A broadcast needs no reply: it must be sent promptly.
        started = time.monotonic()
        transport.request(b"\x10\x08", BROADCAST_MAC, expecting_reply=False, timeout=1)
        assert time.monotonic() - started < 0.5
    finally:
        transport.stop()


def test_i_am_on_mstp_reports_480():
    port_a, port_b = make_bus()
    slave = MstpSlaveSim(port_b, mac=2, master_mac=1)
    slave.start()
    transport = MstpTransport(port_a, mac=1)
    transport.start()
    try:
        found = transport.who_is(timeout=1.5)
        assert found and all(r["max_apdu"] == 480 for r in found)
    finally:
        slave.stop()
        transport.stop()


# ---------------------------------------------------------------------------
# Server <-> MS/TP wiring
# ---------------------------------------------------------------------------
@pytest.fixture
def mstp_server(server):
    from bacnet.mstp_sim import MstpDevice, build_loopback, sim_devices
    transport, slave = build_loopback(mac=1, slave_mac=2)
    # One BACnet device per MS/TP node: controller 1001 at MAC 2 and 2002 at
    # MAC 3 (the old two-node slave answered for both from one MAC).
    second = MstpDevice(transport.bus, 3, sim_devices()[1]).start()
    saved = dict(server.MSTP)
    server.MSTP.update({"transport": transport, "client": MstpClient(transport),
                        "port": "sim", "baud": 38400, "mac": 1, "max_master": 127,
                        "connected": True, "error": None})
    server.CACHE.clear()
    assert transport.wait_for_ring(5.0)
    yield server, slave
    second.stop()
    slave.stop()
    transport.stop()
    server.MSTP.clear()
    server.MSTP.update(saved)
    server.CACHE.clear()


def test_server_reads_writes_and_rpm_over_mstp(mstp_server):
    """D-29: the server passes device= on every call; MstpClient refused it,
    so every MS/TP read, RPM and write from the app raised TypeError (and
    safe_read reported every point as having no value)."""
    server, slave = mstp_server
    assert isinstance(server.link_read("mstp:2", 1, 101, 85, device=1001), float)
    assert isinstance(server.safe_read("mstp:2", 1, 101, 85, device=1001), float)
    rpm = server.link_rpm("mstp:2", [(1, 101, [85, 77])], device=1001)
    assert rpm[(1, 101)]["properties"][77]
    assert server.link_write("mstp:2", 1, 101, 85, 33.0, priority=8, device=1001) is True
    assert abs(server.link_read("mstp:2", 1, 101, 85, device=1001) - 33.0) < 0.01
    server.link_write("mstp:2", 1, 101, 85, None, priority=8, device=1001)


def test_mstp_write_timeout_says_it_may_have_applied(mstp_server):
    from bacnet.client import BacnetTimeout
    server, slave = mstp_server
    slave.silent = True
    with pytest.raises(BacnetTimeout) as err:
        server.MSTP["client"].write_property(2, 1, 101, 85, 1.0, priority=8, timeout=0.6)
    assert "may have applied" in str(err.value)


@pytest.mark.parametrize("body, needle", [
    ({"port": "/dev/null", "baud": 4800}, "baud rate must be one of"),
    ({"port": "/dev/null", "baud": 14400}, "baud rate must be one of"),
    ({"port": "/dev/null", "baud": 38400, "mac": 128}, "0-127"),
    ({"port": "/dev/null", "baud": 38400, "mac": 50, "max_master": 20}, "Max Master"),
])
def test_mstp_connect_refuses_nonstandard_settings(api, body, needle):
    response = api.post("/api/mstp/connect", json=body)
    assert response.status_code == 400
    assert needle in response.get_json()["error"]


def test_mstp_discover_load_and_write_through_the_api(mstp_server, api):
    """The whole console flow over MS/TP: discover, open a device, write."""
    server, slave = mstp_server
    found = api.get("/api/discover?transport=mstp&timeout=1.5").get_json()
    devices = found.get("devices") or []
    assert {d["instance"] for d in devices} >= {1001, 2002}, found
    row = next(d for d in devices if d["instance"] == 1001)
    assert row["transport"] == "mstp" and row["mac"] == 2
    assert next(d for d in devices if d["instance"] == 2002)["mac"] == 3
    assert row["name"] != "Device-1001", row     # identity read over MS/TP worked
    loaded = api.get("/api/device?address=mstp:2&instance=1001").get_json()
    objects = loaded.get("objects") or []
    assert len(objects) >= 20, loaded
    av = next(o for o in objects if o["type"] == 1 and o["instance"] == 101)
    assert isinstance(av.get("present_value"), float)
    res = api.post("/api/write", json={
        "address": "mstp:2", "object_type": 1, "instance": 101, "value": 55.5,
        "priority": 8, "device_instance": 1001, "confirm": True})
    assert res.status_code == 200, res.get_json()
    assert abs(server.link_read("mstp:2", 1, 101, 85, device=1001) - 55.5) < 0.01
    api.post("/api/write", json={"address": "mstp:2", "object_type": 1, "instance": 101,
                                 "relinquish": True, "priority": 8,
                                 "device_instance": 1001, "confirm": True})
