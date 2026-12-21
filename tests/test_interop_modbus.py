"""Modbus interop with pymodbus, both ways, over TCP and RTU.

pymodbus is an independent stack, so each direction checks one side's
framing and PDUs against the other's.

A.  bacpro's master -> a pymodbus server: every read and write function
    bacpro uses (FC 1-6, 15, 16), unit-ID routing on one connection, an
    exception response, FC 43 device identification.  What a write left in
    the server is read back with pymodbus' own client.
B.  a pymodbus client -> bacpro's slave (the simulator): the same functions,
    an exception, FC 43, and silence for a unit the slave does not own.
C.  RTU both ways on a virtual null-modem: bacpro's RTU master to a
    pymodbus RTU server, and a pymodbus RTU client to bacpro's RTU slave.
    The cable is two joined pseudo-terminals (real ttys, POSIX) and, on
    every platform, loopback TCP carrying the raw RTU bytes through
    pyserial's socket:// handler, so Windows runs this section too.

Timing (t1.5 / t3.5) and split or merged frames are Phase 2 material
(CONFORMANCE.md), not covered here.
"""
from __future__ import annotations

import os
import struct
import time

import pytest
import testenv

from modbus import codec as mc
from modbus.master import ModbusMaster, RtuTransport, TcpTransport

testenv.pytest_importorskip("pymodbus")

from mbstack import PtyPair, PymodbusServer, SocketLine  # noqa: E402

U1_HR = [100 + i for i in range(40)] + list(struct.unpack(">HH", struct.pack(">f", 21.5)))
U1_IR = [500 + 3 * i for i in range(20)]
U1_CO = [1, 0, 1, 1, 0, 0, 1, 0] + [0] * 40
U1_DI = [0, 1, 1, 0, 1] + [0] * 40
U2_HR = [9000 + i for i in range(60)]
IDENTITY = {0: "ACME Pumps", 1: "AP-100", 2: "2.4.1", 4: "Booster set", 5: "AP-100-3"}


# ===================================================================== A
@pytest.fixture(scope="module")
def pyserver():
    srv = PymodbusServer({1: {"hr": U1_HR, "ir": U1_IR, "co": U1_CO, "di": U1_DI},
                          2: {"hr": U2_HR}}, identity=IDENTITY).start()
    yield srv
    srv.stop()


@pytest.fixture
def master(pyserver):
    m = ModbusMaster(TcpTransport("127.0.0.1", pyserver.port, timeout=2.0), unit=1)
    yield m
    m.close()


@pytest.fixture
def pyclient(pyserver):
    cli = pyserver.client()
    yield cli
    cli.close()


def test_reads_match_what_the_pymodbus_server_holds(master):
    assert master.read_holding_registers(0, 10) == U1_HR[:10]
    assert master.read_input_registers(0, 10) == U1_IR[:10]
    assert master.read_coils(0, 8) == [bool(b) for b in U1_CO[:8]]
    assert master.read_discrete_inputs(0, 5) == [bool(b) for b in U1_DI[:5]]
    regs = master.read_holding_registers(40, 2)
    assert mc.format_registers(regs, "f32") == [21.5]


def test_unit_ids_route_on_one_connection(master):
    assert master.read_holding_registers(0, 3, unit=2) == U2_HR[:3]
    assert master.read_holding_registers(0, 3, unit=1) == U1_HR[:3]


def test_each_write_function_lands_in_the_server(master, pyclient):
    master.write_register(20, 4321)                       # FC 6
    assert pyclient.read_holding_registers(20, count=1, device_id=1).registers == [4321]
    master.write_registers(22, [1, 2, 65535])             # FC 16
    assert pyclient.read_holding_registers(22, count=3, device_id=1).registers == [1, 2, 65535]
    master.write_coil(30, True)                           # FC 5
    assert pyclient.read_coils(30, count=1, device_id=1).bits[0] is True
    master.write_coil(30, False)
    assert pyclient.read_coils(30, count=1, device_id=1).bits[0] is False
    master.write_coils(32, [True, False, True, True, False, True, False, True, True])  # FC 15
    assert pyclient.read_coils(32, count=9, device_id=1).bits[:9] == \
        [True, False, True, True, False, True, False, True, True]
    # Unit 2 untouched by unit 1's writes to the same addresses.
    assert pyclient.read_holding_registers(20, count=5, device_id=2).registers == U2_HR[20:25]


def test_an_exception_response_is_reported_with_its_code(master):
    with pytest.raises(mc.ModbusException) as info:
        master.read_holding_registers(len(U1_HR) + 50, 2)
    assert info.value.code == 0x02
    assert "illegal data address" in str(info.value)


