"""Modbus conformance tests (MB-AP v1.1b3, MB-TCP v1.0b, MB-SL v1.02).

Each test pins one rule the previous code broke.  Everything runs on
loopback against bacpro's own slave or scripted stand-ins.
"""
import socket
import struct
import threading
import time

import pytest

from modbus import codec as mc
from modbus.master import ModbusMaster, RtuTransport, TcpTransport
from modbus.slave import ModbusRtuSlave, ModbusTcpSlave, make_rtu_pair


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _tcp_slave(cls=ModbusTcpSlave, **kw):
    sim = cls(host="127.0.0.1", port=0, **kw)
    sim.start()
    sim.port = sim._server.getsockname()[1]
    return sim


def _rtu_master(serial, timeout=0.5, baud=9600):
    t = RtuTransport.__new__(RtuTransport)
    t.port, t.baudrate, t.timeout = "loop", baud, timeout
    t.parity, t.stopbits, t.bytesize = "N", 1, 8
    t._serial = serial
    t._lock = threading.Lock()
    t._frame_gap = RtuTransport._gap_for(baud)
    return ModbusMaster(t, unit=1, timeout=timeout, retries=0)


class SlowSlave(ModbusTcpSlave):
    """A TCP-to-RTU gateway: every answer takes 400 ms."""

    def handle_pdu(self, unit, pdu):
        time.sleep(0.4)
        return super().handle_pdu(unit, pdu)


class RecordingSlave(ModbusTcpSlave):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seen = []

    def handle_pdu(self, unit, pdu):
        self.seen.append((unit, bytes(pdu)))
        return super().handle_pdu(unit, pdu)


class TwoConnectionGateway(ModbusTcpSlave):
    """Accepts two TCP connections at a time and resets the rest, as many
    PLCs and serial gateways do."""

    def _accept_loop(self):
        while self._running and self._server:
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            live = [c for c in self._clients if c.fileno() != -1]
            if len(live) >= 2:
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                struct.pack("ii", 1, 0))
                conn.close()                         # RST
                continue
            self._clients.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()


class PaddedSlave(ModbusTcpSlave):
    """Answers a register read with one register more than asked for."""

    def handle_pdu(self, unit, pdu):
        response = super().handle_pdu(unit, pdu)
        if response and response[0] == 3:
            return bytes([3, response[1] + 2]) + response[2:] + b"\x00\x2a"
        return response


class StreamingIdSlave(ModbusTcpSlave):
    """Read Device Identification split over several replies (More Follows)."""

    def handle_pdu(self, unit, pdu):
        if pdu[:2] != bytes([0x2B, 0x0E]):
            return super().handle_pdu(unit, pdu)
        objects = {0: "Acme", 1: "AC-9", 2: "4.2", 3: "acme.example", 4: "Chiller",
                   5: "CH-500", 6: "Plant 2"}
        start = pdu[3] if pdu[3] in objects else 0
        chunk = [k for k in sorted(objects) if k >= start][:2]
        more = chunk[-1] != max(objects)
        body = bytearray([0x2B, 0x0E, pdu[2], 0x82, 0xFF if more else 0x00,
                          chunk[-1] + 1 if more else 0, len(chunk)])
        for k in chunk:
            raw = objects[k].encode()
            body += bytes([k, len(raw)]) + raw
        return bytes(body)


def _raw_tcp(port, frame, wait=0.5):
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
        s.sendall(frame)
        try:
            return s.recv(512)
        except socket.timeout:
            return b""


# ---------------------------------------------------------------------------
# Discovery (scan)
# ---------------------------------------------------------------------------
def test_scan_waits_the_whole_timeout_for_a_slow_gateway():
    """The pipelined probe gave up after the first 250 ms without a byte, so a
    gateway answering in 400 ms read as absent even with a 2 s timeout."""
    sim = _tcp_slave(SlowSlave, units=[1, 5])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=2.0), unit=1)
    try:
        results = master.scan(units=range(1, 7), timeout=2.0)
        assert [r["unit"] for r in results if r["online"]] == [1, 5]
    finally:
        master.close()
        sim.stop()


def test_scan_uses_the_operators_probe_register():
    """The UI sends a probe function and address; the backend ignored them."""
    sim = _tcp_slave(RecordingSlave, units=[1])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=1.0), unit=1)
    try:
        master.scan(units=[1], function=mc.FC_READ_COILS, address=17, count=1, timeout=0.5)
        assert (1, mc.build_read_request(mc.FC_READ_COILS, 17, 1)) in sim.seen
    finally:
        master.close()
        sim.stop()


def test_scan_retries_units_whose_connection_was_refused():
    sim = _tcp_slave(TwoConnectionGateway, units=[2, 9, 17, 30])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=1.0), unit=1)
    try:
        results = master.scan(units=range(1, 33), timeout=0.5)
        assert [r["unit"] for r in results if r["online"]] == [2, 9, 17, 30]
    finally:
        master.close()
        sim.stop()


