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
from concurrent.futures import ThreadPoolExecutor, as_completed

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

    def _connect(self):
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock

    def exchange(self, adu: bytes) -> bytes:
        with self._lock:
            self._connect()
            self._sock.sendall(adu)
            header = self._recv_exact(7)
            if len(header) < 7:
                raise mc.ModbusError("connection closed before MBAP header")
            _txn, _proto, length, _unit = struct.unpack(">HHHB", header)
            body = self._recv_exact(max(0, length - 1))
            return header + body

    def exchange_many(self, adus: list[bytes], timeout: float | None = None) -> list[bytes | None]:
        """Send several ADUs back to back, then collect the replies.

        Modbus/TCP is a pipelined protocol: the transaction id in the MBAP
        header lets a master have many requests in flight on one socket.  A
        unit sweep therefore costs one round trip rather than four, and a unit
        that does not exist costs one timeout rather than four.
        """
        if not adus:
            return []
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        with self._lock:
            self._connect()
            try:
                self._sock.sendall(b"".join(adus))
            except OSError:
                self.close()
                return [None] * len(adus)
            wanted = {}
            for adu in adus:
                if len(adu) >= 2:
                    wanted[struct.unpack(">H", adu[:2])[0]] = None
            results: dict[int, bytes] = {}
            while len(results) < len(wanted):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    self._sock.settimeout(min(remaining, 0.25))
                    header = self._recv_exact(7)
                except (socket.timeout, OSError, mc.ModbusError):
                    # _recv_exact reports a quiet slice as ModbusError.  It used
                    # to escape here, so the first quiet 250 ms ended the whole
                    # probe: a unit answering in 300 ms was called absent even
                    # with a 1 s scan timeout, and the probe logged nothing.
                    if time.monotonic() >= deadline:
                        break
                    continue
                if len(header) < 7:
                    break
                txn, _proto, length, _unit = struct.unpack(">HHHB", header)
                try:
                    self._sock.settimeout(max(0.05, deadline - time.monotonic()))
                    body = self._recv_exact(max(0, length - 1))
                except (socket.timeout, OSError, mc.ModbusError):
                    break
                if len(body) < max(0, length - 1):
                    break
                if txn in wanted:
                    results[txn] = header + body
            try:
                self._sock.settimeout(self.timeout)
            except OSError:
                pass
        return [results.get(struct.unpack(">H", a[:2])[0]) if len(a) >= 2 else None
                for a in adus]

    def _recv_exact(self, count: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < count:
            try:
                chunk = self._sock.recv(count - len(chunks))
            except socket.timeout:
                raise mc.ModbusError("timed out waiting for the slave")
            if not chunk:
                break
            chunks.extend(chunk)
        return bytes(chunks)

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def describe(self) -> dict:
        return {"kind": "tcp", "host": self.host, "port": self.port}


class RtuTransport(ModbusTransport):
    """Modbus RTU over a serial port (typically a USB RS-485 converter).

    The port is opened through :func:`bacnet.rs485.open_port`, which lowers an
    FTDI adapter's latency timer (the NOVUS USB-i485 is FTDI based), refuses a
    port that bacpro's MS/TP link already holds, and turns OS errors into
    sentences an operator can act on.
    """

    kind = "rtu"
    OWNER = "Modbus RTU"

    def __init__(self, port: str, baudrate: int = 9600, parity: str = "N",
                 stopbits: int = 1, bytesize: int = 8, timeout: float = 1.0,
                 serial_factory=None, direction: str = "auto"):
        from bacnet import rs485

        self.port = port
        self.baudrate = int(baudrate)
        self.parity = (str(parity or "N").upper()[:1]) or "N"
        if self.parity not in ("N", "E", "O", "M", "S"):
            raise mc.ModbusError("parity must be N, E or O")
        self.stopbits = int(stopbits)
        if self.stopbits not in (1, 2):
            raise mc.ModbusError("stop bits must be 1 or 2")
        self.bytesize = int(bytesize)
        if self.bytesize not in (7, 8):
            raise mc.ModbusError("data bits must be 7 or 8")
        self.timeout = timeout
        # None: unknown yet; True: the adapter hands back our own request
        # before the reply (2-wire converters with the receiver always on).
        self.echo = None
        self._serial_factory = serial_factory
        self.direction = direction
        # "up", or "lost" after the converter failed (unplugged, driver
        # fault); the next request reopens it, under a new name if need be.
        self.link_state = "up"
        self.link_error: str | None = None
        self.reconnects = 0
        rs485.claim(port, self.OWNER)
        try:
            self._serial, self.adapter = self._open(port)
        except Exception:
            rs485.release(port, self.OWNER)
            raise
        self._lock = threading.Lock()
        # Modbus RTU defines a frame boundary as 3.5 character times of silence.
        # A slave that has only just finished its reply is still parsing; writing
        # into that gap makes it treat our request as a continuation and the CRC
        # fails.  At 9600 baud 3.5 chars is ~4 ms, at 115200 it is ~0.3 ms -- so
        # compute it rather than guessing a fixed sleep.
        self._frame_gap = max(0.0015, (3.5 * 11) / float(self.baudrate))
        time.sleep(0.05)
        try:
            self._serial.reset_input_buffer()
        except Exception:
            pass

    def _open(self, device: str):
        from bacnet import rs485
        return rs485.open_port(
            device, self.baudrate, parity=self.parity, stopbits=self.stopbits,
            bytesize=self.bytesize, timeout=0.02, write_timeout=max(1.0, self.timeout),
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
        if self._serial_factory is not None and device is None:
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
            self._frame_gap = max(0.0015, (3.5 * 11) / float(self.baudrate))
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
            if len(buf) < 8 or buf[2] != mc.MEI_READ_DEVICE_ID:
                return None
            pos, objects = 8, buf[7]
            for _ in range(objects):
                if len(buf) < pos + 2:
                    return None
                pos += 2 + buf[pos + 1]
            return pos + 2
        return None

    def exchange(self, adu: bytes, timeout: float | None = None,
                 expect_reply: bool = True, settle: float = 0.1) -> bytes:
        with self._lock:
            if getattr(self, "_serial", None) is None:
                self._reopen()
            try:
                return self._exchange_locked(adu, timeout, expect_reply, settle)
            except mc.ModbusError:
                raise
            except Exception as exc:  # noqa: BLE001 - SerialException, OSError, ...
                raise self._link_lost(exc) from exc

    def _exchange_locked(self, adu: bytes, timeout: float | None,
                         expect_reply: bool, settle: float = 0.1) -> bytes:
        # Honour the silent interval before starting a new frame.
        time.sleep(getattr(self, "_frame_gap", 0.004))
        self._serial.reset_input_buffer()
        control = getattr(self._serial, "bacpro_direction", None)
        if control is not None:
            control.before_tx(self._serial)
        self._serial.write(adu)
        on_wire = time.perf_counter() + 0.001 + len(adu) * self._char_time()
        if control is not None and control.manual:
            control.after_tx(self._serial, on_wire, time.perf_counter)
        if not expect_reply:
            # Broadcast (unit 0): slaves act but never answer.  Leave the
            # turnaround delay the standard asks for before the next frame.
            time.sleep(max(0.0, on_wire - time.perf_counter()) + settle)
            return b""
        # No flush(): on Windows pyserial's flush() polls in 50 ms steps.
        # The read deadline below allows for the time on the wire instead.
        reply = self._receive(bytes(adu), timeout)
        if len(reply) < 3:
            raise mc.ModbusError("timed out waiting for the slave")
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
        timeout = max(0.05, float(self.timeout if timeout is None else timeout))
        deadline = time.monotonic() + len(adu) * self._char_time() + timeout
        ambiguous = len(adu) > 1 and adu[1] in (mc.FC_WRITE_SINGLE_COIL,
                                                mc.FC_WRITE_SINGLE_REGISTER)
        echo = getattr(self, "echo", None)
        checking = echo is not False      # the first octets may be our own request
        buf = bytearray()
        last_rx = None
        gap = self._silence_gap()
        while True:
            if checking:
                n = len(buf)
                if n and bytes(buf) != adu[:n]:
                    checking = False      # the slave's reply, not an echo
                    if echo is None and not ambiguous:
                        self.echo = echo = False
                elif n >= len(adu):
                    if ambiguous and not echo:
                        # FC 05/06 replies repeat the request byte for byte;
                        # without proof of an echo this copy is the reply.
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
            if self._serial is not None:
                self._serial.close()
        except Exception:
            pass
        self._serial = None
        try:
            from bacnet import rs485
            rs485.release(self.port, self.OWNER)
        except Exception:
            pass

    def describe(self) -> dict:
        info = {"kind": "rtu", "port": self.port, "baudrate": self.baudrate,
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
        self.unit = int(unit) & 0xFF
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

    def _exchange_pdu(self, pdu: bytes, unit: int | None = None,
                      timeout: float | None = None,
                      retries: int | None = None) -> bytes:
        """One transaction.  *timeout* / *retries* override the connection's
        for this call only (a unit sweep must not wait a full read timeout,
        twice, for every absent unit)."""
        unit = self.unit if unit is None else (int(unit) & 0xFF)
        rtu = self.transport.kind != "tcp"
        if not rtu:
            adu = mc.build_mbap(self._next_transaction(), unit, pdu)
        else:
            adu = mc.build_rtu(unit, pdu)
        if rtu and unit == 0:
            # RTU broadcast: every slave acts on it, none may answer.
            started = time.perf_counter()
            with self._exchange_lock:
                self.transport.exchange(adu, expect_reply=False)
            self._record(adu, b"", unit, pdu, started, None)
            return pdu

        attempts = (self.retries if retries is None else max(0, int(retries))) + 1
        last_error: Exception | None = None
        for _attempt in range(attempts):
            started = time.perf_counter()
            try:
                with self._exchange_lock:
                    if timeout is not None and rtu:
                        raw = self.transport.exchange(adu, timeout=timeout)
                    elif timeout is not None:
                        raw = self._tcp_exchange(adu, timeout)
                    else:
                        raw = self.transport.exchange(adu)
                if self.transport.kind == "tcp":
                    _txn, _unit, response = mc.parse_mbap(raw)
                else:
                    _unit, response = mc.parse_rtu(raw)
                self._record(adu, raw, unit, pdu, started, None)
                return response
            except (mc.ModbusException, mc.LinkLostError) as exc:
                # A Modbus exception is the slave's answer, and a lost
                # converter will not come back for a retry: report at once.
                self._record(adu, b"", unit, pdu, started, str(exc))
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(0.05)
        message = str(last_error) if last_error else "no response"
        self._record(adu, b"", unit, pdu, started, message)
        raise mc.ModbusError(message)

    def _tcp_exchange(self, adu: bytes, timeout: float) -> bytes:
        transport = self.transport
        old = transport.timeout
        transport.timeout = timeout
        try:
            if transport._sock is not None:
                transport._sock.settimeout(timeout)
            return transport.exchange(adu)
        except Exception:
            transport.close()          # a late reply must not answer the next request
            raise
        finally:
            transport.timeout = old
            if transport._sock is not None:
                transport._sock.settimeout(old)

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
        response = self._exchange_pdu(pdu, unit, timeout, retries)
        values = mc.parse_response(response)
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
    def write_coil(self, address: int, value: bool, unit: int | None = None):
        pdu = mc.build_write_single_coil(address, value)
        return mc.parse_response(self._exchange_pdu(pdu, unit))

    def write_register(self, address: int, value: int, unit: int | None = None):
        pdu = mc.build_write_single_register(address, value)
        return mc.parse_response(self._exchange_pdu(pdu, unit))

    def write_coils(self, address: int, values, unit: int | None = None):
        pdu = mc.build_write_multiple_coils(address, values)
        return mc.parse_response(self._exchange_pdu(pdu, unit))

    def write_registers(self, address: int, values, unit: int | None = None):
        pdu = mc.build_write_multiple_registers(address, values)
        return mc.parse_response(self._exchange_pdu(pdu, unit))

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    def read_device_identification(self, unit: int, read_code: int = 1,
                                   object_id: int = 0,
                                   timeout: float | None = None) -> dict:
        """Read Device Identification (FC 43 / MEI 14) for one unit."""
        pdu = mc.build_device_id_request(read_code, object_id)
        raw = self._exchange_pdu(pdu, unit, timeout, 0 if timeout is not None else None)
        return mc.parse_device_id_response(raw)

    # The four probes are sent as one burst on TCP.  Whichever answers first
    # tells us the unit is alive; FC 43/14 additionally tells us *what* it is,
    # which is what makes a scan result useful rather than just a number.
    def _probe_pdus(self) -> list[tuple[str, bytes]]:
        return [
            ("identity", mc.build_device_id_request(1, 0)),
            ("holding", mc.build_read_request(mc.FC_READ_HOLDING_REGISTERS, 0, 2)),
            ("input", mc.build_read_request(mc.FC_READ_INPUT_REGISTERS, 0, 2)),
            ("coils", mc.build_read_request(mc.FC_READ_COILS, 0, 8)),
        ]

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

    def probe_unit(self, unit: int, timeout: float = 0.4) -> dict:
        """Identify one unit id with a single round trip where possible."""
        started = time.perf_counter()
        result = {
            "unit": unit, "online": False, "response": "timeout", "status": "absent",
            "error": None, "code": None, "ms": 0, "identification": None,
            "answered": [],
        }

        if self.transport.kind == "tcp":
            pdus = self._probe_pdus()
            adus = [mc.build_mbap(self._next_transaction(), unit, pdu) for _name, pdu in pdus]
            try:
                raws = self.transport.exchange_many(adus, timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                result["error"] = str(exc)
                result["ms"] = round((time.perf_counter() - started) * 1000)
                return result
            first_error = None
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
                    try:
                        ident = mc.parse_device_id_response(response)
                    except mc.ModbusException as exc:
                        online, status = self._exception_status(exc.code)
                        result["answered"].append(name)
                        if online:
                            result["online"] = True
                            result["response"] = "exception"
                            result["status"] = status
                            result["code"] = exc.code
                            result["error"] = str(exc)
                        continue
                    except Exception:  # noqa: BLE001
                        continue
                    result["answered"].append(name)
                    result["online"] = True
                    result["identification"] = ident["named"]
                    if result["status"] == "absent":
                        result["status"] = "online"
                        result["response"] = "data"
                    continue
                try:
                    mc.parse_response(response)
                except mc.ModbusException as exc:
                    online, status = self._exception_status(exc.code)
                    result["answered"].append(name)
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
                if result["status"] == "absent":
                    result["status"] = "online"
                    result["response"] = "data"
            if not result["online"] and first_error:
                result["error"] = first_error
            result["ms"] = round((time.perf_counter() - started) * 1000)
            return result

        # Serial: one request at a time, because the bus is shared.  Each
        # probe gets the sweep's short timeout and no retry: an absent unit
        # costs one timeout, not two full read timeouts.
        try:
            values = self.read(mc.FC_READ_HOLDING_REGISTERS, 0, 2, unit=unit,
                               timeout=timeout, retries=0)
            result.update(online=True, response="data", status="online", values=values)
        except mc.ModbusException as exc:
            online, status = self._exception_status(exc.code)
            result.update(online=online, response="exception", status=status,
                          code=exc.code, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)
        if result["online"]:
            try:
                ident = self.read_device_identification(unit, timeout=timeout)
                result["identification"] = ident["named"]
            except Exception:  # noqa: BLE001
                pass
        result["ms"] = round((time.perf_counter() - started) * 1000)
        return result

    def probe(self, unit: int, function: int = mc.FC_READ_HOLDING_REGISTERS,
              address: int = 0, count: int = 1, timeout: float = 0.4) -> dict:
        """Ask one unit id whether it exists (single explicit read)."""
        started = time.time()
        try:
            values = self.read(function, address, count, unit=unit,
                               timeout=timeout, retries=0)
            return {"unit": unit, "online": True, "response": "data",
                    "values": values, "ms": round((time.time() - started) * 1000)}
        except mc.ModbusException as exc:
            online, status = self._exception_status(exc.code)
            return {"unit": unit, "online": online, "response": "exception",
                    "status": status, "error": str(exc), "code": exc.code,
                    "ms": round((time.time() - started) * 1000)}
        except Exception as exc:  # noqa: BLE001
            return {"unit": unit, "online": False, "response": "timeout",
                    "error": str(exc), "ms": round((time.time() - started) * 1000)}

    def _spawn(self):
        """A throwaway master on its own TCP connection, for parallel scans."""
        info = self.transport.describe()
        if info.get("kind") != "tcp":
            return None
        transport = TcpTransport(info["host"], info["port"], timeout=self.timeout)
        return ModbusMaster(transport, unit=self.unit, timeout=self.timeout, retries=0)

    def _probe_isolated(self, unit, timeout, identify):
        master = self._spawn()
        if master is None:
            return self.probe_unit(unit, timeout)
        try:
            return master.probe_unit(unit, timeout)
        finally:
            # Carry the probe's frames back to the master the panel is bound
            # to; the throwaway connection is about to be closed and its log
            # would go with it.
            self._merge_traffic(master.recent_traffic(self.TRAFFIC_MAX))
            master.close()

    def scan(self, units=None, function: int = mc.FC_READ_HOLDING_REGISTERS,
             address: int = 0, count: int = 1, timeout: float = 0.4,
             workers: int = 32, identify: bool = True) -> list[dict]:
        """Sweep a range of unit ids.

        On TCP the sweep runs 32 units wide and each unit costs one pipelined
        round trip, so all 247 ids finish in a couple of seconds on a healthy
        gateway.  On a serial bus the sweep is sequential by physics.
        """
        units = list(range(1, 248)) if units is None else list(units)
        results: list[dict] = []
        if self.transport.kind == "rtu":
            for unit in units:
                results.append(self.probe_unit(unit, timeout))
                if getattr(self.transport, "link_state", "up") != "up":
                    # Every unit would look absent: say what really happened.
                    raise mc.LinkLostError(self.transport.link_error
                                           or "The RS-485 converter stopped responding.")
            return results

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {
                pool.submit(self._probe_isolated, unit, timeout, identify): unit
                for unit in units
            }
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:  # noqa: BLE001
                    results.append({"unit": futures[future], "online": False,
                                    "response": "error", "status": "error",
                                    "error": str(exc)})
        results.sort(key=lambda item: item["unit"])
        return results

    def close(self):
        self.transport.close()
