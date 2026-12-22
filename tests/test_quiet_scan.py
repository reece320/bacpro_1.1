"""The quiet Who-Is against a modelled broadcast network."""
import struct
import threading
import time

import pytest

from bacnet.client import BacnetClient
from bacnet import netinfo

SUBNET, PC, ROUTER = "10.7.1.255", "10.7.1.200", "10.7.1.10"


def _i_am(inst):
    return (bytes([0x10, 0x00, 0xC4]) + ((8 << 22) | inst).to_bytes(4, "big")
            + bytes([0x22, 0x05, 0xC4, 0x91, 0x03, 0x21, 0x08]))


class _Site:
    """Devices on 10.7.1.0/24; the first is a router to network 100."""

    def __init__(self, client, devices=5, routed=0, tells=True, forwards=True,
                 deaf=(), drop=lambda asked, inst: False):
        self.client = client
        self.local = {1000 + n: f"10.7.1.{10 + n}" for n in range(devices)}
        self.routed = {5000 + n: bytes([n + 1]) for n in range(routed)}
        self.tells, self.forwards = tells, forwards
        self.deaf, self.drop = set(deaf), drop
        self.asked = {}                       # instance -> Who-Is it could answer
        self.datagrams = 0

    def _reply(self, npdu, host):
        frame = b"\x81\x0b" + struct.pack(">H", len(npdu) + 4) + npdu
        threading.Timer(0.02, self.client._handle_frame,
                        (frame, (host, 47808))).start()

    def _ask(self, inst, low, high):
        if not low <= inst <= high:
            return False
        self.asked[inst] = self.asked.get(inst, 0) + 1
        return not self.drop(self.asked[inst], inst)

    def receive(self, frame, dest):
        self.datagrams += 1
        npdu = frame[4:]
        if npdu[1] & 0x80:
            if self.routed and self.tells:
                self._reply(b"\x01\x80\x01\x00\x64", ROUTER)
            return
        info = BacnetClient._parse_npdu_full(npdu)
        dnet, apdu = info["dnet"], info["apdu"]
        low, high = 0, 4194303
        if len(apdu) > 2:
            n = apdu[2] & 7
            low = high = int.from_bytes(apdu[3:3 + n], "big")
        everyone = dest[0] in (SUBNET, "255.255.255.255")
        for inst, host in self.local.items():
            if ((everyone or dest[0] == host) and dnet in (None, 0xFFFF)
                    and not (dnet and inst in self.deaf)
                    and self._ask(inst, low, high)):
                self._reply(b"\x01\x00" + _i_am(inst), host)
        if (everyone or dest[0] == ROUTER) and (
                dnet == 100 or (dnet == 0xFFFF and self.forwards)):
            for inst, mac in self.routed.items():
                if self._ask(inst, low, high):
                    self._reply(b"\x01\x08\x00\x64\x01" + mac + _i_am(inst), ROUTER)


class _Socket:
    def __init__(self, port):
        self.port, self.site = port, None

    def getsockname(self):
        return ("0.0.0.0", self.port)

    def sendto(self, data, dest):
        self.site.receive(data, dest)


@pytest.fixture
def scan(monkeypatch):
    client = BacnetClient(port=0)
    client.demo_target = False
    real = client.socks
    recv, send = _Socket(47808), _Socket(50000)
    client.socks = [
        {"sock": recv, "ip": "", "broadcast": None, "role": "recv"},
        {"sock": send, "ip": PC, "broadcast": SUBNET, "role": "send"}]
    monkeypatch.setattr(netinfo, "directed_broadcasts", lambda *a: [SUBNET])
    import ipaddress
    monkeypatch.setattr(netinfo, "attached_networks",
                        lambda: [ipaddress.ip_network("10.7.1.0/24")])

    def run(quiet=True, expected=None, timeout=1.5, **site):
        model = _Site(client, **site)
        recv.site = send.site = model
        found = client.who_is(timeout=timeout, quiet=quiet, expected=expected)
        return {r["device_instance"] for r in found}, model, client.last_who_is

    yield run
    client.socks = real
    client.close()


def test_each_device_is_asked_once_a_round(scan):
    found, site, stats = scan(devices=6, routed=3)
    assert found == set(site.local) | set(site.routed)
    assert set(site.asked.values()) == {3} and stats["rounds"] == 3
    assert not stats["full"]
    loud, before, _ = scan(quiet=False, devices=6, routed=3)
    assert loud == found
    assert site.datagrams <= 0.35 * before.datagrams
    assert sum(site.asked.values()) <= 0.4 * sum(before.asked.values())


def test_devices_that_ignore_a_network_number_are_found(scan):
    found, _site, stats = scan(devices=4, deaf=(1001, 1002))
    assert found == {1000, 1001, 1002, 1003} and not stats["full"]


def test_a_router_that_does_not_name_its_networks(scan):
    found, site, _ = scan(devices=2, routed=3, tells=False)
    assert set(site.routed) <= found


def test_a_router_that_does_not_pass_on_global_broadcasts(scan):
    found, site, _ = scan(devices=2, routed=3, forwards=False)
    assert set(site.routed) <= found


def test_rounds_go_on_while_they_find_somebody(scan):
    # 1002 only hears the third time, 1003 the fourth.
    late = {1002: 3, 1003: 4}
    found, _site, stats = scan(devices=4, timeout=2.0,
                               drop=lambda n, inst: n < late.get(inst, 0))
    assert found == {1000, 1001, 1002, 1003} and stats["rounds"] >= 4


def test_nothing_found_falls_back_to_the_full_scan(scan):
    # Every device misses the first two rounds.
    found, _site, stats = scan(devices=3, drop=lambda n, _inst: n < 3)
    assert stats["full"] and found == {1000, 1001, 1002}


def test_a_known_device_that_is_missing_is_asked_for_by_number(scan):
    found, site, stats = scan(devices=4, expected=[1000, 1001, 1002, 1003, 77],
                              drop=lambda n, inst: inst == 1003 and n < 4)
    assert 1003 in found and stats["recovered"] == [1003]
    assert site.asked[1000] == 3, "nobody else is asked again"


def test_another_sites_devices_are_not_chased(scan):
    _found, site, stats = scan(devices=3, expected=range(9000, 9050))
    assert stats["sent"] <= 5 and stats["recovered"] == []
