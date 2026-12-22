"""What a failed Modbus write tells the operator, and what it leaves in the log.

Safety: a Modbus write is sent once and never repeated behind the operator's
back (DEFECTS.md).  When its reply is lost the device may still have acted
on it.  A BACnet write that loses its reply says so; a Modbus write said only
"timed out waiting for the slave", which reads as "nothing happened" and
invites a second write.  Now:

* sent, then no reply (or a broken link, or a reply that does not confirm
  it): "may have applied it ... read the value back before writing again",
  with ``may_have_applied: true``;
* refused before anything reached the wire (no connection, broadcast unit):
  "Nothing was written", with ``sent: false``;
* an exception reply: codes 1, 2, 3, 6 and 10 (illegal function, address,
  value, busy, gateway path unavailable) mean the device or gateway did not
  act; any other code (4 device failure while acting, 5 accepted and still
  being carried out, 11 gateway target did not answer, unknown codes) may
  have applied it.  Meanings as in the Modbus Application Protocol exception
  code table, clause not verified.

Every failed write is in the command log with its outcome and error, as a
failed BACnet write is; before, only successful Modbus writes were logged.

Independent evidence: a pymodbus server applies a write whose reply a proxy
in this file drops; exception replies are raw frames built here with
struct, not by bacpro's encoder.
"""
from __future__ import annotations

import importlib.util
import os
import socket
import struct
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402
from modbus import codec as mc  # noqa: E402
from modbus.master import ModbusMaster, RtuTransport, TcpTransport  # noqa: E402


def _connect(api, port, timeout=0.5):
    res = api.post("/api/modbus/connect", json={
        "mode": "tcp", "host": "127.0.0.1", "port": port, "unit": 1,
        "timeout": timeout})
    assert res.status_code == 200, res.get_json()


def _newest_write(api):
    log = api.get("/api/audit").get_json()
    entries = log if isinstance(log, list) else log.get("entries", log.get("audit", []))
    return [e for e in entries if e.get("type") == "modbus-write"][0]


@pytest.fixture
def disconnect(api):
    yield
    api.post("/api/modbus/disconnect", json={})


class DroppingProxy:
    """Forwards a client's Modbus/TCP requests to a server and drops the
    server's replies to writes (FC 5, 6, 15, 16), as a lossy link would."""

    WRITES = (5, 6, 15, 16)

    def __init__(self, upstream_port):
        self.upstream_port = upstream_port
        self.forwarded = []            # PDUs sent on to the server
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        up = socket.create_connection(("127.0.0.1", self.upstream_port), timeout=2)
        conn.settimeout(0.2)
        buf = b""
        try:
            while self.running:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                buf += chunk
                while len(buf) >= 7:
                    length = struct.unpack(">H", buf[4:6])[0]
                    if len(buf) < 6 + length:
                        break
                    frame, buf = buf[:6 + length], buf[6 + length:]
                    pdu = frame[7:]
                    self.forwarded.append(pdu)
                    up.sendall(frame)
                    reply = up.recv(4096)
                    if pdu[0] not in self.WRITES:
                        conn.sendall(reply)
        except OSError:
            pass
        finally:
            up.close()
            conn.close()

    def close(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


def test_a_write_whose_reply_is_lost_says_it_may_have_applied(api, disconnect):
    if importlib.util.find_spec("pymodbus") is None:
        testenv.pytest_skip("pymodbus is not installed")
    from mbstack import PymodbusServer
    srv = PymodbusServer({1: {"hr": [0] * 20}}).start()
    proxy = DroppingProxy(srv.port)
    try:
        _connect(api, proxy.port)
        res = api.post("/api/modbus/write", json={"kind": "register", "address": 7,
                                                  "value": 1234})
        body = res.get_json()
        assert res.status_code == 502, body
        assert body.get("may_have_applied") is True, body
        assert body.get("sent") is True, body
        assert "may have applied" in body["error"], body
        assert "read the value back" in body["error"].lower(), body
        # It was sent once, and the device did apply it: the warning is real.
        writes = [p for p in proxy.forwarded if p[0] == 6]
        assert len(writes) == 1, proxy.forwarded
        cli = srv.client()
        try:
            held = cli.read_holding_registers(7, count=1, device_id=1).registers[0]
        finally:
            cli.close()
        assert held == 1234
        entry = _newest_write(api)
        assert entry["outcome"] == "failed", entry
        assert entry["may_have_applied"] is True, entry
        assert entry["address"] == 7 and entry["values"] == [1234], entry
        assert "may have applied" in entry["error"], entry
    finally:
        proxy.close()
        srv.stop()


def test_a_write_that_could_not_be_sent_says_nothing_was_written(api, scripted, disconnect):
    stub = scripted(lambda n, txn, unit, pdu: [("close",)])
    _connect(api, stub.port)
    # The first read finds the connection closed; the transport drops it.
    api.post("/api/modbus/read", json={"function": 3, "address": 0, "count": 1})
    stub.close()                       # nothing listens any more
    time.sleep(0.3)
    before = len(stub.requests)
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 3,
                                              "value": 9})
    body = res.get_json()
    assert res.status_code == 502, body
    assert body.get("sent") is False, body
    assert body.get("may_have_applied") is False, body
    assert "nothing was written" in body["error"].lower(), body
    assert len(stub.requests) == before
    entry = _newest_write(api)
    assert entry["outcome"] == "failed" and entry["may_have_applied"] is False, entry
    assert "nothing was written" in entry["error"].lower(), entry


