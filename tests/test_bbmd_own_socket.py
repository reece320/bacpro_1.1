"""BBMD traffic leaves from bacpro's own socket (vigilant d702117, "M1").

Registration, its renewals, Read-FDT/BDT and Distribute-Broadcast-To-Network
were all sent from the shared receiver on UDP 47808.  On a PC that also runs
a BMS server (WebCTRL, Niagara, ...) the server binds <IP>:47808, and the OS
delivers a unicast reply to the most specific binding: the BBMD's
BVLC-Result went to the BMS server, so registration "failed", and the
Forwarded-NPDU I-Ams for bacpro's Who-Is went there too.  The 1.8.3 fix for
confirmed requests (send from the adapter's own socket, main already has it)
never covered BVLC.

The fake BBMD here models that host: anything it sends to the receiver's
port is lost, as on the real PC.  Loopback only.
"""
import socket
import struct
import threading

import pytest

import bacnet.client as bc
from bacnet import encoding as enc


class BmsHostBbmd:
    """A BBMD whose replies to bacpro's 47808 receiver are stolen."""

    DEVICE = 4242

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.stolen_port = None
        self.fdt = {}                       # (ip, port) -> ttl
        self.lost = 0
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _send(self, frame, addr):
        if self.stolen_port is not None and addr[1] == self.stolen_port:
            self.lost += 1                  # delivered to the BMS server instead
            return
        self.sock.sendto(frame, addr)

    @staticmethod
    def _bvlc(function, payload):
        return struct.pack(">BBH", 0x81, function, 4 + len(payload)) + payload

    def _loop(self):
        self.sock.settimeout(0.2)
        while self._running:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 4 or data[0] != 0x81:
                continue
            function, payload = data[1], data[4:]
            if function == 0x05:                                # Register-Foreign-Device
                self.fdt[addr] = struct.unpack(">H", payload[:2])[0]
                self._send(self._bvlc(0x00, b"\x00\x00"), addr)
            elif function == 0x06:                              # Read-FDT
                body = b"".join(socket.inet_aton(ip) + struct.pack(">HHH", port, ttl, ttl)
                                for (ip, port), ttl in self.fdt.items())
                self._send(self._bvlc(0x07, body), addr)
            elif function == 0x09:                              # Distribute-Broadcast
                # Answer the Who-Is with an I-Am forwarded to every foreign device.
                iam = (bytes([0x01, 0x00, 0x10, 0x00]) + enc.enc_objid(8, self.DEVICE)
                       + enc.enc_unsigned(1476) + enc.enc_enum(3) + enc.enc_unsigned(999))
                origin = socket.inet_aton("127.0.0.1") + struct.pack(">H", 47999)
                for entry in list(self.fdt):
                    self._send(self._bvlc(0x04, origin + iam), entry)

    def close(self):
        self._running = False
        self.sock.close()


@pytest.fixture
def host():
    bbmd = BmsHostBbmd()
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    receiver = next(e for e in client.socks if e.get("role") == "recv")
    # The entry records the port asked for (0 here); the socket knows the real one.
    receiver_port = receiver["sock"].getsockname()[1]
    bbmd.stolen_port = receiver_port
    yield client, bbmd, receiver_port
    client.stop_foreign_registration()
    client.close()
    bbmd.close()


def test_registration_reaches_bacpro_on_a_bms_host(host):
    client, bbmd, receiver_port = host
    target = ("127.0.0.1", bbmd.port)
    result = client.register_foreign_device(target, ttl=60, timeout=1.5)
    assert result["ok"], result
    fdt = client.read_fdt(target, timeout=1.5)
    ports = {e["port"] for e in fdt}
    assert receiver_port not in ports, "registered from the shared 47808 receiver"
    own = {e["sock"].getsockname()[1] for e in client.socks if e.get("role") == "send"}
    assert ports <= own, (fdt, own)


def test_who_is_through_the_bbmd_reaches_bacpro_on_a_bms_host(host):
    client, bbmd, _ = host
    target = ("127.0.0.1", bbmd.port)
    assert client.start_foreign_registration(target, ttl=60)["ok"]
    found = client.who_is(timeout=1.5, auto_broadcast=False, global_broadcast=False)
    assert BmsHostBbmd.DEVICE in {d["device_instance"] for d in found}, (found, bbmd.lost)
    assert bbmd.lost == 0, f"{bbmd.lost} BBMD frames went to the shared receiver"
