"""BIP-5 and BIP-6 against bacpypes3's own BBMD and foreign device.

bacpypes3 is an independent BACnet stack.  Here it is the BBMD bacpro
registers with, and a second foreign device of the same BBMD, so every
BVLL frame bacpro relies on (Register-Foreign-Device, its Result,
Distribute-Broadcast-To-Network, Forwarded-NPDU) is built or read by
bacpypes3, not by bacpro's simulator.

BIP-5: bacpypes3's BBMD keeps a foreign device's entry for its
Time-to-Live plus 5 s (``BIPBBMD.register_foreign_device``), less than the
30 s grace bacnet-stack's bvlc.c quotes, and drops it when that runs out.
If bacpro's renewal came late the entry would vanish.

BIP-6: a device that bacpypes3's BBMD relays in a Forwarded-NPDU is learned
at the originating address bacpypes3 put in that frame, and a write to it
goes there, never to the BBMD, which is a device too (DEFECTS.md D-20).
Both bacpypes3 devices hold an analog-value,1 so a misdirected write shows.

Clause not verified.
"""
from __future__ import annotations

import asyncio
import socket
import time

import pytest

import testenv
from b3stack import B3Stack
from bacnet.client import BacnetClient

from conftest import free_port

testenv.pytest_importorskip("bacpypes3")

BBMD_INST = 599100
REMOTE_INST = 599101


def _objects(instance, name, value):
    def build():
        from bacpypes3.local.analog import AnalogValueObjectCmd
        from bacpypes3.local.device import DeviceObject
        return [
            DeviceObject(objectIdentifier=("device", instance), objectName=name,
                         vendorIdentifier=999, maxApduLengthAccepted=1476,
                         segmentationSupported="segmentedBoth"),
            AnalogValueObjectCmd(objectIdentifier=("analog-value", 1),
                                 objectName=f"{name} setpoint", presentValue=value,
                                 statusFlags=[0, 0, 0, 0], units="degreesCelsius",
                                 outOfService=False, relinquishDefault=value),
        ]
    return build


class _LinkStack(B3Stack):
    """B3Stack with a BBMD or foreign-device link layer instead of a normal one."""

    def __init__(self, objects_factory, instance, link_factory):
        super().__init__(objects_factory, instance)
        self._link_factory = link_factory
        self.link = None

    async def _build(self):
        from bacpypes3.app import Application
        from bacpypes3.pdu import IPv4Address

        objects = self._factory()
        self.app = Application.from_object_list(objects)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(self.address)
        addr = IPv4Address(f"127.0.0.1:{self.port}")
        self.link = self._link_factory(addr, sock)
        self.app.link_layers[objects[0].objectIdentifier] = self.link
        self.app.nsap.bind(self.link, address=addr)
        await asyncio.sleep(0.05)

    def fdt(self):
        """The BBMD's foreign device table: {(host, port): (ttl, remaining)}."""
        async def get():
            return {tuple(e.fdAddress.addrTuple): (e.fdTTL, e.fdRemain)
                    for e in self.link.bbmdFDT}
        return self.call(get)


def _bbmd_link(addr, sock):
    from bacpypes3.ipv4.link import BBMDLinkLayer
    return BBMDLinkLayer(addr, bind_socket=sock)


def _foreign_link(addr, sock):
    from bacpypes3.ipv4.link import ForeignLinkLayer
    return ForeignLinkLayer(addr, bind_socket=sock)


@pytest.fixture
def bbmd():
    stack = _LinkStack(_objects(BBMD_INST, "B3-BBMD", 10.0), BBMD_INST, _bbmd_link).start()
    yield stack
    stack.stop()


@pytest.fixture
def remote(bbmd):
    """A bacpypes3 device registered with the bacpypes3 BBMD as a foreign device."""
    stack = _LinkStack(_objects(REMOTE_INST, "B3-Remote", 20.0), REMOTE_INST,
                       _foreign_link).start()

    async def register():
        from bacpypes3.pdu import IPv4Address
        stack.link.register(IPv4Address(f"127.0.0.1:{bbmd.port}"), 60)
        for _ in range(100):
            if stack.link.bbmdRegistrationStatus == 0:
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"registration status {stack.link.bbmdRegistrationStatus}")
    stack.call(register)
    yield stack
    stack.stop()


@pytest.fixture
def client():
    c = BacnetClient(port=free_port(), demo_target=False)
    time.sleep(0.2)
    yield c
    c.close()


def _our_address(client, bbmd):
    port = client._bbmd_sock(bbmd.address).getsockname()[1]
    return ("127.0.0.1", port)


def test_the_bacpypes3_bbmd_never_drops_bacpro_between_renewals(bbmd, client):
    result = client.start_foreign_registration(bbmd.address, ttl=20)
    assert result["ok"], result
    us = _our_address(client, bbmd)
    seen = []
    end = time.time() + 12.5               # a renewal is due after 10 s (TTL / 2)
    while time.time() < end:
        entry = bbmd.fdt().get(us)
        assert entry is not None, (f"bacpypes3 dropped bacpro's registration after "
                                   f"{len(seen) * 0.5:.1f} s: {seen}")
        seen.append(entry)
        time.sleep(0.5)
    assert {ttl for ttl, _ in seen} == {20}, seen
    remaining = [left for _, left in seen]
    assert min(remaining) > 0, remaining
    rises = [b for a, b in zip(remaining, remaining[1:]) if b > a]
    assert rises, f"no renewal reached bacpypes3 in 12.5 s: {remaining}"
    assert client.foreign_status()["renewals"] >= 1


def test_a_device_bacpypes3_relays_is_written_at_its_own_address_not_the_bbmd(
        bbmd, remote, client):
    assert client.start_foreign_registration(bbmd.address, ttl=60)["ok"]
    assert _our_address(client, bbmd) in bbmd.fdt()

    async def announce():
        remote.app.i_am()                 # a global broadcast: the BBMD relays it
    remote.call(announce)

    record = None
    for _ in range(40):
        record = next((r for r in client.iams()
                       if r["device_instance"] == REMOTE_INST), None)
        if record:
            break
        time.sleep(0.05)
    assert record is not None, client.iams()
    # It came in bacpypes3's Forwarded-NPDU, from the BBMD, and bacpro kept
    # the originating address that frame carried.
    assert record.get("via") == bbmd.address, record
    assert (record["address"], record["port"]) == remote.address, record

    plan, _ = client._send_plan(remote.address, REMOTE_INST)
    assert plan and all(dest == remote.address for _sock, dest, _kw in plan), plan

    client.write_property(remote.address, 2, 1, 85, 42.5, priority=8, device=REMOTE_INST)
    assert float(remote.attr("analog-value,1", "presentValue")) == 42.5
    assert float(bbmd.attr("analog-value,1", "presentValue")) == 10.0


def test_the_explanation_for_a_relayed_device_says_where_requests_go(bbmd, remote, client):
    """When a read fails, the console shows client.explain().  For a device
    learned from a Forwarded-NPDU, requests go to the device's own address
    (above), so the explanation must say that, not that they go back
    through the BBMD."""
    assert client.start_foreign_registration(bbmd.address, ttl=60)["ok"]

    async def announce():
        remote.app.i_am()
    remote.call(announce)
    for _ in range(40):
        if any(r["device_instance"] == REMOTE_INST for r in client.iams()):
            break
        time.sleep(0.05)
    text = client.explain(remote.address, REMOTE_INST)
    assert f"127.0.0.1:{remote.port}" in text, text
    assert f"127.0.0.1:{bbmd.port}" in text, text
    assert "back through the BBMD" not in text, text
