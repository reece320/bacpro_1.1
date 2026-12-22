"""Real exchanges, dissected by tshark.

Each test records a real exchange on loopback (see pcaprec: a relay in the
middle, or the byte log of a serial line), writes it as a pcap file and
lets tshark, Wireshark's command-line dissector, decode every packet.  That
is a decoder bacpro did not write: a field bacpro encodes wrongly shows up
as a malformed packet, an expert warning, or a value that differs from what
was sent.

A.  bacpro (through its API) -> a bacpypes3 device over BACnet/IP: Who-Is /
    I-Am, the point walk, writes at priority 8 and their relinquish.
B.  a bacpypes3 client -> bacpro's simulator over BACnet/IP: ReadProperty of
    each point type, ReadPropertyMultiple, a write and relinquish, an error.
C.  bacpro's MS/TP client <-> the MS/TP simulator: token passing, poll for
    master, a read, a write and relinquish (LINKTYPE_BACNET_MS_TP).
D.  bacpro's Modbus TCP master -> a pymodbus server: FC 1-6, 15, 16, 43 and
    an exception response.
E.  bacpro's Modbus RTU master -> a pymodbus RTU server on a virtual serial
    line (pty on POSIX, socket:// everywhere): frames and CRCs.
F.  bacpro's BVLC requests to a scripted BBMD (Register-Foreign-Device,
    Read-BDT, Read-FDT, Delete-FDT-Entry, Distribute-Broadcast-To-Network),
    and bacpro's reading of the BBMD's replies against tshark's.
G.  Requests to a controller behind a router (the simulator's network 100):
    DNET, DADR and hop count on the way out, SNET on the way back.

tshark is a required tool: without it these tests fail under
BACPRO_REQUIRE_ORACLES=1 (CI installs it on Linux and Windows).
"""
from __future__ import annotations

import os
import struct
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pcaprec  # noqa: E402
import testenv  # noqa: E402

PRIORITY_8 = "Priority: (Unsigned) 8"


@pytest.fixture(autouse=True)
def _tshark():
    if not pcaprec.tshark_path():
        testenv.pytest_skip("tshark not installed")


@pytest.fixture
def tmpdir_path():
    with tempfile.TemporaryDirectory(prefix="bacpro-pcap-") as path:
        yield path


def _f(row, name):
    return row["fields"].get(name, [])


def _requests(rows, service):
    return [r for r in rows if _f(r, "bacapp.type") == ["0"]
            and _f(r, "bacapp.confirmed_service") == [str(service)]]


def _single_register_value(row):
    """The value of an FC 6 request as tshark shows it.  Wireshark 4.2 gives
    the raw octets (modbus.data "10:e1"); 4.6 decodes the register
    (modbus.regval_uint16).  Either way it must be the value bacpro wrote."""
    values = [int(v) for v in _f(row, "modbus.regval_uint16")]
    for data in _f(row, "modbus.data"):
        octets = bytes.fromhex(data.replace(":", ""))
        if len(octets) == 2:
            values.append(int.from_bytes(octets, "big"))
    return values


def _answered(rows, request, kinds=("2", "3")):
    """The response rows (SimpleACK 2 / ComplexACK 3) carrying the request's invoke ID."""
    invoke = _f(request, "bacapp.invoke_id")
    index = rows.index(request)
    return [r for r in rows[index + 1:] if _f(r, "bacapp.type") and _f(r, "bacapp.type")[0] in kinds
            and _f(r, "bacapp.invoke_id") == invoke]


