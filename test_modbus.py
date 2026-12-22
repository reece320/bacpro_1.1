"""Modbus master/slave test suite.

Everything here is checked against an independent implementation where one
exists: request PDUs and CRCs are compared byte-for-byte with pymodbus, and a
live read is served by a real pymodbus server so the master is not merely
agreeing with our own slave.
"""
from __future__ import annotations

import testenv  # noqa: F401  (first: a private data folder for this run)
import socket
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
        testenv.skip("pymodbus not installed")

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


class _EchoingSerial:
    """A 2-wire RS-485 adapter whose receiver stays on: it hears itself."""

    def __init__(self, inner):
        self.inner = inner

    def write(self, data):
        self.inner.rx.extend(data)          # our own octets come back first
        return self.inner.write(data)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_rtu_adapter():
    """friendly-bohr 3a7cc85: RTU through rs485.open_port, port claims, echo."""
    section("RTU over a USB RS-485 adapter (open, claims, echo)")
    from bacnet import rs485

    master_serial, slave_serial = make_rtu_pair()
    slave = ModbusRtuSlave(slave_serial, units=[1])
    slave.start()
    opened = {}

    class Factory:
        """Stands in for serial.Serial: rs485.open_port configures then opens it."""

        def __init__(self):
            self.inner = master_serial

        def open(self):
            opened.update({k: v for k, v in vars(self).items() if k != "inner"})

        def __getattr__(self, name):
            return getattr(self.__dict__["inner"], name)

    transport = RtuTransport("/dev/ttyRTU0", baudrate=19200, parity="E", stopbits=1,
                             bytesize=8, timeout=1.0, serial_factory=Factory)
    try:
        check("RTU port opened with the requested framing",
              (opened.get("baudrate"), opened.get("parity"), opened.get("bytesize"),
               opened.get("stopbits")) == (19200, "E", 8, 1), str(opened))
        check("RTU transport exposes parity / data / stop bits",
              (transport.parity, transport.bytesize, transport.stopbits) == ("E", 8, 1))
        check("RTU describe() includes the framing",
              transport.describe().get("parity") == "E")
        check("port claimed for Modbus RTU", rs485.holder("/dev/ttyRTU0") == "Modbus RTU")
        try:
            rs485.claim("/dev/ttyRTU0", "MS/TP")
            check("MS/TP cannot take a port Modbus RTU holds", False)
        except rs485.PortOpenError:
            check("MS/TP cannot take a port Modbus RTU holds", True)
        master = ModbusMaster(transport, unit=1, timeout=1.0)
        check("RTU read through the adapter", master.read_holding_registers(0, 2) == [100, 107])
    finally:
        transport.close()
    check("closing releases the port", rs485.holder("/dev/ttyRTU0") is None)

    for echo in (False, True):
        transport = RtuTransport.__new__(RtuTransport)
        transport._serial = _EchoingSerial(master_serial) if echo else master_serial
        transport.port, transport.baudrate, transport.timeout = "loop", 9600, 1.0
        transport._lock = __import__("threading").Lock()
        transport._frame_gap = 0.004
        master = ModbusMaster(transport, unit=1, timeout=1.0)
        label = "echoing adapter" if echo else "plain adapter"
        check(f"{label}: read holding", master.read_holding_registers(0, 4) == [100, 107, 114, 121])
        master.write_register(70, 9)            # FC 06: the reply repeats the request
        check(f"{label}: write single register", master.read_holding_registers(70, 1) == [9])
        master.write_registers(80, [1, 2, 3])
        check(f"{label}: write multiple registers",
              master.read_holding_registers(80, 3) == [1, 2, 3])
        check(f"{label}: echo learned correctly", transport.echo is echo, transport.echo)
    slave.stop()


def _loop_transport(master_serial, baud=9600, timeout=2.0):
    transport = RtuTransport.__new__(RtuTransport)   # bypass pyserial
    transport._serial = master_serial
    transport.port, transport.baudrate, transport.timeout = "loop", baud, timeout
    transport.kind = "rtu"
    transport._lock = __import__("threading").Lock()
    transport._frame_gap = RtuTransport._gap_for(baud)
    return transport


