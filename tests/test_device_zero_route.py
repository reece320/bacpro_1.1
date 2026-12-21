"""Device instance 0 is a real device, not "no device" (vigilant 66ae41c L4).

The route table keyed a request that names no device with instance 0, the
same key as a real device 0.  Behind a router, where every controller
answers from the router's address, a request at that address naming no
device -- which means "the router's own device" -- picked up device 0's
DNET/DADR and went to controller 0 instead; and device 0's own route could
be overwritten by an address-only entry.

Device 0 is a valid instance (0..4194302; only 4194303 is the wildcard).
The I-Ams here are built by hand from the frame layout and fed through the
client's own receive path; nothing is sent.

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import struct

import pytest

import bacnet.client as bc
from bacnet import encoding as enc

ROUTER = ("127.0.0.1", 47901)
NET, MAC = 5, b"\x07"


def _iam(instance, snet=None, sadr=b""):
    apdu = (bytes([0x10, 0x00]) + enc.enc_objid(8, instance)
            + enc.enc_unsigned(480) + enc.enc_enum(3) + enc.enc_unsigned(24))
    if snet is None:
        npdu = bytes([0x01, 0x00])
    else:   # control 0x08: SNET/SLEN/SADR present (135 6.2.2)
        npdu = bytes([0x01, 0x08]) + struct.pack(">HB", snet, len(sadr)) + sadr
    body = npdu + apdu
    return struct.pack(">BBH", 0x81, 0x0B, 4 + len(body)) + body


@pytest.fixture
def client():
    c = bc.BacnetClient(port=0, timeout=0.5, demo_target=False)
    yield c
    c.close()


@pytest.mark.parametrize("order", ["router first", "device 0 first"])
def test_no_device_means_the_router_not_device_zero(client, order):
    frames = [_iam(1000), _iam(0, NET, MAC)]
    if order != "router first":
        frames.reverse()
    for frame in frames:
        client._handle_frame(frame, ROUTER)

    zero = client.route_for(ROUTER, 0)
    assert zero.get("snet") == NET and zero.get("sadr") == MAC, zero
    assert client.is_routed(ROUTER, 0)

    local = client.route_for(ROUTER)          # no device named: the router itself
    assert local.get("snet") is None, f"an unnamed request would go to device 0: {local}"
    assert client.route_for(ROUTER, 1000).get("snet") is None

    # And the plan a request naming no device would use carries no DNET.
    plan, _pinned = client._send_plan(ROUTER)
    assert plan, "no rung at all"
    assert all(kwargs.get("dnet") is None for _s, _d, kwargs in plan), plan


def test_unnamed_request_never_takes_device_zeros_route_key(client):
    client._handle_frame(_iam(1000), ROUTER)
    client._handle_frame(_iam(0, NET, MAC), ROUTER)
    assert client._resolve_route_key(ROUTER, None) != client._route_key(ROUTER, 0)


def test_unnamed_write_at_a_router_with_device_zero_is_refused(server, api):
    """The API refuses a write that names no device when several share the
    address.  It counted instances with ``if key[2]``, so a router with only
    device 0 behind it looked like one device and the write went ahead."""
    router = ("127.0.0.1", 47902)
    client = server.ip_client
    for frame in (_iam(1000), _iam(0, NET, MAC)):
        client._handle_frame(frame, router)
    try:
        r = api.post("/api/write", json={
            "address": f"{router[0]}:{router[1]}", "object_type": 2, "instance": 1,
            "value": 21.5, "priority": 8})
        assert r.status_code == 400, (r.status_code, r.get_json())
        assert "share" in r.get_json()["error"], r.get_json()
    finally:
        with client._route_lock:
            for key in [k for k in client._routes if k[:2] == router]:
                client._routes.pop(key, None)


def test_diagnose_explains_device_zero_by_its_own_route(server, api):
    """Diagnose of device 0 explained the failure for "no device" instead
    (``instance or None``), i.e. with the router's own route."""
    router = ("127.0.0.1", 47903)
    client = server.ip_client
    for frame in (_iam(1000), _iam(0, NET, MAC)):
        client._handle_frame(frame, router)
    try:
        r = api.get(f"/api/diagnose?address={router[0]}:{router[1]}&instance=0")
        assert r.status_code == 200, r.get_json()
        detail = r.get_json()["detail"]
        assert f"network {NET} behind a router" in detail, detail
    finally:
        with client._route_lock:
            for key in [k for k in client._routes if k[:2] == router]:
                client._routes.pop(key, None)
