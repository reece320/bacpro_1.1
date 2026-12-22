"""On a PC where another program shares UDP 47808, no request leaves from
bacpro's 47808 socket (3c: ``_send_plan`` on a PC that also runs a BMS
server).

bacpro can hold 0.0.0.0:47808 while a BMS server (WebCTRL, Niagara, ...)
holds <IP>:47808: both binds succeed on Windows, and a unicast datagram
addressed to <IP>:47808 is delivered to the more specific binding, the
server.  A request sent from bacpro's 47808 socket is answered to
<IP>:47808, so:

* bacpro never sees the answer (the rung only costs the controller work);
* the BMS server receives a Complex-ACK for an invoke ID bacpro chose.  A
  server with its own request outstanding to that controller under the same
  invoke ID (8 bits, so about 1 in 256 per outstanding request) may take
  bacpro's answer for its own: a wrong value in the BMS.

The ladder already led with bacpro's own socket, but a read that timed out
on it walked on to the 47808 socket (and a lost datagram is all it takes).
Now, once the server has seen another program on the port, the 47808 socket
is left out of every send plan.  On a PC where bacpro holds 47808 alone the
rung stays (some controllers answer only requests sourced from 47808).
"""
import socket
import threading
import time

import pytest

import bacnet.client as bc


class Silent:
    """A controller that never answers; records each request's source port."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.sources = []
        self._run = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self._run:
            try:
                _data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            self.sources.append(addr[1])

    def close(self):
        self._run = False
        self.sock.close()


@pytest.fixture
def client():
    c = bc.BacnetClient(port=0, timeout=0.6, demo_target=False)
    yield c
    c.close()


def _recv_port(client):
    # The bound port: with port=0 the "port" field records 0 (AUDIT_PROGRESS).
    return next(e["sock"].getsockname()[1] for e in client.socks if e["role"] == "recv")


def test_a_read_that_times_out_never_leaves_from_a_shared_47808_socket(client):
    device = Silent()
    try:
        client.shared_receiver = True
        with pytest.raises(bc.BacnetTimeout):
            client.read_property(("127.0.0.1", device.port), 2, 1, 85, timeout=0.6,
                                 retries=1)
        time.sleep(0.1)
        assert device.sources, "the read was not sent at all"
        assert _recv_port(client) not in device.sources, (
            f"sent from the shared receiver :{_recv_port(client)}: {device.sources}")
    finally:
        device.close()


def test_a_47808_socket_bacpro_holds_alone_stays_on_the_ladder(client):
    device = Silent()
    try:
        client.shared_receiver = False
        with pytest.raises(bc.BacnetTimeout):
            client.read_property(("127.0.0.1", device.port), 2, 1, 85, timeout=0.6,
                                 retries=0)
        time.sleep(0.1)
        assert _recv_port(client) in device.sources, device.sources
    finally:
        device.close()


def test_the_port_watch_marks_the_receiver_shared(monkeypatch):
    import server
    monkeypatch.setattr(server.ip_client, "bind_fallback", False, raising=False)
    monkeypatch.setitem(server.PORT_STATE, "sharers", None)
    monkeypatch.setattr(server.netinfo, "udp_port_owners",
                        lambda port: [{"pid": 4242, "name": "WebCTRL.exe",
                                       "address": "10.0.0.5:47808"}])
    try:
        server._check_port()
        assert server.ip_client.shared_receiver is True
        monkeypatch.setitem(server.PORT_STATE, "sharers", None)
        monkeypatch.setattr(server.netinfo, "udp_port_owners", lambda port: [])
        server._check_port()
        assert server.ip_client.shared_receiver is False
    finally:
        server.ip_client.shared_receiver = False
