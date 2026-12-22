"""MS/TP: devices beyond a router, segmented replies, and listen-only."""
import time

import pytest

from bacnet.client import BacnetError
from bacnet.mstp import (
    BROADCAST_MAC, FRAME_DATA_NOT_EXPECTING_REPLY, FRAME_POLL_FOR_MASTER,
    FRAME_TEST_REQUEST, FRAME_TOKEN, MstpClient, MstpError, MstpTransport,
    apdu_to_npdu, build_frame, npdu_source, npdu_to_apdu,
)
from bacnet.mstp_sim import (
    MstpRouterSim, MstpSegmentingSim, make_bus, make_trunk,
)

NAME, VALUE, LIST = 77, 85, 76


@pytest.fixture
def bus():
    running = []

    def start(cls, **kwargs):
        ours, theirs = make_bus()
        sim = cls(theirs, mac=2, master_mac=1, **kwargs)
        sim.start()
        transport = MstpTransport(ours, mac=1)
        transport.start()
        running.extend([transport, sim])
        return transport, MstpClient(transport), sim

    yield start
    for node in running:
        node.stop()


# ---------------------------------------------------------------------------
# beyond a router
# ---------------------------------------------------------------------------
def test_npci_round_trip():
    apdu = b"\x10\x08"
    npdu = apdu_to_npdu(apdu, True, route=(100, b"\x05"))
    assert npdu == b"\x01\x24\x00\x64\x01\x05\xff" + apdu
    assert npdu_to_apdu(npdu) == apdu
    assert npdu_source(npdu) is None
    both = b"\x01\x28\x00\x01\x01\x09" + b"\x00\x64\x02\x05\x06" + b"\xff" + apdu
    assert npdu_source(both) == (100, b"\x05\x06")
    assert npdu_source(b"\x01\x08\x00") is None          # truncated


@pytest.mark.parametrize("says_postponed", [True, False])
def test_devices_beyond_a_router_are_found_and_read(bus, says_postponed):
    # 0.4 s is longer than Treply_timeout: the answer arrives well after the
    # token has moved on, whether or not the router said Reply Postponed.
    transport, client, _sim = bus(MstpRouterSim, delay=0.4,
                                  says_postponed=says_postponed)
    found = {r["device_instance"]: r for r in transport.who_is(timeout=2.5)}
    assert {7001, 7002, 7003} <= set(found)
    assert (found[7002]["snet"], found[7002]["sadr"]) == (100, b"\x11")
    assert client.read_property(2, 8, 7001, NAME, device=7001) == "ARCNET-AHU-1"
    assert client.read_property(2, 8, 7003, NAME, device=7003) == "ARCNET-VAV-7"


def test_a_write_beyond_a_router_reaches_that_device_only(bus):
    transport, client, sim = bus(MstpRouterSim)
    transport.who_is(timeout=1.0)
    client.write_property(2, 2, 1, VALUE, 25.5, priority=8, device=7002)
    assert client.read_property(2, 2, 1, VALUE, device=7002) == 25.5
    assert client.read_property(2, 2, 1, VALUE, device=7001) == 23.0


def test_a_device_not_scanned_yet_is_looked_up_before_it_is_written(bus):
    transport, client, sim = bus(MstpRouterSim)
    client.write_property(2, 2, 1, VALUE, 26.5, priority=8, device=7003)
    assert transport.route_to(2, 7003) == (100, b"\x2A")
    assert client.read_property(2, 2, 1, VALUE, device=7003) == 26.5


def test_an_instance_the_router_does_not_have_is_never_written(bus, monkeypatch):
    transport, client, sim = bus(MstpRouterSim)
    monkeypatch.setattr(client, "identify", lambda macs: [
        {"device_instance": 1001, "mac": 2}])
    with pytest.raises(BacnetError, match="not found at MS/TP MAC 2"):
        client.write_property(2, 2, 1, VALUE, 1.0, priority=8, device=999)
    assert not sim.write_log


def test_a_reply_from_another_network_is_not_accepted():
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1)
    import threading
    waiting = {"invoke": 9, "awaiting": True, "dest": 3, "route": (100, b"\x05"),
               "event": threading.Event()}
    transport._requests.append(waiting)
    ack = b"\x20\x09\x0f"
    assert not transport._handle_apdu(ack, 3, 1)
    assert not transport._handle_apdu(ack, 3, 1, (100, b"\x06"))
    assert transport._handle_apdu(ack, 3, 1, (100, b"\x05"))


def test_the_server_loads_a_device_beyond_a_router(server, api, bus, monkeypatch):
    transport, client, _sim = bus(MstpRouterSim)
    monkeypatch.setitem(server.MSTP, "transport", transport)
    monkeypatch.setitem(server.MSTP, "client", client)
    monkeypatch.setitem(server.MSTP, "connected", True)
    server.CACHE.clear()
    found = api.get("/api/discover?transport=mstp&timeout=1.5").get_json()
    row = next(d for d in found["devices"] if d["instance"] == 7001)
    assert (row["name"], row["network"], row["via_router"]) == ("ARCNET-AHU-1", 100, True)
    data = api.get("/api/device?address=2&instance=7001").get_json()
    assert {"Space Temperature", "Operating Mode"} <= {o["name"] for o in data["objects"]}
    assert data["device"]["network"] == 100


