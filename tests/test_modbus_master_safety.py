"""Modbus master safety on live plant (from claude/safety-review-v1.9 b9fd19a).

Cases 1, 2 and 5 already held on main and are kept as regression tests;
case 3 (unit 0) failed: main refused unit 0 only in the HTTP API, so any
other caller of ModbusMaster could still broadcast a write to every slave
on the line.  The sweep case (few persistent connections, one request per
absent unit) is carried with the Modbus gateway sweep work, not here.

The slave is a scripted raw-socket server (not bacpro's own slave), and the
RTU line is a byte-level fake that returns a frame built for another unit.
"""
import struct
import threading
import time

import pytest

from modbus import codec as mc
from modbus.master import ModbusMaster, RtuTransport, TcpTransport


class ScriptedTcpSlave:
    """A raw Modbus/TCP server whose behaviour each test scripts."""

    def __init__(self, handler):
        import socket as _s
        import threading as _t
        self.handler = handler
        self.requests = []
        self.connections = 0
        self.open_now = 0
        self.peak_open = 0
        self.lock = _t.Lock()
        self.srv = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
        self.srv.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(32)
        self.port = self.srv.getsockname()[1]
        self.running = True
        _t.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        import threading as _t
        while self.running:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with self.lock:
                self.connections += 1
                self.open_now += 1
                self.peak_open = max(self.peak_open, self.open_now)
            _t.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        try:
            while self.running:
                head = conn.recv(7)
                if len(head) < 7:
                    break
                txn, _p, length, unit = struct.unpack(">HHHB", head)
                pdu = conn.recv(length - 1)
                self.requests.append((txn, unit, pdu))
                reply = self.handler(self, txn, unit, pdu)
                if reply is not None:
                    conn.sendall(struct.pack(">HHHB", txn, 0, len(reply) + 1, unit) + reply)
        except OSError:
            pass
        finally:
            with self.lock:
                self.open_now -= 1
            conn.close()

    def close(self):
        self.running = False
        self.srv.close()



def test_a_late_reply_never_answers_the_next_request():
    def slow_first(server, txn, unit, pdu):
        address = struct.unpack(">H", pdu[1:3])[0]
        if len(server.requests) == 1:
            time.sleep(0.5)
        return bytes([3, 2]) + struct.pack(">H", address)   # value = address
    srv = ScriptedTcpSlave(slow_first)
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.2),
                          unit=1, timeout=0.2, retries=0)
    try:
        with pytest.raises(Exception):
            master.read_holding_registers(100, 1)
        time.sleep(0.5)
        values = [master.read_holding_registers(addr, 1)[0] for addr in (200, 300)]
        assert values == [200, 300]
    finally:
        master.close(); srv.close()


def test_an_unanswered_write_is_sent_once():
    srv = ScriptedTcpSlave(lambda server, txn, unit, pdu:
                           None if pdu[0] == 6 else bytes([3, 2, 0, 1]))
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.2),
                          unit=1, timeout=0.2, retries=2)
    try:
        with pytest.raises(Exception):
            master.write_register(10, 1234)
        time.sleep(0.1)
        assert len([r for r in srv.requests if r[2][0] == 6]) == 1
    finally:
        master.close(); srv.close()


@pytest.mark.parametrize("op", ["write_register", "write_coil", "read"])
def test_unit_0_is_refused_before_anything_is_sent(op):
    srv = ScriptedTcpSlave(lambda server, txn, unit, pdu: bytes([3, 2, 0, 1]))
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.2),
                          unit=1, timeout=0.2, retries=0)
    calls = {"write_register": lambda: master.write_register(1, 1, unit=0),
             "write_coil": lambda: master.write_coil(1, True, unit=0),
             "read": lambda: master.read_holding_registers(0, 1, unit=0)}
    try:
        with pytest.raises(mc.ModbusError, match="broadcast"):
            calls[op]()
        time.sleep(0.1)
        assert srv.requests == []
    finally:
        master.close(); srv.close()


def test_a_master_bound_to_unit_0_sends_nothing():
    srv = ScriptedTcpSlave(lambda server, txn, unit, pdu: bytes([3, 2, 0, 1]))
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.2),
                          unit=0, timeout=0.2, retries=0)
    try:
        with pytest.raises(mc.ModbusError, match="broadcast"):
            master.write_register(1, 1)
        result = master.probe_unit(0, 0.2)
        assert not result["online"] and "broadcast" in (result["error"] or "")
        time.sleep(0.1)
        assert srv.requests == []
    finally:
        master.close(); srv.close()


class FakeLine:
    def __init__(self):
        self.rx = bytearray()
        self.reply = b""

    @property
    def in_waiting(self):
        return len(self.rx)

    def read(self, n=1):
        chunk = bytes(self.rx[:n]); del self.rx[:n]
        return chunk

    def write(self, data):
        self.rx += self.reply

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.rx.clear()

    def close(self):
        pass


def _rtu_master(unit=3):
    rtu = RtuTransport.__new__(RtuTransport)
    rtu.port, rtu.baudrate, rtu.timeout = "fake", 19200, 0.2
    rtu._serial, rtu._lock = FakeLine(), threading.Lock()
    rtu._frame_gap = 0.002
    return rtu, ModbusMaster(rtu, unit=unit, timeout=0.2, retries=0)


def test_rtu_reply_from_another_unit_is_rejected():
    rtu, master = _rtu_master()
    rtu._serial.reply = mc.build_rtu(4, bytes([3, 2, 0, 9]))      # unit 4 answers
    with pytest.raises(mc.ModbusError, match="unit 4"):
        master.read_holding_registers(0, 1)


def test_rtu_device_identification_is_read_whole():
    rtu, master = _rtu_master()
    ident = (bytes([0x2B, 0x0E, 1, 1, 0, 0, 3, 0, 4]) + b"ACME" + bytes([1, 3])
             + b"X10" + bytes([2, 3]) + b"1.2")
    rtu._serial.reply = mc.build_rtu(3, ident)
    info = master.read_device_identification(3)
    assert "ACME" in str(info)
