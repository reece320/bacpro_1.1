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

    def exchange(self, adu: bytes, timeout: float | None = None) -> bytes:
        """Send one request and return *its* reply.

        The reply is matched on the MBAP transaction id.  A reply that arrives
        after its request timed out used to be read as the answer to the next
        request, and every value from then on belonged to the register before
        -- wrong data on screen, and an acknowledgement for the wrong write.
        Stale frames are now skipped, and any failure closes the socket so
        nothing late can leak into the next exchange.
        """
        want = struct.unpack(">H", adu[:2])[0] if len(adu) >= 2 else None
        with self._lock:
            self._connect()
            try:
                if timeout is not None:
                    self._sock.settimeout(timeout)
                deadline = time.monotonic() + (timeout if timeout is not None
                                               else self.timeout)
                self._sock.sendall(adu)
                while True:
                    header = self._recv_exact(7)
                    if len(header) < 7:
                        raise mc.ModbusError("connection closed before MBAP header")
                    txn, _proto, length, _unit = struct.unpack(">HHHB", header)
                    if not 1 <= length <= 254:
                        raise mc.ModbusError("malformed MBAP length")
                    body = self._recv_exact(length - 1)
                    if len(body) < length - 1:
                        raise mc.ModbusError("connection closed mid-frame")
                    if want is None or txn == want:
                        return header + body
                    if time.monotonic() >= deadline:
                        raise mc.ModbusError("timed out waiting for the slave")
            except Exception:
                self.close()
                raise
            finally:
                if self._sock is not None and timeout is not None:
                    try:
                        self._sock.settimeout(self.timeout)
                    except OSError:
                        pass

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
                except (socket.timeout, OSError):
                    if time.monotonic() >= deadline:
                        break
                    continue
                if len(header) < 7:
                    break
                txn, _proto, length, _unit = struct.unpack(">HHHB", header)
                body = self._recv_exact(max(0, length - 1))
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
    kind = "rtu"

    def __init__(self, port: str, baudrate: int = 9600, parity: str = "N",
                 stopbits: int = 1, bytesize: int = 8, timeout: float = 1.0):
        try:
            import serial  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise mc.ModbusError(
                "pyserial is required for Modbus RTU; install pyserial") from exc
        import serial

        self.port = port
        self.baudrate = int(baudrate)
        self.timeout = timeout
        self._serial = serial.Serial(
            port=port, baudrate=int(baudrate), bytesize=int(bytesize),
            parity=str(parity).upper()[:1] or "N", stopbits=int(stopbits),
            timeout=timeout, write_timeout=timeout,
        )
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

    def exchange(self, adu: bytes, timeout: float | None = None) -> bytes:
        wait = self.timeout if timeout is None else max(0.02, float(timeout))
        with self._lock:
            # Honour the silent interval before starting a new frame.
            time.sleep(getattr(self, "_frame_gap", 0.004))
            self._serial.reset_input_buffer()
            self._serial.write(adu)
            self._serial.flush()
            head = self._read_exact(3, wait)
            if len(head) < 3:
                raise mc.ModbusError("timed out waiting for the slave")
            if head[0] != adu[0] or (head[1] & 0x7F) != adu[1]:
                # A late reply from the previous unit, or another master on the
                # bus.  Never hand it back as this request's answer.
                self._drain()
                raise mc.ModbusError(
                    f"reply from unit {head[0]} function {head[1]:#04x} does not "
                    "match the request")
            function = head[1]
            if function & 0x80:
                tail = self._read_exact(2, wait)
            elif function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS,
                              mc.FC_READ_HOLDING_REGISTERS, mc.FC_READ_INPUT_REGISTERS):
                tail = self._read_exact(head[2] + 2, wait)
            elif function == mc.FC_READ_DEVICE_IDENTIFICATION:
                # Variable length with no byte count up front: read until the
                # line goes quiet.  Reading a fixed five octets truncated every
                # identification reply, so RTU devices never showed a name.
                tail = self._read_until_quiet(wait)
            else:
                tail = self._read_exact(5, wait)
            return head + tail

    def _read_exact(self, count: int, timeout: float | None = None) -> bytes:
        chunks = bytearray()
        deadline = time.time() + max(0.05, self.timeout if timeout is None else timeout)
        while len(chunks) < count and time.time() < deadline:
            chunk = self._serial.read(count - len(chunks))
            if chunk:
                chunks.extend(chunk)
        return bytes(chunks)

    def _read_until_quiet(self, timeout: float) -> bytes:
        chunks = bytearray()
        gap = max(0.02, self._frame_gap * 2)
        deadline = time.time() + max(0.05, timeout)
        last = time.time()
        while time.time() < deadline:
            waiting = getattr(self._serial, "in_waiting", 0) or 0
            if waiting:
                chunks.extend(self._serial.read(waiting))
                last = time.time()
                continue
            if chunks and time.time() - last >= gap:
                break
            time.sleep(0.002)
        return bytes(chunks)

    def _drain(self):
        time.sleep(max(0.01, self._frame_gap * 4))
        try:
            self._serial.reset_input_buffer()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            self._serial.close()
        except Exception:
            pass

    def describe(self) -> dict:
        return {"kind": "rtu", "port": self.port, "baudrate": self.baudrate}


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

    # ------------------------------------------------------------------
    # Low level
    # ------------------------------------------------------------------
    def _next_transaction(self) -> int:
        with self._lock:
            self._transaction = (self._transaction + 1) & 0xFFFF
            return self._transaction

    # Function codes that only read.  Only these are ever retried: repeating a
    # write that timed out can apply it twice (a pulse, a counter reset, a
    # toggle), so a failed write is reported, never re-sent.
    READ_FUNCTIONS = {mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS,
                      mc.FC_READ_HOLDING_REGISTERS, mc.FC_READ_INPUT_REGISTERS,
                      mc.FC_READ_DEVICE_IDENTIFICATION}

    def check_unit(self, unit: int) -> int:
        """Unit 0 is broadcast: every slave on the bus obeys it and none
        answers.  It is never sent.  TCP also allows 255 (the "this device"
        address of a native Modbus/TCP server)."""
        unit = int(unit)
        allowed = 1 <= unit <= 247 or (unit == 255 and self.transport.kind == "tcp")
        if not allowed:
            raise mc.ModbusError(f"unit id {unit} is not allowed (use 1-247"
                                 + (", or 255 for a TCP device" if self.transport.kind == "tcp"
                                    else "") + "; 0 is broadcast)")
        return unit

    def _exchange_pdu(self, pdu: bytes, unit: int | None = None,
                      timeout: float | None = None,
                      retries: int | None = None) -> bytes:
        unit = self.check_unit(self.unit if unit is None else unit)
        if retries is None:
            retries = self.retries if pdu and pdu[0] in self.READ_FUNCTIONS else 0

        last_error: Exception | None = None
        started = time.perf_counter()
        adu = b""
        for _attempt in range(max(0, retries) + 1):
            # A fresh transaction id per attempt, so a late reply to the first
            # attempt can never be taken for the answer to the retry.
            if self.transport.kind == "tcp":
                adu = mc.build_mbap(self._next_transaction(), unit, pdu)
            else:
                adu = mc.build_rtu(unit, pdu)
            started = time.perf_counter()
            try:
                with self._exchange_lock:
                    raw = self.transport.exchange(adu, timeout=timeout)
                if self.transport.kind == "tcp":
                    _txn, _unit, response = mc.parse_mbap(raw)
                else:
                    _unit, response = mc.parse_rtu(raw)
                self._record(adu, raw, unit, pdu, started, None)
                return response
            except mc.ModbusException as exc:
                self._record(adu, b"", unit, pdu, started, str(exc))
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(0.05)
        message = str(last_error) if last_error else "no response"
        self._record(adu, b"", unit, pdu, started, message)
        raise mc.ModbusError(message)

    # ------------------------------------------------------------------
    # Traffic log
    # ------------------------------------------------------------------
    def _record(self, request: bytes, response: bytes, unit: int,
                pdu: bytes, started: float, error) -> None:
        try:
            self.traffic.append({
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
            })
        except Exception:  # noqa: BLE001 - logging must never break a read
            pass

    def recent_traffic(self, limit: int = 60) -> list:
        items = list(self.traffic)
        return items[-max(1, int(limit)):]

    def clear_traffic(self) -> None:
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
        merged = list(self.traffic) + list(entries)
        merged.sort(key=lambda item: item.get("t", 0.0))
        self.traffic.clear()
        for item in merged[-self.TRAFFIC_MAX:]:
            self.traffic.append(item)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def read(self, function: int, address: int, count: int,
             unit: int | None = None):
        pdu = mc.build_read_request(function, address, count)
        response = self._exchange_pdu(pdu, unit)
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
        raw = self._exchange_pdu(pdu, unit)
        return mc.parse_device_id_response(raw)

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

    def probe_unit(self, unit: int, timeout: float = 0.4,
                   function: int = mc.FC_READ_HOLDING_REGISTERS,
                   address: int = 0, count: int = 1,
                   identify: bool = True) -> dict:
        """Ask one unit id whether it exists, with ONE request.

        Any answer -- data or a Modbus exception other than 0x0B -- proves the
        unit is there, so one read is enough.  The sweep used to pipeline four
        requests per unit over 32 parallel connections: 128 requests queued
        at once on a gateway that is also serving the BMS, and on a TCP-to-RTU
        gateway every one of them a serial-bus timeout for an absent unit.
        Identification (FC 43/14) is asked only of a unit that answered.
        """
        started = time.perf_counter()
        result = {
            "unit": unit, "online": False, "response": "timeout", "status": "absent",
            "error": None, "code": None, "ms": 0, "identification": None,
            "answered": [],
        }
        try:
            pdu = mc.build_read_request(function, address, count)
            values = mc.parse_response(self._exchange_pdu(pdu, unit, timeout=timeout,
                                                          retries=0))
            result.update(online=True, response="data", status="online",
                          values=values[:count])
            result["answered"].append("read")
        except mc.ModbusException as exc:
            online, status = self._exception_status(exc.code)
            result.update(online=online, response="exception", status=status,
                          code=exc.code, error=str(exc))
            result["answered"].append("read")
        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)
        if result["online"] and identify:
            try:
                raw = self._exchange_pdu(mc.build_device_id_request(1, 0), unit,
                                         timeout=timeout, retries=0)
                ident = mc.parse_device_id_response(raw)
                result["identification"] = ident["named"]
                result["answered"].append("identity")
            except Exception:  # noqa: BLE001 - FC 43 is optional
                pass
        result["ms"] = round((time.perf_counter() - started) * 1000)
        return result

    def probe(self, unit: int, function: int = mc.FC_READ_HOLDING_REGISTERS,
              address: int = 0, count: int = 1, timeout: float = 0.4) -> dict:
        """Ask one unit id whether it exists (single explicit read)."""
        result = self.probe_unit(unit, timeout, function, address, count,
                                 identify=False)
        out = {"unit": unit, "online": result["online"],
               "response": result["response"], "ms": result["ms"]}
        for key in ("values", "status", "error", "code"):
            if result.get(key) is not None:
                out[key] = result[key]
        return out

    def _spawn(self):
        """A second master on its own TCP connection, for a parallel sweep."""
        info = self.transport.describe()
        if info.get("kind") != "tcp":
            return None
        transport = TcpTransport(info["host"], info["port"], timeout=self.timeout)
        return ModbusMaster(transport, unit=self.unit, timeout=self.timeout, retries=0)

    def scan(self, units=None, function: int = mc.FC_READ_HOLDING_REGISTERS,
             address: int = 0, count: int = 1, timeout: float = 0.4,
             workers: int = 2, identify: bool = True) -> list[dict]:
        """Sweep a range of unit ids.

        Serial: one unit at a time, as the bus demands.  TCP: ``workers``
        connections, each kept open for its share of the sweep (a connection
        per probe is 247 connect/close cycles on a gateway with a handful of
        connection slots, some of which the site BMS is using).  Each
        connection has one request outstanding at a time.
        """
        units = list(range(1, 248)) if units is None else list(units)
        if self.transport.kind == "rtu" or workers <= 1 or len(units) <= 1:
            return [self.probe_unit(u, timeout, function, address, count, identify)
                    for u in units]

        workers = max(1, min(int(workers), 16, len(units)))
        lanes = [units[i::workers] for i in range(workers)]
        results: list[dict] = []

        def lane(chunk, use_self):
            master = self if use_self else self._spawn()
            out = []
            try:
                for unit in chunk:
                    try:
                        out.append(master.probe_unit(unit, timeout, function,
                                                     address, count, identify))
                    except Exception as exc:  # noqa: BLE001
                        out.append({"unit": unit, "online": False,
                                    "response": "error", "status": "error",
                                    "error": str(exc)})
            finally:
                if not use_self:
                    self._merge_traffic(master.recent_traffic(self.TRAFFIC_MAX))
                    master.close()
            return out

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(lane, chunk, index == 0)
                       for index, chunk in enumerate(lanes)]
            for future in as_completed(futures):
                results.extend(future.result())
        results.sort(key=lambda item: item["unit"])
        return results

    def close(self):
        self.transport.close()
