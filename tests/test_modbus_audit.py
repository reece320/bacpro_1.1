"""Modbus audit tests (MB-AP v1.1b3, MB-SL v1.02, MB-TCP).  Loopback only."""
import os
import re
import struct
import time

import pytest

from modbus import codec as mc
from modbus.master import ModbusMaster, RtuTransport, TcpTransport
from modbus.slave import FakeSerial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _writes(sim):
    return len(sim.writes)


# ------------------------------------------------------------ quantity limits
def test_read_quantity_limits(api, mconnected):
    """MB-04 -- MB-AP 6.1/6.3: 2000 bits, 125 registers per read."""
    before = mconnected.requests
    for fc, count in ((1, 2001), (2, 2001), (3, 126), (4, 126), (3, 0)):
        res = api.post("/api/modbus/read", json={"function": fc, "address": 0, "count": count})
        assert res.status_code == 400, (fc, count)
    assert mconnected.requests == before
    res = api.post("/api/modbus/read", json={"function": 3, "address": 0, "count": 125})
    assert res.status_code == 200 and len(res.get_json()["values"]) == 125


def test_write_quantity_limits(api, mconnected):
    """MB-05 -- MB-AP 6.11/6.12: 1968 coils, 123 registers per write."""
    before = mconnected.requests
    res = api.post("/api/modbus/write", json={"kind": "registers", "address": 0,
                                              "values": [1] * 124})
    assert res.status_code == 400, res.get_json()
    res = api.post("/api/modbus/write", json={"kind": "coils", "address": 0,
                                              "values": [1] * 1969})
    assert res.status_code == 400, res.get_json()
    assert mconnected.requests == before


# --------------------------------------------------- write target validation
@pytest.mark.parametrize("address", [-1, 65536, 70000, "abc"])
def test_write_address_not_masked(api, mconnected, address):
    """MB-06 -- MB-AP 4.4: an address outside 0..65535 is refused, not wrapped."""
    before = mconnected.requests
    res = api.post("/api/modbus/write", json={"kind": "register", "address": address,
                                              "value": 1})
    assert res.status_code == 400, res.get_json()
    assert mconnected.requests == before


def test_tcp_unit_255_is_the_direct_device_address(api, mconnected):
    """MB-TCP 4.4.1: a device addressed by IP alone is sent unit 0xFF; some
    TCP devices answer nothing else.  It used to be refused as reserved."""
    mconnected.add_unit(255)
    res = api.post("/api/modbus/read", json={"function": 3, "unit": 255,
                                             "address": 0, "count": 2})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["unit"] == 255


def test_rtu_refuses_unit_255():
    from modbus import api as mapi
    with pytest.raises(mapi.BadRequest):
        mapi._check_unit(255, tcp=False)
    assert mapi._check_unit(255, tcp=True) == 255


def test_write_block_must_fit_address_space(api, mconnected):
    before = mconnected.requests
    res = api.post("/api/modbus/write", json={"kind": "registers", "address": 65530,
                                              "values": [1] * 10})
    assert res.status_code == 400, res.get_json()
    assert mconnected.requests == before


@pytest.mark.parametrize("unit", [0, 248, 254, 256, 300, -1, "x"])
def test_unit_id_validation(api, mconnected, unit):
    """MB-07 -- MB-SL 2.2: 1..247; 0 is broadcast (refused); 248..254 reserved.
    255 is legal on Modbus/TCP (MB-TCP 4.4.1); see test_tcp_unit_255."""
    before = _writes(mconnected)
    res = api.post("/api/modbus/write", json={"kind": "register", "unit": unit,
                                              "address": 5, "value": 111})
    assert res.status_code == 400, (unit, res.get_json())
    assert _writes(mconnected) == before
    res = api.post("/api/modbus/read", json={"function": 3, "unit": unit,
                                             "address": 0, "count": 1})
    assert res.status_code == 400, (unit, res.get_json())


def test_unit_300_never_reaches_unit_44(api, mconnected):
    """The exact field failure: unit 300 & 0xFF == 44."""
    api.post("/api/modbus/write", json={"kind": "register", "unit": 300,
                                        "address": 5, "value": 111})
    assert mconnected.units[44].holding[5] != 111


