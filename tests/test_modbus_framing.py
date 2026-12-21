"""Modbus frames split across segments, merged in one segment, or handed
over in pieces by a serial converter.

TCP is a byte stream: a Modbus/TCP frame can arrive in several segments,
and a client may send its next request before the previous answer (two
frames in one segment).  The MBAP length field is what delimits a frame
(MBAP header layout as pymodbus builds it: transaction, protocol 0, length,
unit; clause not verified).  On a serial line a PC sees a frame in the
pieces its USB converter hands over.

Every frame here is built or decoded by pymodbus (FramerSocket, FramerRTU,
DecodePDU) or comes from a pymodbus server or client, never from bacpro's
own codec.

Serial note, recorded in CONFORMANCE.md: a silence of 3.5 character times
ends an RTU frame, and a silence over 1.5 character times inside one
breaks it (t1.5 / t3.5, as bacpro's code and its earlier audit quote the
serial line specification; clause not verified).  bacpro's RTU slave keeps
to that: the octets of a request close together are one frame, a request
with a silence inside is dropped and the slave stays in step.  bacpro's
RTU master, like pymodbus' RTU framer, delimits a reply by its length and
CRC instead: a PC cannot see the wire's gaps through a USB converter, which
hands bytes over in latency-timer chunks.  The master test below delivers a
reply in pieces 5 ms apart and bacpro assembles it.
"""
from __future__ import annotations

import socket
import time

import pytest
import testenv

testenv.pytest_importorskip("pymodbus")

from mbstack import PymodbusServer, SocketLine, SplitRelay  # noqa: E402

HR = [100 + i for i in range(40)]
CO = [1, 0, 1, 1, 0, 0, 1, 0] + [0] * 40
IDENTITY = {0: "ACME Pumps", 1: "AP-100", 2: "2.4.1"}


@pytest.fixture(scope="module")
def pyserver():
    srv = PymodbusServer({1: {"hr": HR, "co": CO}}, identity=IDENTITY).start()
    yield srv
    srv.stop()


def _master(port):
    from modbus.master import ModbusMaster, TcpTransport
    return ModbusMaster(TcpTransport("127.0.0.1", port, timeout=2.0), unit=1)


# ------------------------------------------------- bacpro master receiving
@pytest.mark.parametrize("how", ["one octet per segment", "header, pause, PDU"])
def test_master_assembles_a_reply_split_across_segments(pyserver, how):
    relay = (SplitRelay(("127.0.0.1", pyserver.port), chunk=1, delay=0.002)
             if how.startswith("one") else
             SplitRelay(("127.0.0.1", pyserver.port), split_at=7, pause=0.3))
    m = _master(relay.port)
    try:
        assert m.read_holding_registers(0, 10) == HR[:10]
        assert m.read_coils(0, 8) == [bool(b) for b in CO[:8]]
        m.write_registers(20, [7, 8, 9])
        assert m.read_holding_registers(20, 3) == [7, 8, 9]
        ident = m.read_device_identification(1)
        assert ident["named"]["VendorName"] == IDENTITY[0]
    finally:
        m.close()
        relay.close()
    assert relay.segments_to_client > 8, "the relay did not split anything"


# --------------------------------------------------- bacpro slave receiving
@pytest.fixture
def slave():
    from conftest import free_port
    from modbus.slave import ModbusTcpSlave
    sim = ModbusTcpSlave(host="127.0.0.1", port=free_port(socket.SOCK_STREAM), units=[1])
    sim.start()
    time.sleep(0.1)
    yield sim
    sim.stop()


def _request(tid, address, count, unit=1):
    from pymodbus.framer import FramerSocket
    from pymodbus.pdu import DecodePDU
    from pymodbus.pdu.register_message import ReadHoldingRegistersRequest
    pdu = ReadHoldingRegistersRequest(address=address, count=count, dev_id=unit,
                                      transaction_id=tid)
    return FramerSocket(DecodePDU(False)).buildFrame(pdu)


def _responses(data):
    """Every complete response in ``data``, decoded by pymodbus."""
    from pymodbus.framer import FramerSocket
    from pymodbus.pdu import DecodePDU
    framer = FramerSocket(DecodePDU(False))
    out = []
    while data:
        used, pdu = framer.handleFrame(data, 0, 0)
        if not used or pdu is None:
            break
        out.append(pdu)
        data = data[used:]
    return out


def _read_until(sock, frames, timeout=3.0):
    sock.settimeout(0.2)
    data = b""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            chunk = b""
        if chunk:
            data += chunk
        if len(_responses(data)) >= frames:
            break
    return _responses(data)


def _connect(slave):
    sock = socket.create_connection(("127.0.0.1", slave.port), timeout=3)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def test_slave_answers_a_request_sent_one_octet_at_a_time(slave):
    frame = _request(7, 0, 5)
    sock = _connect(slave)
    try:
        for octet in frame:
            sock.sendall(bytes([octet]))
            time.sleep(0.002)
        got = _read_until(sock, 1)
    finally:
        sock.close()
    assert len(got) == 1 and got[0].transaction_id == 7
    assert got[0].registers == slave.units[1].holding[:5]


