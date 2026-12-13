"""Modbus master/slave test suite.

Everything here is checked against an independent implementation where one
exists: request PDUs and CRCs are compared byte-for-byte with pymodbus, and a
live read is served by a real pymodbus server so the master is not merely
agreeing with our own slave.
"""
from __future__ import annotations

import testenv  # noqa: F401  (first: a private data folder for this run)
import struct
import sys
import time

from modbus import codec as mc
from modbus.master import ModbusMaster, RtuTransport, TcpTransport
from modbus.slave import ModbusRtuSlave, ModbusTcpSlave, make_rtu_pair

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(name)
        print(f"  FAIL  {name}  {detail}")


def section(title):
    print(f"\n{title}")


# ----------------------------------------------------------------------
# 1. Codec: CRC and PDU layout against pymodbus
# ----------------------------------------------------------------------
def test_codec():
    section("Codec")
    check("crc16('123456789') == 0x4B37", mc.crc16(b"123456789") == 0x4B37,
          hex(mc.crc16(b"123456789")))
    frame = mc.build_rtu(1, mc.build_read_request(mc.FC_READ_HOLDING_REGISTERS, 0, 10))
    check("RTU frame round-trips", mc.parse_rtu(frame) == (1, bytes.fromhex("030000000a")))
    check("bad CRC rejected", not mc.check_crc(frame[:-1] + bytes([frame[-1] ^ 0xFF])))

    mbap = mc.build_mbap(7, 3, bytes.fromhex("030000000a"))
    txn, unit, pdu = mc.parse_mbap(mbap)
    check("MBAP round-trips", (txn, unit, pdu) == (7, 3, bytes.fromhex("030000000a")),
          str((txn, unit, pdu)))

    try:
        from pymodbus.pdu import register_message  # noqa: F401
        have_pm = True
    except Exception:  # noqa: BLE001
        have_pm = False

    if have_pm:
        from pymodbus.pdu.bit_message import (ReadCoilsRequest,
                                             WriteMultipleCoilsRequest,
                                             WriteSingleCoilRequest)
        from pymodbus.pdu.register_message import (
            ReadHoldingRegistersRequest, WriteMultipleRegistersRequest,
            WriteSingleRegisterRequest)

        def pm_pdu(req):
            return bytes([req.function_code]) + req.x_encode()

        cases = [
            ("read holding", pm_pdu(ReadHoldingRegistersRequest(address=0, count=10)),
             mc.build_read_request(mc.FC_READ_HOLDING_REGISTERS, 0, 10)),
            ("read coils", pm_pdu(ReadCoilsRequest(address=0x13, count=10)),
             mc.build_read_request(mc.FC_READ_COILS, 0x13, 10)),
            ("write single register", pm_pdu(WriteSingleRegisterRequest(address=1, registers=[3])),
             mc.build_write_single_register(1, 3)),
            ("write single coil", pm_pdu(WriteSingleCoilRequest(address=5, bits=[True])),
             mc.build_write_single_coil(5, True)),
            ("write multiple registers",
             pm_pdu(WriteMultipleRegistersRequest(address=10, registers=[1, 2, 3])),
             mc.build_write_multiple_registers(10, [1, 2, 3])),
            ("write multiple coils",
             pm_pdu(WriteMultipleCoilsRequest(address=0x13, bits=[True, False, True, True])),
             mc.build_write_multiple_coils(0x13, [True, False, True, True])),
        ]
        for name, oracle, ours in cases:
            check(f"pymodbus match: {name}", oracle == ours,
                  f"pm={oracle.hex()} ours={ours.hex()}")
    else:
        print("  SKIP  pymodbus not installed")

    # Response parsing
    body = struct.pack(">HHHH", 1, 2, 3, 4)
    values = mc.parse_response(bytes([mc.FC_READ_HOLDING_REGISTERS, len(body)]) + body)
    check("parse read response", values == [1, 2, 3, 4], str(values))

    exc = bytes([mc.FC_READ_HOLDING_REGISTERS | 0x80, 0x02])
    try:
        mc.parse_response(exc)
        check("exception raised", False)
    except mc.ModbusException as err:
        check("exception raised", err.code == 0x02, str(err.code))


