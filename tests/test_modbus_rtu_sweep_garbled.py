"""An RTU sweep does not count a unit that answered with a garbled frame as
silent.

A unit at the wrong parity, or on a noisy line, answers with a frame whose
CRC fails.  The sweep asked each unit once and put any failure, garbled or
not, under "N silent": the technician was told nothing answered when
something did.  Now a unit whose reply came back garbled is asked once more;
if the second reply is good the unit is listed, and if it is garbled again
the unit is listed as a garbled reply.

A unit that is silent on the first pass is asked once more when the pass is
over (the owner's choice, 22 Dec 2026: a missed unit costs a site visit, a
second pass costs a minute or two).  It used to be asked once.

The frames here are written out byte by byte, with a CRC worked out by the
test's own loop rather than bacpro's codec.
"""
import time

import pytest

from modbus.master import ModbusMaster, RtuTransport

FC_READ_HOLDING = 0x03
FC_DEVICE_ID = 0x2B


def _crc(frame: bytes) -> bytes:
    crc = 0xFFFF
    for byte in frame:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, crc >> 8])


def _frame(body: bytes) -> bytes:
    return body + _crc(body)


def _garbled(body: bytes) -> bytes:
    good = _frame(body)
    return good[:-1] + bytes([good[-1] ^ 0x5A])


class FakeBus:
    """Stands in for serial.Serial.  Unit 4 garbles its first reply, unit 6
    garbles every reply, unit 7 misses its first request altogether (a frame
    lost to noise), every other unit is silent.  Device identification
    is refused with exception 01 so the sweep does not wait on it."""

    instances = []

    def __init__(self, **kw):
        self.timeout = 0.02
        self.is_open = False
        self.asked = []             # (unit, function) per request
        self._pending = b""
        FakeBus.instances.append(self)

    def open(self):
        self.is_open = True

    def close(self):
        self.is_open = False

    def reset_input_buffer(self):
        self._pending = b""

    def flush(self):
        pass

    @property
    def in_waiting(self):
        return len(self._pending)

    def write(self, adu):
        adu = bytes(adu)
        unit, function = adu[0], adu[1]
        self.asked.append((unit, function))
        if function == FC_DEVICE_ID and unit in (4, 6, 7):
            self._pending = _frame(bytes([unit, FC_DEVICE_ID | 0x80, 0x01]))
        elif function == FC_READ_HOLDING and unit == 4:
            body = bytes([4, FC_READ_HOLDING, 2, 0x00, 0x2A])
            first = self.asked.count((4, FC_READ_HOLDING)) == 1
            self._pending = _garbled(body) if first else _frame(body)
        elif function == FC_READ_HOLDING and unit == 7:
            if self.asked.count((7, FC_READ_HOLDING)) > 1:
                self._pending = _frame(bytes([7, FC_READ_HOLDING, 2, 0x00, 0x07]))
        elif function == FC_READ_HOLDING and unit == 6:
            self._pending = _garbled(bytes([6, FC_READ_HOLDING, 2, 0x01, 0x00]))
        return len(adu)

    def read(self, n=1):
        if not self._pending:
            time.sleep(0.005)
            return b""
        chunk, self._pending = self._pending[:n], self._pending[n:]
        return chunk


@pytest.fixture
def bus():
    FakeBus.instances.clear()
    yield
    FakeBus.instances.clear()


def _sweep():
    master = ModbusMaster(RtuTransport("loop", 19200, timeout=0.1,
                                       serial_factory=FakeBus), unit=1)
    try:
        port = FakeBus.instances[-1]
        port.asked.clear()
        results = {r["unit"]: r for r in master.scan(units=range(1, 9), timeout=0.1)}
        return results, port.asked
    finally:
        master.close()


def test_a_unit_whose_first_reply_was_garbled_is_asked_again_and_listed(bus):
    results, asked = _sweep()
    unit = results[4]
    assert unit["online"] is True and unit["status"] == "online", unit
    assert unit["values"] == [42], unit
    assert unit.get("retried") is True, unit
    assert asked.count((4, FC_READ_HOLDING)) == 2


def test_a_unit_that_always_garbles_is_listed_as_garbled_not_silent(bus):
    results, asked = _sweep()
    unit = results[6]
    assert unit["status"] == "garbled", unit
    assert unit["online"] is False, unit
    assert "crc" in (unit["error"] or "").lower(), unit
    assert asked.count((6, FC_READ_HOLDING)) == 2


def test_a_unit_that_missed_its_first_request_is_found(bus):
    results, asked = _sweep()
    unit = results[7]
    assert unit["online"] is True and unit["values"] == [7], unit
    assert unit.get("retried") is True, unit
    assert list(results) == list(range(1, 9)), "results stay in unit order"


def test_a_silent_unit_is_asked_twice_the_second_time_after_the_first_pass(bus):
    results, asked = _sweep()
    reads = [unit for unit, function in asked if function == FC_READ_HOLDING]
    for unit in (1, 2, 3, 5, 8):
        assert results[unit]["status"] == "absent", results[unit]
        assert reads.count(unit) == 2, (unit, asked)
    first_pass_end = reads.index(8)
    assert reads[first_pass_end + 1:] == [1, 2, 3, 5, 7, 8], reads


def test_the_scan_route_lists_garbled_units_apart_from_silent_ones(api, monkeypatch, bus):
    import serial
    monkeypatch.setattr(serial, "Serial", FakeBus)
    res = api.post("/api/modbus/connect", json={
        "mode": "rtu", "serial_port": "/dev/ttyFAKE0", "baudrate": 19200,
        "parity": "E", "stopbits": 1, "unit": 1, "timeout": 0.1})
    assert res.status_code == 200, res.get_json()
    try:
        res = api.post("/api/modbus/scan", json={"start": 1, "end": 8, "timeout": 0.1})
        assert res.status_code == 200, res.get_json()
        body = res.get_json()
        assert [r["unit"] for r in body["online"]] == [4, 7], body
        assert [r["unit"] for r in body["garbled"]] == [6], body
        assert body["offline_count"] == 5, body
    finally:
        api.post("/api/modbus/disconnect")
