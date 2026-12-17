"""A typed address is used exactly as typed, or refused; never wrapped.

Safety: an MS/TP frame carries its destination in one octet, and
build_frame wrote ``dest & 0xFF``.  Nothing before it checked the range, so
"mstp:258" was sent to MAC 2 -- another controller -- and a write meant for
one device landed on another (the same defect as Modbus unit 300 reaching
unit 44, fixed in v1.9).  "mstp:255" is the MS/TP broadcast address: every
station would act on a write and none can confirm it.

Accuracy: a BACnet/IP port outside 1-65535 typed in an address
("10.0.0.5:99999") was accepted and failed later with an OS error.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bacnet import mstp  # noqa: E402
from bacnet.mstp import MstpClient  # noqa: E402


@pytest.fixture
def mstp_server(server):
    from bacnet.mstp_sim import build_loopback
    transport, slave = build_loopback(mac=1, slave_mac=2)
    saved = dict(server.MSTP)
    server.MSTP.update({"transport": transport, "client": MstpClient(transport),
                        "port": "sim", "baud": 38400, "mac": 1, "max_master": 127,
                        "connected": True, "error": None})
    server.CACHE.clear()
    assert transport.wait_for_ring(5.0)
    yield server, transport
    slave.stop()
    transport.stop()
    server.MSTP.clear()
    server.MSTP.update(saved)
    server.CACHE.clear()


@pytest.mark.parametrize("text", ["mstp:258", "mstp:255", "mstp:-1", "mstp:abc", "mstp:"])
def test_an_mstp_address_outside_0_to_254_is_refused(server, text):
    with pytest.raises(ValueError, match="0-254|MS/TP"):
        server.resolve_address(text)


def test_a_write_to_mac_258_never_reaches_mac_2(mstp_server):
    """Before the fix this write changed the controller at MAC 2 (60.15 ->
    77.0) and the operator was told "No reply from MAC 258"."""
    server, transport = mstp_server
    slot8 = server.link_read("mstp:2", 1, 101, 87, device=1001)[7]
    target = 77.0
    with pytest.raises(ValueError):
        server.link_write("mstp:258", 1, 101, 85, target, priority=8, device=1001)
    # The value drifts on its own in the simulator; slot 8 is what a write sets.
    assert server.link_read("mstp:2", 1, 101, 87, device=1001)[7] == slot8
    assert abs(server.link_read("mstp:2", 1, 101, 85, device=1001) - target) > 0.5


def test_the_write_api_refuses_mac_258(mstp_server, api):
    server, _ = mstp_server
    res = api.post("/api/write", json={"address": "mstp:258", "device": 1001,
                                       "object_type": 1, "instance": 101, "value": 12,
                                       "priority": 8})
    assert res.status_code == 400, res.get_json()
    assert "0-254" in res.get_json()["error"], res.get_json()


@pytest.mark.parametrize("dest", [256, 300, -1])
def test_an_mstp_frame_is_never_built_for_a_wrapped_address(dest):
    with pytest.raises(ValueError):
        mstp.build_frame(mstp.FRAME_DATA_EXPECTING_REPLY, dest, 1, b"\x01")


def test_the_broadcast_mac_still_builds():
    frame = mstp.build_frame(mstp.FRAME_DATA_NOT_EXPECTING_REPLY, 255, 1, b"\x01\x20")
    assert frame[3] == 255


@pytest.mark.parametrize("text", ["10.0.0.5:99999", "10.0.0.5:0", "10.0.0.5:-1",
                                  "10.0.0.5:", "10.0.0.5:47808x"])
def test_an_ip_port_outside_1_to_65535_is_refused(server, text):
    with pytest.raises(ValueError, match="1-65535"):
        server.parse_address(text)


def test_an_ip_address_pair_with_a_bad_port_is_refused(server):
    with pytest.raises(ValueError, match="1-65535"):
        server.resolve_address(("10.0.0.5", 70000))


def test_a_good_ip_address_is_unchanged(server):
    assert server.parse_address("10.0.0.5:47809") == ("10.0.0.5", 47809)
    assert server.resolve_address(("10.0.0.5", 47810)) == ("ip", ("10.0.0.5", 47810))