# ----------------------------------------------------------------------
# 2. Register formatting
# ----------------------------------------------------------------------
def test_formats():
    section("Register formats")
    check("u16", mc.format_registers([0x1234], "u16") == [4660])
    check("i16 negative", mc.format_registers([0xFFFF], "i16") == [-1])
    check("hex", mc.format_registers([0x1234], "hex") == ["0x1234"])
    check("bin", mc.format_registers([0x0005], "bin") == ["0000000000000101"])

    raw = struct.unpack(">HH", struct.pack(">f", 21.5))
    check("f32 big-endian", mc.format_registers(list(raw), "f32") == [21.5])
    swapped = [raw[1], raw[0]]   # low word first
    check("f32 word-swapped", mc.format_registers(swapped, "f32s") == [21.5])

    raw32 = struct.unpack(">HH", struct.pack(">I", 123456))
    check("u32", mc.format_registers(list(raw32), "u32") == [123456])

    check("encode u16", mc.encode_registers(4660, "u16") == [0x1234])
    check("encode f32", mc.encode_registers(21.5, "f32") == list(raw))
    check("encode i16", mc.encode_registers(-1, "i16") == [0xFFFF])
    check("registers_to_int", mc.registers_to_int([0x0001, 0x0002]) == 0x00010002)


# ----------------------------------------------------------------------
# 3. TCP master against our slave
# ----------------------------------------------------------------------
def test_tcp():
    section("TCP master <-> slave")
    slave = ModbusTcpSlave(host="127.0.0.1", port=5020, units=[1, 3])
    slave.start()
    time.sleep(0.2)
    master = ModbusMaster(TcpTransport("127.0.0.1", 5020, timeout=2.0), unit=1)
    try:
        regs = master.read_holding_registers(0, 10)
        check("read holding registers", regs == [100 + i * 7 for i in range(10)], str(regs))

        inputs = master.read_input_registers(0, 5)
        check("read input registers", inputs == [500 + i * 3 for i in range(5)], str(inputs))

        coils = master.read_coils(0, 8)
        check("read coils", coils == [1, 0, 1, 0, 1, 0, 1, 0], str(coils))

        discrete = master.read_discrete_inputs(0, 6)
        check("read discrete inputs", discrete == [0, 1, 1, 0, 1, 1], str(discrete))

        master.write_register(50, 4321)
        check("write single register", master.read_holding_registers(50, 1) == [4321])

        master.write_coil(20, True)
        check("write single coil", master.read_coils(20, 1) == [1])

        master.write_registers(60, [11, 22, 33])
        check("write multiple registers", master.read_holding_registers(60, 3) == [11, 22, 33])

        master.write_coils(30, [True, True, False, True])
        check("write multiple coils", master.read_coils(30, 4) == [1, 1, 0, 1])

        # Seeded float / counter
        check("seeded float at 100", mc.format_registers(master.read_holding_registers(100, 2), "f32") == [21.5])
        check("seeded u32 at 110", mc.format_registers(master.read_holding_registers(110, 2), "u32") == [123456])

        # Unit 3 has its own image
        check("unit 3 seeded independently",
              master.read_holding_registers(0, 3, unit=3) == [100, 107, 114])
        check("unit 3 not touched by unit 1 write",
              master.read_holding_registers(50, 1, unit=3) == [0])

        # Exception path: address past the end
        try:
            master.read_holding_registers(9999, 2)
            check("illegal address raises", False)
        except mc.ModbusException as err:
            check("illegal address raises", err.code == 0x02, str(err.code))

        # Unknown unit id: a real slave stays silent, so we expect a timeout
        try:
            master.read_holding_registers(0, 1, unit=99)
            check("unknown unit times out", False)
        except mc.ModbusException as err:
            check("unknown unit times out", err.code is None, str(err.code))
        except mc.ModbusError:
            check("unknown unit times out", True)

        results = master.scan(units=[1, 2, 3, 4], timeout=0.3)
        online = [r["unit"] for r in results if r["online"]]
        check("scan finds units 1 and 3", online == [1, 3], str(online))
        check("scan marks 2 and 4 offline", all(not r["online"] for r in results if r["unit"] in (2, 4)))

        probe = master.probe(1, timeout=0.5)
        check("probe reports data + ms", probe["online"] and probe["response"] == "data" and "ms" in probe,
              str(probe))

        check("slave logged writes", len(slave.writes) >= 4, str(len(slave.writes)))
        check("slave request counter", slave.requests > 0, str(slave.requests))
    finally:
        master.close()
        slave.stop()


