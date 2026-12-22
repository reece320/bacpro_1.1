"""In-memory MS/TP bus + device, used to test the master stack.

``FakeSerial`` gives a node a byte-stream endpoint on a shared RS-485 trunk
(every octet one node writes reaches every other node, as on a real
multidrop pair); ``MstpSlaveSim`` is a BACnet device on the trunk that
answers Who-Is / ReadProperty / WriteProperty.  It keeps MS/TP discipline:
a confirmed request is answered at once (or, in ``postpone`` mode, with Reply
Postponed and the answer sent later), and anything unsolicited -- I-Am --
waits until it holds the token.  This exercises the real frame codec, CRC,
token state machine and APDU exchange without RS-485 hardware.
"""
from __future__ import annotations

import queue
import threading
import time

from .mstp import (
    BROADCAST_MAC, FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY,
    FRAME_POLL_FOR_MASTER, FRAME_REPLY_POSTPONED, FRAME_REPLY_TO_POLL,
    FRAME_TOKEN, MstpTransport, apdu_to_npdu, build_frame, npdu_to_apdu,
    parse_frame,
)
from .simulator import BacnetSimulator, _build_devices, _build_routed_devices


class _Trunk:
    """A shared RS-485 pair: a write reaches every *other* endpoint."""

    def __init__(self):
        self.endpoints = []
        self.lock = threading.Lock()
        self.log = []                 # (monotonic time, writer index, bytes)

    def attach(self) -> "FakeSerial":
        endpoint = FakeSerial(queue.Queue(), None, trunk=self)
        with self.lock:
            endpoint.index = len(self.endpoints)
            self.endpoints.append(endpoint)
        return endpoint

    def broadcast(self, writer, data: bytes):
        with self.lock:
            self.log.append((time.monotonic(), writer.index, data))
            for endpoint in self.endpoints:
                if endpoint is not writer:
                    endpoint.rx.put(data)


class FakeSerial:
    """One node's endpoint: a byte pipe (two-node) or a trunk tap."""

    def __init__(self, rx, tx, trunk: _Trunk = None):
        self.rx = rx
        self.tx = tx
        self.trunk = trunk
        self.index = 0
        self.timeout = 0.05
        self.baudrate = 38400
        self._buffer = bytearray()
        self.closed = False

    @property
    def in_waiting(self) -> int:
        while True:
            try:
                self._buffer += self.rx.get_nowait()
            except queue.Empty:
                break
        return len(self._buffer)

    def read(self, size: int = 1) -> bytes:
        if self.in_waiting < size:
            size = len(self._buffer)
        chunk = bytes(self._buffer[:size])
        del self._buffer[:size]
        return chunk

    def write(self, data: bytes) -> int:
        if self.closed:
            return 0
        if self.trunk is not None:
            self.trunk.broadcast(self, bytes(data))
        else:
            self.tx.put(bytes(data))
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


def make_bus():
    """Return (master_serial, slave_serial) connected back to back."""
    a_to_b = queue.Queue()
    b_to_a = queue.Queue()
    return FakeSerial(b_to_a, a_to_b), FakeSerial(a_to_b, b_to_a)


def make_trunk(nodes: int):
    """Return ``(trunk, [serial, ...])``: *nodes* taps on one shared pair."""
    trunk = _Trunk()
    return trunk, [trunk.attach() for _ in range(nodes)]