def test_a_write_pymodbus_refuses_says_nothing_was_written(api, disconnect):
    if importlib.util.find_spec("pymodbus") is None:
        testenv.pytest_skip("pymodbus is not installed")
    from mbstack import PymodbusServer
    srv = PymodbusServer({1: {"hr": [0] * 20}}).start()
    try:
        _connect(api, srv.port)
        res = api.post("/api/modbus/write", json={"kind": "register", "address": 500,
                                                  "value": 1})
        body = res.get_json()
        assert res.status_code == 502, body
        assert body["exception"] is True and body["code"] == 2, body
        assert body["may_have_applied"] is False and body["sent"] is True, body
        assert "nothing was written" in body["error"].lower(), body
        entry = _newest_write(api)
        assert entry["outcome"] == "failed" and entry["may_have_applied"] is False, entry
    finally:
        srv.stop()


def _exception_frame(txn, unit, function, code):
    # MBAP header and an exception PDU (function | 0x80, code), built here.
    return struct.pack(">HHHBBB", txn, 0, 3, unit, function | 0x80, code)


@pytest.mark.parametrize("code,applied", [
    (1, False), (2, False), (3, False), (6, False), (10, False),
    (4, True), (5, True), (11, True), (9, True)])
def test_an_exception_reply_says_whether_the_write_may_have_applied(
        api, scripted, disconnect, code, applied):
    stub = scripted(lambda n, txn, unit, pdu: [
        ("send", _exception_frame(txn, unit, pdu[0], code))])
    _connect(api, stub.port)
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 4,
                                              "value": 5})
    body = res.get_json()
    assert res.status_code == 502, body
    assert body["exception"] is True and body["code"] == code, body
    assert body.get("may_have_applied") is applied, body
    assert len(stub.requests) == 1
    if applied:
        assert "read the value back" in body["error"].lower(), body
    else:
        assert "nothing was written" in body["error"].lower(), body
    entry = _newest_write(api)
    assert entry["outcome"] == "failed" and entry["may_have_applied"] is applied, entry


def test_a_successful_write_is_logged_with_its_outcome(api, mconnected):
    res = api.post("/api/modbus/write", json={"kind": "register", "address": 12,
                                              "value": 77})
    assert res.status_code == 200, res.get_json()
    entry = _newest_write(api)
    assert entry["outcome"] == "ok" and entry["values"] == [77], entry
    assert not entry.get("error"), entry


class _SilentSerial:
    """A serial port that takes every write and never answers."""

    def __init__(self):
        self.written = []
        self.timeout = 0.02
        self.is_open = True

    def write(self, data):
        self.written.append(bytes(data))
        return len(data)

    def read(self, n=1):
        time.sleep(0.02)
        return b""

    @property
    def in_waiting(self):
        return 0

    def open(self):
        self.is_open = True

    def reset_input_buffer(self):
        pass

    def flush(self):
        pass

    def close(self):
        self.is_open = False


def test_master_marks_a_sent_rtu_write_without_reply():
    port = _SilentSerial()
    master = ModbusMaster(RtuTransport("loop", 19200, timeout=0.1,
                                       serial_factory=lambda **kw: port), unit=1)
    try:
        with pytest.raises(mc.ModbusError) as info:
            master.write_register(3, 9)
        assert getattr(info.value, "may_have_applied", None) is True
        assert len(port.written) == 1
    finally:
        master.close()


def test_master_marks_a_broadcast_write_as_not_sent():
    master = ModbusMaster(TcpTransport("127.0.0.1", 9, timeout=0.1), unit=1)
    with pytest.raises(mc.ModbusError) as info:
        master.write_register(3, 9, unit=0)
    assert getattr(info.value, "may_have_applied", None) is False
    assert getattr(info.value, "sent", None) is False
