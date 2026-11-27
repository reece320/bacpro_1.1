"""Modbus master + slave simulator for bacpro.

Modules
-------
codec    RTU CRC-16, MBAP framing, PDU builders/parsers, register formats
master   TCP and RTU transports, read/write services, unit-ID scan
slave    Slave core plus TCP/RTU servers (used by the simulator and the tests)
api      Flask routes that expose the above to the console

The package is intentionally dependency-free apart from ``pyserial`` for RTU.
"""
from __future__ import annotations

from .codec import (
    EXCEPTION_CODES,
    FORMAT_LABELS,
    FORMATS,
    FUNCTION_NAMES,
    ModbusError,
    ModbusException,
    crc16,
    format_registers,
    parse_response,
)
from .master import ModbusMaster, RtuTransport, TcpTransport
from .slave import ModbusRtuSlave, ModbusTcpSlave, SlaveCore, UnitData

__all__ = [
    "EXCEPTION_CODES",
    "FORMAT_LABELS",
    "FORMATS",
    "FUNCTION_NAMES",
    "ModbusError",
    "ModbusException",
    "ModbusMaster",
    "ModbusRtuSlave",
    "ModbusTcpSlave",
    "RtuTransport",
    "SlaveCore",
    "TcpTransport",
    "UnitData",
    "crc16",
    "format_registers",
    "parse_response",
]