# ===================================================================== A
def test_bacpro_to_a_bacpypes3_device_dissects_cleanly(server, api, tmpdir_path):
    testenv.pytest_importorskip("bacpypes3")
    from b3stack import B3Stack
    from test_interop_bacnet import B3_INST, _device_objects, _scan

    dev = B3Stack(_device_objects, B3_INST).start()
    tap = pcaprec.UdpTap(("127.0.0.1", dev.port))
    server.ip_client.demo_target = False
    server.CACHE.clear()
    address = f"127.0.0.1:{tap.port}"
    try:
        status = _scan(api, address)
        assert status["phase"] == "done", status
        data = api.get(f"/api/device?address={address}&instance={B3_INST}").get_json()
        assert any(o["type"] == 2 and o["instance"] == 1 for o in data["objects"])
        target = {"address": address, "device_instance": B3_INST, "instance": 1,
                  "device_name": "B3-Plant"}
        for obj_type, value, name in [(2, 23.5, "Setpoint"), (14, 3, "Damper Mode"),
                                      (4, 1, "Fan Cmd")]:
            res = api.post("/api/write", json=dict(target, object_type=obj_type, value=value,
                                                   priority=8, point_name=name))
            assert res.status_code == 200, res.get_json()
            res = api.post("/api/write", json=dict(target, object_type=obj_type, relinquish=True,
                                                   priority=8, point_name=name))
            assert res.status_code == 200, res.get_json()
    finally:
        time.sleep(0.2)
        cap = tap.pcap()
        tap.stop()
        dev.stop()
        server.CACHE.clear()

    rows = pcaprec.dissect(cap, [f"udp.port=={tap.port},bvlc"], tmpdir_path)
    assert rows, "nothing recorded"
    assert pcaprec.problems(rows) == []
    assert all("bacapp" in r["protocols"] for r in rows), [r["protocols"] for r in rows]

    who_is = [r for r in rows if _f(r, "bacapp.unconfirmed_service") == ["8"]]
    i_am = [r for r in rows if _f(r, "bacapp.unconfirmed_service") == ["0"]]
    assert who_is and i_am
    assert str(B3_INST) in _f(i_am[0], "bacapp.instance_number")
    assert _f(i_am[0], "bacapp.vendor_identifier") == ["260"]

    reads = _requests(rows, 14) + _requests(rows, 12)
    assert reads, "no ReadProperty(Multiple) in the walk"
    for request in reads:
        assert _answered(rows, request, ("3", "5")), f"read {request['number']} got no answer"

    writes = _requests(rows, 15)
    seen = []
    for w in writes:
        kind = ("real" if _f(w, "bacapp.present_value.real") else
                "uint" if _f(w, "bacapp.present_value.uint") else
                "enum" if _f(w, "bacapp.present_value.enum_index") else
                "null" if _f(w, "bacapp.present_value.null") else "?")
        value = (_f(w, "bacapp.present_value.real") or _f(w, "bacapp.present_value.uint")
                 or _f(w, "bacapp.present_value.enum_index") or [""])[0]
        assert PRIORITY_8 in w["texts"], (w["number"], w["texts"])
        assert _f(w, "bacapp.property_identifier") == ["85"]
        assert _f(w, "bacapp.instance_number") == ["1"]
        assert len(_answered(rows, w, ("2",))) == 1, f"write {w['number']} not acknowledged once"
        seen.append((kind, value))
    # Each write and each relinquish sent once, with the datatype the object
    # takes: REAL for analog, UNSIGNED for multi-state, ENUMERATED for binary.
    assert seen == [("real", "23.5"), ("null", ""), ("uint", "3"), ("null", ""),
                    ("enum", "1"), ("null", "")], seen


# ===================================================================== B
def test_bacpypes3_to_bacpros_simulator_dissects_cleanly(tmpdir_path):
    testenv.pytest_importorskip("bacpypes3")
    from bacpypes3.primitivedata import Null, Real
    from b3stack import client_stack
    from bacnet.simulator import BacnetSimulator
    from conftest import free_port

    sim = BacnetSimulator(port=free_port())
    sim.jitter = 0
    sim.start()
    tap = pcaprec.UdpTap(("127.0.0.1", sim.port))
    cli = client_stack()
    addr = f"127.0.0.1:{tap.port}"
    try:
        assert cli.who_is(addr, 1001, 1001)
        for objid in ("device,1001", "analog-input,101", "binary-output,101",
                      "multi-state-output,101", "multi-state-input,101", "analog-value,101"):
            prop = "object-name" if objid.startswith("device") else "present-value"
            cli.read(addr, objid, prop)
        cli.rpm(addr, ["analog-value,101", ["present-value", "object-name", "units"],
                       "multi-state-value,101", ["present-value", "state-text"]])
        cli.write(addr, "analog-value,101", "present-value", Real(23.5), priority=8)
        cli.write(addr, "analog-value,101", "present-value", Null(()), priority=8)
        cli.read(addr, "analog-value,9999", "present-value")
    finally:
        time.sleep(0.2)
        cap = tap.pcap()
        cli.stop()
        tap.stop()
        sim.stop()

    rows = pcaprec.dissect(cap, [f"udp.port=={tap.port},bvlc"], tmpdir_path)
    assert pcaprec.problems(rows) == []
    acks = [r for r in rows if _f(r, "bacapp.type") == ["3"]
            and _f(r, "bacapp.confirmed_service") == ["12"]]
    kinds = []
    for r in acks:
        for kind in ("real", "uint", "enum_index", "char_string"):
            if _f(r, f"bacapp.present_value.{kind}"):
                kinds.append(kind)
                break
        else:
            kinds.append(tuple(sorted(k for k in r["fields"] if k.startswith("bacapp."))))
    # device name, AI real, BO enumerated, MSO unsigned, MSI unsigned, AV real
    assert kinds[1:] == ["real", "enum_index", "uint", "uint", "real"], kinds
    assert any(r["fields"].get("bacapp.object_name") for r in acks[:1]) or \
        _f(acks[0], "bacapp.present_value.char_string"), acks[0]["fields"]
    rpm_ack = [r for r in rows if _f(r, "bacapp.type") == ["3"]
               and _f(r, "bacapp.confirmed_service") == ["14"]]
    assert rpm_ack and _f(rpm_ack[0], "bacapp.present_value.real")
    writes = _requests(rows, 15)
    assert [PRIORITY_8 in w["texts"] for w in writes] == [True, True]
    assert all(len(_answered(rows, w, ("2",))) == 1 for w in writes)
    errors = [r for r in rows if _f(r, "bacapp.type") == ["5"]]
    assert errors and _f(errors[-1], "bacapp.error_class") == ["1"] \
        and _f(errors[-1], "bacapp.error_code") == ["31"], [e["fields"] for e in errors]