@pytest.mark.parametrize("fmt,value", [
    ("u16", 70000), ("u16", -1), ("i16", 40000), ("i16", -40000),
    ("hex", "0x1FFFF"), ("u16", "abc"), ("u16", 1.5)])
def test_register_value_range(api, mconnected, fmt, value):
    """MB-08 -- a value that does not fit the data type is refused, never wrapped."""
    before = _writes(mconnected)
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 6,
                                              "value": value, "format": fmt})
    assert res.status_code == 400, (fmt, value, res.get_json())
    assert _writes(mconnected) == before


@pytest.mark.parametrize("values,fmt", [([70000], "u16"), (["-1"], "u16"),
                                        (["4294967296"], "u32"), (["1e40"], "f32")])
def test_multi_register_value_range(api, mconnected, values, fmt):
    before = _writes(mconnected)
    res = api.post("/api/modbus/write", json={"kind": "registers", "address": 6,
                                              "values": values, "format": fmt})
    assert res.status_code == 400, (values, fmt, res.get_json())
    assert _writes(mconnected) == before


def test_valid_writes_still_work(api, mconnected):
    for body, check in (
        ({"kind": "register", "address": 6, "value": 65535, "format": "u16"},
         lambda u: u.holding[6] == 65535),
        ({"kind": "register", "address": 7, "value": -1, "format": "i16"},
         lambda u: u.holding[7] == 0xFFFF),
        ({"kind": "registers", "address": 8, "values": ["21.5"], "format": "f32"},
         lambda u: u.holding[8:10] == [0x41AC, 0x0000]),
        ({"kind": "coil", "address": 3, "value": True}, lambda u: u.coils[3] == 1),
    ):
        res = api.post("/api/modbus/write", json=body)
        assert res.status_code == 200, (body, res.get_json())
        assert check(mconnected.units[1]), body


def test_modbus_address_convention_text():
    """MB-09 -- MB-AP 4.4: the UI says addresses are 0-based PDU addresses and
    maps 4xxxx notation correctly (40001 == address 0)."""
    js = open(os.path.join(ROOT, "static/app.js"), encoding="utf-8").read()
    assert "40001/2 (address 100)" not in js
    assert len(re.findall(r"0-based", js)) >= 3


def test_default_port_502(api, monkeypatch):
    """MB-24 -- MB-TCP 4.1."""
    monkeypatch.setattr(TcpTransport, "_connect", lambda self: None)
    res = api.post("/api/modbus/connect", json={"mode": "tcp", "host": "127.0.0.1"})
    assert res.get_json()["target"] == "127.0.0.1:502"
    api.post("/api/modbus/disconnect", json={})


# --------------------------------------------------------- data type vectors
VECTORS = [
    ("u16", 65535, [0xFFFF]), ("i16", -1, [0xFFFF]), ("i16", -32768, [0x8000]),
    ("u32", 123456, [0x0001, 0xE240]), ("u32s", 123456, [0xE240, 0x0001]),
    ("i32", -2, [0xFFFF, 0xFFFE]), ("i32s", -2, [0xFFFE, 0xFFFF]),
    ("f32", 21.5, [0x41AC, 0x0000]), ("f32s", 21.5, [0x0000, 0x41AC]),
    ("f32", -1.0, [0xBF80, 0x0000]),
]


@pytest.mark.parametrize("fmt,value,regs", VECTORS)
def test_known_vectors_encode(fmt, value, regs):
    """MB-10 -- IEEE-754 / two's-complement vectors."""
    assert mc.encode_registers(value, fmt) == regs


@pytest.mark.parametrize("fmt,value,regs", VECTORS)
def test_known_vectors_decode(fmt, value, regs):
    assert mc.format_registers(regs, fmt)[0] == pytest.approx(value)


def test_byte_orders_and_64_bit_types_are_offered():
    """MB-11 -- the gap this test used to record (BADC/DCBA, FLOAT64 and
    INT64 not offered) is closed in v1.10; the values are checked against
    pymodbus and hand-worked vectors in tests/test_modbus_types.py."""
    for fmt in ("f32b", "f32r", "u32b", "i32r", "f64", "i64", "u64s", "f64r"):
        assert fmt in mc.FORMATS


