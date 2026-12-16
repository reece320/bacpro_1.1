"""A request never takes longer than the timeout its caller gave.

Once a device has answered, its route is pinned and the next request goes to
that rung alone with the whole timeout.  When the pinned rung went quiet, the
client dropped the pin and walked the whole ladder again with a *fresh* full
timeout ("a stale pin is not an attempt"), so a read with timeout=1.5 took
3.0 s.  Every budget above the client counts on the timeout it passes: the
scan's device summary (3.5 s) ran out on a live controller that ignores RPM,
and the device was reported unreadable although it answers ReadProperty in a
millisecond (an accuracy fault), and an offline device cost every poll twice
its timeout.

The pinned rung still gets the whole timeout to answer: its request stays
outstanding while the rest of the ladder is tried, and a late reply on it is
accepted.  A write is never re-sent on another rung (unchanged).
"""
import socket
import time

import pytest

from bacnet.client import BacnetClient, BacnetTimeout
from bacnet.simulator import BacnetSimulator
from conftest import free_port


class _Quiet:
    """A socket whose sends vanish: a pinned route that has gone stale."""

    def __init__(self, sock):
        self._sock = sock

    def sendto(self, data, *args):
        return len(data)

    def __getattr__(self, name):
        return getattr(self._sock, name)


class _Mutable(BacnetSimulator):
    mute = False

    def _handle_read_property(self, apdu, addr, route=None):
        if not self.mute:
            return super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if not self.mute:
            return super()._handle_rpm(apdu, addr, route)


@pytest.fixture
def pinned():
    sim = _Mutable(port=free_port())
    sim.start()
    time.sleep(0.2)
    client = BacnetClient(port=free_port(), timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", sim.port)
    client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
    assert client.read_property(addr, 8, 1001, 77, timeout=1.0, retries=0,
                                device=1001) == "AHU-1"
    rungs, is_pinned = client._send_plan(addr, 1001)
    assert is_pinned, "the read should have pinned its route"
    yield client, sim, addr
    client.close()
    sim.stop()


@pytest.mark.parametrize("service", ["ReadProperty", "ReadPropertyMultiple"])
def test_a_silent_pinned_device_costs_one_timeout(pinned, service):
    client, sim, addr = pinned
    sim.mute = True
    started = time.time()
    with pytest.raises(BacnetTimeout):
        if service == "ReadProperty":
            client.read_property(addr, 8, 1001, 77, timeout=1.0, retries=0, device=1001)
        else:
            client.read_property_multiple(addr, [(8, 1001, [(77, None)])],
                                          timeout=1.0, device=1001)
    took = time.time() - started
    assert took < 1.25, f"{service} with timeout=1.0 took {took:.2f} s"


def test_a_stale_pin_still_finds_another_route_in_time(pinned):
    client, sim, addr = pinned
    key = client._resolve_route_key(addr, 1001)
    winner = client._routes[key]["winner"]
    winner["sock"] = _Quiet(winner["sock"])      # only the pinned rung goes quiet
    started = time.time()
    value = client.read_property(addr, 8, 1001, 77, timeout=1.0, retries=0,
                                 device=1001)
    took = time.time() - started
    assert value == "AHU-1"
    assert took < 1.25, took


def test_a_slow_reply_on_the_pinned_rung_is_still_taken(pinned):
    """The pinned rung is not cut short: a device that answers in 0.8 s of a
    1.0 s timeout is read, on the route it already uses."""
    client, sim, addr = pinned
    sim.latency = 0.8
    started = time.time()
    value = client.read_property(addr, 8, 1001, 77, timeout=1.0, retries=0, device=1001)
    assert value == "AHU-1", value
    assert time.time() - started < 1.25