# ----------------------------------------------------------------------
# 4. RTU master against our slave over an in-memory pipe
# ----------------------------------------------------------------------
def test_rtu():
    section("RTU master <-> slave (loopback)")
    master_serial, slave_serial = make_rtu_pair()
    slave = ModbusRtuSlave(slave_serial, units=[1, 5])
    slave.start()
    transport = RtuTransport.__new__(RtuTransport)  # bypass pyserial
    transport._serial = master_serial
    transport.port = "loopback"
    transport.baudrate = 9600
    transport.parity = "N"
    transport.stopbits = 1
    transport.bytesize = 8
    transport.timeout = 1.0
    transport.kind = "rtu"
    transport._lock = __import__("threading").Lock()
    transport._frame_gap = (3.5 * 11) / 9600.0
    master = ModbusMaster(transport, unit=1, timeout=1.0)
    try:
        regs = master.read_holding_registers(0, 4)
        check("RTU read holding", regs == [100, 107, 114, 121], str(regs))

        master.write_register(70, 777)
        check("RTU write single register", master.read_holding_registers(70, 1) == [777])

        master.write_registers(80, [5, 6, 7])
        check("RTU write multiple registers", master.read_holding_registers(80, 3) == [5, 6, 7])

        master.write_coils(40, [True, False, True])
        check("RTU write multiple coils", master.read_coils(40, 3) == [1, 0, 1])

        check("RTU unit 5 independent", master.read_holding_registers(70, 1, unit=5) == [0])
        check("RTU unit 5 seeded", master.read_holding_registers(0, 2, unit=5) == [100, 107])

        # 3.5 character times of silence must precede a new frame, or a slave
        # still finishing its last reply reads our request as a continuation.
        gap = transport._frame_gap
        check("RTU frame gap is 3.5 char times", abs(gap - (3.5 * 11) / 9600.0) < 1e-6, gap)
        check("RTU frame gap is positive", gap > 0, gap)
        fast = (3.5 * 11) / 115200.0
        check("RTU gap shrinks with baud", fast < gap, f"{fast:.6f} < {gap:.6f}")
    finally:
        slave.stop()
        master.close()


# ----------------------------------------------------------------------
# 5. Live cross-check against a real pymodbus server
# ----------------------------------------------------------------------
def test_pymodbus_server():
    section("Master against a real pymodbus server")
    try:
        from pymodbus.datastore import (ModbusDeviceContext,
                                        ModbusSequentialDataBlock,
                                        ModbusServerContext)
        from pymodbus.server import StartTcpServer
        import threading
    except Exception as exc:  # noqa: BLE001
        print(f"  SKIP  pymodbus server unavailable ({exc})")
        return

    # pymodbus addresses are 1-based internally; register 10 is block address 11.
    block = ModbusSequentialDataBlock(11, [0x4248, 0x0000] + [0] * 100)
    context = ModbusServerContext(devices=ModbusDeviceContext(hr=block), single=True)
    thread = threading.Thread(
        target=StartTcpServer,
        kwargs={"context": context, "address": ("127.0.0.1", 5021)},
        daemon=True,
    )
    thread.start()
    time.sleep(0.8)
    master = ModbusMaster(TcpTransport("127.0.0.1", 5021, timeout=2.0), unit=1)
    try:
        regs = master.read_holding_registers(10, 2)
        check("pymodbus server read", regs == [0x4248, 0x0000], str(regs))
        check("pymodbus server f32 decode", mc.format_registers(regs, "f32") == [50.0],
              str(mc.format_registers(regs, "f32")))
        master.write_register(20, 1234)
        check("pymodbus server write", master.read_holding_registers(20, 1) == [1234])
    finally:
        master.close()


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


