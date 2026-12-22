"""NPDU-5 against a bacpypes3 router and bacpypes3 devices behind it.

bacpypes3 is an independent BACnet stack.  Here it is the router between
the IP network (network 1) and virtual networks 100 and 200, and the
devices behind it: MAC 05 and MAC 06 on network 100, MAC 05 on network 200.
The I-Am, the replies and the SNET/SADR on them are all built by bacpypes3,
not by bacpro's simulator.

To test that a reply from another source is never taken, the router hands
a copy of bacpro's request for 100/05 to 100/06 and to 200/05 as well.
Each answers it at once (the same invoke ID, its own analog-value,1), and
the router stamps its SNET/SADR on the answer: one has the wrong MAC, the
other the wrong network.  100/05 answers 0.3 s later.  bacpro must wait
for 100/05.

Clause not verified.
"""
from __future__ import annotations

import asyncio
import copy
import socket
import threading
import time

import pytest

import testenv
from bacnet.client import BacnetClient

from conftest import free_port

testenv.pytest_importorskip("bacpypes3")

ROUTER_INST, ASKED_INST, OTHER_MAC_INST, OTHER_NET_INST = 599210, 599200, 599201, 599202
ASKED_VALUE = 17.5
DELAY = 0.3


def _device(instance, name, value):
    from bacpypes3.local.analog import AnalogValueObjectCmd
    from bacpypes3.local.device import DeviceObject
    return [
        DeviceObject(objectIdentifier=("device", instance), objectName=name,
                     vendorIdentifier=999, maxApduLengthAccepted=1476,
                     segmentationSupported="segmentedBoth"),
        AnalogValueObjectCmd(objectIdentifier=("analog-value", 1), objectName=f"{name} SP",
                             presentValue=value, statusFlags=[0, 0, 0, 0],
                             units="degreesCelsius", outOfService=False,
                             relinquishDefault=value),
    ]


class RoutedSite:
    """A bacpypes3 router (IP network 1 to virtual networks 100 and 200)
    and three bacpypes3 devices behind it, on one asyncio loop."""

    def __init__(self):
        self.port = free_port()
        self.address = ("127.0.0.1", self.port)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever,
                                        name="bacpypes3-router", daemon=True)
        self.duplicate = False           # copy requests for 100/05 to 100/06 and 200/05
        self.answers = {"asked": 0, "other_mac": 0, "other_net": 0}
        self.apps = []

    def call(self, coro_fn, *args, timeout=15.0):
        return asyncio.run_coroutine_threadsafe(coro_fn(*args), self.loop).result(timeout)

    def start(self):
        self._thread.start()
        self.call(self._build)
        return self

    async def _build(self):
        from bacpypes3.app import Application, NormalLinkLayer_ipv4
        from bacpypes3.local.device import DeviceObject
        from bacpypes3.pdu import IPv4Address, LocalStation, RemoteStation
        from bacpypes3.vlan import VirtualNetwork
        from bacpypes3.vlan.link import VirtualLinkLayer

        lans = {net: f"bacpro-test-net{net}-{self.port}" for net in (100, 200)}
        for lan in lans.values():
            VirtualNetwork(lan)

        router = Application.from_object_list([
            DeviceObject(objectIdentifier=("device", ROUTER_INST), objectName="B3-Router",
                         vendorIdentifier=999, maxApduLengthAccepted=1476,
                         segmentationSupported="segmentedBoth")])
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(self.address)
        addr = IPv4Address(f"127.0.0.1:{self.port}")
        router.nsap.bind(NormalLinkLayer_ipv4(addr, bind_socket=sock), net=1, address=addr)
        for net, lan in lans.items():
            router.nsap.bind(VirtualLinkLayer(LocalStation(b"\x01"), lan), net=net)

        forward = router.nsap.process_npdu
        site = self

        async def process_npdu(adapter, npdu):
            dadr = npdu.npduDADR
            if (site.duplicate and adapter.adapterNet == 1 and dadr is not None
                    and dadr.addrNet == 100 and dadr.addrAddr == b"\x05"):
                for net, mac in ((100, b"\x06"), (200, b"\x05")):
                    twin = copy.deepcopy(npdu)
                    twin.npduDADR = RemoteStation(net, mac)
                    await forward(adapter, twin)
            await forward(adapter, npdu)
        router.nsap.process_npdu = process_npdu

        for net, mac, instance, name, value, key, delay in (
                (100, b"\x05", ASKED_INST, "B3-Asked", ASKED_VALUE, "asked", DELAY),
                (100, b"\x06", OTHER_MAC_INST, "B3-OtherMac", 99.0, "other_mac", 0.0),
                (200, b"\x05", OTHER_NET_INST, "B3-OtherNet", 55.0, "other_net", 0.0)):
            app = Application.from_object_list(_device(instance, name, value))
            app.nsap.bind(VirtualLinkLayer(LocalStation(mac), lans[net]), net=net,
                          address=LocalStation(mac))
            answer = app.do_ReadPropertyRequest

            async def slow(apdu, answer=answer, key=key, delay=delay):
                if site.duplicate and delay:
                    await asyncio.sleep(delay)
                site.answers[key] += 1
                return await answer(apdu)
            app.do_ReadPropertyRequest = slow
            self.apps.append(app)
        self.apps.append(router)
        await asyncio.sleep(0.1)

    def stop(self):
        async def close():
            for app in self.apps:
                app.close()
        try:
            self.call(close, timeout=5)
        except Exception:  # noqa: BLE001 - best effort at teardown
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5)


@pytest.fixture
def site():
    s = RoutedSite().start()
    yield s
    s.stop()


@pytest.fixture
def client():
    c = BacnetClient(port=free_port(), demo_target=False)
    time.sleep(0.2)
    yield c
    c.close()


def _discover(client, site):
    found = client.who_is(targets=[site.address], unicast_only=True,
                          global_broadcast=True, timeout=2.0)
    return {r["device_instance"]: r for r in found}


def test_bacpypes3_router_stamps_the_routed_device_and_bacpro_reads_it(site, client):
    found = _discover(client, site)
    asked = found.get(ASKED_INST)
    assert asked is not None, found
    assert (asked["address"], asked["port"]) == site.address
    assert asked.get("snet") == 100 and asked.get("sadr") == b"\x05", asked
    assert found[ROUTER_INST].get("snet") is None, found[ROUTER_INST]
    # DNET 100 / DADR 05 reaches the device; no DNET reaches the router.
    assert client.read_property(site.address, 8, ASKED_INST, 77, device=ASKED_INST,
                                timeout=2.0) == "B3-Asked"
    assert client.read_property(site.address, 8, ROUTER_INST, 77, device=ROUTER_INST,
                                timeout=2.0) == "B3-Router"
    assert client.read_property(site.address, 2, 1, 85, device=ASKED_INST,
                                timeout=2.0) == pytest.approx(ASKED_VALUE)


def test_an_answer_from_another_routed_device_is_not_taken(site, client):
    _discover(client, site)
    site.duplicate = True
    started = time.time()
    value = client.read_property(site.address, 2, 1, 85, device=ASKED_INST, timeout=2.0)
    took = time.time() - started
    # 100/06 and 200/05 did answer, first; only 100/05's answer is used.
    assert site.answers["other_mac"] == 1 and site.answers["other_net"] == 1, site.answers
    assert value == pytest.approx(ASKED_VALUE), value
    assert took >= DELAY, took