class MstpSlaveSim(BacnetSimulator):
    """A BACnet MS/TP master device that shares the simulator's object model.

    ``postpone=True`` makes it answer every confirmed request with Reply
    Postponed and send the real answer the next time it holds the token, as
    a router or a busy controller does.  ``reply_delay`` delays immediate
    answers (Treply_delay is 250 ms at most).  ``silent`` stops it answering
    confirmed requests at all.
    """

    max_apdu = 480                  # the most a 501-octet MS/TP frame carries

    def __init__(self, serial_port, mac: int = 2, master_mac: int = 1,
                 postpone: bool = False, reply_delay: float = 0.0,
                 next_station: int = None):
        # Deliberately not calling BacnetSimulator.__init__ (no UDP socket).
        self.port = 0
        self.devices = _build_devices()
        self.sock = None
        self._running = False
        self._thread = None
        self.requests = 0
        self.write_log = []
        self.serial = serial_port
        self.mac = mac
        self.master_mac = master_mac
        self.next_station = next_station
        self.postpone = postpone
        self.reply_delay = reply_delay
        self.silent = False
        self.tokens = 0
        self._buffer = b""
        self._reply_to = None          # answering a DER from this MAC now
        self._outbox = []              # (dest, apdu) waiting for the token

    # -- outbound ----------------------------------------------------------
    def _send(self, apdu: bytes, addr=None, device=None):
        if self._reply_to is not None and not self.postpone:
            if self.reply_delay:
                time.sleep(self.reply_delay)
            self._write(FRAME_DATA_NOT_EXPECTING_REPLY, self._reply_to,
                        apdu_to_npdu(apdu))
            return
        # Unsolicited (I-Am) or postponed: wait for the token.  An I-Am goes
        # to everyone; a postponed answer goes back to the requester.
        dest = self._reply_to if self._reply_to is not None else BROADCAST_MAC
        self._outbox.append((dest, apdu))

    def _write(self, frame_type: int, dest: int, data: bytes = b""):
        try:
            self.serial.write(build_frame(frame_type, dest, self.mac, data))
            self.serial.flush()
        except Exception:
            pass

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def _loop(self):
        while self._running:
            try:
                waiting = self.serial.in_waiting
                if not waiting:
                    time.sleep(0.002)
                    continue
                self._buffer += self.serial.read(waiting)
            except Exception:
                break

            while True:
                parsed = parse_frame(self._buffer)
                if not parsed:
                    break
                frame_type, dest, src, data, consumed = parsed
                self._buffer = self._buffer[consumed:]
                if frame_type in ("bad-crc", "bad-length"):
                    continue
                self._handle_frame(frame_type, dest, src, data)

    def _handle_frame(self, frame_type, dest, src, data):
        if dest not in (self.mac, BROADCAST_MAC):
            return
        if frame_type == FRAME_TOKEN and dest == self.mac:
            self.tokens += 1
            self._use_token(src)
            return
        if frame_type == FRAME_POLL_FOR_MASTER and dest == self.mac:
            self._write(FRAME_REPLY_TO_POLL, src)
            return
        if frame_type in (FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY):
            apdu = npdu_to_apdu(data)
            if not apdu:
                return
            expecting = frame_type == FRAME_DATA_EXPECTING_REPLY and dest == self.mac
            if expecting and self.silent:
                return
            if expecting and self.postpone:
                self._write(FRAME_REPLY_POSTPONED, src)
            self._reply_to = src if expecting else None
            try:
                self._dispatch(apdu)
            finally:
                self._reply_to = None

    def _use_token(self, from_mac: int):
        if self._outbox:
            dest, apdu = self._outbox.pop(0)       # Nmax_info_frames = 1
            self._write(FRAME_DATA_NOT_EXPECTING_REPLY, dest, apdu_to_npdu(apdu))
        to_mac = self.next_station if self.next_station is not None else from_mac
        self._write(FRAME_TOKEN, to_mac)

    def _pass_token(self, to_mac: int):
        self._write(FRAME_TOKEN, to_mac)

    def _dispatch(self, apdu: bytes):
        pdu_type = apdu[0] & 0xF0
        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x08:
            self._handle_who_is(apdu, None)
        elif pdu_type == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0C:
            self.requests += 1
            self._handle_read_property(apdu, None)
        elif pdu_type == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0F:
            self.requests += 1
            self._handle_write_property(apdu, None)
        elif pdu_type == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0E:
            self.requests += 1
            self._handle_rpm(apdu, None)


