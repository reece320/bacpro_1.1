"""Modbus master: TCP and RTU transports plus read/write/scan helpers.

The master speaks the wire protocol directly through :mod:`modbus.codec`, so
it works against any compliant slave (PLCs, VFDs, meters, gateways).
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from collections import deque

from . import codec as mc


class ModbusTransport:
    """Base class: exchange one ADU with the slave."""

    kind = "base"

    def exchange(self, adu: bytes) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self):
        pass

    def describe(self) -> dict:
        return {"kind": self.kind}


class TcpTransport(ModbusTransport):
    kind = "tcp"

    def __init__(self, host: str, port: int = 502, timeout: float = 2.0):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        # Set when the slave refused, reset or closed the connection (rather
        # than simply not answering in time): a scan re-asks those units.
        self.peer_closed = False
        # When this side last dropped the connection because a request went
        # unanswered (exchange_many).  A refusal soon after most likely means
        # the device has not freed the old connection yet.
        self.dropped_at: float | None = None

    def _connect(self):
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock

    # MBAP Length counts the unit id plus the PDU (MB-TCP 3.1.3): at least a  [clause not verified]
    # unit and a function code, at most a unit and a 253-octet PDU.
    MBAP_MIN_LENGTH = 2
    MBAP_MAX_LENGTH = 254

    def _read_frame(self, deadline: float):
        """One MBAP frame, or ``None`` if *deadline* passes before it starts.

        A frame that starts but does not finish, or whose header is not a
        Modbus header (protocol id 0, sane length), leaves the stream out of
        step: that raises, and the caller drops the connection.
        """
        header = self._recv_until(7, deadline)
        if not header:
            return None
        if len(header) < 7:
            raise mc.ModbusError("timed out mid-frame waiting for the slave")
        txn, proto, length, _unit = struct.unpack(">HHHB", header)
        if proto != 0 or not self.MBAP_MIN_LENGTH <= length <= self.MBAP_MAX_LENGTH:
            raise mc.ModbusError(
                f"not a Modbus/TCP reply (protocol id {proto}, length {length})")
        body = self._recv_until(length - 1, deadline + self.timeout)
        if len(body) < length - 1:
            raise mc.ModbusError("connection closed mid-frame")
        return txn, header + body

    def exchange(self, adu: bytes, timeout: float | None = None) -> bytes:
        """Send one ADU and return the reply carrying the same transaction id.

        Modbus Messaging on TCP/IP 3.1.3 (clause not verified): the transaction identifier pairs a
        response with its request.  A reply that arrives after its request
        timed out would otherwise be read as the answer to the *next* request
        -- a value from the wrong register shown as current.  Frames with a
        different id are discarded, and any failure drops the connection so
        nothing stale can be left in the stream (the next call reconnects).
        """
        want = struct.unpack(">H", adu[:2])[0]
        wait = self.timeout if timeout is None else float(timeout)
        with self._lock:
            try:
                try:
                    self._connect()
                except OSError as exc:
                    exc.sent = False      # no connection: nothing reached the wire
                    raise
                self._sock.sendall(adu)
                deadline = time.monotonic() + wait
                while True:
                    frame = self._read_frame(deadline)
                    if frame is None:
                        raise mc.ModbusError("timed out waiting for the slave")
                    if frame[0] == want:
                        return frame[1]
            except (mc.ModbusError, OSError):
                self.close()
                raise

    def exchange_many(self, adus: list[bytes], timeout: float | None = None) -> list[bytes | None]:
        """Send several ADUs back to back, then collect the replies.

        Modbus/TCP is a pipelined protocol: the transaction id in the MBAP
        header lets a master have many requests in flight on one socket.  A
        unit sweep therefore costs one round trip rather than four, and a unit
        that does not exist costs one timeout rather than four.

        Every reply that arrives before the deadline is collected.  (This used
        to give up at the first 250 ms without a byte, whatever timeout was
        asked for, so a gateway answering in 300 ms read as absent.)

        If a request is still unanswered at the deadline the connection is
        dropped, as :meth:`exchange` does on a timeout.  A unit sweep keeps
        its connections from unit to unit, and a gateway that works through
        each connection's requests in order would otherwise make the next
        unit's requests wait behind the silent unit's: a unit that is there
        would read as absent.
        """
        if not adus:
            return []
        wait = self.timeout if timeout is None else float(timeout)
        wanted = {struct.unpack(">H", adu[:2])[0] for adu in adus if len(adu) >= 2}
        results: dict[int, bytes] = {}
        with self._lock:
            self.peer_closed = False
            try:
                self._connect()
                self._sock.sendall(b"".join(adus))
                deadline = time.monotonic() + wait
                while len(results) < len(wanted):
                    frame = self._read_frame(deadline)
                    if frame is None:
                        self.dropped_at = time.monotonic()
                        self.close()
                        break
                    if frame[0] in wanted:
                        results[frame[0]] = frame[1]
            except (mc.ModbusError, OSError) as exc:
                if isinstance(exc, OSError) or "closed" in str(exc):
                    self.peer_closed = True
                self.close()
        return [results.get(struct.unpack(">H", a[:2])[0]) if len(a) >= 2 else None
                for a in adus]

    def dropped_recently(self, within: float = 2.0) -> bool:
        """True if this side dropped the connection after a silence less
        than *within* seconds ago."""
        return self.dropped_at is not None and time.monotonic() - self.dropped_at < within

    def open(self) -> bool:
        """Connect now, if not connected already.  False if the slave
        refused: the caller's next request reports that properly."""
        with self._lock:
            try:
                self._connect()
            except OSError:
                return False
            return True

    def _recv_until(self, count: int, deadline: float) -> bytes:
        """Up to *count* octets, stopping at *deadline* or end of stream."""
        chunks = bytearray()
        while len(chunks) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(count - len(chunks))
            except socket.timeout:
                break
            if not chunk:
                self.peer_closed = True
                if chunks:
                    break
                raise mc.ModbusError("connection closed by the slave")
            chunks.extend(chunk)
        return bytes(chunks)

    def _recv_exact(self, count: int) -> bytes:
        return self._recv_until(count, time.monotonic() + self.timeout)

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def describe(self) -> dict:
        return {"kind": "tcp", "host": self.host, "port": self.port}


