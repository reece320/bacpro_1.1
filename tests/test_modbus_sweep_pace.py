"""The Modbus TCP unit sweep holds no more connections than "Network load"
allows (owner's decision B, PHASE5_PROPOSAL.md: 1 at Gentle, 4 at Balanced,
8 at Fast).

v1.9 opened a new TCP connection for every unit, 32 at once.  Many gateways
accept only a few connections and some site BMSs hold one of them, so a sweep
could push the BMS off the gateway.  The sweep now runs on a fixed number of
connections, the first of which is the master's own: at Gentle it opens no
other connection at all.

What is counted is what bacpro holds open: every TcpTransport connect and
close is wrapped, so the count is exact on the client side.  (A count kept
in the slave lags each close by the time its thread takes to see the FIN.)

The gateways here are a few lines of raw MBAP written from the frame layout,
not bacpro's slave, where the behaviour under test is the gateway's.
"""
import socket
import struct
import threading
import time

import pytest

import settings
from modbus.master import ModbusMaster, TcpTransport
from modbus.slave import ModbusTcpSlave


def _slave(units):
    sim = ModbusTcpSlave(host="127.0.0.1", port=0, units=units)
    sim.start()
    sim.port = sim._server.getsockname()[1]
    return sim


def _master(port, timeout=1.0):
    return ModbusMaster(TcpTransport("127.0.0.1", port, timeout=timeout), unit=1,
                        timeout=timeout, retries=0)


@pytest.fixture
def held(monkeypatch):
    """Connections bacpro holds open now, at most at once, and opened."""
    count = {"now": 0, "peak": 0, "opened": 0}
    lock = threading.Lock()
    connect, close = TcpTransport._connect, TcpTransport.close

    def counted_connect(self):
        fresh = self._sock is None
        connect(self)
        if fresh and self._sock is not None:
            with lock:
                count["now"] += 1
                count["opened"] += 1
                count["peak"] = max(count["peak"], count["now"])

    def counted_close(self):
        had = self._sock is not None
        close(self)
        if had:
            with lock:
                count["now"] -= 1

    monkeypatch.setattr(TcpTransport, "_connect", counted_connect)
    monkeypatch.setattr(TcpTransport, "close", counted_close)
    return count


def _reset(count):
    count["peak"] = count["now"]
    count["opened"] = 0


@pytest.mark.parametrize("width", [1, 4, 8])
def test_a_sweep_never_holds_more_connections_than_its_width(held, width):
    present = list(range(3, 61, 5))
    sim = _slave(present)
    master = _master(sim.port)
    try:
        master.read_holding_registers(0, 1, unit=3)     # connected, as after Connect
        _reset(held)
        results = master.scan(units=range(1, 61), timeout=0.15, workers=width)
        assert [r["unit"] for r in results if r["online"]] == present
        assert [r["unit"] for r in results] == list(range(1, 61)), "every unit once"
        assert held["peak"] <= width, held
        if width > 1:
            assert held["peak"] > 1, "the width is a cap, not a serialiser"
    finally:
        master.close()
        sim.stop()


def test_a_gentle_sweep_uses_only_the_masters_own_connection(held):
    sim = _slave(list(range(1, 9)))
    master = _master(sim.port)
    try:
        master.read_holding_registers(0, 1)
        _reset(held)
        results = master.scan(units=range(1, 9), timeout=0.3, workers=1)
        assert all(r["online"] for r in results)
        assert held["opened"] == 0, held
    finally:
        master.close()
        sim.stop()


def test_units_that_answer_share_their_lanes_connections(held):
    """v1.9 opened one connection per unit: 20 here.  A lane keeps its
    connection while the units on it answer."""
    sim = _slave(list(range(1, 21)))
    master = _master(sim.port)
    try:
        master.read_holding_registers(0, 1)
        _reset(held)
        master.clear_traffic()
        results = master.scan(units=range(1, 21), timeout=0.3, workers=4)
        assert all(r["online"] for r in results)
        assert held["opened"] <= 3, held        # the master's own is the fourth
        # Every lane's frames reach the master's Traffic panel.
        assert {e["unit"] for e in master.recent_traffic(200)} == set(range(1, 21))
    finally:
        master.close()
        sim.stop()


