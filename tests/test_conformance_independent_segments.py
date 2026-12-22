"""APDU-4 against a bacpypes3 device whose answer only arrives segmented.

bacpypes3 is an independent BACnet stack.  It segments the device's
Object_List (2,001 entries, about 10 kB) and runs its own server-side
segmentation state machine: it sends a window of segments, waits for
bacpro's SegmentACK and, after a negative one, sends again from the
segment after the one bacpro names.

A UDP relay sits between bacpro and the device.  It can deliver segment 2
before segment 1, as a network may, and it decodes every SegmentACK bacpro
sends with bacpypes3's own APDU decoder.

After a swapped window, bacpypes3's resend of segment 1 is itself out of
order for bacpro (it already has it), so each later window draws another
negative ACK until the last segment.  bacpypes3's own client does the same
(ClientSSM.segmented_confirmation NAKs any segment but the next), so the
test checks the first negative ACK, the resend and the data, not the count.

Sequence numbers wrapping past 255 are not tested here: bacpro accepts at
most 64 segments, so a device that keeps to that never sends 256
(tests/test_conformance_audit.py covers the wrap with bacpro's own frames).

Clause not verified.
"""
from __future__ import annotations

import socket
import threading
import time

import pytest

import testenv
from b3stack import B3Stack

from bacnet.client import BacnetClient

from conftest import free_port

testenv.pytest_importorskip("bacpypes3")

INSTANCE = 599300
AVS = 2000


def _objects():
    from bacpypes3.local.analog import AnalogValueObject
    from bacpypes3.local.device import DeviceObject
    objs = [DeviceObject(objectIdentifier=("device", INSTANCE), objectName="B3-Segmented",
                         vendorIdentifier=999, maxApduLengthAccepted=1476,
                         segmentationSupported="segmentedBoth", maxSegmentsAccepted=64)]
    for i in range(1, AVS + 1):
        objs.append(AnalogValueObject(objectIdentifier=("analog-value", i),
                                      objectName=f"AV-{i}", presentValue=float(i),
                                      statusFlags=[0, 0, 0, 0], units="degreesCelsius",
                                      outOfService=False))
    return objs


@pytest.fixture(scope="module")
def device():
    stack = B3Stack(_objects, INSTANCE).start()
    yield stack
    stack.stop()


def _apdu(datagram: bytes):
    """The APDU of a BVLC Original-Unicast datagram with a plain NPDU, or None."""
    if len(datagram) < 7 or datagram[0] != 0x81 or datagram[1] != 0x0A:
        return None
    if datagram[4] != 0x01 or datagram[5] & 0xA8:      # DNET/SNET/network message
        return None
    return datagram[6:]


class Relay:
    """bacpro <-> relay <-> device, on loopback.  Optionally holds the first
    segment 1 of a segmented answer until segment 2 has gone past."""

    def __init__(self, device_address):
        self.device = device_address
        self.front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.front.bind(("127.0.0.1", 0))
        self.back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.back.bind(("127.0.0.1", 0))
        self.address = self.front.getsockname()
        self.peer = None
        self.swap = False
        self.held = None
        self.segments_sent = []           # sequence numbers the device sent
        self.acks = []                    # bacpro's SegmentACKs, decoded by bacpypes3
        self._stop = False
        for sock, fn in ((self.front, self._from_bacpro), (self.back, self._from_device)):
            sock.settimeout(0.2)
            threading.Thread(target=self._pump, args=(sock, fn), daemon=True).start()

    def _pump(self, sock, fn):
        while not self._stop:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            fn(data, addr)

    def _from_bacpro(self, data, addr):
        self.peer = addr
        apdu = _apdu(data)
        if apdu and apdu[0] >> 4 == 4:                 # SegmentACK-PDU
            from bacpypes3.apdu import APDU
            from bacpypes3.pdu import PDU
            ack = APDU.decode(PDU(apdu))
            self.acks.append((bool(ack.apduNak), ack.apduSeq, ack.apduWin))
        self.back.sendto(data, self.device)

    def _from_device(self, data, _addr):
        apdu = _apdu(data)
        if apdu and apdu[0] >> 4 == 3 and apdu[0] & 0x08:   # a segment of a ComplexACK
            seq = apdu[2]
            self.segments_sent.append(seq)
            if self.swap and seq == 1 and self.held is None:
                self.held = data                        # deliver it after segment 2
                return
            self.front.sendto(data, self.peer)
            if self.swap and seq == 2 and self.held is not None:
                self.front.sendto(self.held, self.peer)
                self.swap = False
            return
        self.front.sendto(data, self.peer)

    def settle(self, quiet=0.3):
        """Wait until nothing has passed for *quiet* seconds: bacpro's read
        can return before the relay has decoded its last SegmentACK."""
        seen = -1
        while seen != len(self.acks) + len(self.segments_sent):
            seen = len(self.acks) + len(self.segments_sent)
            time.sleep(quiet)

    def close(self):
        self._stop = True
        time.sleep(0.3)
        self.front.close()
        self.back.close()


@pytest.fixture
def relay(device):
    r = Relay(device.address)
    yield r
    r.close()


@pytest.fixture
def client():
    c = BacnetClient(port=free_port(), demo_target=False)
    time.sleep(0.2)
    yield c
    c.close()


def _window(device, size):
    async def set_window():
        device.app.asap.proposedWindowSize = size
    device.call(set_window)


def _object_list(client, relay):
    items = client.read_property(relay.address, 8, INSTANCE, 76, device=INSTANCE,
                                 timeout=3.0, retries=0)
    assert isinstance(items, list), items
    assert len(items) == AVS + 1
    assert items[0] == {"type": 8, "instance": INSTANCE}
    assert [o["instance"] for o in items[1:]] == list(range(1, AVS + 1))
    relay.settle()
    return items


def test_a_segment_out_of_order_gets_a_negative_ack_and_bacpypes3_resends(device, relay,
                                                                          client):
    _window(device, 2)
    relay.swap = True
    _object_list(client, relay)
    assert relay.acks[0] == (False, 0, 2), relay.acks
    naks = [(seq, win) for nak, seq, win in relay.acks if nak]
    # Segment 2 came before 1: bacpro names segment 0 as the last in order.
    assert naks and naks[0] == (0, 2), relay.acks
    # bacpypes3 sent segment 1 again after the negative ACK.
    assert relay.segments_sent.count(1) >= 2, relay.segments_sent
    # and bacpro's last ACK is positive, for the last segment.
    assert relay.acks[-1] == (False, max(relay.segments_sent), 2), relay.acks


def test_acks_come_at_the_end_of_each_window_bacpypes3_proposes(device, relay, client):
    _window(device, 4)
    try:
        _object_list(client, relay)
    finally:
        _window(device, 2)
    last = max(relay.segments_sent)
    assert relay.segments_sent == list(range(last + 1)), relay.segments_sent
    assert last >= 5, relay.segments_sent
    assert all(not nak and win == 4 for nak, _seq, win in relay.acks), relay.acks
    # The first segment at once, then the end of each window of 4, then the last.
    expect = sorted({0, last, *range(4, last + 1, 4)})
    assert [seq for _nak, seq, _win in relay.acks] == expect, relay.acks
