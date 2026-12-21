"""A unit sweep through a TCP gateway reads exception codes by meaning
(friendly-bohr 248c89b test_modbus.py test_gateway_exceptions, adapted).

* 0x0B "gateway target device failed to respond": the unit is absent;
* 0x0A "gateway path unavailable": a gateway fault worth showing, not a unit;
* 0x06 "slave device busy": present, not written off;
* a unit id nobody answers for stays silent and reads as absent;
* a gateway that answers Read Device Identification itself does not make a
  unit it reports 0x0B for look present;
* a read through a faulted gateway raises, naming the exception.

main had the classification (ModbusMaster._exception_status, test_inventory)
but no end-to-end sweep through a gateway (TEST_REPORT section 4 lists the
gateway sweep as an open risk).  The gateway here is a few lines of raw MBAP
written from the frame layout (7-octet MBAP header; an exception response is
the function code with bit 7 set, then the exception code), not bacpro's own
slave, so the frames the master decodes are not ones bacpro encoded.  Clause
numbers not verified.
"""
import socket
import struct
import threading

import pytest

from modbus import codec as mc
from modbus.master import ModbusMaster, TcpTransport

EXCEPTIONS = {10: 0x0B, 11: 0x0A, 12: 0x06}
ANSWERS = {1}
# A gateway that answers Read Device Identification itself, for a unit id it
# reports 0x0B for on every read: pymodbus' server does this (an empty list
# of objects), and so does a gateway that names itself.
SELF_IDENTIFIED = {13: [], 14: [(0, b"GW Vendor"), (1, b"GW-1"), (2, b"1.0")]}


def _identification(objects) -> bytes:
    """FC 43 / MEI 14 reply: read code 1, conformity 0x81, no more objects."""
    body = bytes([0x2B, 0x0E, 0x01, 0x81, 0x00, 0x00, len(objects)])
    for obj_id, text in objects:
        body += bytes([obj_id, len(text)]) + text
    return body


def _reply(unit: int, pdu: bytes):
    """The gateway's answer PDU, or None for silence."""
    fc = pdu[0]
    if unit in SELF_IDENTIFIED:
        if fc == 0x2B:
            return _identification(SELF_IDENTIFIED[unit])
        return bytes([fc | 0x80, 0x0B])
    if unit in EXCEPTIONS:
        return bytes([fc | 0x80, EXCEPTIONS[unit]])
    if unit not in ANSWERS:
        return None
    if fc in (1, 2) and len(pdu) >= 5:
        qty = struct.unpack(">H", pdu[3:5])[0]
        size = (qty + 7) // 8
        return bytes([fc, size]) + bytes(size)
    if fc in (3, 4) and len(pdu) >= 5:
        qty = struct.unpack(">H", pdu[3:5])[0]
        return bytes([fc, 2 * qty]) + bytes(2 * qty)
    return bytes([fc | 0x80, 0x01])          # illegal function (FC 43 and the rest)


class RawGateway:
    def __init__(self):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        self.seen = []
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self._stop:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _exact(conn, count):
        data = b""
        while len(data) < count:
            chunk = conn.recv(count - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def _serve(self, conn):
        with conn:
            while True:
                try:
                    header = self._exact(conn, 7)
                    if header is None:
                        return
                    txn, proto, length, unit = struct.unpack(">HHHB", header)
                    pdu = self._exact(conn, length - 1)
                    if pdu is None:
                        return
                except OSError:
                    return
                self.seen.append((unit, pdu[0]))
                answer = _reply(unit, pdu)
                if answer is None:
                    continue
                frame = struct.pack(">HHHB", txn, 0, len(answer) + 1, unit) + answer
                try:
                    conn.sendall(frame)
                except OSError:
                    return

    def stop(self):
        self._stop = True
        self.server.close()


@pytest.fixture
def swept():
    gateway = RawGateway()
    master = ModbusMaster(TcpTransport("127.0.0.1", gateway.port, timeout=1.0))
    try:
        rows = {r["unit"]: r for r in master.scan(units=[1, 2, 10, 11, 12], timeout=0.3)}
        yield master, rows
    finally:
        master.close()
        gateway.stop()


def test_a_unit_that_answers_is_online(swept):
    _master, rows = swept
    assert rows[1]["online"] and rows[1]["status"] == "online", rows[1]


def test_a_unit_id_nobody_answers_is_absent(swept):
    _master, rows = swept
    assert not rows[2]["online"] and rows[2]["response"] == "timeout", rows[2]


def test_gateway_target_failed_to_respond_means_absent(swept):
    _master, rows = swept
    assert not rows[10]["online"] and rows[10]["status"] == "absent", rows[10]


def test_gateway_path_unavailable_is_shown_as_a_gateway_fault(swept):
    _master, rows = swept
    row = rows[11]
    assert row["online"] and row["status"] == "gateway-fault" and row["code"] == 0x0A, row


def test_a_busy_unit_is_present_not_written_off(swept):
    _master, rows = swept
    row = rows[12]
    assert row["online"] and row["status"] == "busy" and row["code"] == 0x06, row


def test_a_read_through_a_faulted_gateway_names_the_exception(swept):
    master, _rows = swept
    with pytest.raises(mc.ModbusException) as caught:
        master.read(mc.FC_READ_HOLDING_REGISTERS, 0, 1, unit=11)
    assert caught.value.code == 0x0A and "gateway path unavailable" in str(caught.value)


@pytest.mark.parametrize("unit", sorted(SELF_IDENTIFIED))
def test_the_gateways_own_identification_does_not_bring_an_absent_unit_online(unit):
    """Every read for the unit came back 0x0B: the gateway says the target did
    not answer.  An FC 43 reply the gateway made itself is not the unit."""
    gateway = RawGateway()
    master = ModbusMaster(TcpTransport("127.0.0.1", gateway.port, timeout=1.0))
    try:
        row = master.scan(units=[unit], timeout=0.3)[0]
    finally:
        master.close()
        gateway.stop()
    assert any(fc == 0x2B for u, fc in gateway.seen if u == unit), gateway.seen
    assert not row["online"] and row["status"] == "absent", row
    assert not row["identification"], row