# ---------------------------------------------------------------- exceptions
@pytest.mark.parametrize("code,label", [
    (1, "illegal function"), (2, "illegal data address"), (3, "illegal data value"),
    (4, "slave device failure"), (6, "slave device busy"),
    (0x0A, "gateway path unavailable"), (0x0B, "gateway target failed to respond")])
def test_exception_codes_decoded(scripted, code, label):
    """MB-13 -- MB-AP 7."""
    stub = scripted(lambda n, txn, unit, pdu: [
        ("send", stub.reply(txn, unit, bytes([pdu[0] | 0x80, code])))])
    master = ModbusMaster(TcpTransport("127.0.0.1", stub.port, timeout=0.5), unit=1,
                          timeout=0.5)
    try:
        with pytest.raises(mc.ModbusException) as err:
            master.read_holding_registers(0, 1)
        assert err.value.code == code and label in str(err.value)
    finally:
        master.close()


# --------------------------------------------------------------- MBAP / TCP
def _regs_reply(stub, txn, unit, value):
    return ("send", stub.reply(txn, unit, bytes([3, 2]) + struct.pack(">H", value)))


def test_stale_reply_discarded(scripted):
    """MB-14 -- MB-TCP 3.1.3: a late reply must not answer the next request."""
    def behaviour(n, txn, unit, pdu):
        if n == 1:
            return [("sleep", 0.7), _regs_reply(stub, txn, unit, 1111)]
        return [_regs_reply(stub, txn, unit, 2222)]
    stub = scripted(behaviour)
    master = ModbusMaster(TcpTransport("127.0.0.1", stub.port, timeout=0.4), unit=1,
                          timeout=0.4, retries=0)
    try:
        with pytest.raises(mc.ModbusError):
            master.read_holding_registers(0, 1)
        time.sleep(0.6)            # the stale reply is now sitting in the socket
        assert master.read_holding_registers(0, 1) == [2222]
    finally:
        master.close()


def test_reconnect_after_drop(scripted):
    """MB-15 -- MB-TCP 4.3: a dropped connection is re-opened on the next request."""
    def behaviour(n, txn, unit, pdu):
        if n == 1:
            return [_regs_reply(stub, txn, unit, 7), ("close",)]
        return [_regs_reply(stub, txn, unit, 8)]
    stub = scripted(behaviour)
    master = ModbusMaster(TcpTransport("127.0.0.1", stub.port, timeout=0.5), unit=1,
                          timeout=0.5)
    try:
        assert master.read_holding_registers(0, 1) == [7]
        time.sleep(0.2)
        assert master.read_holding_registers(0, 1) == [8]
    finally:
        master.close()


@pytest.mark.parametrize("wrong", ["function", "unit"])
def test_mismatched_response_rejected(scripted, wrong):
    """MB-16 -- a reply for another function or unit is a protocol error."""
    def behaviour(n, txn, unit, pdu):
        fc = 4 if wrong == "function" else 3
        u = unit + 1 if wrong == "unit" else unit
        return [("send", stub.reply(txn, u, bytes([fc, 2, 0, 9])))]
    stub = scripted(behaviour)
    master = ModbusMaster(TcpTransport("127.0.0.1", stub.port, timeout=0.4), unit=1,
                          timeout=0.4, retries=0)
    try:
        with pytest.raises(mc.ModbusError):
            master.read_holding_registers(0, 1)
    finally:
        master.close()


def test_write_not_retried(scripted):
    """MB-17 -- a write that timed out may already have been applied; it must
    not be sent again behind the operator's back."""
    def behaviour(n, txn, unit, pdu):
        if n == 1:
            return []                       # swallow the first write
        return [("send", stub.reply(txn, unit, pdu[:5]))]
    stub = scripted(behaviour)
    master = ModbusMaster(TcpTransport("127.0.0.1", stub.port, timeout=0.4), unit=1,
                          timeout=0.4)
    try:
        with pytest.raises(mc.ModbusError):
            master.write_register(5, 123)
        time.sleep(0.2)
        writes = [r for r in stub.requests if r[2][:1] == b"\x06"]
        assert len(writes) == 1, writes
    finally:
        master.close()