# ===================================================================== C
def _mstp_capture(log):
    """Frames out of a trunk log ``(time, writer, chunk)``, one record each."""
    cap = pcaprec.Pcap(pcaprec.LINKTYPE_MSTP)
    buffers: dict = {}
    for at, writer, chunk in log:
        buf = buffers.get(writer, b"") + chunk
        frames = pcaprec.mstp_frames(buf)
        used = 0
        for frame in frames:
            used = buf.index(frame, used) + len(frame)
            cap.add(frame, time.time() - time.monotonic() + at)
        buffers[writer] = buf[used:]
    return cap


def test_mstp_exchange_dissects_cleanly(tmpdir_path):
    from bacnet.mstp import MstpClient, MstpTransport
    from bacnet.mstp_sim import MstpSlaveSim, make_trunk

    trunk, (ours, peer) = make_trunk(2)
    slave = MstpSlaveSim(peer, mac=2, master_mac=1)
    slave.start()
    transport = MstpTransport(ours, mac=1, max_master=4)
    transport.start()
    try:
        time.sleep(0.8)
        client = MstpClient(transport)
        assert client.read_property(2, 8, 1001, 77, timeout=2.0) == "AHU-1"
        assert client.write_property(2, 2, 101, 85, 23.5, priority=8, timeout=2.0)
        assert client.write_property(2, 2, 101, 85, None, priority=8, timeout=2.0)
        time.sleep(0.2)
    finally:
        slave.stop()
        transport.stop()
    cap = _mstp_capture(list(trunk.log))
    rows = pcaprec.dissect(cap, [], tmpdir_path)
    assert len(rows) > 10
    assert pcaprec.problems(rows) == []
    types = {(_f(r, "mstp.frame_type") or ["?"])[0] for r in rows}
    assert {"0", "5", "6"} <= types or {"0", "5"} <= types, types
    with_data = [r for r in rows if _f(r, "mstp.data_crc")]
    assert with_data and all(_f(r, "mstp.checksum.status") for r in with_data)
    statuses = {s for r in rows for s in _f(r, "mstp.checksum.status")}
    assert statuses <= {"1"}, f"a CRC tshark does not accept: {statuses}"
    writes = _requests(rows, 15)
    assert len(writes) == 2
    assert _f(writes[0], "bacapp.present_value.real") == ["23.5"]
    assert _f(writes[1], "bacapp.present_value.null")
    assert all(PRIORITY_8 in w["texts"] for w in writes)
    assert all(len(_answered(rows, w, ("2",))) == 1 for w in writes)