class _PerConnectionSerialGateway:
    """A TCP-to-RTU gateway that works through each connection's requests in
    order.  A unit nobody answers costs it ``serial_timeout`` per request
    before it moves on (and it sends nothing back); unit ids in ``present``
    answer a register read at once, anything else with exception 01.

    If the sweep kept its connection after a silent unit, the next unit's
    requests would queue behind the silent unit's and miss their deadline:
    a unit that is there would be reported absent.
    """

    def __init__(self, present, serial_timeout):
        self.present = set(present)
        self.serial_timeout = serial_timeout
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _exact(conn, count):
        data = b""
        while len(data) < count:
            chunk = conn.recv(count - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def _serve(self, conn):
        try:
            while self.running:
                head = self._exact(conn, 7)
                if head is None:
                    return
                txn, _proto, length, unit = struct.unpack(">HHHB", head)
                body = self._exact(conn, length - 1)
                if body is None:
                    return
                if unit not in self.present:
                    time.sleep(self.serial_timeout)
                    continue
                if body[0] == 3:
                    count = struct.unpack(">H", body[3:5])[0]
                    pdu = bytes([3, 2 * count]) + bytes(2 * count)
                else:
                    pdu = bytes([body[0] | 0x80, 0x01])
                conn.sendall(struct.pack(">HHHB", txn, 0, len(pdu) + 1, unit) + pdu)
        except OSError:
            return
        finally:
            conn.close()

    def stop(self):
        self.running = False
        self.sock.close()


@pytest.mark.parametrize("width", [1, 4])
def test_a_silent_unit_does_not_hold_up_the_next_unit_on_its_connection(width):
    """Units 1-4 are silent (four requests each, 0.25 s apiece, queued at the
    gateway: a second of work after the sweep has given up on the unit);
    units 5-8 answer at once.  Every lane meets a silent unit first."""
    gw = _PerConnectionSerialGateway(present=range(5, 9), serial_timeout=0.25)
    master = _master(gw.port)
    try:
        results = master.scan(units=range(1, 9), timeout=0.3, workers=width)
        assert [r["unit"] for r in results if r["online"]] == [5, 6, 7, 8]
    finally:
        master.close()
        gw.stop()


class _LimitedGateway(ModbusTcpSlave):
    """Accepts ``limit`` connections and closes any more at once."""

    limit = 2
    refused = 0

    def _accept_loop(self):
        while self._running and self._server:
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if len([c for c in self._clients if c.fileno() != -1]) >= self.limit:
                self.refused += 1
                conn.close()
                continue
            self._clients.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()


def _limited(limit, present):
    sim = _LimitedGateway(host="127.0.0.1", port=0, units=present)
    sim.limit = limit
    sim.start()
    sim.port = sim._server.getsockname()[1]
    return sim


@pytest.mark.parametrize("present", [[2, 9, 17, 30], list(range(1, 33))],
                         ids=["mostly-silent", "all-answer"])
def test_a_lane_the_device_refuses_hands_its_unit_back(present):
    """Fast asks for 8 connections of a gateway that takes 2.  The refused
    lanes give their unit back to the others and stop.  No unit is reported
    absent for want of a connection, and none is lost or swept twice."""
    sim = _limited(2, present)
    master = _master(sim.port)
    try:
        master.read_holding_registers(0, 1, unit=2)
        results = master.scan(units=range(1, 33), timeout=0.3, workers=8)
        assert [r["unit"] for r in results] == list(range(1, 33))
        assert [r["unit"] for r in results if r["online"]] == present
        if len(present) == 32:
            # Nobody silent, so no connection is dropped and opened again:
            # each refused lane was refused once, not once for every unit
            # it would have asked.  7 lanes, one of them let in.
            assert sim.refused == 6, sim.refused
    finally:
        master.close()
        sim.stop()


class _SlowToFreeGateway(ModbusTcpSlave):
    """Takes ``limit`` connections, and frees each one ``lag`` seconds after
    the client has closed it."""

    limit = 1
    lag = 0.15

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.slots = 0
        self.refused = 0
        self.slot_lock = threading.Lock()

    def _accept_loop(self):
        while self._running and self._server:
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.slot_lock:
                if self.slots >= self.limit:
                    self.refused += 1
                    conn.close()
                    continue
                self.slots += 1
            self._clients.append(conn)
            threading.Thread(target=self._serve_then_free, args=(conn,), daemon=True).start()

    def _serve_then_free(self, conn):
        try:
            self._serve(conn)
        finally:
            time.sleep(self.lag)
            with self.slot_lock:
                self.slots -= 1


@pytest.mark.parametrize("width", [1, 4])
def test_a_connection_the_device_frees_late_does_not_make_a_unit_absent(width):
    """After a silent unit the sweep drops its connection and opens a new one
    for the next unit at once.  A device that takes one connection and frees
    it a moment later refuses the new one: that unit is asked again after a
    short wait, not reported absent."""
    present = [2, 5, 9]
    sim = _SlowToFreeGateway(host="127.0.0.1", port=0, units=present)
    sim.start()
    sim.port = sim._server.getsockname()[1]
    master = _master(sim.port)
    try:
        master.read_holding_registers(0, 1, unit=2)
        results = master.scan(units=range(1, 11), timeout=0.2, workers=width)
        assert sim.refused >= 1, "the test must meet a connection not yet freed"
        assert [r["unit"] for r in results if r["online"]] == present
        assert not [r["unit"] for r in results if r.get("connection_failed")]
    finally:
        master.close()
        sim.stop()


@pytest.mark.parametrize("present", [[3, 7], list(range(1, 13))],
                         ids=["mostly-silent", "all-answer"])
def test_the_masters_own_connection_is_opened_first(present):
    """A device that takes one connection gives it to the master's own, which
    the console goes on using after the sweep, and not to a lane that is
    about to close: the sweep needs no second pass to ask units again."""
    sim = _limited(1, present)
    master = _master(sim.port)          # not connected yet
    try:
        results = master.scan(units=range(1, 13), timeout=0.3, workers=4)
        assert [r["unit"] for r in results if r["online"]] == present
        assert not [r["unit"] for r in results if r.get("retried")]
        if len(present) == 12:
            # Nobody silent, so no connection is dropped and opened again (a
            # device slow to free the old one refuses that once, and the unit
            # is asked again): each of the 3 lanes is refused once at most.
            assert sim.refused <= 3, sim.refused
    finally:
        master.close()
        sim.stop()


@pytest.mark.parametrize("pace, limit", [("gentle", 1), ("balanced", 4), ("fast", 8)])
def test_the_sweep_follows_the_network_load_setting(api, held, pace, limit):
    present = list(range(1, 25, 2))
    sim = _slave(present)
    res = api.post("/api/modbus/connect", json={
        "mode": "tcp", "host": "127.0.0.1", "port": sim.port, "unit": 1, "timeout": 1.0})
    assert res.status_code == 200, res.get_json()
    try:
        settings.update(net_pace=pace)
        _reset(held)
        res = api.post("/api/modbus/scan", json={"start": 1, "end": 24, "timeout": 0.15})
        body = res.get_json()
        assert res.status_code == 200, body
        assert sorted(u["unit"] for u in body["online"]) == present
        assert held["peak"] <= limit, held
        assert body["connections"] == limit
    finally:
        settings.update(net_pace="balanced")
        api.post("/api/modbus/disconnect", json={})
        sim.stop()


def test_a_broken_pace_setting_never_widens_the_sweep(api, held, server, monkeypatch):
    """The same rule as the BACnet client's: a setting that cannot be read
    means Balanced, never unlimited."""
    present = [1, 5]
    sim = _slave(present)
    res = api.post("/api/modbus/connect", json={
        "mode": "tcp", "host": "127.0.0.1", "port": sim.port, "unit": 1, "timeout": 1.0})
    assert res.status_code == 200, res.get_json()

    readable = settings.get

    def broken(key, *args, **kwargs):
        if key == "net_pace":
            raise RuntimeError("settings file unreadable")
        return readable(key, *args, **kwargs)
    monkeypatch.setattr(settings, "get", broken)
    try:
        res = api.post("/api/modbus/scan", json={"start": 1, "end": 12, "timeout": 0.15})
        body = res.get_json()
        assert res.status_code == 200, body
        assert sorted(u["unit"] for u in body["online"]) == present
        assert body["connections"] == 4
        assert held["peak"] <= 4, held
    finally:
        monkeypatch.setattr(settings, "get", readable)
        api.post("/api/modbus/disconnect", json={})
        sim.stop()
