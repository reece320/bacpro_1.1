"""Modbus RTU through a 2-wire converter that hears its own transmission.

Many USB to RS-485 converters keep their receiver on while they transmit,
so every request comes back to the master ahead of the slave's reply.  For
Write Single Coil (FC 05) and Write Single Register (FC 06) the slave's
normal reply repeats the request octet for octet (Modbus Application
Protocol 6.5 and 6.6, clause numbers as main's master.py gives them; clause
not verified here), so the echo looks exactly like a confirmation.

These tests use the in-memory serial pair with bacpro's own RTU slave and
are behaviour tests, not conformance evidence.
"""
from __future__ import annotations

import threading
import time

import pytest

from modbus import codec as mc
from modbus.master import ModbusMaster, RtuTransport
from modbus.slave import ModbusRtuSlave, make_rtu_pair


class EchoingSerial:
    """A 2-wire converter whose receiver stays on: it hears itself."""

    def __init__(self, inner):
        self.inner = inner

    def write(self, data):
        self.inner.rx.extend(data)          # our own octets come back first
        return self.inner.write(data)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _transport(serial, timeout=0.3, baud=9600):
    t = RtuTransport.__new__(RtuTransport)
    t.port, t.baudrate, t.timeout = "loop", baud, timeout
    t.parity, t.stopbits, t.bytesize = "N", 1, 8
    t._serial = serial
    t._lock = threading.Lock()
    t._frame_gap = RtuTransport._gap_for(baud)
    return t


@pytest.fixture
def line():
    master_serial, slave_serial = make_rtu_pair()
    master_serial.timeout = 0.02          # what a real port is opened with
    slave = ModbusRtuSlave(slave_serial, units=[1])
    slave.start()
    yield master_serial, slave
    slave.stop()


def test_reads_through_an_echoing_converter(line):
    master_serial, _slave = line
    master = ModbusMaster(_transport(EchoingSerial(master_serial)), unit=1,
                          timeout=0.3, retries=0)
    assert master.read_holding_registers(0, 4) == [100, 107, 114, 121]


def test_write_through_an_echoing_converter_is_confirmed_by_the_reply(line):
    master_serial, slave = line
    transport = _transport(EchoingSerial(master_serial))
    master = ModbusMaster(transport, unit=1, timeout=0.3, retries=0)
    master.read_holding_registers(0, 1)            # learns that it echoes
    master.write_register(70, 9)
    assert slave.units[1].holding[70] == 9
    assert master.read_holding_registers(70, 1) == [9]
    master.write_coil(3, True)
    assert master.read_coils(3, 1) == [1]


def test_echo_of_a_write_is_never_taken_for_the_reply_when_nothing_answers():
    """Nothing on the line but the converter's own echo.  Before: the echo
    of FC 06 passed every check and the write was reported done."""
    master_serial, _slave_serial = make_rtu_pair()      # no slave at all
    master_serial.timeout = 0.02
    master = ModbusMaster(_transport(EchoingSerial(master_serial)), unit=1,
                          timeout=0.3, retries=0)
    for write in (lambda: master.write_register(70, 9),
                  lambda: master.write_coil(3, True)):
        with pytest.raises(mc.ModbusError) as info:
            write()
        assert "sent once" in str(info.value).lower()


def test_write_after_the_echo_is_known_waits_for_the_slave(line):
    master_serial, slave = line
    transport = _transport(EchoingSerial(master_serial))
    master = ModbusMaster(transport, unit=1, timeout=0.3, retries=0)
    master.read_holding_registers(0, 1)
    assert transport.echo is True
    slave.stop()
    time.sleep(0.1)
    with pytest.raises(mc.ModbusError):
        master.write_register(70, 9)


def test_plain_converter_learns_no_echo_from_a_read(line):
    master_serial, _slave = line
    transport = _transport(master_serial)
    master = ModbusMaster(transport, unit=1, timeout=0.3, retries=0)
    assert master.read_holding_registers(0, 2) == [100, 107]
    assert transport.echo is False
    master.write_register(70, 5)                   # confirmed by the one copy
    assert master.read_holding_registers(70, 1) == [5]


def test_multiple_register_write_through_an_echoing_converter(line):
    """FC 16's reply differs from its request, so no prior read is needed."""
    master_serial, slave = line
    master = ModbusMaster(_transport(EchoingSerial(master_serial)), unit=1,
                          timeout=0.3, retries=0)
    master.write_registers(80, [1, 2, 3])
    assert [slave.units[1].holding[a] for a in (80, 81, 82)] == [1, 2, 3]