class MstpRouterSim(MstpSlaveSim):
    """A BACnet router on the trunk, with three controllers on network *net*.

    Requests carrying their DNET/DADR are answered ``delay`` seconds later, when
    the router next holds the token, with the device's SNET/SADR.
    ``says_postponed=False`` models a router that does not send Reply Postponed.
    """

    def __init__(self, serial_port, mac: int = 2, master_mac: int = 1,
                 net: int = 100, delay: float = 0.0, says_postponed: bool = True,
                 **kwargs):
        super().__init__(serial_port, mac=mac, master_mac=master_mac, **kwargs)
        self.devices = {**self.devices, **_build_routed_devices(net)}
        self.delay = delay
        self.says_postponed = says_postponed
        self._from = None

    def _handle_frame(self, frame_type, dest, src, data):
        if (frame_type not in (FRAME_DATA_EXPECTING_REPLY,
                               FRAME_DATA_NOT_EXPECTING_REPLY)
                or dest not in (self.mac, BROADCAST_MAC)):
            super()._handle_frame(frame_type, dest, src, data)
            return
        from .client import BacnetClient
        info = BacnetClient._parse_npdu_full(data)
        if not info or not info["apdu"]:
            return
        if info["dnet"] is None:
            super()._handle_frame(frame_type, dest, src, data)
            return
        if frame_type == FRAME_DATA_EXPECTING_REPLY and self.says_postponed:
            self._write(FRAME_REPLY_POSTPONED, src)
        self._from = src if dest == self.mac else BROADCAST_MAC
        try:
            BacnetSimulator._dispatch_npdu(self, data, None)
        finally:
            self._from = None

    def _send(self, apdu: bytes, addr=None, device=None):
        if self._from is None:
            super()._send(apdu, addr, device)
            return
        net, mac = (device or {}).get("net"), (device or {}).get("mac")
        npdu = (bytes([0x01, 0x08, net >> 8, net & 0xFF, len(mac)]) + mac + apdu
                if net else b"\x01\x00" + apdu)
        self._outbox.append((self._from, npdu, time.monotonic() + self.delay))

    def _use_token(self, from_mac: int):
        if self._outbox and len(self._outbox[0]) == 3:
            dest, npdu, ready = self._outbox[0]
            if time.monotonic() >= ready:
                self._outbox.pop(0)
                self._write(FRAME_DATA_NOT_EXPECTING_REPLY, dest, npdu)
            self._write(FRAME_TOKEN, self.next_station
                        if self.next_station is not None else from_mac)
            return
        super()._use_token(from_mac)


class MstpSegmentingSim(MstpSlaveSim):
    """Sends a long ComplexACK in segments (clause 5.4.5), ``window`` at a time.

    ``lose`` is a set of segment numbers whose first transmission is dropped."""

    max_apdu = 65535                # build the whole reply; _send cuts it up
    segment_size = 470

    def __init__(self, *args, window: int = 4, lose=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.window = window
        self.lose = set(lose)
        self.segments_sent = 0
        self.acks = []
        self._out = None

    def _send(self, apdu: bytes, addr=None, device=None):
        if apdu[0] & 0xF0 != 0x30 or len(apdu) <= 480 or self._reply_to is None:
            super()._send(apdu, addr, device)
            return
        if not self._accepts_segments:
            super()._send(bytes([0x71, apdu[1], 4]), addr, device)
            return
        body = apdu[3:]
        self._out = {"invoke": apdu[1], "service": apdu[2], "dest": self._reply_to,
                     "parts": [body[i:i + self.segment_size]
                               for i in range(0, len(body), self.segment_size)]}
        self._write(FRAME_DATA_NOT_EXPECTING_REPLY, self._reply_to,
                    apdu_to_npdu(self._part(0)))

    def _part(self, number: int) -> bytes:
        parts = self._out["parts"]
        more = number < len(parts) - 1
        self.segments_sent += 1
        return bytes([0x3C if more else 0x38, self._out["invoke"], number & 0xFF,
                      self.window, self._out["service"]]) + parts[number]

    def _dispatch(self, apdu: bytes):
        if apdu[0] & 0xF0 == 0x00:
            self._accepts_segments = bool(apdu[0] & 0x02)
        if apdu[0] & 0xF0 == 0x40 and self._out:
            self.acks.append((bool(apdu[0] & 0x02), apdu[2]))
            first = apdu[2] + 1
            for number in range(first, min(first + self.window,
                                           len(self._out["parts"]))):
                if number in self.lose:
                    self.lose.discard(number)
                    continue
                self._outbox.append((self._out["dest"], self._part(number)))
            return
        super()._dispatch(apdu)


def build_loopback(mac: int = 1, slave_mac: int = 2, max_master: int = 127):
    """Create a started master transport talking to a simulated device."""
    master_serial, slave_serial = make_bus()
    slave = MstpSlaveSim(slave_serial, mac=slave_mac, master_mac=mac)
    slave.start()
    transport = MstpTransport(master_serial, mac=mac, max_master=max_master)
    transport.start()
    return transport, slave
