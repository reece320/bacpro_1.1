"""A read is not sent from an adapter that cannot reach the controller.

Every attempt walked one source socket per adapter.  On a laptop with
Ethernet, Wi-Fi, a VPN and Hyper-V a controller that did not answer got six
or more datagrams per attempt, most of them from adapters on other subnets,
whose replies could never come back.

The other adapters are left out only when it is certain they are no use: the
controller is on one adapter's own subnet, or one adapter's socket has heard
it.  An adapter on the same subnet stays, and so does every adapter when
nothing says which one is right (a controller behind an IP router on a PC
with two default gateways).
"""
import socket

import pytest

import bacnet.client as bc


@pytest.fixture
def client():
    c = bc.BacnetClient(port=0, timeout=0.5, demo_target=False)
    kept = list(c.socks)
    recv = next(e for e in c.socks if e["role"] == "recv")
    made = []

    def adapter(ip, netmask):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        made.append(sock)
        return {"sock": sock, "ip": ip, "port": sock.getsockname()[1],
                "netmask": netmask, "broadcast": None, "name": ip, "role": "send"}
    nics = {"lan": adapter("10.1.0.5", "255.255.255.0"),
            "wifi": adapter("192.168.7.5", "255.255.255.0"),
            "vpn": adapter("172.20.0.5", "255.255.0.0"),
            "lan2": adapter("10.1.0.6", "255.255.255.0")}
    c.socks = [recv, nics["lan"], nics["wifi"], nics["vpn"]]
    c._os_source_ip = lambda host: None
    c.nics, c.recv_entry = nics, recv
    yield c
    c.socks = kept
    for sock in made:
        sock.close()
    c.close()


def _sources(client, host):
    plan, _pinned = client._send_plan((host, 47808))
    names = {id(e["sock"]): n for n, e in client.nics.items()}
    names[id(client.recv_entry["sock"])] = "recv"
    return [names[id(sock)] for sock, _dest, _kw in plan]


def test_a_controller_on_an_adapters_subnet_is_not_asked_from_the_others(client):
    assert _sources(client, "10.1.0.77") == ["lan", "recv"]


def test_two_adapters_on_that_subnet_are_both_tried(client):
    client.socks.append(client.nics["lan2"])
    assert _sources(client, "10.1.0.77") == ["lan", "recv", "lan2"]


def test_every_adapter_is_tried_when_nothing_says_which_is_right(client):
    assert sorted(_sources(client, "10.50.0.9")) == ["lan", "recv", "vpn", "wifi"]


def test_the_routing_tables_choice_alone_does_not_drop_the_others(client):
    """Two default gateways: the OS may pick Wi-Fi for a controller that only
    the BACnet adapter's gateway reaches."""
    client._os_source_ip = lambda host: "192.168.7.5"
    got = _sources(client, "10.50.0.9")
    assert got[0] == "wifi" and sorted(got) == ["lan", "recv", "vpn", "wifi"]


def test_an_adapter_that_heard_the_controller_is_enough(client):
    client._learn_route(("10.50.0.9", 47808), {}, None, client.nics["vpn"]["port"])
    assert sorted(_sources(client, "10.50.0.9")) == ["recv", "vpn"]


def test_hearing_it_on_the_wildcard_receiver_says_nothing_about_the_adapter(client):
    client._learn_route(("10.50.0.9", 47808), {}, None, client.recv_entry["port"])
    assert sorted(_sources(client, "10.50.0.9")) == ["lan", "recv", "vpn", "wifi"]
