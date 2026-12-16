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
        # Set when the slave refused, reset or closed the connection (rather
        # than simply not answering in time): a scan re-asks those units.
        self.peer_closed = False

    def _connect(self):
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock

    # MBAP Length counts the unit id plus the PDU (MB-TCP 3.1.3): at least a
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

        Modbus Messaging on TCP/IP 3.1.3: the transaction identifier pairs a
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
                self._connect()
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
                        break
                    if frame[0] in wanted:
                        results[frame[0]] = frame[1]
            except (mc.ModbusError, OSError) as exc:
                if isinstance(exc, OSError) or "closed" in str(exc):
                    self.peer_closed = True
                self.close()
        return [results.get(struct.unpack(">H", a[:2])[0]) if len(a) >= 2 else None
                for a in adus]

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
        self.parity = str(parity).upper()[:1] or "N"
        self.stopbits = int(stopbits)
        self.bytesize = int(bytesize)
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
        self._frame_gap = self._gap_for(self.baudrate)
        time.sleep(0.05)
        try:
            self._serial.reset_input_buffer()
        except Exception:
            pass

    @staticmethod
    def _gap_for(baudrate: float) -> float:
        """t3.5 per Modbus over Serial Line 2.5.1.1.

        3.5 character times (11 bits each) up to 19200 baud; above that the
        spec fixes t3.5 at 1.750 ms because slaves cannot time shorter gaps.
        """
        baudrate = float(baudrate)
        if baudrate > 19200:
            return 0.00175
        return (3.5 * 11) / baudrate

    def exchange(self, adu: bytes, timeout: float | None = None) -> bytes:
        wait = getattr(self, "timeout", 1.0) if timeout is None else float(timeout)
        with self._lock:
            # Honour the silent interval before starting a new frame.
            time.sleep(getattr(self, "_frame_gap", 0.004))
            self._serial.reset_input_buffer()
            self._serial.write(adu)
            self._serial.flush()
            deadline = time.monotonic() + max(0.05, wait)
            head = self._read_exact(3, deadline)
            if len(head) < 3:
                raise mc.ModbusError("timed out waiting for the slave")
            # Once the reply has started, its octets follow back to back; give
            # the rest a fresh allowance rather than whatever was left.
            deadline = max(deadline, time.monotonic() + max(0.05, wait))
            function = head[1]
            if function & 0x80:
                tail = self._read_exact(2, deadline)
            elif function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS,
                              mc.FC_READ_HOLDING_REGISTERS, mc.FC_READ_INPUT_REGISTERS):
                tail = self._read_exact(head[2] + 2, deadline)
            elif function == mc.FC_READ_DEVICE_IDENTIFICATION:
                tail = self._read_device_id_tail(head, deadline)
            else:
                tail = self._read_exact(5, deadline)
            return head + tail

    def _read_device_id_tail(self, head: bytes, deadline: float) -> bytes:
        """FC 43/14 replies are variable length (MB-AP 6.21): the fixed part,
        then ``count`` objects of (id, length, value), then the CRC.  Reading
        a fixed eight octets cut every identification reply short."""
        if head[2] != mc.MEI_READ_DEVICE_ID:
            return self._read_exact(2, deadline)      # not ours: let CRC fail
        fixed = self._read_exact(5, deadline)         # code, conf, more, next, n
        out = bytearray(fixed)
        if len(fixed) < 5:
            return bytes(out)
        for _ in range(fixed[4]):
            obj = self._read_exact(2, deadline)
            out += obj
            if len(obj) < 2:
                return bytes(out)
            value = self._read_exact(obj[1], deadline)
            out += value
            if len(value) < obj[1]:
                return bytes(out)
        out += self._read_exact(2, deadline)
        return bytes(out)

    def _read_exact(self, count: int, deadline: float | None = None) -> bytes:
        chunks = bytearray()
        if deadline is None:
            deadline = time.monotonic() + max(0.05, getattr(self, "timeout", 1.0))
        while len(chunks) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                # The port's own timeout would otherwise block a 0.3 s scan
                # probe for the connection's full timeout.
                self._serial.timeout = remaining
            except Exception:  # noqa: BLE001
                pass
            chunk = self._serial.read(count - len(chunks))
            if chunk:
                chunks.extend(chunk)
        return bytes(chunks)

    def close(self):
        try:
            self._serial.close()
        except Exception:
            pass

    def describe(self) -> dict:
        return {"kind": "rtu", "port": self.port, "baudrate": self.baudrate,
                "framing": f"{getattr(self, 'bytesize', 8)}"
                           f"{getattr(self, 'parity', 'N')}"
                           f"{getattr(self, 'stopbits', 1)}"}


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

    # ------------------------------------------------------------------
    # Low level
    # ------------------------------------------------------------------
    def _next_transaction(self) -> int:
        with self._lock:
            self._transaction = (self._transaction + 1) & 0xFFFF
            return self._transaction

    @staticmethod
    def _refuse_broadcast(unit: int) -> None:
        """Unit 0 is broadcast (MB-SL 2.2): every slave acts, none answers.

        The HTTP API already refuses it; this guard is here so that no other
        caller -- a sweep, a script, a future feature -- can broadcast a
        write to every device on a line, or through a gateway onto one.
        """
        if unit == 0:
            raise mc.ModbusError(
                "unit 0 is the Modbus broadcast address: every device on the "
                "line would act on it and none can confirm. Nothing was sent.")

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
        attempts = (self.retries if retries is None else max(0, int(retries))) + 1
        for _attempt in range(attempts):
            started = time.perf_counter()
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
             unit: int | None = None, timeout: float | None = None,
             retries: int | None = None):
        pdu = mc.build_read_request(function, address, count)
        response = self._exchange_pdu(pdu, unit, retries=retries, timeout=timeout)
        values = mc.parse_response(response)
        # MB-AP 6.1-6.4: the byte count is exactly ceil(N/8) for bits and 2N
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
    def _write(self, pdu: bytes, unit):
        response = self._exchange_pdu(pdu, unit, retries=0)
        mc.parse_response(response)
        # MB-AP 6.5/6.6 echo the whole request; 6.11/6.12 echo address and
        # quantity.  Anything else means the slave did not do what we asked.
        expect = pdu if pdu[0] in (mc.FC_WRITE_SINGLE_COIL,
                                   mc.FC_WRITE_SINGLE_REGISTER) else pdu[:5]
        if response[:len(expect)] != expect:
            raise mc.ModbusError(
                f"write echo mismatch: sent {expect.hex(' ')}, got {response.hex(' ')}")
        return mc.parse_response(response)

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
        # sets More Follows and names the next object id (MB-AP 6.21).
        objects: dict[int, str] = {}
        result = None
        next_object = object_id
        for _ in range(16):
            pdu = mc.build_device_id_request(read_code, next_object)
            raw = self._exchange_pdu(pdu, unit, timeout=timeout)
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

        # Serial: one request at a time, because the bus is shared.  The
        # probe's own timeout applies and an absent unit is asked once: with
        # the connection's 2 s timeout and a retry, a 247-unit sweep of a
        # quiet line took 17 minutes.
        function, address, count = probe or self.DEFAULT_PROBE
        try:
            values = self.read(function, address, count, unit=unit,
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
        old_timeout = self.timeout
        self.timeout = timeout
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
        finally:
            self.timeout = old_timeout

    def _spawn(self):
        """A throwaway master on its own TCP connection, for parallel scans."""
        info = self.transport.describe()
        if info.get("kind") != "tcp":
            return None
        transport = TcpTransport(info["host"], info["port"], timeout=self.timeout)
        return ModbusMaster(transport, unit=self.unit, timeout=self.timeout, retries=0)

    def _probe_isolated(self, unit, timeout, identify, probe=None):
        master = self._spawn()
        if master is None:
            return self.probe_unit(unit, timeout, probe)
        try:
            return master.probe_unit(unit, timeout, probe)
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
        probe = (function, address, count)
        results: list[dict] = []
        if self.transport.kind == "rtu":
            for unit in units:
                results.append(self.probe_unit(unit, timeout, probe))
            return results

        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(units) or 1))) as pool:
            futures = {
                pool.submit(self._probe_isolated, unit, timeout, identify, probe): unit
                for unit in units
            }
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:  # noqa: BLE001
                    results.append({"unit": futures[future], "online": False,
                                    "response": "error", "status": "error",
                                    "error": str(exc), "connection_failed": True})
        # Many PLCs and gateways accept only a handful of TCP connections at
        # once and refuse or reset the rest.  A refused probe says nothing
        # about the unit, so ask those again one at a time on the master's own
        # connection instead of reporting them absent.
        retry = [r["unit"] for r in results if r.get("connection_failed")]
        if retry:
            by_unit = {r["unit"]: r for r in results}
            for unit in retry:
                again = self.probe_unit(unit, timeout, probe)
                again["retried"] = True
                by_unit[unit] = again
            results = list(by_unit.values())
        results.sort(key=lambda item: item["unit"])
        return results

    def close(self):
        self.transport.close()