# ===================================================================== D
def test_modbus_tcp_exchange_dissects_cleanly(tmpdir_path):
    testenv.pytest_importorskip("pymodbus")
    from mbstack import PymodbusServer
    from modbus import codec as mc
    from modbus.master import ModbusMaster, TcpTransport

    hr = [100 + i for i in range(40)]
    srv = PymodbusServer({1: {"hr": hr, "ir": [500 + i for i in range(20)],
                              "co": [1, 0, 1] + [0] * 40, "di": [0, 1, 1] + [0] * 40}},
                         identity={0: "ACME Pumps", 1: "AP-100", 2: "2.4.1"}).start()
    tap = pcaprec.TcpTap(("127.0.0.1", srv.port))
    m = ModbusMaster(TcpTransport("127.0.0.1", tap.port, timeout=2.0), unit=1)
    try:
        m.read_coils(0, 3)
        m.read_discrete_inputs(0, 3)
        assert m.read_holding_registers(0, 4) == hr[:4]
        m.read_input_registers(0, 4)
        m.write_coil(30, True)
        m.write_register(20, 4321)
        m.write_coils(32, [True, False, True])
        m.write_registers(22, [1, 2, 65535])
        with pytest.raises(mc.ModbusException):
            m.read_holding_registers(len(hr) + 50, 2)
        m.read_device_identification(1)
        time.sleep(0.2)
    finally:
        m.close()
        time.sleep(0.1)
        cap = tap.pcap()
        tap.stop()
        srv.stop()
    rows = pcaprec.dissect(cap, [f"tcp.port=={tap.port},mbtcp"], tmpdir_path,
                           prefs=(f"mbtcp.tcp.port:{tap.port}",))
    modbus = [r for r in rows if _f(r, "modbus.func_code")]
    assert pcaprec.problems(rows) == []
    requests = [r for r in modbus if _f(r, "tcp.dstport") == [str(tap.port)]]
    replies = [r for r in modbus if _f(r, "tcp.srcport") == [str(tap.port)]]
    codes = [_f(r, "modbus.func_code")[0] for r in requests]
    assert codes == ["1", "2", "3", "4", "5", "6", "15", "16", "3", "43"], codes
    assert all(_f(r, "mbtcp.unit_id") == ["1"] for r in requests)
    assert len(replies) == len(requests)
    by_code = dict(zip(codes, requests))
    assert _f(by_code["6"], "modbus.reference_num") == ["20"]
    assert _single_register_value(by_code["6"]) == [4321]
    assert _f(by_code["16"], "modbus.regval_uint16") == ["1", "2", "65535"]
    exception = [r for r in replies if _f(r, "modbus.exception_code")]
    assert len(exception) == 1 and _f(exception[0], "modbus.exception_code") == ["2"]
    ident = [r for r in replies if _f(r, "modbus.object_str_value")]
    assert ident and "ACME Pumps" in _f(ident[0], "modbus.object_str_value")


# ===================================================================== E
@pytest.mark.parametrize("kind", ["pty", "socket"] if os.name == "posix" else ["socket"])
def test_modbus_rtu_exchange_dissects_cleanly(kind, tmpdir_path):
    testenv.pytest_importorskip("pymodbus")
    from modbus import codec as mc
    from modbus.master import ModbusMaster
    from test_interop_modbus import _rtu_master_and_server

    transport, srv, line = _rtu_master_and_server(
        kind, {3: {"hr": [7, 8, 9] + [0] * 60, "co": [1, 0, 1] + [0] * 60}})
    m = ModbusMaster(transport, unit=3)
    try:
        m.read_holding_registers(0, 3)
        m.read_coils(0, 3)
        m.write_register(5, 1234)
        m.write_registers(10, [11, 12, 13])
        m.write_coil(20, True)
        with pytest.raises(mc.ModbusException):
            m.read_holding_registers(500, 2)
        time.sleep(0.1)
    finally:
        m.close()
        srv.stop()
        line.close()
    # One frame per turn on the half-duplex line: bytes are joined until the
    # other end starts talking (the master waits for each reply).
    turns = []
    for at, side, chunk in line.log:
        if turns and turns[-1][1] == side:
            turns[-1][2] += chunk
        else:
            turns.append([at, side, bytearray(chunk)])
    cap = pcaprec.Pcap(pcaprec.LINKTYPE_RAW)
    master, slave = ("127.0.0.1", 40001), ("127.0.0.1", 40002)
    for n, (at, side, frame) in enumerate(turns):
        src, dst = (master, slave) if side == "a" else (slave, master)
        cap.add(pcaprec.udp_packet(src, dst, bytes(frame), n), time.time() - time.monotonic() + at)
    rows = pcaprec.dissect(cap, ["udp.port==40002,mbrtu"], tmpdir_path,
                           prefs=("mbrtu.udp.port:40002", "mbrtu.crc_verification:TRUE"))
    assert pcaprec.problems(rows) == []
    assert all(_f(r, "mbrtu.unit_id") == ["3"] for r in rows), [r["fields"] for r in rows]
    assert {s for r in rows for s in _f(r, "mbrtu.crc16.status")} == {"1"}
    requests = [r for r in rows if _f(r, "udp.dstport") == ["40002"]]
    codes = [_f(r, "modbus.func_code")[0] for r in requests]
    assert codes == ["3", "1", "6", "16", "5", "3"], codes
    assert _f(requests[2], "modbus.reference_num") == ["5"]
    assert _single_register_value(requests[2]) == [1234]
    assert _f(requests[3], "modbus.regval_uint16") == ["11", "12", "13"]
    replies = [r for r in rows if _f(r, "udp.srcport") == ["40002"]]
    assert [_f(r, "modbus.exception_code") for r in replies][-1] == ["2"]