def test_simulator_takes_a_burst_of_connections():
    """listen(8) dropped SYNs during a 32-wide scan: live units read absent.

    The burst is asked for: the sweep's own width now comes from "Network
    load" (1, 4 or 8 connections), and this test is about the simulator
    taking 32 connections at once, which another master may still open."""
    sim = _tcp_slave(units=list(range(1, 248, 10)))
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=0.4), unit=1,
                          retries=0)
    try:
        started = time.monotonic()
        results = master.scan(timeout=0.4, workers=32)
        assert sorted(r["unit"] for r in results if r["online"]) == sorted(sim.units)
        assert time.monotonic() - started < 5
    finally:
        master.close()
        sim.stop()


def test_rtu_scan_uses_the_probe_timeout_and_asks_once():
    """A serial sweep used the connection's timeout and retried: 247 absent
    units at 2 s took 17 minutes."""
    master_serial, slave_serial = make_rtu_pair()
    slave = ModbusRtuSlave(slave_serial, units=[2])
    slave.start()
    master = _rtu_master(master_serial, timeout=2.0)
    master.retries = 1
    try:
        started = time.monotonic()
        results = master.scan(units=[1, 2, 3, 4], timeout=0.1)
        elapsed = time.monotonic() - started
        assert [r["unit"] for r in results if r["online"]] == [2]
        assert elapsed < 1.5, elapsed
    finally:
        slave.stop()
        master.close()


# ---------------------------------------------------------------------------
# RTU
# ---------------------------------------------------------------------------
def test_rtu_read_device_identification():
    """FC 43 replies are variable length; the master read a fixed 8 octets
    and the slave framed the 7-octet request as 8."""
    master_serial, slave_serial = make_rtu_pair()
    slave = ModbusRtuSlave(slave_serial, units=[1])
    slave.start()
    master = _rtu_master(master_serial)
    try:
        ident = master.read_device_identification(1, read_code=2)
        assert ident["named"]["VendorName"] == "bacpro"
        assert ident["named"]["ModelName"] == "SIM-1000"
        # and the line is still in step afterwards
        assert master.read_holding_registers(0, 2) == [100, 107]
    finally:
        slave.stop()
        master.close()


def test_rtu_connect_through_the_api(api, monkeypatch):
    """RtuTransport had no parity/bytesize/stopbits attributes, so every RTU
    connect answered 502 and left the serial port open."""
    import serial
    opened = []

    class Dummy:
        # Configured, then opened (so RTS can be set before open): record
        # the settings in force when open() is called.
        def __init__(self, **kw):
            self.__dict__.update(settings=dict(kw), kw=None, closed=False)
            opened.append(self)

        def __setattr__(self, name, value):
            self.settings[name] = value

        def open(self):
            self.__dict__["kw"] = dict(self.settings)

        def reset_input_buffer(self):
            pass

        def close(self):
            self.__dict__["closed"] = True

    monkeypatch.setattr(serial, "Serial", Dummy)
    res = api.post("/api/modbus/connect", json={
        "mode": "rtu", "serial_port": "/dev/ttyUSB9", "baudrate": 19200,
        "parity": "E", "stopbits": 1, "unit": 3})
    try:
        assert res.status_code == 200, res.get_json()
        assert res.get_json()["target"] == "/dev/ttyUSB9 @ 19200 8E1"
        kw = opened[0].kw
        assert (kw["baudrate"], kw["parity"], kw["stopbits"], kw["bytesize"]) == (19200, "E", 1, 8)
    finally:
        api.post("/api/modbus/disconnect")
    assert opened[0].closed


def test_rtu_slave_does_not_answer_broadcast():
    master_serial, slave_serial = make_rtu_pair()
    slave = ModbusRtuSlave(slave_serial, units=[1])
    slave.units[0] = slave.units[1]          # acts on broadcast
    slave.start()
    try:
        master_serial.write(mc.build_rtu(0, mc.build_write_single_register(7, 99)))
        time.sleep(0.3)
        assert slave.units[1].holding[7] == 99
        assert master_serial.in_waiting == 0
    finally:
        slave.stop()


# ---------------------------------------------------------------------------
# Response validation (master)
# ---------------------------------------------------------------------------
def test_register_byte_count_must_match_the_request():
    sim = _tcp_slave(PaddedSlave, units=[1])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=1.0), unit=1)
    try:
        with pytest.raises(mc.ModbusError, match="data bytes"):
            master.read_holding_registers(0, 2)
    finally:
        master.close()
        sim.stop()


def test_device_identification_follows_more_follows():
    sim = _tcp_slave(StreamingIdSlave, units=[1])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=1.0), unit=1)
    try:
        ident = master.read_device_identification(1, read_code=2)
        assert len(ident["objects"]) == 7
        assert ident["named"]["UserApplicationName"] == "Plant 2"
    finally:
        master.close()
        sim.stop()


