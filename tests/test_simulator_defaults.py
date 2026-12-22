"""The simulators listen on loopback unless told otherwise (vigilant da67320;
TEST_REPORT section 4 risk 5).

ModbusTcpSlave defaulted to 0.0.0.0, so a script that started it with the
defaults put a writable Modbus device on whatever network the laptop was
plugged into -- on site, the BMS LAN.  The console always passed
127.0.0.1; the library default now matches.  The BACnet simulator already
defaults to loopback.

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import inspect

from bacnet.simulator import BacnetSimulator
from modbus.slave import ModbusTcpSlave


def _default_host(cls):
    return inspect.signature(cls.__init__).parameters["host"].default


def test_modbus_slave_defaults_to_loopback():
    assert _default_host(ModbusTcpSlave) == "127.0.0.1"


def test_bacnet_simulator_defaults_to_loopback():
    assert _default_host(BacnetSimulator) == "127.0.0.1"


def test_modbus_slave_started_with_defaults_binds_loopback():
    slave = ModbusTcpSlave(port=0)
    slave.start()
    try:
        assert slave._server.getsockname()[0] == "127.0.0.1"
    finally:
        slave.stop()
