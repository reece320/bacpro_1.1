"""Modbus RTU is 8 data bits; 7 is refused before the port is opened.

RTU carries every byte of the frame (unit, function, data, CRC) as a full
octet.  With 7 data bits the converter drops the top bit of each byte, so a
CRC or a value above 0x7F reaches the bus changed.  The transport and the
API both accepted 7 (Modbus ASCII uses 7 data bits; bacpro does not speak
ASCII).  Modbus over serial line specification, clause not verified.
"""
import pytest

from modbus import codec as mc
from modbus.master import RtuTransport


def _opened_ports(monkeypatch):
    import serial
    opened = []

    class Dummy:
        def __init__(self, **kw):
            self.__dict__.update(settings=dict(kw), closed=False)
            opened.append(self)

        def __setattr__(self, name, value):
            self.settings[name] = value

        def open(self):
            pass

        def reset_input_buffer(self):
            pass

        def close(self):
            self.__dict__["closed"] = True

    monkeypatch.setattr(serial, "Serial", Dummy)
    return opened


def test_the_transport_refuses_7_data_bits(monkeypatch):
    opened = _opened_ports(monkeypatch)
    with pytest.raises(mc.ModbusError, match="8 data bits"):
        RtuTransport("COMX", baudrate=9600, parity="E", stopbits=1, bytesize=7)
    assert opened == []


def test_the_transport_opens_the_port_with_8_data_bits(monkeypatch):
    opened = _opened_ports(monkeypatch)
    t = RtuTransport("COMX", baudrate=9600, parity="E", stopbits=1, bytesize=8)
    try:
        assert t.bytesize == 8
        assert opened[0].settings["bytesize"] == 8
    finally:
        t.close()


def test_the_api_refuses_7_data_bits_and_opens_nothing(api, monkeypatch):
    opened = _opened_ports(monkeypatch)
    res = api.post("/api/modbus/connect", json={
        "mode": "rtu", "serial_port": "/dev/ttyUSB9", "baudrate": 9600,
        "parity": "E", "stopbits": 1, "bytesize": 7, "unit": 1})
    try:
        assert res.status_code == 400, res.get_json()
        assert "8 data bits" in res.get_json()["error"]
        assert opened == []
    finally:
        api.post("/api/modbus/disconnect")