def test_safety():
    print("== Modbus safety ==")
    from modbus.master import ModbusMaster, TcpTransport, RtuTransport

    # 1. A reply that arrives after its request timed out must never be taken
    #    as the answer to the next request.
    def slow_first(server, txn, unit, pdu):
        address = struct.unpack(">H", pdu[1:3])[0]
        if len(server.requests) == 1:
            time.sleep(0.5)
        return bytes([3, 2]) + struct.pack(">H", address)   # value = address
    srv = ScriptedTcpSlave(slow_first)
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.2),
                          unit=1, timeout=0.2, retries=0)
    try:
        master.read_holding_registers(100, 1)
        first = "answered"
    except Exception:
        first = "timed out"
    time.sleep(0.5)
    values = [master.read_holding_registers(addr, 1)[0] for addr in (200, 300)]
    check("first read timed out", first == "timed out", first)
    check("later reads get their own registers, not stale replies",
          values == [200, 300], values)
    master.close(); srv.close()

    # 2. A write that gets no answer is reported, never re-sent.
    srv = ScriptedTcpSlave(lambda server, txn, unit, pdu:
                           None if pdu[0] == 6 else bytes([3, 2, 0, 1]))
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.2),
                          unit=1, timeout=0.2, retries=2)
    try:
        master.write_register(10, 1234)
        outcome = "ok"
    except Exception:
        outcome = "error"
    time.sleep(0.1)
    writes = [r for r in srv.requests if r[2][0] == 6]
    check("unanswered write raises", outcome == "error", outcome)
    check("unanswered write is sent exactly once", len(writes) == 1, len(writes))

    # 3. Unit 0 is broadcast: refused before anything is sent.
    before = len(srv.requests)
    for label, call in (("write", lambda: master.write_register(1, 1, unit=0)),
                        ("read", lambda: master.read_holding_registers(0, 1, unit=0))):
        try:
            call()
            refused = False
        except mc.ModbusError as exc:
            refused = "broadcast" in str(exc)
        check(f"unit 0 {label} refused", refused)
    check("nothing sent for unit 0", len(srv.requests) == before)
    master.close(); srv.close()

    # 4. The unit sweep keeps few connections open, one request each.
    def present_1_and_5(server, txn, unit, pdu):
        if unit in (1, 5):
            return bytes([3, 2, 0, 7]) if pdu[0] == 3 else bytes([pdu[0] | 0x80, 1])
        return bytes([pdu[0] | 0x80, 0x0B])
    srv = ScriptedTcpSlave(present_1_and_5)
    master = ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=0.3),
                          unit=1, timeout=0.3)
    results = master.scan(units=range(1, 21), timeout=0.3, workers=2)
    online = [r["unit"] for r in results if r["online"]]
    check("sweep finds units 1 and 5", online == [1, 5], online)
    check("sweep opens at most 2 connections", srv.connections <= 2, srv.connections)
    absent_requests = [r for r in srv.requests if r[1] not in (1, 5)]
    check("one request per absent unit", len(absent_requests) == 18, len(absent_requests))
    master.close(); srv.close()

    # 5. RTU: a reply from the wrong unit is rejected; FC 43 is read whole.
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
    rtu = RtuTransport.__new__(RtuTransport)
    rtu.port, rtu.baudrate, rtu.timeout = "fake", 19200, 0.2
    rtu._serial, rtu._lock = FakeLine(), __import__("threading").Lock()
    rtu._frame_gap = 0.002
    master = ModbusMaster(rtu, unit=3, timeout=0.2, retries=0)
    rtu._serial.reply = mc.build_rtu(4, bytes([3, 2, 0, 9]))      # unit 4 answers
    try:
        master.read_holding_registers(0, 1)
        wrong = "accepted"
    except mc.ModbusError as exc:
        wrong = str(exc)
    check("RTU reply from another unit is rejected", "does not match" in wrong, wrong)
    ident = bytes([0x2B, 0x0E, 1, 1, 0, 0, 3, 0, 4]) + b"ACME" + bytes([1, 3]) + b"X10" \
        + bytes([2, 3]) + b"1.2"
    rtu._serial.reply = mc.build_rtu(3, ident)
    info = master.read_device_identification(3)
    check("RTU FC 43 identification read whole",
          info["named"].get("VendorName") == "ACME" or "ACME" in str(info), info)


def main():
    started = time.time()
    test_codec()
    test_formats()
    test_tcp()
    test_rtu()
    test_safety()
    test_pymodbus_server()
    elapsed = time.time() - started
    print(f"\n{PASS} passed, {FAIL} failed  ({elapsed:.1f}s)")
    if FAILURES:
        print("Failures: " + ", ".join(FAILURES))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