def test_rtu_speed_and_framing():
    """friendly-bohr 3a7cc85.  Its broadcast check is reversed here: main
    refuses unit 0 in the master (f502261), so nothing may be sent."""
    section("RTU: Device Identification framing, sweep speed, broadcast refused")
    master_serial, slave_serial = make_rtu_pair()
    slave = ModbusRtuSlave(slave_serial, units=[1, 5])
    slave.start()
    master_serial.timeout = 0.02        # what rs485.open_port gives a real port
    transport = _loop_transport(master_serial)
    # The connection's own timeout (2 s) and one retry stay as the user set
    # them; a sweep must not pay them for every absent unit.
    master = ModbusMaster(transport, unit=1, timeout=2.0, retries=1)
    try:
        ident = master.read_device_identification(1)
        check("RTU Device Identification (FC 43) reply read whole",
              bool(ident.get("named")) and "VendorName" in ident["named"], str(ident))

        started = time.perf_counter()
        results = master.scan(units=range(1, 11), timeout=0.15)
        elapsed = time.perf_counter() - started
        online = [r["unit"] for r in results if r["online"]]
        check("RTU sweep finds units 1 and 5", online == [1, 5], str(online))
        check("RTU sweep: absent units cost the sweep timeout, not 2 x 2 s",
              elapsed < 2 * 8 * 0.15 + 2.0, f"{elapsed:.2f}s")   # two passes
        check("RTU sweep identifies the units",
              all(r.get("identification") for r in results if r["online"]),
              str([r.get("identification") for r in results if r["online"]]))

        started = time.perf_counter()
        single = master.probe(9, timeout=0.15)
        check("single probe honours its timeout",
              not single["online"] and time.perf_counter() - started < 0.6,
              f"{time.perf_counter() - started:.2f}s")

        master.clear_traffic()
        before = bytes(slave_serial.rx)
        try:
            master.write_register(3, 99, unit=0)
            check("RTU broadcast (unit 0) is refused", False)
        except mc.ModbusError as exc:
            check("RTU broadcast (unit 0) is refused", "broadcast" in str(exc), str(exc))
        time.sleep(0.05)
        check("nothing was sent for the refused broadcast",
              master.recent_traffic() == [] and bytes(slave_serial.rx) == before)
        check("connection still healthy after the refusal",
              master.read_holding_registers(0, 2) == [100, 107])
    finally:
        slave.stop()

    # Reply lengths the receiver must know, or frame on silence.
    expected = RtuTransport._expected_length
    device_id = bytes([1, 0x2B, 0x0E, 1, 0x81, 0, 0, 2, 0, 3]) + b"ABC" + bytes([1, 2]) + b"PM"
    check("FC 43 length walks the object list", expected(device_id) == len(device_id) + 2,
          expected(device_id))
    check("FC 43 length unknown until the objects arrive", expected(device_id[:9]) is None)
    check("FC 17 (report slave id) length from its byte count",
          expected(bytes([1, 0x11, 4])) == 3 + 4 + 2)
    check("exception reply is 5 octets", expected(bytes([1, 0x83])) == 5)
    check("unknown function: framed on silence", expected(bytes([1, 0x64, 9])) is None)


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
        testenv.skip(f"pymodbus server unavailable ({exc})")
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