def test_device_identification_matches_the_server(master):
    ident = master.read_device_identification(1)
    assert ident["objects"][0] == IDENTITY[0]
    assert ident["objects"][1] == IDENTITY[1]
    assert ident["objects"][2] == IDENTITY[2]
    assert ident["named"]["VendorName"] == IDENTITY[0]


# Basic identification objects too long for one reply (253 octets): pymodbus
# sets More Follows and names the next object, so the reply comes in two.
SPLIT_IDENTITY = {0: "ACME Pumps " + "V" * 189, 1: "AP-100 " + "P" * 113, 2: "2.4.1"}


@pytest.fixture
def split_server():
    srv = PymodbusServer({1: {"hr": U1_HR}}, identity=SPLIT_IDENTITY).start()
    yield srv
    srv.stop()


def _split_master(srv):
    return ModbusMaster(TcpTransport("127.0.0.1", srv.port, timeout=2.0), unit=1)


def test_pymodbus_splits_this_identification_over_two_replies(split_server):
    """The premise of the next two tests: pymodbus really sets More Follows."""
    master = _split_master(split_server)
    try:
        first = mc.parse_device_id_response(
            master._exchange_pdu(mc.build_device_id_request(1, 0), 1))
    finally:
        master.close()
    assert first["more"], first
    assert set(first["objects"]) < set(SPLIT_IDENTITY), first["objects"]
    assert first["next_object"] == max(first["objects"]) + 1, first


def test_device_identification_follows_pymodbus_more_follows(split_server):
    master = _split_master(split_server)
    try:
        ident = master.read_device_identification(1)
    finally:
        master.close()
    assert ident["objects"] == SPLIT_IDENTITY


def test_a_scan_names_the_unit_with_every_object_pymodbus_sends(split_server):
    """A sweep names a unit from its identification.  The sweep's one burst
    gets pymodbus' first reply only; the rest must be read too, or the unit
    is shown with its vendor and without its product code and revision."""
    master = _split_master(split_server)
    try:
        (result,) = master.scan(units=[1], timeout=0.5)
    finally:
        master.close()
    assert result["online"], result
    assert result["identification"] == {"VendorName": SPLIT_IDENTITY[0],
                                        "ProductCode": SPLIT_IDENTITY[1],
                                        "MajorMinorRevision": SPLIT_IDENTITY[2]}, result


# ===================================================================== B
@pytest.fixture(scope="module")
def slave():
    from conftest import free_port
    from modbus.slave import ModbusTcpSlave
    port = free_port(__import__("socket").SOCK_STREAM)
    s = ModbusTcpSlave(port=port, units=[1, 5])
    s.start()
    time.sleep(0.1)
    yield s
    s.stop()


@pytest.fixture
def client_of_slave(slave):
    from pymodbus.client import ModbusTcpClient
    cli = ModbusTcpClient("127.0.0.1", port=slave.port, timeout=1, retries=0)
    assert cli.connect()
    yield cli
    cli.close()


def test_pymodbus_reads_the_slave_image(slave, client_of_slave):
    image = slave.units[1]
    rr = client_of_slave.read_holding_registers(0, count=20, device_id=1)
    assert not rr.isError() and rr.registers == image.holding[:20]
    rr = client_of_slave.read_input_registers(0, count=10, device_id=1)
    assert not rr.isError() and rr.registers == image.input[:10]
    rr = client_of_slave.read_coils(0, count=8, device_id=1)
    assert not rr.isError() and rr.bits[:8] == [bool(b) for b in image.coils[:8]]
    rr = client_of_slave.read_discrete_inputs(0, count=8, device_id=1)
    assert not rr.isError() and rr.bits[:8] == [bool(b) for b in image.discrete[:8]]
    rr = client_of_slave.read_holding_registers(100, count=2, device_id=1)
    assert struct.unpack(">f", struct.pack(">HH", *rr.registers))[0] == pytest.approx(21.5)


def test_pymodbus_writes_land_in_the_slave(slave, client_of_slave):
    image = slave.units[5]
    assert not client_of_slave.write_register(50, 777, device_id=5).isError()
    assert image.holding[50] == 777
    assert not client_of_slave.write_registers(60, [1, 2, 3], device_id=5).isError()
    assert image.holding[60:63] == [1, 2, 3]
    assert not client_of_slave.write_coil(40, True, device_id=5).isError()
    assert image.coils[40] == 1
    assert not client_of_slave.write_coils(41, [True, False, True], device_id=5).isError()
    assert image.coils[41:44] == [1, 0, 1]
    assert slave.units[1].holding[50] != 777, "unit 1 took unit 5's write"