RTU_DATA_BITS_ERROR = ("Modbus RTU needs 8 data bits (7 data bits is Modbus ASCII, "
                       "which bacpro does not speak)")


class RtuTransport(ModbusTransport):
    """Modbus RTU over a serial port (typically a USB RS-485 converter).

    The port is opened through :func:`bacnet.rs485.open_port`, which lowers an
    FTDI adapter's latency timer, refuses a port that bacpro's MS/TP link
    already holds, and turns OS errors into sentences an operator can act on
    (friendly-bohr 3a7cc85 / 5d09943).
    """

    kind = "rtu"
    OWNER = "Modbus RTU"

    # The write single coil / register replies repeat the request octet for
    # octet, so a converter's echo of the request looks like a confirmation.
    _MIRRORED = (mc.FC_WRITE_SINGLE_COIL, mc.FC_WRITE_SINGLE_REGISTER)

    UNCONFIRMED = (
        "Write sent once, but not confirmed: one copy of it came back, and "
        "bacpro cannot yet tell this converter's echo of its own transmission "
        "from the device's reply (for this write the two are identical). The "
        "device may have applied it: read the value back to check. After one "
        "read through this converter, writes are confirmed.")

    def __init__(self, port: str, baudrate: int = 9600, parity: str = "N",
                 stopbits: int = 1, bytesize: int = 8, timeout: float = 1.0,
                 serial_factory=None, direction: str = "auto"):
        from bacnet import rs485

        self.port = port
        self.baudrate = int(baudrate)
        self.parity = (str(parity or "N").upper()[:1]) or "N"
        if self.parity not in ("N", "E", "O"):
            raise mc.ModbusError("parity must be N, E or O")
        self.stopbits = int(stopbits)
        if self.stopbits not in (1, 2):
            raise mc.ModbusError("stop bits must be 1 or 2")
        self.bytesize = int(bytesize)
        if self.bytesize != 8:
            # RTU sends every byte of the frame, CRC included, as a full
            # octet; with 7 data bits the top bit of each byte is lost.
            # 7 data bits belongs to Modbus ASCII, which bacpro does not
            # speak.  Modbus over serial line, clause not verified.
            raise mc.ModbusError(RTU_DATA_BITS_ERROR)
        self.timeout = timeout
        # None: not known yet; True: the converter hands back our own request
        # ahead of the reply (2-wire converters whose receiver stays on).
        self.echo = None
        self._serial_factory = serial_factory
        self.direction = direction
        # "up", or "lost" after the converter failed (unplugged, driver
        # fault); the next request reopens it, under a new name if need be.
        self.link_state = "up"
        self.link_error: str | None = None
        self.reconnects = 0
        self._lock = threading.Lock()
        # Modbus RTU defines a frame boundary as 3.5 character times of silence.
        # A slave that has only just finished its reply is still parsing; writing
        # into that gap makes it treat our request as a continuation and the CRC
        # fails.  At 9600 baud 3.5 chars is ~4 ms, at 115200 it is ~0.3 ms -- so
        # compute it rather than guessing a fixed sleep.
        self._frame_gap = self._gap_for(self.baudrate)
        rs485.claim(port, self.OWNER)
        try:
            self._serial, self.adapter = self._open(port)
        except Exception:
            rs485.release(port, self.OWNER)
            raise
        time.sleep(0.05)
        try:
            self._serial.reset_input_buffer()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _gap_for(baudrate: float) -> float:
        """t3.5 per Modbus over Serial Line 2.5.1.1.  [clause not verified]

        3.5 character times (11 bits each) up to 19200 baud; above that the
        spec fixes t3.5 at 1.750 ms because slaves cannot time shorter gaps.
        """
        baudrate = float(baudrate)
        if baudrate > 19200:
            return 0.00175
        return (3.5 * 11) / baudrate

    def _open(self, device: str):
        from bacnet import rs485
        return rs485.open_port(
            device, self.baudrate, parity=self.parity, stopbits=self.stopbits,
            bytesize=self.bytesize, timeout=0.02,
            write_timeout=max(1.0, float(self.timeout)),
            serial_factory=self._serial_factory, direction=self.direction)

    def _link_lost(self, exc: Exception) -> mc.ModbusError:
        from bacnet import rs485
        try:
            self._serial.close()
        except Exception:  # noqa: BLE001
            pass
        self._serial = None
        self.link_state = "lost"
        self.link_error = rs485.explain_io_error(self.port, exc)
        return mc.LinkLostError(self.link_error)

    def _reopen(self):
        """Open the converter again after it was lost; raise while it is absent."""
        from bacnet import rs485
        info = getattr(self, "adapter", None) or {}
        device = None
        try:
            device = rs485.find_port(info.get("serial_number"), info.get("vid"),
                                     info.get("pid"), fallback=self.port)
        except Exception:  # noqa: BLE001
            device = None
        if getattr(self, "_serial_factory", None) is not None and device is None:
            device = self.port          # test doubles are not in the OS port list
        if not device:
            raise mc.LinkLostError(self.link_error or (
                f"The RS-485 converter on {self.port} is missing. Plug it back in; "
                "bacpro reopens it on the next request."))
        if device != self.port:
            rs485.claim(device, self.OWNER)
            rs485.release(self.port, self.OWNER)
            self.port = device
        try:
            self._serial, self.adapter = self._open(device)
        except Exception as exc:  # noqa: BLE001
            raise mc.LinkLostError(f"{exc} (before that: {self.link_error})") from exc
        self.link_state = "up"
        self.link_error = None
        self.reconnects += 1
        self.echo = None
        time.sleep(0.05)

    def _char_time(self) -> float:
        return 11.0 / float(getattr(self, "baudrate", 9600) or 9600)

    def reconfigure(self, baudrate: int, parity: str = "N", stopbits: int = 1):
        """Change the line settings of the open port in place."""
        with self._lock:
            self.baudrate = int(baudrate)
            self.parity = (str(parity or "N").upper()[:1]) or "N"
            self.stopbits = int(stopbits)
            self._frame_gap = self._gap_for(self.baudrate)
            self.echo = None
            if self._serial is not None:
                self._serial.baudrate = self.baudrate
                self._serial.parity = self.parity
                self._serial.stopbits = self.stopbits
                try:
                    self._serial.reset_input_buffer()
                except Exception:  # noqa: BLE001
                    pass

    # Replies whose length is fixed by the function code alone.
    _FIXED_REPLY = {0x05: 8, 0x06: 8, 0x0F: 8, 0x10: 8, 0x07: 5, 0x08: 8, 0x0B: 8,
                    0x16: 10}
    # Replies of the form unit, function, byte count, data..., CRC.
    _COUNTED_REPLY = {mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS,
                      mc.FC_READ_HOLDING_REGISTERS, mc.FC_READ_INPUT_REGISTERS,
                      0x0C, 0x11, 0x14, 0x15, 0x17}

    @classmethod
    def _expected_length(cls, buf: bytes):
        """Total length of the reply that starts with *buf*, once knowable.

        ``None`` means "not known yet" (or never, for a function this table
        does not describe): the receiver then ends the frame on the 3.5
        character silence the RTU framing defines.
        """
        if len(buf) < 2:
            return None
        function = buf[1]
        if function & 0x80:
            return 5
        if function in cls._FIXED_REPLY:
            return cls._FIXED_REPLY[function]
        if function in cls._COUNTED_REPLY:
            return None if len(buf) < 3 else 3 + buf[2] + 2
        if function == 0x18:                       # Read FIFO: 2-octet byte count
            return None if len(buf) < 4 else 4 + ((buf[2] << 8) | buf[3]) + 2
        if function == mc.FC_READ_DEVICE_IDENTIFICATION:
            # unit fc mei code conformity more next count {id len value}* crc
            # (FC 43/14 replies are variable length: reading a fixed eight
            # octets cut every identification reply short.)
            if len(buf) < 8 or buf[2] != mc.MEI_READ_DEVICE_ID:
                return None
            pos, objects = 8, buf[7]
            for _ in range(objects):
                if len(buf) < pos + 2:
                    return None
                pos += 2 + buf[pos + 1]
            return pos + 2
        return None

    def exchange(self, adu: bytes, timeout: float | None = None) -> bytes:
        with self._lock:
            if getattr(self, "_serial", None) is None:
                try:
                    self._reopen()
                except Exception as exc:
                    exc.sent = False      # no port: nothing reached the line
                    raise
            try:
                return self._exchange_locked(adu, timeout)
            except mc.ModbusError:
                raise
            except Exception as exc:  # noqa: BLE001 - SerialException, OSError, ...
                raise self._link_lost(exc) from exc

    def _exchange_locked(self, adu: bytes, timeout: float | None) -> bytes:
        port = self._serial
        # A port opened by open_port reads in 20 ms slices; a longer read
        # timeout would hold every read past the deadline asked for.
        slice_ = getattr(port, "timeout", None)
        if slice_ is None or slice_ > 0.05:
            try:
                port.timeout = 0.02
            except Exception:  # noqa: BLE001
                pass
        # Honour the silent interval before starting a new frame.
        time.sleep(getattr(self, "_frame_gap", 0.004))
        port.reset_input_buffer()
        control = getattr(port, "bacpro_direction", None)
        if control is not None:
            control.before_tx(port)
        port.write(adu)
        on_wire = time.perf_counter() + 0.001 + len(adu) * self._char_time()
        if control is not None and control.manual:
            control.after_tx(port, on_wire, time.perf_counter)
        # No flush(): on Windows pyserial's flush() polls in 50 ms steps.
        # The read deadline below allows for the time on the wire instead.
        reply = self._receive(bytes(adu), timeout)
        if len(reply) < 3:
            error = mc.ModbusError("timed out waiting for the slave")
            error.heard = len(reply)
            raise error
        return reply

    def _silence_gap(self) -> float:
        """Silence that ends a frame of unknown length: 3.5 characters plus the
        converter's receive buffering, which delivers octets in bursts."""
        latency = 0.0
        adapter = getattr(self, "adapter", None) or {}
        try:
            from bacnet import rs485
            latency = rs485.effective_latency(adapter) if adapter else 0.0
        except Exception:  # noqa: BLE001
            pass
        return max(0.02, 3.5 * self._char_time()) + 2 * latency + 0.01

    def _receive(self, adu: bytes, timeout: float | None = None) -> bytes:
        """The slave's reply to *adu*, with any echo of *adu* removed.

        While the echo is not known, octets that repeat the request are held
        back: a mismatch shows them to be the reply, a complete copy shows
        them to be the echo.  For FC 05/06 a complete copy proves nothing,
        since the reply repeats the request too; a second copy (or any other
        answer) must follow to show the first was the echo, and a lone copy
        is reported as unconfirmed rather than taken for the device's reply.
        """
        timeout = max(0.05, float(self.timeout if timeout is None else timeout))
        deadline = time.monotonic() + len(adu) * self._char_time() + timeout
        mirrored = len(adu) > 1 and adu[1] in self._MIRRORED
        echo = getattr(self, "echo", None)
        checking = echo is not False      # the first octets may be our own request
        lone_copy = False                 # FC 05/06: one copy held, echo unknown
        buf = bytearray()
        last_rx = None
        gap = self._silence_gap()
        while True:
            if checking:
                n = len(buf)
                if n and bytes(buf) != adu[:n]:
                    checking = False      # the slave's reply, not an echo
                    if lone_copy:
                        self.echo = echo = True   # the held copy was the echo
                        lone_copy = False
                    elif echo is None and not mirrored:
                        self.echo = echo = False
                elif n >= len(adu):
                    if mirrored and echo is None and not lone_copy:
                        # Echo or reply: identical.  Keep listening.
                        lone_copy = True
                        del buf[:len(adu)]
                        last_rx = None
                        deadline = time.monotonic() + timeout
                        continue
                    if lone_copy:
                        # A second copy: the first was the echo, this is the reply.
                        self.echo = True
                        return bytes(buf[:len(adu)])
                    self.echo = echo = True
                    del buf[:len(adu)]
                    checking = False
                    # the reply follows the echo: allow it a full timeout
                    deadline = time.monotonic() + timeout
                    continue
            expected = None if checking else self._expected_length(bytes(buf))
            if expected is not None and len(buf) >= expected:
                return bytes(buf[:expected])
            now = time.monotonic()
            if (expected is None and not checking and len(buf) >= 5
                    and last_rx is not None and now - last_rx >= gap):
                return bytes(buf)         # frame of unknown length ended
            if now >= deadline:
                if lone_copy:
                    raise mc.ModbusError(self.UNCONFIRMED)
                return bytes(buf)
            want = (len(adu) - len(buf)) if checking else \
                ((expected - len(buf)) if expected is not None else 1)
            chunk = self._serial.read(max(1, want))
            if chunk:
                buf.extend(chunk)
                last_rx = time.monotonic()
                # A long reply takes its own time on the wire: never cut it
                # off while it is still arriving.
                remaining = (expected - len(buf)) if expected is not None else 8
                deadline = max(deadline, last_rx + gap + max(0, remaining)
                               * self._char_time())

    def close(self):
        try:
            if getattr(self, "_serial", None) is not None:
                self._serial.close()
        except Exception:  # noqa: BLE001
            pass
        self._serial = None
        try:
            from bacnet import rs485
            rs485.release(self.port, self.OWNER)
        except Exception:  # noqa: BLE001
            pass

    def describe(self) -> dict:
        info = {"kind": "rtu", "port": self.port, "baudrate": self.baudrate,
                "framing": f"{getattr(self, 'bytesize', 8)}"
                           f"{getattr(self, 'parity', 'N')}"
                           f"{getattr(self, 'stopbits', 1)}",
                "parity": getattr(self, "parity", "N"),
                "bytesize": getattr(self, "bytesize", 8),
                "stopbits": getattr(self, "stopbits", 1),
                "echo": getattr(self, "echo", None),
                "link": getattr(self, "link_state", "up"),
                "link_error": getattr(self, "link_error", None),
                "reconnects": getattr(self, "reconnects", 0)}
        adapter = getattr(self, "adapter", None)
        if adapter:
            info.update({"adapter": adapter.get("adapter"),
                         "latency_ms": adapter.get("latency_ms"),
                         "warnings": adapter.get("warnings") or []})
        return info


