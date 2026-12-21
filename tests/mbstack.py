"""pymodbus on loopback and on a virtual serial pair, for the interop tests.

pymodbus is an independent Modbus stack, so bacpro's master against a
pymodbus server, and a pymodbus client against bacpro's slave, check one
side's framing and PDUs against the other's.

``PtyPair`` is a virtual null-modem: two pseudo-terminals whose master ends
are joined by a thread, so a program on ``pair.a`` and one on ``pair.b``
talk as if over a serial cable.  POSIX only.
"""
from __future__ import annotations

import asyncio
import os
import select
import threading
import time

from conftest import free_port


def _context(devices: dict):
    """A pymodbus server context: {unit: {"co": [...], "di": [...],
    "hr": [...], "ir": [...]}}, each list starting at Modbus address 0."""
    from pymodbus.datastore import (ModbusDeviceContext, ModbusSequentialDataBlock,
                                    ModbusServerContext)
    stores = {}
    for unit, tables in devices.items():
        # pymodbus offsets its data blocks by one: block address 1 is Modbus
        # address 0 (protocol address + 1, see pymodbus' datastore docs).
        blocks = {name: ModbusSequentialDataBlock(1, list(tables.get(name, [0] * 100)))
                  for name in ("co", "di", "hr", "ir")}
        stores[unit] = ModbusDeviceContext(**blocks)
    return ModbusServerContext(devices=stores, single=False)


def _identity(info: dict | None):
    if not info:
        return None
    from pymodbus.pdu.device import ModbusDeviceIdentification
    return ModbusDeviceIdentification(info=info)


class _LoopThread:
    def __init__(self, name):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name=name, daemon=True)
        self.thread.start()

    def call(self, coro, timeout=10.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)


class PymodbusServer:
    """A pymodbus Modbus/TCP server, or RTU server on *serial_port*."""

    def __init__(self, devices: dict, identity: dict | None = None,
                 serial_port: str | None = None, baudrate: int = 19200,
                 **server_options):
        """*server_options* go to pymodbus' server as they are, such as its
        ``trace_pdu`` and ``trace_packet`` hooks."""
        self.context = _context(devices)
        self._options = server_options
        self.port = free_port(__import__("socket").SOCK_STREAM)
        self._identity = _identity(identity)
        self._serial_port = serial_port
        self._baudrate = baudrate
        self._runner = _LoopThread("pymodbus-server")
        self.server = None

    def start(self) -> "PymodbusServer":
        self._runner.call(self._start())
        return self

    async def _start(self):
        from pymodbus.server import ModbusSerialServer, ModbusTcpServer
        if self._serial_port:
            self.server = ModbusSerialServer(self.context, identity=self._identity,
                                             port=self._serial_port,
                                             baudrate=self._baudrate, timeout=0.5,
                                             **self._options)
        else:
            self.server = ModbusTcpServer(self.context, identity=self._identity,
                                          address=("127.0.0.1", self.port),
                                          **self._options)
        await self.server.serve_forever(background=True)
        await asyncio.sleep(0.1)

    def client(self):
        """A pymodbus client of this server: pymodbus reading its own server is
        the evidence of what bacpro's master wrote there."""
        if self._serial_port:
            raise ValueError("an RTU server's port is taken; open the other end")
        from pymodbus.client import ModbusTcpClient
        cli = ModbusTcpClient("127.0.0.1", port=self.port, timeout=2, retries=0)
        assert cli.connect(), "pymodbus client could not connect"
        return cli

    def stop(self):
        if self.server is not None:
            try:
                self._runner.call(self.server.shutdown(), timeout=5)
            except Exception:  # noqa: BLE001 - best effort at teardown
                pass
        self._runner.stop()


class PtyPair:
    """Two pseudo-terminals joined like a null-modem cable.

    ``log`` records what crossed the cable: ``(monotonic time, "a" or "b",
    bytes)``, "a" for bytes written at end ``a``."""

    def __init__(self):
        import tty
        self.log = []
        self._fds = []
        names = []
        for _ in range(2):
            master, slave = os.openpty()
            tty.setraw(slave)
            self._fds.append((master, slave))
            names.append(os.ttyname(slave))
        self.a, self.b = names
        self._running = True
        self._thread = threading.Thread(target=self._pump, name="pty-null-modem",
                                        daemon=True)
        self._thread.start()

    def _pump(self):
        ma, mb = self._fds[0][0], self._fds[1][0]
        peer = {ma: mb, mb: ma}
        side = {ma: "a", mb: "b"}
        while self._running:
            try:
                ready, _, _ = select.select([ma, mb], [], [], 0.05)
            except (OSError, ValueError):
                return
            for fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    continue
                if data:
                    self.log.append((time.monotonic(), side[fd], data))
                    os.write(peer[fd], data)

    def close(self):
        self._running = False
        self._thread.join(timeout=2)
        for master, slave in self._fds:
            for fd in (master, slave):
                try:
                    os.close(fd)
                except OSError:
                    pass