class FirstIdReplyOnlySlave(StreamingIdSlave):
    """Sets More Follows, then never answers the request for the rest."""

    def handle_pdu(self, unit, pdu):
        if pdu[:2] == bytes([0x2B, 0x0E]) and pdu[3] != 0:
            time.sleep(1.0)
            return None
        return super().handle_pdu(unit, pdu)


def test_a_scan_keeps_the_first_objects_when_the_rest_never_come():
    sim = _tcp_slave(FirstIdReplyOnlySlave, units=[1])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=1.0), unit=1)
    try:
        (result,) = master.scan(units=[1], timeout=0.3)
    finally:
        master.close()
        sim.stop()
    assert result["online"] and result["status"] == "online", result
    assert result["identification"] == {"VendorName": "Acme", "ProductCode": "AC-9"}, result


def test_reply_with_bad_mbap_header_drops_the_connection():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def serve():
        conn, _ = server.accept()
        request = conn.recv(64)
        # protocol id 7 and an absurd length: not Modbus/TCP
        conn.sendall(request[:2] + struct.pack(">HHB", 7, 0xFFF0, 1) + b"\x03\x02\x00\x01")
        time.sleep(0.5)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    master = ModbusMaster(TcpTransport("127.0.0.1", port, timeout=0.5), unit=1, retries=0)
    try:
        started = time.monotonic()
        with pytest.raises(mc.ModbusError, match="not a Modbus/TCP reply"):
            master.read_holding_registers(0, 1)
        assert time.monotonic() - started < 0.4
        assert master.transport._sock is None
    finally:
        master.close()
        server.close()


# ---------------------------------------------------------------------------
# Slave (the test oracle and demo device) -- MB-AP 6.x exception rules
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("pdu, code", [
    (struct.pack(">BHH", 3, 0, 0), 0x03),        # quantity 0
    (struct.pack(">BHH", 3, 0, 126), 0x03),      # quantity > 125 (crashed the thread)
    (struct.pack(">BHH", 1, 0, 2001), 0x03),     # bits > 2000
    (struct.pack(">BHH", 3, 999, 2), 0x02),      # runs past the image
    (struct.pack(">BHH", 5, 99999 % 65536, 0x1234), 0x03),   # bad coil value first
    (struct.pack(">BHHB", 15, 0, 9, 1) + b"\x01", 0x03),     # byte count != ceil(N/8)
    (struct.pack(">BHHB", 16, 0, 2, 2) + b"\x00\x01", 0x03),  # byte count != 2N
    (bytes([3, 0]), 0x03),                       # truncated
    (bytes([0x41]), 0x01),                       # unknown function
], ids=["qty-0", "qty-126", "bits-2001", "past-image", "coil-value", "fc15-bytecount",
        "fc16-bytecount", "truncated", "unknown-fc"])
def test_slave_exception_rules(pdu, code):
    sim = _tcp_slave(units=[1])
    try:
        reply = _raw_tcp(sim.port, struct.pack(">HHHB", 9, 0, len(pdu) + 1, 1) + pdu)
        assert reply[7:] == bytes([pdu[0] | 0x80, code]), reply.hex(" ")
        # the connection's thread survived: a normal read still works
        ok = _raw_tcp(sim.port, mc.build_mbap(10, 1, mc.build_read_request(3, 0, 1)))
        assert ok[7:] == bytes([3, 2, 0, 100])
    finally:
        sim.stop()


def test_slave_ignores_frames_with_another_protocol_id():
    sim = _tcp_slave(units=[1])
    try:
        frame = struct.pack(">HHHB", 1, 5, 6, 1) + mc.build_read_request(3, 0, 1)
        assert _raw_tcp(sim.port, frame, wait=0.3) == b""
    finally:
        sim.stop()


def test_slave_device_id_stream_starts_at_object_id():
    sim = _tcp_slave(units=[1])
    master = ModbusMaster(TcpTransport("127.0.0.1", sim.port, timeout=1.0), unit=1)
    try:
        raw = master._exchange_pdu(mc.build_device_id_request(2, 3), 1)
        parsed = mc.parse_device_id_response(raw)
        assert min(parsed["objects"]) == 3
        assert parsed["conformity"] == 0x82
        basic = mc.parse_device_id_response(
            master._exchange_pdu(mc.build_device_id_request(1, 0), 1))
        assert sorted(basic["objects"]) == [0, 1, 2]
    finally:
        master.close()
        sim.stop()


# ---------------------------------------------------------------------------
# API input
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("body, needle", [
    ({"function": 5}, "probe function"),
    ({"function": 3, "count": 126}, "probe count"),
    ({"start": 10, "end": 5}, "below the first"),
    ({"timeout": 9}, "0.05-5"),
    ({"start": "x"}, "first unit id"),
])
def test_scan_rejects_bad_probe_settings(api, mconnected, body, needle):
    res = api.post("/api/modbus/scan", json=body)
    assert res.status_code == 400, res.get_json()
    assert needle in res.get_json()["error"]
