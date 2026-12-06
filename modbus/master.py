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
        """Send one ADU and return the reply carrying the same transaction id.

        Two field failures are handled here.  Many gateways and PLCs close an
        idle TCP connection after a minute or so; the old code kept the dead
        socket and every later read failed until the operator reconnected.
        And a reply that arrives after we gave up on it used to be read as the
        answer to the *next* request -- the wrong registers, silently.  Now any
        failure drops the connection (the next attempt reconnects), and a
        reply with a stale transaction id is discarded.
        """
        want = struct.unpack(">H", adu[:2])[0] if len(adu) >= 2 else None
        with self._lock:
            try:
                for attempt in range(2):
                    self._connect()
                    try:
                        self._sock.sendall(adu)
                    except OSError:
                        # The peer closed the idle connection.  Reconnect once.
                        self.close()
                        if attempt:
                            raise
                        continue
                    break
                deadline = time.monotonic() + self.timeout
                while True:
                    header = self._recv_exact(7)
                    if len(header) < 7:
                        raise mc.ModbusError("connection closed before MBAP header")
                    txn, _proto, length, _unit = struct.unpack(">HHHB", header)
                    body = self._recv_exact(max(0, length - 1))
                    if len(body) < max(0, length - 1):
                        raise mc.ModbusError("connection closed mid-frame")
                    if want is None or txn == want:
                        return header + body
                    # A late reply to an earlier, abandoned request.
                    if time.monotonic() >= deadline:
                        raise mc.ModbusError("timed out waiting for the slave")
            except Exception:
                self.close()
                raise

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
            except OSError as exc:
                # The connection is gone, which says nothing about the units.
                self.close()
                raise ConnectionResetError(f"send failed ({exc})") from exc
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
                    # Wait for the *whole* remaining budget.  The old 0.25 s
                    # slices looked like a polling loop, but _recv_exact turns
                    # a socket timeout into ModbusError, which escaped it -- so
                    # any unit slower than 250 ms (typical behind a TCP-to-RTU
                    # gateway) was reported absent.
                    self._sock.settimeout(max(0.01, remaining))
                    header = self._recv_exact(7)
                except (mc.ModbusError, socket.timeout):
                    break                       # the deadline passed
                except OSError as exc:
                    # Reset / aborted.  Windows reports a gateway that is out
                    # of client slots this way (Linux sees a clean close).
                    self.close()
                    if not results:
                        raise ConnectionResetError(
                            f"connection closed by the slave ({exc})") from exc
                    break
                if len(header) < 7:
                    if not results and not header:
                        # The peer closed the connection without answering
                        # anything -- a gateway out of client slots does
                        # exactly this.  That is a connection failure, not an
                        # absent unit.
                        self.close()
                        raise ConnectionResetError("connection closed by the slave")
                    break
                txn, _proto, length, _unit = struct.unpack(">HHHB", header)
                try:
                    body = self._recv_exact(max(0, length - 1))
                except (mc.ModbusError, OSError):
                    break
                if len(body) < max(0, length - 1):
                    break
                if txn in wanted:
                    results[txn] = header + body
            if len(results) < len(wanted):
                # Something is still in flight (or half-read).  Drop the
                # connection so a late reply can never be taken as the answer
                # to the next request on this socket.
                self.close()
            else:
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

    def exchange(self, adu: bytes) -> bytes:
        with self._lock:
            # Honour the silent interval before starting a new frame.
            time.sleep(getattr(self, "_frame_gap", 0.004))
            self._serial.reset_input_buffer()
            self._serial.write(adu)
            self._serial.flush()
            head = self._read_exact(3)
            if len(head) < 3:
                raise mc.ModbusError("timed out waiting for the slave")
            function = head[1]
            if function & 0x80:
                tail = self._read_exact(2)
            elif function in (mc.FC_READ_COILS, mc.FC_READ_DISCRETE_INPUTS,
                              mc.FC_READ_HOLDING_REGISTERS, mc.FC_READ_INPUT_REGISTERS):
                tail = self._read_exact(head[2] + 2)
            elif function == 0x2B:
                # Read Device Identification has no length octet: the frame
                # ends at the first silent interval.  Reading a fixed five
                # bytes cut it short, so identification never worked on RTU.
                tail = self._read_until_silence()
            else:
                tail = self._read_exact(5)
            return head + tail

    def _read_until_silence(self, limit: int = 256) -> bytes:
        """Read until the line goes quiet for a few character times."""
        chunks = bytearray()
        quiet = max(0.02, self._frame_gap * 3)
        deadline = time.time() + max(0.05, self.timeout)
        last = time.time()
        old_timeout = self._serial.timeout
        try:
            self._serial.timeout = quiet
            while len(chunks) < limit and time.time() < deadline:
                chunk = self._serial.read(limit - len(chunks))
                if chunk:
                    chunks.extend(chunk)
                    last = time.time()
                elif chunks and time.time() - last >= quiet:
                    break
        finally:
            self._serial.timeout = old_timeout
        return bytes(chunks)

    def _read_exact(self, count: int) -> bytes:
        chunks = bytearray()
        deadline = time.time() + max(0.05, self.timeout)
        while len(chunks) < count and time.time() < deadline:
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

    def _exchange_pdu(self, pdu: bytes, unit: int | None = None) -> bytes:
        unit = self.unit if unit is None else (int(unit) & 0xFF)
        if self.transport.kind == "tcp":
            adu = mc.build_mbap(self._next_transaction(), unit, pdu)
        else:
            adu = mc.build_rtu(unit, pdu)

        last_error: Exception | None = None
        for _attempt in range(self.retries + 1):
            started = time.perf_counter()
            try:
                with self._exchange_lock:
                    raw = self.transport.exchange(adu)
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
                # The connection itself failed (refused, reset, too many
                # clients).  That says nothing about the unit, so the sweep
                # asks again on a connection it already has.
                result["conn_error"] = isinstance(exc, OSError)
                result["ms"] = round((time.perf_counter() - started) * 1000)
                return result
            first_error = None
            # A unit that answered nothing at all is not logged frame by frame:
            # a 247-unit sweep would otherwise fill the Traffic panel with
            # ~1,000 timeouts and push every real transaction out of it.
            heard = any(raw is not None for raw in raws)
            for index, ((name, pdu), raw) in enumerate(zip(pdus, raws)):
                # Log the probe like any other transaction, so a sweep shows up
                # in the Traffic panel instead of the panel looking dead.
                if heard:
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

        # Serial: one request at a time, because the bus is shared.
        try:
            values = self.read(mc.FC_READ_HOLDING_REGISTERS, 0, 2, unit=unit)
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
        # The wait happens in the transport, so that is where the timeout must
        # go (setting only the master's attribute had no effect at all).
        transport_timeout = getattr(self.transport, "timeout", None)
        self._set_transport_timeout(timeout)
        started = time.time()
        try:
            values = self.read(function, address, count, unit=unit)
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
            if transport_timeout is not None:
                self._set_transport_timeout(transport_timeout)

    def _set_transport_timeout(self, timeout: float) -> None:
        transport = self.transport
        if not hasattr(transport, "timeout"):
            return
        transport.timeout = timeout
        sock = getattr(transport, "_sock", None)        # an open TCP connection
        if sock is not None:
            try:
                sock.settimeout(timeout)
            except OSError:
                pass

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
            return results

        def sweep(batch, width):
            out = []
            with ThreadPoolExecutor(max_workers=max(1, width)) as pool:
                futures = {
                    pool.submit(self._probe_isolated, unit, timeout, identify): unit
                    for unit in batch
                }
                for future in as_completed(futures):
                    try:
                        out.append(future.result())
                    except Exception as exc:  # noqa: BLE001
                        out.append({"unit": futures[future], "online": False,
                                    "response": "error", "status": "error",
                                    "error": str(exc), "conn_error": True})
            return out

        results = sweep(units, workers)
        # Many gateways, VFDs and meters accept only a handful of TCP clients
        # (four is common, some accept one).  A 32-wide sweep then gets most of
        # its connections refused and reported every unit behind them as
        # absent.  Ask again for just those units -- first a few connections
        # wide, then one at a time over the connection we already hold -- so a
        # strict device is found instead of silently missed.
        for width in (4, 0):
            failed = [r["unit"] for r in results if r.get("conn_error")]
            if not failed:
                break
            keep = [r for r in results if not r.get("conn_error")]
            if width:
                retried = sweep(failed, width)
            else:
                retried = [self.probe_unit(unit, timeout) for unit in failed]
            results = keep + retried
        results.sort(key=lambda item: item["unit"])
        return results

    def close(self):
        self.transport.close()