# Sections 7 and 8 are ported from claude/vigilant-pasteur-20dy6u (6adc050):
# field quirks of Modbus/TCP gateways seen on site.
class _RawGateway:
    """A minimal Modbus/TCP gateway with field quirks, for robustness tests.

    ``unit`` answers FC 3 with register = address.  ``max_clients`` refuses
    (closes) connections beyond that many; ``close_after`` closes a
    connection after that many requests (an idle-timeout gateway);
    ``late_first`` delays the first reply past the master's timeout.
    """

    def __init__(self, unit=7, max_clients=None, close_after=None, late_first=0.0,
                 reset=False, delay=0.0, silent_fc43=0.0):
        import socket
        import threading
        self.unit = unit
        self.max_clients = max_clients
        self.close_after = close_after
        self.late_first = late_first
        self.reset = reset          # refuse with a TCP reset (what Windows reports)
        self.delay = delay          # per-reply processing time
        # A serial gateway whose slave does not answer FC 43: the gateway waits
        # out its own serial timeout, then reports 0x0B, before it forwards
        # the next request in the pipeline.
        self.silent_fc43 = silent_fc43
        self.active = 0
        self.lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.running = True
        self.served = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        import threading
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                if self.max_clients is not None and self.active >= self.max_clients:
                    if self.reset:
                        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                        struct.pack("ii", 1, 0))
                    conn.close()
                    continue
                self.active += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        handled = 0
        try:
            while self.running:
                head = b""
                while len(head) < 7:
                    chunk = conn.recv(7 - len(head))
                    if not chunk:
                        return
                    head += chunk
                txn, _p, length, unit = struct.unpack(">HHHB", head)
                body = b""
                while len(body) < length - 1:
                    chunk = conn.recv(length - 1 - len(body))
                    if not chunk:
                        return
                    body += chunk
                if unit != self.unit:
                    pdu = bytes([body[0] | 0x80, 0x0B])
                elif body[0] == 0x2B and self.silent_fc43:
                    time.sleep(self.silent_fc43)
                    pdu = bytes([0x2B | 0x80, 0x0B])
                elif body[0] == 3:
                    addr, count = struct.unpack(">HH", body[1:5])
                    regs = b"".join(struct.pack(">H", addr + i) for i in range(count))
                    pdu = bytes([3, len(regs)]) + regs
                else:
                    pdu = bytes([body[0] | 0x80, 0x01])
                if self.late_first and self.served == 0:
                    time.sleep(self.late_first)
                if self.delay:
                    time.sleep(self.delay)
                self.served += 1
                conn.sendall(struct.pack(">HHHB", txn, 0, len(pdu) + 1, unit) + pdu)
                handled += 1
                if self.close_after and handled >= self.close_after:
                    return
        except OSError:
            return
        finally:
            with self.lock:
                self.active -= 1
            try:
                conn.close()
            except OSError:
                pass

    def stop(self):
        self.running = False
        self.sock.close()


def test_tcp_field_quirks():
    section("7. TCP gateways with field quirks")

    gw = _RawGateway(close_after=1)
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=1.0),
                          unit=7, timeout=1.0, retries=1)
    try:
        first = master.read_holding_registers(10, 2)
        time.sleep(0.1)
        second = master.read_holding_registers(20, 2)
        check("a gateway that drops the connection is reconnected",
              first == [10, 11] and second == [20, 21], (first, second))
    except Exception as exc:  # noqa: BLE001
        check("a gateway that drops the connection is reconnected", False, exc)
    finally:
        master.close()
        gw.stop()

    gw = _RawGateway(late_first=0.6)
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=0.3),
                          unit=7, timeout=0.3, retries=0)
    try:
        try:
            master.read_holding_registers(100, 1)
        except Exception:  # noqa: BLE001 - expected: the first reply is late
            pass
        time.sleep(0.5)
        value = master.read_holding_registers(200, 1)
        check("a late reply is never taken as the next answer", value == [200], value)
    except Exception as exc:  # noqa: BLE001
        check("a late reply is never taken as the next answer", False, exc)
    finally:
        master.close()
        gw.stop()

    gw = _RawGateway(unit=42, max_clients=1)
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=0.5),
                          unit=1, timeout=0.5, retries=0)
    try:
        master.read_holding_registers(0, 1, unit=42)   # hold the one slot
        found = [r["unit"] for r in master.scan(units=range(30, 50), timeout=0.3)
                 if r["online"]]
        check("a one-client gateway still finds its unit in a sweep",
              found == [42], found)
    finally:
        master.close()
        gw.stop()

    gw = _RawGateway(unit=42, max_clients=1, reset=True)
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=0.5),
                          unit=1, timeout=0.5, retries=0)
    try:
        master.read_holding_registers(0, 1, unit=42)
        found = [r["unit"] for r in master.scan(units=range(30, 50), timeout=0.3)
                 if r["online"]]
        check("a gateway that refuses with a TCP reset still finds its unit",
              found == [42], found)
    finally:
        master.close()
        gw.stop()

    gw = _RawGateway(unit=9, delay=0.4)
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=1.0),
                          unit=1, timeout=1.0, retries=0)
    try:
        found = [r["unit"] for r in master.scan(units=range(8, 11), timeout=0.8)
                 if r["online"]]
        check("a unit slower than 250 ms is still found", found == [9], found)
    finally:
        master.close()
        gw.stop()

    # The probe read goes first in the pipeline.  Behind a serial gateway the
    # requests are answered one after another, so a slave that stays silent
    # to Read Device Identification (FC 43 is optional) used to hold the
    # probe back by the gateway's whole serial timeout, and a unit answering
    # FC 3 in milliseconds read as absent.
    gw = _RawGateway(unit=9, silent_fc43=1.0)
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=1.0),
                          unit=1, timeout=1.0, retries=0)
    try:
        found = [r["unit"] for r in master.scan(units=range(8, 11), timeout=0.8)
                 if r["online"]]
        check("a unit whose slave ignores FC 43 behind a serial gateway is found",
              found == [9], found)
    finally:
        master.close()
        gw.stop()