def test_pymodbus_sees_the_slaves_exception_code(slave, client_of_slave):
    size = len(slave.units[1].holding)
    rr = client_of_slave.read_holding_registers(size - 1, count=2, device_id=1)
    assert rr.isError()
    assert rr.exception_code == 0x02


def test_pymodbus_reads_the_slaves_device_identification(slave, client_of_slave):
    rr = client_of_slave.read_device_information(read_code=1, object_id=0, device_id=1)
    assert not rr.isError(), rr
    image = slave.units[1]
    info = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in rr.information.items()}
    assert info[0] == image.vendor_name
    assert info[1] == image.product_code
    assert info[2] == image.revision


def test_a_unit_the_slave_does_not_own_gets_no_answer(slave, client_of_slave):
    from pymodbus.exceptions import ModbusIOException
    started = time.time()
    with pytest.raises(ModbusIOException):
        client_of_slave.read_holding_registers(0, count=1, device_id=99)
    assert time.time() - started >= 0.8, "an answer came for a unit nobody owns"


# ===================================================================== C
LINES = ["pty", "socket"] if os.name == "posix" else ["socket"]


def _rtu_master_and_server(kind, devices):
    """(master transport, pymodbus server, cable) for bacpro master -> pymodbus."""
    if kind == "pty":
        line = PtyPair()
        srv = PymodbusServer(devices, serial_port=line.b, baudrate=19200).start()
        time.sleep(0.3)
        return RtuTransport(line.a, baudrate=19200, timeout=1.0), srv, line
    from conftest import free_port
    from serial.urlhandler.protocol_socket import Serial as SocketSerial
    port = free_port(__import__("socket").SOCK_STREAM)
    srv = PymodbusServer(devices, serial_port=f"socket://127.0.0.1:{port}",
                         baudrate=19200).start()
    time.sleep(0.3)
    line = SocketLine(upstream=("127.0.0.1", port))
    return (RtuTransport(line.a, baudrate=19200, timeout=1.0, serial_factory=SocketSerial),
            srv, line)


def _rtu_slave_port_and_client(kind):
    """(bacpro slave's serial object, pymodbus RTU client, cable)."""
    import serial
    from pymodbus.client import ModbusSerialClient
    if kind == "pty":
        line = PtyPair()
        port = serial.Serial(line.b, baudrate=19200, timeout=0.05)
    else:
        line = SocketLine()
        port = serial.serial_for_url(line.b, timeout=0.05)
        time.sleep(0.1)
    cli = ModbusSerialClient(line.a, baudrate=19200, timeout=1, retries=0)
    return port, cli, line


@pytest.mark.parametrize("kind", LINES)
def test_bacpro_rtu_master_against_a_pymodbus_rtu_server(kind):
    transport, srv, line = _rtu_master_and_server(
        kind, {3: {"hr": [7, 8, 9] + [0] * 60, "co": [1, 0, 1] + [0] * 60}})
    m = ModbusMaster(transport, unit=3)
    try:
        assert m.read_holding_registers(0, 3) == [7, 8, 9]
        assert m.read_coils(0, 3) == [True, False, True]
        m.write_registers(10, [11, 12, 13])
        assert m.read_holding_registers(10, 3) == [11, 12, 13]
        m.write_coil(20, True)
        assert m.read_coils(20, 1) == [True]
        with pytest.raises(mc.ModbusException) as info:
            m.read_holding_registers(500, 2)
        assert info.value.code == 0x02
    finally:
        m.close()
        srv.stop()
        line.close()


@pytest.mark.parametrize("kind", LINES)
def test_a_pymodbus_rtu_client_against_bacpros_rtu_slave(kind):
    from modbus.slave import ModbusRtuSlave
    port, cli, line = _rtu_slave_port_and_client(kind)
    slave = ModbusRtuSlave(port, units=[4])
    slave.start()
    try:
        assert cli.connect()
        image = slave.units[4]
        rr = cli.read_holding_registers(0, count=5, device_id=4)
        assert not rr.isError(), rr
        assert rr.registers == image.holding[:5]
        assert not cli.write_register(7, 4242, device_id=4).isError()
        assert image.holding[7] == 4242
        rr = cli.read_holding_registers(len(image.holding) - 1, count=2, device_id=4)
        assert rr.isError() and rr.exception_code == 0x02
    finally:
        cli.close()
        slave.stop()
        port.close()
        line.close()