class SocketLine:
    """A null-modem cable for platforms without ptys: loopback TCP carrying
    the raw serial bytes (RTU frames with their CRC), opened with pyserial's
    ``socket://`` URL handler.

    Without ``upstream`` the first two connections to ``url`` are joined to
    each other ("a" first, then "b").  With ``upstream`` (host, port) each
    connection is joined to a new connection there, for a peer that listens
    itself (pymodbus' serial server on a ``socket://`` port does).  ``log``
    is kept as in :class:`PtyPair`."""

    def __init__(self, upstream=None, chunk: int = 0, delay: float = 0.0):
        import socket
        self.upstream = upstream
        # chunk > 0: pass the bytes on in pieces of this size, ``delay``
        # seconds apart, as a USB serial converter hands them over.
        self.chunk = chunk
        self.delay = delay
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.port = self.listener.getsockname()[1]
        self.a = self.b = f"socket://127.0.0.1:{self.port}"
        self.log = []
        self._socks = []
        self._running = True
        threading.Thread(target=self._accept, name="socket-line", daemon=True).start()

    def _accept(self):
        import socket
        self.listener.settimeout(0.1)
        waiting = None
        while self._running:
            try:
                conn, _addr = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._socks.append(conn)
            if self.upstream:
                peer = socket.create_connection(self.upstream, timeout=5)
                peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._socks.append(peer)
                self._join(conn, peer)
            elif waiting is None:
                waiting = conn
            else:
                self._join(waiting, conn)
                waiting = None

    def _join(self, a, b):
        def pump():
            side = {a: "a", b: "b"}
            peer = {a: b, b: a}
            while self._running:
                try:
                    ready, _, _ = select.select([a, b], [], [], 0.05)
                except (OSError, ValueError):
                    return
                for sock in ready:
                    try:
                        data = sock.recv(4096)
                    except OSError:
                        data = b""
                    if not data:
                        return
                    self.log.append((time.monotonic(), side[sock], data))
                    pieces = ([data[i:i + self.chunk] for i in range(0, len(data), self.chunk)]
                              if self.chunk else [data])
                    try:
                        for n, piece in enumerate(pieces):
                            if n and self.delay:
                                time.sleep(self.delay)
                            peer[sock].sendall(piece)
                    except OSError:
                        return
        threading.Thread(target=pump, name="socket-line-pump", daemon=True).start()

    def close(self):
        self._running = False
        for sock in self._socks + [self.listener]:
            try:
                sock.close()
            except OSError:
                pass


class SplitRelay:
    """A loopback TCP relay to ``upstream`` that delivers each chunk the
    server sends in pieces: ``chunk`` octets at a time, ``delay`` seconds
    apart, or split once after ``split_at`` octets with ``pause`` seconds
    between the halves.  Each piece goes out as its own TCP segment
    (TCP_NODELAY), so the client sees a Modbus/TCP reply arrive split."""

    def __init__(self, upstream, chunk: int = 0, delay: float = 0.0,
                 split_at: int = 0, pause: float = 0.0):
        import socket
        self.upstream = upstream
        self.chunk, self.delay = chunk, delay
        self.split_at, self.pause = split_at, pause
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.port = self.listener.getsockname()[1]
        self.segments_to_client = 0
        self._socks = []
        self._running = True
        threading.Thread(target=self._accept, name="split-relay", daemon=True).start()

    def _pieces(self, data):
        if self.split_at and len(data) > self.split_at:
            return [data[:self.split_at], data[self.split_at:]], self.pause
        if self.chunk:
            return [data[i:i + self.chunk] for i in range(0, len(data), self.chunk)], self.delay
        return [data], 0.0

    def _accept(self):
        import socket
        self.listener.settimeout(0.1)
        while self._running:
            try:
                front, _addr = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            back = socket.create_connection(self.upstream, timeout=5)
            for sock in (front, back):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._socks += [front, back]
            threading.Thread(target=self._pump, args=(front, back), daemon=True).start()

    def _pump(self, front, back):
        while self._running:
            try:
                ready, _, _ = select.select([front, back], [], [], 0.05)
            except (OSError, ValueError):
                return
            for sock in ready:
                try:
                    data = sock.recv(4096)
                except OSError:
                    data = b""
                if not data:
                    return
                try:
                    if sock is front:
                        back.sendall(data)
                        continue
                    pieces, gap = self._pieces(data)
                    for n, piece in enumerate(pieces):
                        if n and gap:
                            time.sleep(gap)
                        front.sendall(piece)
                        self.segments_to_client += 1
                except OSError:
                    return

    def close(self):
        self._running = False
        for sock in self._socks + [self.listener]:
            try:
                sock.close()
            except OSError:
                pass
