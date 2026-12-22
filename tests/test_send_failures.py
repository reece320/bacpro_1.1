"""A rung that cannot be sent never hides a timeout, or a reply.

Found by the Windows CI job: a socket bound to a LAN address cannot send to
127.0.0.1 there ([WinError 10049]).  A read's ladder includes such rungs, and
two things went wrong:

* the send error replaced the earlier rung's timeout as the reported cause,
  so a silent device was reported as "not located ... Send failed" instead
  of "no reply" (an accuracy fault in what the operator is told);
* when the failed rung was the last one, the rungs already sent were not
  given the rest of the timeout, so a slow device's in-time reply was lost.

Any OS can fail a send: an adapter that is down, a cable unplugged.  The
failing rung is simulated with a socket whose sendto raises.
"""
import socket
import time

import pytest

from bacnet.client import BacnetClient, BacnetTimeout
from bacnet.simulator import BacnetSimulator
from conftest import free_port


class _Unsendable:
    """A socket stand-in whose every send fails, as on a dead adapter."""

    def sendto(self, *_a, **_k):
        raise OSError(10049, "The requested address is not valid in its context")


def _patch_plan(client, extra_last=True):
    real = client._send_plan

    def plan(address, device=None, every_source=False):
        rungs, pinned = real(address, device, every_source)
        rungs = rungs[:1]
        bad = (_Unsendable(), rungs[0][1], dict(rungs[0][2]))
        return (rungs + [bad]) if extra_last else ([bad] + rungs), pinned

    client._send_plan = plan


def test_a_failed_send_does_not_replace_the_timeout():
    silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    silent.bind(("127.0.0.1", 0))
    client = BacnetClient(port=free_port(), timeout=0.6, demo_target=False)
    _patch_plan(client)
    try:
        with pytest.raises(BacnetTimeout):
            client.read_property(("127.0.0.1", silent.getsockname()[1]), 8, 1234, 77,
                                 timeout=0.6, retries=0)
    finally:
        client.close()
        silent.close()


def test_a_failed_last_rung_leaves_the_rest_of_the_timeout_to_the_others():
    sim = BacnetSimulator(port=free_port(), latency=1.0)   # past the first rung's 0.8 s share
    sim.start()
    time.sleep(0.2)
    client = BacnetClient(port=free_port(), timeout=1.6, demo_target=False)
    _patch_plan(client)
    try:
        started = time.time()
        name = client.read_property(("127.0.0.1", sim.port), 8, 1001, 77,
                                    timeout=1.6, retries=0)
        assert name == "AHU-1"
        assert time.time() - started < 1.6
    finally:
        client.close()
        sim.stop()


def test_a_failed_first_rung_is_skipped():
    sim = BacnetSimulator(port=free_port())
    sim.start()
    time.sleep(0.2)
    client = BacnetClient(port=free_port(), timeout=1.0, demo_target=False)
    _patch_plan(client, extra_last=False)
    try:
        assert client.read_property(("127.0.0.1", sim.port), 8, 1001, 77,
                                    timeout=1.0, retries=0) == "AHU-1"
    finally:
        client.close()
        sim.stop()


class _WindowsLoopback:
    """A LAN-bound socket as Windows treats it: it cannot send to 127.x."""

    def __init__(self, sock):
        self._sock = sock

    def sendto(self, data, *args):
        if str(args[-1][0]).startswith("127."):
            raise OSError(10049, "The requested address is not valid in its context")
        return self._sock.sendto(data, *args)

    def __getattr__(self, name):
        return getattr(self._sock, name)


class _Mutable(BacnetSimulator):
    """A controller that can be powered off (it stops answering reads)."""
    mute = False

    def _handle_read_property(self, apdu, addr, route=None):
        if not self.mute:
            return super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if not self.mute:
            return super()._handle_rpm(apdu, addr, route)


def test_an_offline_device_is_stale_not_thousands_of_requests(server):
    """The Windows CI job's test_points failure (also on main c0991fa there):
    a powered-off controller's first poll took 10-60 s and ~1,000 requests,
    because every rung from a LAN socket "failed" instantly and the server
    took the send error for an answer from the device."""
    import testenv
    client = server.ip_client
    wrapped = []
    for entry in client.socks:
        if entry.get("role") == "send" and not entry.get("loopback"):
            wrapped.append((entry, entry["sock"]))
            entry["sock"] = _WindowsLoopback(entry["sock"])
    if not wrapped:
        testenv.pytest_skip("needs a non-loopback adapter to stand in for Windows")
    sim = _Mutable(port=free_port(), large_points=60)
    sim.start()
    time.sleep(0.3)
    client.demo_target = False
    addr = ("127.0.0.1", sim.port)
    try:
        server.load_device(addr, 4004, refresh=True)
        sim.mute = True
        sim.requests = 0
        started = time.time()
        data = server.load_device(addr, 4004, refresh=True)
        took = time.time() - started
        assert data["stats"].get("stale"), data["stats"]
        assert took < 10.0, took
        assert sim.requests < 60, sim.requests
    finally:
        for entry, sock in wrapped:
            entry["sock"] = sock
        sim.stop()
        server.CACHE.clear()
