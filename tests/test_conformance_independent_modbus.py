"""MB-8 and MB-17 against pymodbus, a Modbus stack bacpro shares no code with.

Every frame bacpro's master decodes here was built by pymodbus' own server
and framer, and every count of what bacpro sent is pymodbus' count of what it
received.  The in-house tests use a scripted socket written for bacpro; these
do not.

* MB-8: pymodbus answers a unit it does not hold with exception 0x0B
  ("gateway target device failed to respond"), so that code comes from
  pymodbus unprompted.  pymodbus has no state that answers 0x0A ("gateway
  path unavailable"), so for one unit the server's ``trace_pdu`` hook swaps
  in pymodbus' own ``ExceptionResponse`` with that code; pymodbus still
  builds and frames it.
* MB-17: the server's hooks drop the reply to a write, or hold back a read
  reply until after bacpro has given up on it.  pymodbus' datastore then
  shows what the dropped write did.

Clause numbers not verified.
"""
from __future__ import annotations

import threading
import time

import pytest
import testenv  # first: a private data folder for this run

from modbus import codec as mc
from modbus.master import ModbusMaster, TcpTransport

testenv.pytest_importorskip("pymodbus")

from mbstack import PymodbusServer  # noqa: E402
from pymodbus.pdu import ExceptionResponse  # noqa: E402

HR = [1000 + i for i in range(400)]     # register n holds 1000 + n
ABSENT = 10                             # pymodbus holds no such unit: 0x0B
PATH_DOWN = 11                          # the hook answers 0x0A for this one


class Recorder:
    """pymodbus' trace hooks: what it received and sent, with optional
    changes to what it sends."""

    def __init__(self):
        self.lock = threading.Lock()
        self.received = []          # (unit, function code)
        self.sent = []              # (unit, function code, exception code)
        self.drop_writes = False    # send nothing back for FC 6
        self.hold_first_read = 0.0  # seconds to sit on the first FC 3 reply
        self._held = False

    def trace_pdu(self, sending, pdu):
        if not sending:
            with self.lock:
                self.received.append((pdu.dev_id, pdu.function_code))
            return pdu
        if pdu.dev_id == PATH_DOWN:
            # 0x0A, gateway path unavailable (pymodbus names it
            # ExcCodes.GATEWAY_PATH_UNAVIABLE; the number is used here in case
            # a later pymodbus corrects the spelling).
            swapped = ExceptionResponse(pdu.function_code, 0x0A)
            swapped.transaction_id = pdu.transaction_id
            swapped.dev_id = pdu.dev_id
            pdu = swapped
        if pdu.function_code == 3 and self.hold_first_read and not self._held:
            self._held = True
            time.sleep(self.hold_first_read)    # pymodbus' loop sits on it
        with self.lock:
            self.sent.append((pdu.dev_id, pdu.function_code,
                              getattr(pdu, "exception_code", 0)))
        return pdu

    def trace_packet(self, sending, packet):
        # MBAP header is 7 octets; the function code follows.
        if sending and self.drop_writes and len(packet) > 7 and packet[7] == 6:
            return b""
        return packet

    def writes_received(self):
        with self.lock:
            return [r for r in self.received if r[1] == 6]


@pytest.fixture
def rig():
    rec = Recorder()
    srv = PymodbusServer({1: {"hr": HR}}, trace_pdu=rec.trace_pdu,
                         trace_packet=rec.trace_packet).start()
    try:
        yield srv, rec
    finally:
        srv.stop()


def _master(srv, **kw):
    timeout = kw.pop("timeout", 0.5)
    return ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=timeout),
                        unit=1, timeout=timeout, **kw)


# ---------------------------------------------------------------- MB-8
def test_pymodbus_0x0b_for_a_missing_unit_reads_as_absent(rig):
    srv, rec = rig
    master = _master(srv)
    try:
        rows = {r["unit"]: r for r in master.scan(units=[1, ABSENT], timeout=0.5,
                                                  identify=False)}
    finally:
        master.close()
    assert (ABSENT, 0x83, 0x0B) in rec.sent, rec.sent     # pymodbus' own answer
    assert rows[1]["online"] and rows[1]["status"] == "online", rows[1]
    assert not rows[ABSENT]["online"] and rows[ABSENT]["status"] == "absent", rows[ABSENT]


def test_pymodbus_0x0a_reads_as_a_gateway_fault_not_a_unit(rig):
    srv, rec = rig
    master = _master(srv)
    try:
        rows = {r["unit"]: r for r in master.scan(units=[PATH_DOWN], timeout=0.5,
                                                  identify=False)}
        with pytest.raises(mc.ModbusException) as caught:
            master.read_holding_registers(0, 1, unit=PATH_DOWN)
    finally:
        master.close()
    assert (PATH_DOWN, 0x83, 0x0A) in rec.sent, rec.sent
    row = rows[PATH_DOWN]
    assert row["online"] and row["status"] == "gateway-fault" and row["code"] == 0x0A, row
    assert caught.value.code == 0x0A
    assert "gateway path unavailable" in str(caught.value)


def test_a_write_answered_0x0a_did_not_reach_the_device_but_0x0b_may_have(rig):
    """0x0A: the gateway had no path, so nothing reached the unit.  0x0B: the
    gateway passed it on and heard nothing back, so it may have acted."""
    srv, _rec = rig
    master = _master(srv)
    try:
        with pytest.raises(mc.ModbusException) as path_down:
            master.write_register(5, 1, unit=PATH_DOWN)
        with pytest.raises(mc.ModbusException) as absent:
            master.write_register(5, 1, unit=ABSENT)
    finally:
        master.close()
    assert path_down.value.code == 0x0A and path_down.value.may_have_applied is False
    assert absent.value.code == 0x0B and absent.value.may_have_applied is True


# ---------------------------------------------------------------- MB-17
def test_an_unanswered_write_reaches_pymodbus_once_and_may_have_applied(rig):
    srv, rec = rig
    rec.drop_writes = True
    master = _master(srv, timeout=0.3, retries=2)
    try:
        with pytest.raises(Exception) as caught:
            master.write_register(10, 1234)
    finally:
        master.close()
    time.sleep(0.2)
    assert rec.writes_received() == [(1, 6)], rec.received
    assert caught.value.may_have_applied is True
    # pymodbus did apply it: this is why bacpro must not send it again.
    cli = srv.client()
    try:
        assert cli.read_holding_registers(10, count=1, device_id=1).registers == [1234]
    finally:
        cli.close()


def test_a_late_pymodbus_reply_never_answers_the_next_request(rig):
    srv, rec = rig
    rec.hold_first_read = 0.6
    master = _master(srv, timeout=0.25, retries=0)
    try:
        with pytest.raises(Exception):
            master.read_holding_registers(100, 1)
        time.sleep(0.6)
        values = [master.read_holding_registers(addr, 1)[0] for addr in (200, 300)]
    finally:
        master.close()
    assert values == [HR[200], HR[300]], values
