"""MS/TP conformance tests (ASHRAE 135-2020 clause 9).

Each test pins one rule of the data link that the original implementation
broke.  Byte vectors come from the standard (Annex G) and the bacnet-stack
reference unit tests; timing rules from clause 9.5.3 / 9.5.6.
"""
import queue
import threading
import time

import pytest

from bacnet import mstp
from bacnet.mstp import (
    BROADCAST_MAC, FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY,
    FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL, FRAME_TOKEN, MstpClient,
    MstpTimeout, MstpTransport, apdu_to_npdu, build_frame, npdu_to_apdu,
    parse_frame,
)
from bacnet.mstp_sim import FakeSerial, MstpSlaveSim, make_bus, make_trunk


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _frames(trunk, writer_index=None):
    """Decode the trunk log into ``(time, writer, type, dest, src, data)``."""
    out = []
    for at, writer, chunk in list(trunk.log):
        if writer_index is not None and writer != writer_index:
            continue
        buffer = chunk
        while buffer:
            parsed = parse_frame(buffer)
            if not parsed:
                break
            frame_type, dest, src, data, consumed = parsed
            out.append((at, writer, frame_type, dest, src, data))
            buffer = buffer[consumed:]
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
    seen = []
    while stream:
        parsed = parse_frame(stream)
        assert parsed is not None
        seen.append(parsed[:4])
        stream = stream[parsed[4]:]
    assert seen == [(FRAME_TOKEN, 2, 1, b""),
                    (FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2, b"\x01\x00\x10\x08"),
                    (FRAME_POLL_FOR_MASTER, 3, 1, b"")]


def test_bad_header_crc_resynchronises():
    good = build_frame(FRAME_TOKEN, 2, 1)
    bad = bytearray(build_frame(FRAME_TOKEN, 9, 1))
    bad[7] ^= 0x01
    stream = bytes(bad) + good
    results = []
    while stream:
        parsed = parse_frame(stream)
        if parsed is None:
            break
        results.append(parsed[0])
        stream = stream[parsed[4]:]
    assert results[0] == "bad-crc"
    assert results[-1] == FRAME_TOKEN


def test_oversize_frame_skipped_whole():
    header = bytes([0x05, 0x02, 0x01, 0x02, 0x00])          # Length 512
    oversize = b"\x55\xff" + header + bytes([mstp.crc_header(header)])
    oversize += bytes(512) + b"\x00\x00"
    stream = oversize + build_frame(FRAME_TOKEN, 2, 1)
    first = parse_frame(stream)
    assert first[0] == "bad-length" and first[4] == len(oversize)
    assert parse_frame(stream[first[4]:])[0] == FRAME_TOKEN


def test_build_frame_refuses_more_than_501_octets():
    build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, bytes(501))
    with pytest.raises(mstp.MstpError):
        build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, bytes(502))


def test_frame_abort_discards_half_frame():
    transport = MstpTransport(_Capture(), mac=1)
    frame = build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2, b"\x01\x00\x10\x08")
    transport._buffer = frame[:9]
    transport._rx_at = time.monotonic() - (mstp.T_FRAME_ABORT + 0.05)
    assert transport._next_frame() is None
    assert not transport._buffer.startswith(b"\x55\xff")
    transport._buffer += build_frame(FRAME_TOKEN, 1, 2)
    transport._rx_at = time.monotonic()
    assert transport._next_frame()[0] == FRAME_TOKEN


# ---------------------------------------------------------------------------
# NPDU / APDU on MS/TP
# ---------------------------------------------------------------------------
def test_confirmed_request_npdu_sets_expecting_reply():
    assert apdu_to_npdu(b"\x00\x03\x01\x0c", expecting_reply=True)[:2] == b"\x01\x04"
    assert apdu_to_npdu(b"\x10\x08")[:2] == b"\x01\x00"


def test_mstp_client_header_advertises_480_and_no_segmentation():
    sent = []

    class _T:
        def request(self, apdu, mac, expecting, timeout):
            sent.append(apdu)
            raise MstpTimeout("x")

    client = MstpClient(_T())
    with pytest.raises(Exception):
        client.read_property(2, 0, 1, 85, retries=0)
    with pytest.raises(Exception):
        client.read_property_multiple(2, [(0, 1, [85])])
    with pytest.raises(Exception):
        client.write_property(2, 1, 1, 85, 1.0, priority=8)
    for apdu in sent:
        assert apdu[0] == 0x00, "SA must be clear: the MS/TP client cannot reassemble"
        assert apdu[1] == 0x03, "max-APDU code 3 = 480 octets"


def test_ranged_who_is_uses_unsigned_limits():
    transport = MstpTransport(_Capture(), mac=1)
    captured = []
    transport.request = lambda apdu, dest, **kw: captured.append((apdu, dest)) or b""
    transport._running = True
    transport.who_is(1000, 2000, timeout=0)
    apdu, dest = captured[0]
    assert dest == BROADCAST_MAC
    assert apdu == bytes.fromhex("1008" "0A03E8" "1A07D0")


# ---------------------------------------------------------------------------
# Master node behaviour (clause 9.5.6)
# ---------------------------------------------------------------------------
def test_frames_for_other_nodes_are_not_answered():
    port = _Capture()
    transport = MstpTransport(port, mac=1)
    request = apdu_to_npdu(bytes([0x00, 0x03, 0x07, 0x0C]) + b"\x0c\x00\x00\x00\x01\x19\x55", True)
    transport._idle_frame((FRAME_DATA_EXPECTING_REPLY, 5, 9, request))
    transport._idle_frame((FRAME_POLL_FOR_MASTER, 5, 9, b""))
    transport._idle_frame((FRAME_TOKEN, 5, 9, b""))
    assert port.written == []


def test_confirmed_request_to_us_is_rejected_at_once():
    port = _Capture()
    transport = MstpTransport(port, mac=1)
    request = apdu_to_npdu(bytes([0x00, 0x03, 0x07, 0x0C]) + b"\x0c\x00\x00\x00\x01\x19\x55", True)
    transport._idle_frame((FRAME_DATA_EXPECTING_REPLY, 1, 9, request))
    assert len(port.written) == 1
    frame_type, dest, src, data, _ = parse_frame(port.written[0])
    assert (frame_type, dest, src) == (FRAME_DATA_NOT_EXPECTING_REPLY, 9, 1)
    assert npdu_to_apdu(data) == bytes([0x60, 0x07, 9])   # Reject, unrecognized-service


def test_reply_must_come_from_the_node_asked():
    transport = MstpTransport(_Capture(), mac=1)
    request = {"invoke": 5, "awaiting": True, "dest": 2, "event": threading.Event(),
               "response": None}
    transport._requests.append(request)
    simple_ack = bytes([0x20, 0x05, 0x0F])
    assert transport._handle_apdu(simple_ack, src=3, dest=1) is False
    assert transport._handle_apdu(simple_ack, src=2, dest=7) is False
    assert not request["event"].is_set()
    assert transport._handle_apdu(simple_ack, src=2, dest=1) is True
    assert request["response"] == simple_ack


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
    trunk, (ours, other) = make_trunk(2)
    transport = MstpTransport(ours, mac=1, max_master=127)
    transport.start()
    try:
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
    from bacnet.mstp_sim import build_loopback
    transport, slave = build_loopback(mac=1, slave_mac=2)
    saved = dict(server.MSTP)
    server.MSTP.update({"transport": transport, "client": MstpClient(transport),
                        "port": "sim", "baud": 38400, "mac": 1, "max_master": 127,
                        "connected": True, "error": None})
    server.CACHE.clear()
    time.sleep(0.8)
    yield server, slave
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