def test_slave_answers_a_header_whose_pdu_comes_later(slave):
    frame = _request(9, 2, 3)
    sock = _connect(slave)
    try:
        sock.sendall(frame[:7])
        time.sleep(0.3)
        sock.sendall(frame[7:])
        got = _read_until(sock, 1)
    finally:
        sock.close()
    assert len(got) == 1 and got[0].transaction_id == 9
    assert got[0].registers == slave.units[1].holding[2:5]


def test_slave_answers_two_requests_in_one_segment_in_order(slave):
    sock = _connect(slave)
    try:
        sock.sendall(_request(21, 0, 2) + _request(22, 10, 3))
        got = _read_until(sock, 2)
    finally:
        sock.close()
    assert [p.transaction_id for p in got] == [21, 22]
    assert got[0].registers == slave.units[1].holding[0:2]
    assert got[1].registers == slave.units[1].holding[10:13]


# ------------------------------------------------------------------ serial
def test_rtu_master_assembles_a_reply_handed_over_in_pieces():
    from conftest import free_port
    from serial.urlhandler.protocol_socket import Serial as SocketSerial
    from modbus.master import ModbusMaster, RtuTransport
    port = free_port(socket.SOCK_STREAM)
    srv = PymodbusServer({3: {"hr": [7, 8, 9] + [0] * 60}},
                         serial_port=f"socket://127.0.0.1:{port}", baudrate=19200).start()
    time.sleep(0.3)
    line = SocketLine(upstream=("127.0.0.1", port), chunk=3, delay=0.005)
    m = ModbusMaster(RtuTransport(line.a, baudrate=19200, timeout=1.0,
                                  serial_factory=SocketSerial), unit=3)
    try:
        assert m.read_holding_registers(0, 3) == [7, 8, 9]
        m.write_registers(10, [11, 12, 13, 14])
        assert m.read_holding_registers(10, 4) == [11, 12, 13, 14]
    finally:
        m.close()
        srv.stop()
        line.close()


def _rtu_request(unit, address, count):
    from pymodbus.framer import FramerRTU
    from pymodbus.pdu import DecodePDU
    from pymodbus.pdu.register_message import ReadHoldingRegistersRequest
    return FramerRTU(DecodePDU(False)).buildFrame(
        ReadHoldingRegistersRequest(address=address, count=count, dev_id=unit))


def _rtu_response(data):
    from pymodbus.framer import FramerRTU
    from pymodbus.pdu import DecodePDU
    used, pdu = FramerRTU(DecodePDU(False)).handleFrame(data, 0, 0)
    return pdu if used else None


@pytest.fixture
def rtu_slave_line():
    """bacpro's RTU slave (unit 4) on one end of a socket:// line at 9600
    baud (pyserial's default), a raw serial end for the test on the other."""
    import serial
    from modbus.slave import ModbusRtuSlave
    line = SocketLine()
    slave_port = serial.serial_for_url(line.b, timeout=0.05)
    time.sleep(0.1)
    ours = serial.serial_for_url(line.a, timeout=0.05)
    slave = ModbusRtuSlave(slave_port, units=[4])
    slave.start()
    time.sleep(0.1)
    yield slave, ours
    slave.stop()
    ours.close()
    slave_port.close()
    line.close()


def _send_and_read(ours, pieces, gap, wait=0.5):
    for n, piece in enumerate(pieces):
        if n:
            time.sleep(gap)
        ours.write(piece)
    deadline = time.time() + wait
    data = b""
    while time.time() < deadline:
        data += ours.read(256)
    return data


def test_rtu_slave_answers_a_request_whose_octets_come_close_together(rtu_slave_line):
    """Pieces 0.5 ms apart: under t1.5 (1.7 ms at 9600 baud), one frame."""
    slave, ours = rtu_slave_line
    frame = _rtu_request(4, 0, 6)
    data = _send_and_read(ours, [frame[i:i + 2] for i in range(0, len(frame), 2)], 0.0005)
    pdu = _rtu_response(data)
    assert pdu is not None, data.hex()
    assert pdu.registers == slave.units[4].holding[:6]


def test_rtu_slave_drops_a_request_with_a_silence_inside_and_keeps_in_step(rtu_slave_line):
    """A 30 ms silence (past t3.5, 4 ms at 9600 baud) ends the frame: the
    two halves are not a request and get no answer.  The next whole request
    is answered, so the slave is back in step."""
    slave, ours = rtu_slave_line
    frame = _rtu_request(4, 0, 6)
    data = _send_and_read(ours, [frame[:4], frame[4:]], 0.030)
    assert data == b"", f"answered a frame broken by a silence: {data.hex()}"
    pdu = _rtu_response(_send_and_read(ours, [_rtu_request(4, 2, 3)], 0))
    assert pdu is not None and pdu.registers == slave.units[4].holding[2:5]