# ===================================================================== F
def test_bvlc_foreign_device_frames_dissect_cleanly(tmpdir_path):
    import socket
    import threading
    from bacnet.client import BacnetClient

    bbmd = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    bbmd.bind(("127.0.0.1", 0))
    bbmd.settimeout(0.1)
    port = bbmd.getsockname()[1]
    bdt_ack = bytes.fromhex("8103000e") + socket.inet_aton("127.0.0.1") + struct.pack(">H", 47808) \
        + bytes.fromhex("ffffffff")
    fdt_ack = bytes.fromhex("8107000e") + socket.inet_aton("127.0.0.1") \
        + struct.pack(">HHH", 47809, 300, 290)
    result_ok = bytes.fromhex("810000060000")
    replies = {0x05: result_ok, 0x02: bdt_ack, 0x06: fdt_ack, 0x08: result_ok}
    log = []
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                data, addr = bbmd.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            log.append((time.time(), addr, ("127.0.0.1", port), data))
            reply = replies.get(data[1]) if len(data) > 1 else None
            if reply:
                bbmd.sendto(reply, addr)
                log.append((time.time(), ("127.0.0.1", port), addr, reply))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    client = BacnetClient(port=0, timeout=1.0, demo_target=False)
    target = ("127.0.0.1", port)
    try:
        assert client.register_foreign_device(target, ttl=300)["ok"]
        bdt = client.read_bdt(target)
        fdt = client.read_fdt(target)
        assert client.delete_fdt_entry(target, "127.0.0.1", 47809)["ok"]
        client.distribute_broadcast(target, b"\x01\x20\xff\xff\x00\xff\x10\x08")
        time.sleep(0.2)
    finally:
        client.close()
        stop.set()
        thread.join(timeout=2)
        bbmd.close()
    cap = pcaprec.Pcap(pcaprec.LINKTYPE_RAW)
    for n, (at, src, dst, data) in enumerate(log):
        cap.add(pcaprec.udp_packet(src, dst, data, n), at)
    rows = pcaprec.dissect(cap, [f"udp.port=={port},bvlc"], tmpdir_path)
    assert pcaprec.problems(rows) == []
    functions = [_f(r, "bvlc.function")[0] for r in rows]
    # 0x05 register, 0x00 result, 0x02 read BDT, 0x03 ack, 0x06 read FDT,
    # 0x07 ack, 0x08 delete, 0x00 result, 0x09 distribute broadcast
    assert functions == ["0x05", "0x00", "0x02", "0x03", "0x06", "0x07", "0x08", "0x00", "0x09"], \
        functions
    assert _f(rows[0], "bvlc.reg_ttl") == ["300"]
    assert _f(rows[6], "bvlc.fdt_ip") == ["127.0.0.1"] and _f(rows[6], "bvlc.fdt_port") == ["47809"]
    assert "bacnet" in rows[8]["protocols"], rows[8]["protocols"]
    # bacpro read the tables as tshark reads the same octets.
    assert _f(rows[3], "bvlc.bdt_ip") == ["127.0.0.1"] and _f(rows[3], "bvlc.bdt_port") == ["47808"]
    assert bdt == [{"address": "127.0.0.1", "port": 47808}], bdt
    assert _f(rows[5], "bvlc.fdt_ttl") == ["300"] and _f(rows[5], "bvlc.fdt_timeout") == ["290"]
    assert _f(rows[5], "bvlc.fdt_ip") == ["127.0.0.1"] and _f(rows[5], "bvlc.fdt_port") == ["47809"]
    assert fdt == [{"address": "127.0.0.1", "port": 47809, "ttl": 300, "remaining": 290}], fdt


