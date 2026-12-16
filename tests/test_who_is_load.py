"""A Who-Is broadcast is sent once per adapter (claude/safety-review-v1.9 b9fd19a).

Main sent, per adapter and per burst, the limited broadcast and the
adapter's directed broadcast, and then repeated both from the shared
receiver socket.  Those reach exactly the same hosts, so every controller
answered four times -- and an I-Am to a global Who-Is is usually itself a
global broadcast that every router copies onto every MS/TP trunk.  Now each
adapter sends its directed broadcast (the limited broadcast only when the
subnet is unknown), and only unicast destinations are repeated from the
receiver.

The sockets are replaced by recorders, so nothing is sent at all.
"""
import pytest

import bacnet.client as bc
from bacnet import netinfo


class Recorder:
    def __init__(self, real, name, log):
        self.real, self.name, self.log = real, name, log

    def sendto(self, data, dest):
        self.log.append((self.name, tuple(dest), data[1]))
        return len(data)

    def getsockname(self):
        return self.real.getsockname()


@pytest.fixture
def recorded(monkeypatch):
    client = bc.BacnetClient(port=0, timeout=0.3, demo_target=False)
    log = []
    socks = []
    for entry in client.socks:
        if entry.get("loopback"):
            continue
        if entry["role"] == "recv":
            socks.append(dict(entry, sock=Recorder(entry["sock"], "recv", log)))
    real = client.socks[0]["sock"]
    socks.append({"role": "send", "ip": "10.99.0.1", "netmask": "255.255.255.0",
                  "broadcast": "10.99.0.255", "port": 50001, "name": "lan",
                  "sock": Recorder(real, "lan", log)})
    socks.append({"role": "send", "ip": "192.168.5.9", "netmask": "255.255.255.0",
                  "broadcast": None, "port": 50002, "name": "unknown-subnet",
                  "sock": Recorder(real, "nosubnet", log)})
    original = client.socks
    client.socks = socks
    monkeypatch.setattr(netinfo, "directed_broadcasts", lambda *a, **k: ["10.99.0.255"])
    yield client, log
    client.socks = original
    client.close()


def _broadcasts(log):
    return {(name, dest) for name, dest, function in log if function == bc.BVLC_BROADCAST}


def test_one_broadcast_per_adapter(recorded):
    client, log = recorded
    client.who_is(timeout=0.3, global_broadcast=False)
    assert _broadcasts(log) == {("lan", ("10.99.0.255", bc.DEFAULT_PORT)),
                                ("nosubnet", ("255.255.255.255", bc.DEFAULT_PORT))}


def test_no_broadcast_is_repeated_from_the_receiver(recorded):
    client, log = recorded
    client.who_is(timeout=0.3)
    assert not [e for e in log if e[0] == "recv" and e[2] == bc.BVLC_BROADCAST]


def test_unicast_targets_are_still_asked_from_the_receiver(recorded):
    client, log = recorded
    target = ("127.0.0.1", 47999)
    client.who_is(targets=[target], timeout=0.3)
    sources = {name for name, dest, _f in log if dest == target}
    assert "recv" in sources and len(sources) >= 2, sources
