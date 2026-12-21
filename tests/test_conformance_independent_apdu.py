"""APDU-2 and APDU-7 checked against bacpypes3, a BACnet stack bacpro shares
no code with.

* APDU-2: the confirmed-request header bacpro sends over MS/TP is decoded by
  bacpypes3's own APDU decoder, which turns the max-APDU code into octets and
  reads the segmented-response-accepted bit itself.  The BACnet/IP header is
  decoded the same way for contrast.
* APDU-7: bacpro reads a bacpypes3 device from eight threads at once, 400
  requests in all, while three slow reads (one second each in bacpypes3)
  stay in flight, so the invoke IDs go round past IDs still in use.
  bacpypes3 keeps a server transaction for each (peer, invoke ID), so an ID
  reused while still in flight would be taken for a repeat, and that request
  would get the other one's answer or none.  Every answer has to be the one
  for the object asked.

Clause numbers not verified.
"""
from __future__ import annotations

import threading
import time

import pytest
import testenv  # first: a private data folder for this run

from bacnet import client as bc
from bacnet.client import BacnetClient, BacnetTimeout
from bacnet.mstp import MstpClient, MstpReplyLost, MstpTransport

testenv.pytest_importorskip("bacpypes3")

from b3stack import B3Stack  # noqa: E402
from bacpypes3.apdu import (APDU, ConfirmedRequestPDU,  # noqa: E402
                            ReadPropertyMultipleRequest, ReadPropertyRequest,
                            WritePropertyRequest, decode_max_apdu_length_accepted,
                            decode_max_segments_accepted)
from bacpypes3.pdu import PDU  # noqa: E402
from conftest import free_port  # noqa: E402

B3_INST = 433100
AVS = 40
THREADS = 8
ROUNDS = 10          # 400 fast reads: the IDs go round more than once
SLOW = (101, 102, 103)
SLOW_S = 1.0


class _SilentPort:
    """A serial port that takes what is written and never answers."""

    baudrate = 38400
    in_waiting = 0

    def read(self, size=1):
        return b""

    def write(self, data):
        return len(data)


def _decode(apdu: bytes):
    request = APDU.decode(PDU(apdu))
    assert isinstance(request, ConfirmedRequestPDU), request
    return request


# ---------------------------------------------------------------- APDU-2
def test_bacpypes3_reads_the_mstp_header_as_480_octets_unsegmented():
    # A real transport on a port that never answers; only request() is
    # replaced, to capture each APDU as it would go into a frame.
    sent = []
    transport = MstpTransport(_SilentPort(), mac=1)

    def request(apdu, dest, expecting_reply=True, timeout=3.0, **route):
        sent.append(apdu)
        raise MstpReplyLost("captured")

    transport.request = request
    client = MstpClient(transport)
    for call in (lambda: client.read_property(2, 0, 1, 85, retries=0),
                 lambda: client.read_property_multiple(2, [(0, 1, [85])]),
                 lambda: client.write_property(2, 1, 1, 85, 1.0, priority=8)):
        with pytest.raises(BacnetTimeout):
            call()
    assert len(sent) == 3, sent
    services = (ReadPropertyRequest, ReadPropertyMultipleRequest, WritePropertyRequest)
    for apdu, service in zip(sent, services):
        request = _decode(apdu)
        assert not request.apduSeg and not request.apduSA, apdu.hex()
        assert decode_max_apdu_length_accepted(request.apduMaxResp) == 480, apdu.hex()
        service.decode(request)               # and the body parses
    write = WritePropertyRequest.decode(_decode(sent[2]))
    assert tuple(write.objectIdentifier) == (1, 1)
    assert int(write.propertyIdentifier) == 85 and write.priority == 8


def test_bacpypes3_reads_the_ip_header_as_segmented_1476_octets():
    """For contrast (APDU-1): over BACnet/IP bacpro accepts segmented replies."""
    request = _decode(bc.encode_rpm(9, [(2, 1, [85])]))
    assert request.apduSA and not request.apduSeg
    assert decode_max_apdu_length_accepted(request.apduMaxResp) == 1476
    assert decode_max_segments_accepted(request.apduMaxSegs) == 64


# ---------------------------------------------------------------- APDU-7
class _Slow:
    """Mixed into a bacpypes3 object: Present_Value takes SLOW_S to read, so
    the request for it stays in flight while other IDs go round."""

    async def read_property(self, attr, index=None):
        import asyncio
        if attr in ("presentValue", 85):
            await asyncio.sleep(SLOW_S)
        return await super().read_property(attr, index)


def _objects():
    from bacpypes3.local.analog import AnalogValueObject
    from bacpypes3.local.device import DeviceObject

    class SlowAV(_Slow, AnalogValueObject):
        pass

    def av(cls, i):
        return cls(objectIdentifier=("analog-value", i), objectName=f"AV {i}",
                   presentValue=i + 0.5, statusFlags=[0, 0, 0, 0],
                   units="noUnits", outOfService=False)
    return ([DeviceObject(objectIdentifier=("device", B3_INST), objectName="B3-Invoke",
                          vendorIdentifier=260, maxApduLengthAccepted=1476,
                          segmentationSupported="segmentedBoth")]
            + [av(AnalogValueObject, i) for i in range(1, AVS + 1)]
            + [av(SlowAV, i) for i in SLOW])


@pytest.fixture(scope="module")
def b3dev():
    stack = B3Stack(_objects, B3_INST).start()
    yield stack
    stack.stop()


def test_invoke_ids_wrap_in_flight_and_every_answer_is_the_one_asked(b3dev):
    client = BacnetClient(port=free_port(), timeout=3 * SLOW_S, demo_target=False)
    used = []
    pick = client._next_invoke

    def spy():                                # watch, do not change
        invoke = pick()
        used.append(invoke)
        return invoke

    client._next_invoke = spy
    wrong, failed = [], []
    fast_done = threading.Event()
    slow_reads = []

    def read(inst):
        try:
            value = client.read_property(b3dev.address, 2, inst, 85, retries=0)
        except Exception as exc:  # noqa: BLE001 - recorded and asserted
            failed.append((inst, repr(exc)))
            return
        if value != pytest.approx(inst + 0.5):
            wrong.append((inst, value))

    def slow_reader(inst):
        # Keep a request for *inst* in flight until the fast readers finish.
        while not fast_done.is_set():
            read(inst)
            slow_reads.append(inst)

    def fast_reader(k):
        for _ in range(ROUNDS):
            for inst in range(1 + k, AVS + 1, THREADS):
                read(inst)

    slow = [threading.Thread(target=slow_reader, args=(i,)) for i in SLOW]
    fast = [threading.Thread(target=fast_reader, args=(k,)) for k in range(THREADS)]
    try:
        for t in slow:
            t.start()
        time.sleep(SLOW_S / 5)                # the slow requests are out first
        for t in fast:
            t.start()
        for t in fast:
            t.join(120)
        fast_done.set()
        for t in slow:
            t.join(10 * SLOW_S)
    finally:
        fast_done.set()
        client.close()
    assert not wrong, wrong[:10]
    assert not failed, failed[:10]
    # At least one ID per read.  More is right: a first read to a new
    # address walks bacpro's route ladder, and a slow answer can outlast the
    # first rung's share, so that read also goes out on the next rung.
    assert len(used) >= ROUNDS * AVS + len(slow_reads)
    assert all(1 <= i <= 255 for i in used)
    assert max(used) == 255 and len(set(used)) < len(used), "the IDs never wrapped"