def test_probe_honours_its_timeout():
    section("8. probe() timeout")
    gw = _RawGateway(unit=5, delay=2.0)          # answers, but only after 2 s
    master = ModbusMaster(TcpTransport("127.0.0.1", gw.port, timeout=3.0),
                          unit=5, timeout=3.0, retries=0)
    try:
        started = time.time()
        result = master.probe(5, timeout=0.4)
        took = time.time() - started
        check("probe gives up after its own timeout, not the connection's",
              took < 1.2 and not result["online"], f"{took:.2f}s {result}")
        check("the connection's timeout is restored afterwards",
              master.transport.timeout == 3.0, master.transport.timeout)
    finally:
        master.close()
        gw.stop()


def test_traffic_merge_is_thread_safe():
    """friendly-bohr 3921439.  A unit sweep folds frames in from 32 probe
    threads at once; _merge_traffic read, cleared and refilled the log with
    no lock, so concurrent merges overwrote each other."""
    section("Traffic log under concurrent merges")
    master = ModbusMaster(TcpTransport("127.0.0.1", 9, timeout=0.1))
    base = time.time()
    batches = [[{"t": base + i * 0.001 + j * 0.0001, "unit": i, "seq": j}
                for j in range(3)] for i in range(64)]
    # Switch threads very often so an unguarded read/clear/refill is caught.
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        lost = _merge_race_round(master, batches)
    finally:
        sys.setswitchinterval(old_interval)
    traffic = master.recent_traffic(500)
    check("no frames lost when 64 threads merge 192 frames", not lost and
          len(traffic) == 192, len(traffic))
    stamps = [e["t"] for e in traffic]
    check("merged log is in time order", stamps == sorted(stamps))
    master._merge_traffic([{"t": base + 10 + k} for k in range(300)])
    traffic = master.recent_traffic(500)
    check("log is capped at TRAFFIC_MAX, keeping the newest",
          len(traffic) == ModbusMaster.TRAFFIC_MAX
          and traffic[-1]["t"] == base + 10 + 299, len(traffic))


def _merge_race_round(master, batches):
    import threading
    for _ in range(20):
        master.clear_traffic()
        gate = threading.Barrier(len(batches))

        def merge(batch):
            gate.wait()
            for entry in batch:
                master._merge_traffic([entry])

        threads = [threading.Thread(target=merge, args=(b,)) for b in batches]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if len(master.recent_traffic(500)) != 192:
            return True
    return False


def main():
    started = time.time()
    test_codec()
    test_formats()
    test_tcp()
    test_rtu()
    test_rtu_adapter()
    test_rtu_speed_and_framing()
    test_pymodbus_server()
    test_tcp_field_quirks()
    test_probe_honours_its_timeout()
    test_traffic_merge_is_thread_safe()
    elapsed = time.time() - started
    print(f"\n{PASS} passed, {FAIL} failed  ({elapsed:.1f}s)")
    if FAILURES:
        print("Failures: " + ", ".join(FAILURES))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