# ---------------------------------------------------------------------------
# segmented replies
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("window,lose", [(1, ()), (4, ()), (4, (2,)), (16, (1, 3))])
def test_a_long_reply_arrives_in_segments(bus, window, lose):
    transport, client, sim = bus(MstpSegmentingSim, window=window, lose=lose)
    inst = next(iter(sim.devices))
    points = sim.devices[inst]["points"]
    template = dict(points[0])
    points.extend(dict(template, type=2, instance=5000 + n, name=f"P{n}")
                  for n in range(500))
    listed = client.read_property(2, 8, inst, LIST, timeout=2.0, device=inst)
    assert len(listed) == len(points) + 1
    assert transport.stats["segments"] >= 6
    deadline = time.monotonic() + 2          # the last SegmentACK needs the token
    while transport._requests and time.monotonic() < deadline:
        time.sleep(0.01)
    assert transport._requests == []
    assert any(nak for nak, _seq in sim.acks) == bool(lose)


def test_a_wide_read_property_multiple_is_reassembled(bus):
    _transport, client, sim = bus(MstpSegmentingSim)
    inst = next(iter(sim.devices))
    points = sim.devices[inst]["points"]
    points[:] = [dict(p, description="A long description " * 4) for p in points[:12]]
    specs = [(p["type"], p["instance"], [77, 28, 85, 117]) for p in points]
    values = client.read_property_multiple(2, specs, timeout=2.0, device=inst)
    assert len(values) == len(points) and sim.segments_sent > 1


# ---------------------------------------------------------------------------
# listen-only
# ---------------------------------------------------------------------------
def _i_am(instance):
    return bytes([0x10, 0x00, 0xC4]) + ((8 << 22) | instance).to_bytes(4, "big") \
        + bytes([0x22, 0x01, 0xE0, 0x91, 0x03, 0x21, 0x08])


def test_listen_only_never_transmits():
    trunk, (ours, theirs) = make_trunk(2)
    transport = MstpTransport(ours, mac=1, listen_only=True)
    transport.start()
    try:
        for frame in (build_frame(FRAME_POLL_FOR_MASTER, 1, 5),
                      build_frame(FRAME_TOKEN, 1, 5),
                      build_frame(FRAME_TEST_REQUEST, 1, 5, b"x"),
                      build_frame(FRAME_DATA_NOT_EXPECTING_REPLY, BROADCAST_MAC, 5,
                                  apdu_to_npdu(_i_am(1234))),
                      build_frame(FRAME_TOKEN, 6, 5), build_frame(FRAME_TOKEN, 5, 6)):
            theirs.write(frame)
            time.sleep(0.03)
        # Far past Tno_token plus our slot: a master would claim the trunk now.
        time.sleep(1.2)
        status = transport.status()
        with pytest.raises(MstpError, match="listen-only"):
            transport.who_is(timeout=0.1)
        writers = {writer for _at, writer, _chunk in trunk.log}
        assert len(writers) == 1, "only the other node may have written"
        assert status["stats"]["frames_sent"] == 0
        assert status["heard"] == [
            {"mac": 5, "master": True, "instance": 1234},
            {"mac": 6, "master": True, "instance": None}]
        assert status["free_mac"] == 1
    finally:
        transport.stop()


def test_token_round_trip_is_measured():
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1, listen_only=True)
    for _ in range(4):
        transport._buffer = build_frame(FRAME_TOKEN, 6, 5)
        transport._next_frame()
        time.sleep(0.02)
        transport._buffer = build_frame(FRAME_TOKEN, 5, 6)
        transport._next_frame()
        time.sleep(0.02)
    assert 35 <= transport.status()["token_loop_ms"] <= 120


def test_advice_names_the_likely_fault():
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1, listen_only=True)
    assert transport.advice() is None                    # too early to say
    transport._started_at -= 10
    assert "Nothing heard" in transport.advice()
    transport._rx_octets = 500
    assert "baud" in transport.advice()
    transport.stats["frames_received"] = 1000
    assert transport.advice() is None
    transport.stats["crc_errors"] = 200
    assert "damaged" in transport.advice()


def test_the_api_refuses_to_scan_or_read_while_listening(server, api, monkeypatch):
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1, listen_only=True)
    transport.start()
    monkeypatch.setitem(server.MSTP, "transport", transport)
    monkeypatch.setitem(server.MSTP, "client", MstpClient(transport))
    monkeypatch.setitem(server.MSTP, "connected", True)
    try:
        for url in ("/api/discover?transport=mstp", "/api/device?address=5&instance=1"):
            reply = api.get(url)
            assert reply.status_code == 502
            assert "listen-only" in reply.get_json()["error"]
        assert transport.stats["frames_sent"] == 0
    finally:
        transport.stop()