# ===================================================================== G
def test_routed_requests_carry_dnet_and_dadr(tmpdir_path):
    from bacnet.client import BacnetClient
    from bacnet.simulator import BacnetSimulator
    from conftest import free_port

    routed = 7001                     # behind the simulator's router, network 100
    sim = BacnetSimulator(port=free_port(), router_net=100)
    sim.start()
    tap = pcaprec.UdpTap(("127.0.0.1", sim.port))
    client = BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", tap.port)
    try:
        time.sleep(0.15)
        client.read_property(addr, 1, 1, 85, device=routed)
        client.write_property(addr, 1, 1, 85, 33.5, priority=8, device=routed)
        client.write_property(addr, 1, 1, 85, None, priority=8, device=routed)
        time.sleep(0.2)
    finally:
        client.close()
        cap = tap.pcap()
        tap.stop()
        sim.stop()
    rows = pcaprec.dissect(cap, [f"udp.port=={tap.port},bvlc"], tmpdir_path)
    assert pcaprec.problems(rows) == []
    # Before it knows the route bacpro only reads: it asks the router's own
    # address for device 7001, then sends a Who-Is limited to 7001 to every
    # network (DNET 65535). Nothing is written until the I-Am names the route.
    reads, writes = _requests(rows, 12), _requests(rows, 15)
    first_write = rows.index(writes[0])
    whois = [r for r in rows[:first_write] if _f(r, "bacapp.unconfirmed_service") == ["8"]]
    assert any(_f(r, "bacnet.dnet") == ["65535"] and _f(r, "bacnet.hopc") == ["255"] for r in whois)
    assert all(_f(r, "bacapp.who_is.low_limit") == [str(routed)]
               and _f(r, "bacapp.who_is.high_limit") == [str(routed)] for r in whois)
    i_am = [r for r in rows[:first_write] if _f(r, "bacapp.unconfirmed_service") == ["0"]]
    assert i_am and all(_f(r, "bacnet.snet") == ["100"] and _f(r, "bacnet.sadr_mstp") == ["5"]
                        for r in i_am)
    routed_reads = [r for r in reads if _f(r, "bacnet.dnet")]
    assert routed_reads, "the read of AO 1 never went to network 100"
    assert len(writes) == 2
    for r in routed_reads + writes:
        assert _f(r, "bacnet.dnet") == ["100"], r["fields"].get("bacnet.dnet")
        assert _f(r, "bacnet.dlen") == ["1"] and _f(r, "bacnet.dadr_mstp") == ["5"]
        assert _f(r, "bacnet.hopc") == ["255"]
        assert _f(r, "bacnet.control_expect") == ["True"]
        # Not segmented, segmented reply accepted, 64 segments of 1476 octets.
        assert _f(r, "bacapp.segmented_request") == ["False"] and _f(r, "bacapp.SA") == ["True"]
        assert _f(r, "bacapp.max_adpu_size") == ["5"] and _f(r, "bacapp.response_segments") == ["6"], \
            (r["fields"].get("bacapp.max_adpu_size"), r["fields"].get("bacapp.response_segments"))
        answers = _answered(rows, r)
        assert len(answers) == 1, "one answer per request"
        assert _f(answers[0], "bacnet.snet") == ["100"] and _f(answers[0], "bacnet.sadr_mstp") == ["5"]
    assert all(PRIORITY_8 in w["texts"] for w in writes)
    assert _f(writes[0], "bacapp.present_value.real") == ["33.5"]
    assert _f(writes[1], "bacapp.present_value.null")


def test_the_mstp_splitter_uses_the_length_field():
    """The splitter that cuts the serial stream into frames for section C:
    noise before a frame is skipped, the header's length field says where a
    frame with data ends, and a partial frame at the end is left out."""
    token = b"\x55\xff\x00\x10\x05\x00\x00\x8c"          # no data: 8 octets
    data = b"\x55\xff\x06\x01\x02\x00\x02\x7e" + b"\x01\x02" + b"\xaa\xbb"
    stream = b"\x00\xff" + token + data + data[:5]
    assert pcaprec.mstp_frames(stream) == [token, data]