def test_write_echo_verified(scripted):
    """MB-02 -- MB-AP 6.6: a write echo that differs from the request is an error."""
    def behaviour(n, txn, unit, pdu):
        bad = pdu[:3] + bytes([pdu[3], pdu[4] ^ 0xFF])
        return [("send", stub.reply(txn, unit, bad))]
    stub = scripted(behaviour)
    master = ModbusMaster(TcpTransport("127.0.0.1", stub.port, timeout=0.4), unit=1,
                          timeout=0.4, retries=0)
    try:
        with pytest.raises(mc.ModbusError):
            master.write_register(5, 123)
    finally:
        master.close()


# --------------------------------------------------------------------- RTU
def _rtu_transport(serial, baud=9600):
    t = RtuTransport.__new__(RtuTransport)
    t.port, t.baudrate, t.timeout = "loop", baud, 0.3
    t._serial = serial
    import threading
    t._lock = threading.Lock()
    t._frame_gap = RtuTransport._gap_for(baud) if hasattr(RtuTransport, "_gap_for") \
        else max(0.0015, (3.5 * 11) / float(baud))
    return t


def test_rtu_crc_rejects_corrupt():
    """MB-18 -- MB-SL 2.5.1.2: a frame with a bad CRC is rejected."""
    good = mc.build_rtu(1, bytes([3, 2, 0, 42]))
    assert mc.parse_rtu(good) == (1, bytes([3, 2, 0, 42]))
    bad = bytearray(good)
    bad[3] ^= 0x01
    with pytest.raises(mc.ModbusError):
        mc.parse_rtu(bytes(bad))
    # end to end: the master must not return the corrupt value.  The reply
    # is sent when the request is (a frame preloaded before the request was
    # cleared with the input buffer, so this used to pass on a timeout).

    class Replies(FakeSerial):
        def write(self, data):
            self.rx.extend(bad)
            return len(data)

    master = ModbusMaster(_rtu_transport(Replies(bytearray(), bytearray())),
                          unit=1, retries=0)
    with pytest.raises(mc.ModbusError, match="CRC"):
        master.read_holding_registers(0, 1)


def test_rtu_crc_vector():
    """Reference vector from MB-SL Appendix B: 01 03 00 00 00 01 -> 84 0A."""
    assert mc.append_crc(bytes.fromhex("010300000001"))[-2:] == bytes.fromhex("840A")


@pytest.mark.parametrize("baud,minimum", [(9600, 0.00401), (19200, 0.002),
                                          (38400, 0.00175), (115200, 0.00175)])
def test_rtu_frame_gap(baud, minimum):
    """MB-19 -- MB-SL 2.5.1.1: t3.5 = 3.5 chars, fixed 1.75 ms above 19200 baud."""
    if hasattr(RtuTransport, "_gap_for"):
        gap = RtuTransport._gap_for(baud)
    else:
        gap = max(0.0015, (3.5 * 11) / float(baud))
    assert gap >= minimum - 1e-6, (baud, gap)


def test_rtu_serial_params(monkeypatch):
    """MB-20 -- baud, parity, stop bits reach the serial port unchanged.

    The port is configured and then opened (pyserial allows both; this order
    lets RTS be set before open), so the double records what was set by the
    time open() is called, whether passed to the constructor or assigned.
    """
    import serial
    seen = {}

    class Dummy:
        def __init__(self, **kw):
            self.__dict__["settings"] = dict(kw)

        def __setattr__(self, name, value):
            self.settings[name] = value

        def open(self):
            seen.update(self.settings)

        def reset_input_buffer(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(serial, "Serial", Dummy)
    t = RtuTransport("COMX", baudrate=19200, parity="E", stopbits=2, bytesize=8)
    try:
        assert (seen["baudrate"], seen["parity"], seen["stopbits"]) == (19200, "E", 2)
    finally:
        t.close()


def test_modbus_autopoll_floor():
    """MB-23 -- the register view polls no faster than 1 s and never stacks
    a new read on top of one still in flight (no bus flooding)."""
    js = open(os.path.join(ROOT, "static/app.js"), encoding="utf-8").read()
    m = re.search(r"modbusTimer\s*=\s*setInterval\(.*?\},\s*(\d+)\)", js, re.S)
    assert m and int(m.group(1)) >= 1000, "auto-poll interval missing or < 1 s"
    body = js[js.index("async function modRead()"):]
    body = body[:body.index("\n  }\n")]
    assert "inFlight" in body or "reading" in body, "no in-flight guard in modRead"
