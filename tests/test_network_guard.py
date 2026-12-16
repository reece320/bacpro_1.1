"""The test network guard: nothing a test sends may leave the machine.

A scan broadcasts Who-Is on every adapter, and several tests drive a scan
with the demo network running.  Without the guard those datagrams reach the
site LAN of whoever runs the suite.  testenv patches the socket layer so a
datagram or TCP connection to any address that is not loopback (or one of
this machine's own unicast addresses) is dropped and recorded.
"""
import socket

import testenv


def _sendto(addr):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        return sock.sendto(b"\x81\x0b\x00\x04", addr)
    finally:
        sock.close()


def test_guard_is_active_for_the_suite():
    assert getattr(socket.socket, "_bacpro_guarded", False), \
        "testenv must install the loopback guard before any test runs"


def test_unicast_off_the_machine_is_dropped_and_recorded():
    before = len(testenv.BLOCKED)
    # 192.0.2.0/24 is TEST-NET-1 (RFC 5737): never a real host.
    assert _sendto(("192.0.2.10", 47808)) == 4      # looks sent to the caller
    assert testenv.BLOCKED[before:] == [("udp", "192.0.2.10", 47808)]
    del testenv.BLOCKED[before:]


def test_broadcasts_are_dropped_and_recorded():
    before = len(testenv.BLOCKED)
    _sendto(("255.255.255.255", 47808))
    _sendto(("10.99.0.255", 47808))
    assert ("udp", "255.255.255.255", 47808) in testenv.BLOCKED[before:]
    assert ("udp", "10.99.0.255", 47808) in testenv.BLOCKED[before:]
    del testenv.BLOCKED[before:]


def test_tcp_connect_off_the_machine_is_refused_and_recorded():
    before = len(testenv.BLOCKED)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            sock.connect(("192.0.2.10", 502))
            connected = True
        except ConnectionRefusedError:
            connected = False
        assert not connected
        assert sock.connect_ex(("192.0.2.11", 502)) != 0
    finally:
        sock.close()
    assert testenv.BLOCKED[before:] == [("tcp", "192.0.2.10", 502),
                                        ("tcp", "192.0.2.11", 502)]
    del testenv.BLOCKED[before:]


def test_loopback_still_works():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(1.0)
    try:
        _sendto(rx.getsockname())
        data, _ = rx.recvfrom(64)
    finally:
        rx.close()
    assert data == b"\x81\x0b\x00\x04"


def test_forbidden_traffic_is_reported():
    """Only Who-Is broadcasts to 47808 are an expected side effect."""
    assert testenv.forbidden([("udp", "255.255.255.255", 47808),
                              ("udp", "10.99.0.255", 47808)]) == []
    assert testenv.forbidden([("udp", "192.0.2.10", 47808)]) == \
        [("udp", "192.0.2.10", 47808)]
    assert testenv.forbidden([("tcp", "192.0.2.10", 502)]) == \
        [("tcp", "192.0.2.10", 502)]
    assert testenv.forbidden([("udp", "255.255.255.255", 502)]) == \
        [("udp", "255.255.255.255", 502)]