class ModbusMaster:
    """Read/write helper bound to one transport and unit id."""

    TRAFFIC_MAX = 200

    def __init__(self, transport: ModbusTransport, unit: int = 1,
                 timeout: float = 2.0, retries: int = 1):
        self.transport = transport
        # Ring buffer of the last transactions, in wire order. This is what the
        # Traffic panel shows: the actual bytes that went out and came back.
        self.traffic: deque = deque(maxlen=self.TRAFFIC_MAX)
        self.unit = int(unit)
        self.timeout = timeout
        self.retries = max(0, int(retries))
        self._transaction = 0
        self._lock = threading.Lock()
        self._exchange_lock = threading.Lock()   # one transaction at a time
        # Guards self.traffic.  A unit sweep folds frames in from 32 probe
        # threads at once; without this the read/clear/refill in
        # _merge_traffic lets the last thread overwrite the others' frames.
        self._traffic_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Low level
    # ------------------------------------------------------------------
    def _next_transaction(self) -> int:
        with self._lock:
            self._transaction = (self._transaction + 1) & 0xFFFF
            return self._transaction

    @staticmethod
    def _refuse_broadcast(unit: int) -> None:
        """Unit 0 is broadcast (MB-SL 2.2): every slave acts, none answers.  [clause not verified]

        The HTTP API already refuses it; this guard is here so that no other
        caller -- a sweep, a script, a future feature -- can broadcast a
        write to every device on a line, or through a gateway onto one.
        """
        if unit == 0:
            exc = mc.ModbusError(
                "unit 0 is the Modbus broadcast address: every device on the "
                "line would act on it and none can confirm. Nothing was sent.")
            exc.sent = False
            raise exc

    def _exchange_pdu(self, pdu: bytes, unit: int | None = None,
                      retries: int | None = None,
                      timeout: float | None = None) -> bytes:
        # Never mask: unit 300 & 0xFF is unit 44, a different device.  The
        # codec refuses anything outside 0..255.
        unit = self.unit if unit is None else int(unit)
        self._refuse_broadcast(unit)
        if self.transport.kind == "tcp":
            adu = mc.build_mbap(self._next_transaction(), unit, pdu)
        else:
            adu = mc.build_rtu(unit, pdu)

        last_error: Exception | None = None
        # Octets that came back but did not make a reply for this request: a
        # garbled frame says something is there, silence says nothing is.
        heard = 0
        attempts = (self.retries if retries is None else max(0, int(retries))) + 1
        for _attempt in range(attempts):
            started = time.perf_counter()
            raw = b""
            try:
                with self._exchange_lock:
                    if timeout is None:
                        raw = self.transport.exchange(adu)
                    else:
                        raw = self.transport.exchange(adu, timeout=timeout)
                if self.transport.kind == "tcp":
                    _txn, reply_unit, response = mc.parse_mbap(raw)
                else:
                    reply_unit, response = mc.parse_rtu(raw)
                # A reply for another unit or another function is not ours.
                if reply_unit != unit:
                    raise mc.ModbusError(
                        f"reply came from unit {reply_unit}, expected unit {unit}")
                if not response or (response[0] & 0x7F) != pdu[0]:
                    got = f"{response[0]:#04x}" if response else "nothing"
                    raise mc.ModbusError(
                        f"reply is for function {got}, expected {pdu[0]:#04x}")
                self._record(adu, raw, unit, pdu, started, None)
                return response
            except (mc.ModbusException, mc.LinkLostError) as exc:
                # A Modbus exception is the slave's answer, and a lost
                # converter will not come back for a retry: report at once.
                self._record(adu, b"", unit, pdu, started, str(exc))
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                heard = max(heard, len(raw) if raw else int(getattr(exc, "heard", 0) or 0))
                time.sleep(0.05)
        message = str(last_error) if last_error else "no response"
        self._record(adu, b"", unit, pdu, started, message)
        error = mc.ModbusError(message)
        error.heard = heard
        if getattr(last_error, "sent", True) is False:
            error.sent = False
        raise error from last_error

    # ------------------------------------------------------------------
    # Traffic log
    # ------------------------------------------------------------------
    def _record(self, request: bytes, response: bytes, unit: int,
                pdu: bytes, started: float, error) -> None:
        try:
            entry = {
                # Wall-clock stamp plus a fractional sort key.  A unit sweep
                # answers out of order because the probes run in parallel, so
                # the panel needs a key it can re-sort on when the frames from
                # those probes are folded back into this master's log.
                "t": time.time(),
                "time": time.strftime("%H:%M:%S"),
                "unit": unit,
                "function": pdu[0] if pdu else None,
                "request": request.hex(" ").upper(),
                "response": response.hex(" ").upper() if response else "",
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "error": error,
            }
            with self._traffic_lock:
                self.traffic.append(entry)
        except Exception:  # noqa: BLE001 - logging must never break a read
            pass

    def recent_traffic(self, limit: int = 60) -> list:
        with self._traffic_lock:
            items = list(self.traffic)
        return items[-max(1, int(limit)):]

    def clear_traffic(self) -> None:
        with self._traffic_lock:
            self.traffic.clear()

    def _merge_traffic(self, entries) -> None:
        """Fold frames from a throwaway probe connection into this log.

        A unit sweep opens one short connection per probe so the probes can run
        in parallel.  Those frames are real traffic and belong in the panel,
        but they arrive interleaved, so the log is re-sorted on the wall-clock
        key rather than left in completion order.
        """
        if not entries:
            return
        with self._traffic_lock:
            merged = list(self.traffic) + list(entries)
            merged.sort(key=lambda item: item.get("t", 0.0))
            self.traffic.clear()
            self.traffic.extend(merged[-self.TRAFFIC_MAX:])

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def read(self, function: int, address: int, count: int,
             unit: int | None = None, timeout: float | None = None,
             retries: int | None = None):
        pdu = mc.build_read_request(function, address, count)
        response = self._exchange_pdu(pdu, unit, retries=retries, timeout=timeout)
        values = mc.parse_response(response)
        # MB-AP 6.1-6.4: the byte count is exactly ceil(N/8) for bits and 2N  [clause not verified]
        # for registers.  Any other size is a reply to some other request (a
        # gateway mix-up) and its values must not be shown against these
        # addresses.
        bits = function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS)
        expected = (count + 7) // 8 if bits else 2 * count
        if response[1] != expected:
            raise mc.ModbusError(
                f"slave returned {response[1]} data bytes for {count} "
                f"{'bits' if bits else 'registers'}; {expected} were expected")
        return values[:count]

    def read_coils(self, address: int, count: int = 1, unit: int | None = None):
        return self.read(mc.FC_READ_COILS, address, count, unit)

    def read_discrete_inputs(self, address: int, count: int = 1, unit: int | None = None):
        return self.read(mc.FC_READ_DISCRETE_INPUTS, address, count, unit)

    def read_holding_registers(self, address: int, count: int = 1, unit: int | None = None):
        return self.read(mc.FC_READ_HOLDING_REGISTERS, address, count, unit)

    def read_input_registers(self, address: int, count: int = 1, unit: int | None = None):
        return self.read(mc.FC_READ_INPUT_REGISTERS, address, count, unit)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    # A write is sent exactly once.  If the reply is lost the slave may still
    # have acted on it; re-sending behind the operator's back would repeat a
    # command on live plant.  The error is reported and the operator decides.
    #
    # Every failure carries ``sent`` (False only when nothing reached the
    # wire: no connection, no port, a broadcast refused) and
    # ``may_have_applied``, so the caller can tell the operator whether to
    # read the value back before writing again.
    def _write(self, pdu: bytes, unit):
        try:
            response = self._exchange_pdu(pdu, unit, retries=0)
            mc.parse_response(response)
            # MB-AP 6.5/6.6 echo the whole request; 6.11/6.12 echo address and  [clause not verified]
            # quantity.  Anything else means the slave did not do what we asked.
            expect = pdu if pdu[0] in (mc.FC_WRITE_SINGLE_COIL,
                                       mc.FC_WRITE_SINGLE_REGISTER) else pdu[:5]
            if response[:len(expect)] != expect:
                raise mc.ModbusError(
                    f"write echo mismatch: sent {expect.hex(' ')}, got {response.hex(' ')}")
            return mc.parse_response(response)
        except mc.ModbusException as exc:
            exc.sent = True
            exc.may_have_applied = exc.code not in mc.NOT_ACTED_CODES
            raise
        except Exception as exc:
            sent = getattr(exc, "sent", True) is not False
            exc.sent = sent
            exc.may_have_applied = sent
            raise

    def write_coil(self, address: int, value: bool, unit: int | None = None):
        return self._write(mc.build_write_single_coil(address, value), unit)

    def write_register(self, address: int, value: int, unit: int | None = None):
        return self._write(mc.build_write_single_register(address, value), unit)

    def write_coils(self, address: int, values, unit: int | None = None):
        return self._write(mc.build_write_multiple_coils(address, values), unit)

    def write_registers(self, address: int, values, unit: int | None = None):
        return self._write(mc.build_write_multiple_registers(address, values), unit)

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    def read_device_identification(self, unit: int, read_code: int = 1,
                                   object_id: int = 0,
                                   timeout: float | None = None) -> dict:
        """Read Device Identification (FC 43 / MEI 14) for one unit."""
        # Stream access (codes 1-3) may need several transactions: the slave
        # sets More Follows and names the next object id (MB-AP 6.21).  [clause not verified]
        objects: dict[int, str] = {}
        result = None
        next_object = object_id
        for _ in range(16):
            pdu = mc.build_device_id_request(read_code, next_object)
            raw = self._exchange_pdu(pdu, unit, timeout=timeout,
                                     retries=0 if timeout is not None else None)
            result = mc.parse_device_id_response(raw)
            objects.update(result["objects"])
            if read_code == 4 or not result["more"] or result["next_object"] in objects:
                break
            next_object = result["next_object"]
        result["objects"] = objects
        result["named"] = {mc.DEVICE_ID_OBJECTS.get(k, f"Object{k}"): v
                           for k, v in objects.items()}
        return result

    # The four probes are sent as one burst on TCP.  Whichever answers first
    # tells us the unit is alive; FC 43/14 additionally tells us *what* it is,
    # which is what makes a scan result useful rather than just a number.
    DEFAULT_PROBE = (mc.FC_READ_HOLDING_REGISTERS, 0, 2)

    def _probe_pdus(self, probe=None) -> list[tuple[str, bytes]]:
        """The burst sent to each unit.  The operator's probe register, when
        one is given, goes first in place of holding register 0.

        First, because a serial gateway answers a pipeline one request at a
        time: Read Device Identification (optional, and a slave may leave it
        unanswered) ahead of it could cost the gateway's whole serial timeout
        before the probe was even forwarded, and a unit that answers FC 3 at
        once read as absent.  The identity request still follows, so a unit that
        answers it in time is still named.
        """
        function, address, count = probe or self.DEFAULT_PROBE
        pdus = [("probe", mc.build_read_request(function, address, count)),
                ("identity", mc.build_device_id_request(1, 0))]
        if (function, address) != (mc.FC_READ_INPUT_REGISTERS, 0):
            pdus.append(("input", mc.build_read_request(mc.FC_READ_INPUT_REGISTERS, 0, 2)))
        if (function, address) != (mc.FC_READ_COILS, 0):
            pdus.append(("coils", mc.build_read_request(mc.FC_READ_COILS, 0, 8)))
        return pdus

    @staticmethod
    def _exception_status(code: int) -> tuple[bool, str]:
        """Map a Modbus exception to (online, status).

        0x0B means a gateway answered for a target that did not: the unit is
        absent.  0x0A means the gateway itself cannot reach the path: that is a
        gateway fault worth showing.  0x06 means the slave is busy: it exists,
        so back off rather than declare it missing.
        """
        if code == 0x0B:
            return False, "absent"
        if code == 0x0A:
            return True, "gateway-fault"
        if code == 0x06:
            return True, "busy"
        return True, "exception"

    # Fewer octets than a unit id, a function code and one more byte can be
    # the transceiver turning round on an unbiased line, not a reply.
    GARBLED_MIN_OCTETS = 3

    def probe_unit(self, unit: int, timeout: float = 0.4, probe=None) -> dict:
        """Identify one unit id with a single round trip where possible."""
        started = time.perf_counter()
        result = {
            "unit": unit, "online": False, "response": "timeout", "status": "absent",
            "error": None, "code": None, "ms": 0, "identification": None,
            "answered": [],
        }
        try:
            self._refuse_broadcast(int(unit))
        except mc.ModbusError as exc:
            result["error"] = str(exc)
            result["status"] = "refused"
            return result

        if self.transport.kind == "tcp":
            pdus = self._probe_pdus(probe)
            adus = [mc.build_mbap(self._next_transaction(), unit, pdu) for _name, pdu in pdus]
            try:
                raws = self.transport.exchange_many(adus, timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                result["error"] = str(exc)
                result["connection_failed"] = True
                result["ms"] = round((time.perf_counter() - started) * 1000)
                return result
            if not any(raws) and getattr(self.transport, "peer_closed", False):
                result["connection_failed"] = True
            first_error = None
            identity = None
            # 0x0B: a gateway saying the target did not answer.  The unit
            # itself spoke only if a read came back with data or with an
            # exception of its own.
            gateway_says_absent = unit_spoke = False
            for index, ((name, pdu), raw) in enumerate(zip(pdus, raws)):
                # Log the probe like any other transaction, so a sweep shows up
                # in the Traffic panel instead of the panel looking dead.
                self._record(adus[index], raw or b"", unit, pdu, started,
                             None if raw else "timeout")
                if raw is None:
                    continue
                try:
                    _txn, _unit, response = mc.parse_mbap(raw)
                except Exception as exc:  # noqa: BLE001
                    first_error = first_error or str(exc)
                    continue
                if name == "identity":
                    # An exception reply to FC 43 is not presence: many
                    # gateways answer it themselves, for every unit id,
                    # instead of forwarding it.  The parser refuses an
                    # exception PDU, so only a real identification counts,
                    # and only once the reads have been looked at (below).
                    try:
                        identity = mc.parse_device_id_response(response)
                    except Exception:  # noqa: BLE001
                        continue
                    result["answered"].append(name)
                    continue
                try:
                    mc.parse_response(response)
                except mc.ModbusException as exc:
                    online, status = self._exception_status(exc.code)
                    result["answered"].append(name)
                    if exc.code == 0x0B:
                        gateway_says_absent = True
                    else:
                        unit_spoke = True
                    if online:
                        result["online"] = True
                        result["response"] = "exception"
                        result["status"] = status
                        result["code"] = exc.code
                        result["error"] = str(exc)
                    elif first_error is None:
                        first_error = str(exc)
                    continue
                except Exception as exc:  # noqa: BLE001
                    first_error = first_error or str(exc)
                    continue
                result["answered"].append(name)
                result["online"] = True
                unit_spoke = True
                if result["status"] == "absent":
                    result["status"] = "online"
                    result["response"] = "data"
            # An identification counts as presence unless the gateway said
            # 0x0B to the reads and the unit never spoke: then the gateway
            # answered FC 43 itself (pymodbus' server does, with no objects;
            # some gateways name themselves), and the unit is not there.
            if identity is not None and (unit_spoke or not gateway_says_absent):
                result["online"] = True
                result["identification"] = self._rest_of_identity(unit, identity, timeout)
                if result["status"] == "absent":
                    result["status"] = "online"
                    result["response"] = "data"
            if not result["online"] and first_error:
                result["error"] = first_error
            result["ms"] = round((time.perf_counter() - started) * 1000)
            return result

        # Serial: one request at a time, because the bus is shared.  The
        # probe's own timeout applies and a silent unit is asked once here
        # (scan() asks it again after the first pass): with the connection's
        # 2 s timeout and a retry, a 247-unit sweep of a quiet line took
        # 17 minutes.  A unit whose reply came back garbled
        # (bad CRC, cut short, another unit's frame) is there but unheard:
        # it is asked once more, and if it garbles again it is reported as
        # garbled rather than counted silent.
        function, address, count = probe or self.DEFAULT_PROBE
        for attempt in (1, 2):
            try:
                values = self.read(function, address, count, unit=unit,
                                   timeout=timeout, retries=0)
                result.update(online=True, response="data", status="online",
                              values=values, error=None)
            except mc.ModbusException as exc:
                online, status = self._exception_status(exc.code)
                result.update(online=online, response="exception", status=status,
                              code=exc.code, error=str(exc))
            except Exception as exc:  # noqa: BLE001
                result["error"] = str(exc)
                if int(getattr(exc, "heard", 0) or 0) >= self.GARBLED_MIN_OCTETS:
                    if attempt == 1:
                        result["retried"] = True
                        continue
                    result.update(response="garbled", status="garbled")
            break
        if result["online"]:
            try:
                ident = self.read_device_identification(unit, timeout=timeout)
                result["identification"] = ident["named"]
            except Exception:  # noqa: BLE001
                pass
        result["ms"] = round((time.perf_counter() - started) * 1000)
        return result

    def _rest_of_identity(self, unit: int, first: dict, timeout: float) -> dict:
        """The named objects of a probe's identification reply, plus the rest
        when the unit set More Follows (the burst carries the first request
        only, and a unit whose objects fill more than one reply would be
        named by its first objects alone).  If reading the rest fails, the
        objects already read are kept."""
        named = dict(first["named"])
        if first["more"] and first["next_object"] not in first["objects"]:
            try:
                rest = self.read_device_identification(unit, object_id=first["next_object"],
                                                       timeout=timeout)
                named.update(rest["named"])
            except Exception:  # noqa: BLE001  (the unit is named by what it sent)
                pass
        return named

    def probe(self, unit: int, function: int = mc.FC_READ_HOLDING_REGISTERS,
              address: int = 0, count: int = 1, timeout: float = 0.4) -> dict:
        """Ask one unit id whether it exists (single explicit read)."""
        old_timeout = self.timeout
        self.timeout = timeout
        started = time.perf_counter()
        try:
            values = self.read(function, address, count, unit=unit,
                               timeout=timeout, retries=0)
            return {"unit": unit, "online": True, "response": "data",
                    "values": values, "ms": round((time.perf_counter() - started) * 1000)}
        except mc.ModbusException as exc:
            online, status = self._exception_status(exc.code)
            return {"unit": unit, "online": online, "response": "exception",
                    "status": status, "error": str(exc), "code": exc.code,
                    "ms": round((time.perf_counter() - started) * 1000)}
        except Exception as exc:  # noqa: BLE001
            return {"unit": unit, "online": False, "response": "timeout",
                    "error": str(exc), "ms": round((time.perf_counter() - started) * 1000)}
        finally:
            self.timeout = old_timeout

    # Connections a unit sweep holds open at once, by the "Network load"
    # setting (the owner's decision B, PHASE5_PROPOSAL.md item B).  The first
    # is the master's own, so Gentle opens no other connection.  v1.9 opened
    # a new connection for every unit, 32 at once: many gateways accept only
    # a few, and some site BMSs hold one of them.
    SWEEP_CONNECTIONS = {"gentle": 1, "balanced": 4, "fast": 8}

    @classmethod
    def sweep_connections(cls, pace) -> int:
        """The sweep's width for a "Network load" setting; Balanced's for a
        setting that is missing or not one of the three."""
        return cls.SWEEP_CONNECTIONS.get(pace, cls.SWEEP_CONNECTIONS["balanced"])

    def _spawn(self):
        """Another master on a connection of its own, for one lane of a sweep."""
        info = self.transport.describe()
        if info.get("kind") != "tcp":
            return None
        transport = TcpTransport(info["host"], info["port"], timeout=self.timeout)
        return ModbusMaster(transport, unit=self.unit, timeout=self.timeout, retries=0)

    # A device frees a connection a moment after it is closed.  A sweep drops
    # its connection after a silent unit (exchange_many) and opens a new one
    # for the next unit at once, so a device that takes one or two
    # connections can refuse the new one only because the old one is not
    # freed yet.  Then the unit is asked again after this wait.  (The wait is
    # a judgement, not a figure from the Modbus documents.)
    RECONNECT_WAIT = 0.25

    def _probe_guarded(self, master, unit, timeout, probe) -> dict:
        try:
            result = master.probe_unit(unit, timeout, probe)
        except Exception as exc:  # noqa: BLE001 (re-asked on the master's own connection)
            return {"unit": unit, "online": False, "response": "error", "status": "error",
                    "error": str(exc), "connection_failed": True}
        dropped = getattr(master.transport, "dropped_recently", None)
        if result.get("connection_failed") and dropped is not None and dropped():
            time.sleep(self.RECONNECT_WAIT)
            try:
                result = master.probe_unit(unit, timeout, probe)
            except Exception as exc:  # noqa: BLE001 (as above)
                return {"unit": unit, "online": False, "response": "error",
                        "status": "error", "error": str(exc), "connection_failed": True}
        return result

    def _sweep_tcp(self, units: list, timeout: float, probe, width: int) -> list[dict]:
        """Probe *units* on *width* connections at once, one unit at a time on
        each.  The master's own connection is the first lane; the others are
        opened for the sweep and closed after it.

        A lane whose connection the device refuses (it takes only a few)
        stops, and gives its unit back for the other lanes to ask: a refused
        connection says nothing about the unit.
        """
        pending = deque(units)
        done: dict[int, dict] = {}
        lock = threading.Lock()

        def take():
            with lock:
                return pending.popleft() if pending else None

        def own_lane():
            while (unit := take()) is not None:
                result = self._probe_guarded(self, unit, timeout, probe)
                with lock:
                    done[unit] = result

        def extra_lane():
            master = self._spawn()
            if master is None:
                return
            try:
                while (unit := take()) is not None:
                    result = self._probe_guarded(master, unit, timeout, probe)
                    # The lane's frames belong in the panel, as they happen.
                    self._merge_traffic(master.recent_traffic(self.TRAFFIC_MAX))
                    master.clear_traffic()
                    with lock:
                        if result.get("connection_failed"):
                            pending.appendleft(unit)
                            return
                        done[unit] = result
            finally:
                master.close()

        # The master's own connection first, so a device that takes one
        # connection gives it to this one rather than to a lane.
        opener = getattr(self.transport, "open", None)
        if opener is not None:
            opener()
        lanes = [threading.Thread(target=extra_lane, daemon=True,
                                  name=f"modbus-sweep-{n}")
                 for n in range(1, max(1, min(width, len(units))))]
        for lane in lanes:
            lane.start()
        own_lane()
        for lane in lanes:
            lane.join()
        # A unit given back after the master's own lane had finished.
        own_lane()
        return [done[unit] for unit in units]

    def scan(self, units=None, function: int = mc.FC_READ_HOLDING_REGISTERS,
             address: int = 0, count: int = 1, timeout: float = 0.4,
             workers: int = 4, identify: bool = True) -> list[dict]:
        """Sweep a range of unit ids.

        On TCP the sweep runs on *workers* connections at once (the API takes
        1, 4 or 8 from the "Network load" setting), the first of them the
        master's own.  Each connection asks one unit at a time with a single
        pipelined burst, so a unit costs one round trip and an absent unit the
        probe's timeout.  On a serial bus the sweep is sequential by physics.
        """
        units = list(range(1, 248)) if units is None else list(units)
        probe = (function, address, count)
        results: list[dict] = []
        if self.transport.kind == "rtu":
            def ask(unit):
                result = self.probe_unit(unit, timeout, probe)
                if getattr(self.transport, "link_state", "up") != "up":
                    # Every unit would look absent: say what really happened.
                    raise mc.LinkLostError(self.transport.link_error
                                           or "The RS-485 converter stopped responding.")
                return result

            results = [ask(unit) for unit in units]
            # One frame lost to noise is enough to miss a unit.  The silent
            # ones are asked once more, after the pass rather than at once, so
            # that a burst of noise does not take both requests.
            for index, first in enumerate(results):
                if first["status"] == "absent":
                    results[index] = ask(first["unit"])
                    results[index]["retried"] = True
            return results

        results = self._sweep_tcp(units, timeout, probe, max(1, int(workers)))
        # Many PLCs and gateways accept only a handful of TCP connections at
        # once and refuse or reset the rest.  A refused probe says nothing
        # about the unit, so ask those again one at a time on the master's own
        # connection (the sweep's other connections are closed by now)
        # instead of reporting them absent.
        retry = [r["unit"] for r in results if r.get("connection_failed")]
        if retry:
            by_unit = {r["unit"]: r for r in results}
            for unit in retry:
                again = self._probe_guarded(self, unit, timeout, probe)
                again["retried"] = True
                by_unit[unit] = again
            results = list(by_unit.values())
        results.sort(key=lambda item: item["unit"])
        return results

    def close(self):
        self.transport.close()
