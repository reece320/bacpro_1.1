"""An RS-485 MS/TP trunk in memory, for testing without hardware.

:class:`SimBus` is a multi-drop segment.  Every port's transmission reaches
every other port after the real line time (10 bit times per octet), and can
optionally:

* come back to the sender (``echo=True``) -- some USB converters keep their
  receiver enabled while transmitting;
* reach the host late (``latency=0.016``) -- an FTDI chip at its factory
  16 ms latency timer;
* collide -- two ports driving the line at once garble each other, and the
  bus counts it.  ``bus.collisions == 0`` is how the tests prove that a
  station never talked over another.

:class:`MstpDevice` is a BACnet MS/TP controller on that bus: a full master
node (the same clause 9.5.6 state machine bacpro runs) with one Device object  [clause not verified]
and the simulator's point tables behind it.  It answers Who-Is, ReadProperty,
ReadPropertyMultiple and WriteProperty, can postpone its replies, and Aborts
anything that would not fit a 480-octet MS/TP APDU -- the way a real VAV
controller behaves.
"""
from __future__ import annotations

import collections
import copy
import struct
import queue
import threading
import time
from typing import Optional

from .mstp import (BROADCAST_MAC, FRAME_DATA_EXPECTING_REPLY,
                   FRAME_DATA_NOT_EXPECTING_REPLY, FRAME_POLL_FOR_MASTER,
                   FRAME_REPLY_POSTPONED, FRAME_REPLY_TO_POLL, FRAME_TOKEN,
                   MSTP_MAX_APDU, NO_REPLY, POSTPONE, FrameReceiver, MstpTransport,
                   apdu_to_npdu, build_frame, encode_npdu, npdu_to_apdu)
from .simulator import BacnetSimulator, _build_devices


class SimSerialError(OSError):
    """Raised by an unplugged :class:`SimPort`, like pyserial's SerialException."""


class SimBus:
    """A half-duplex RS-485 segment shared by any number of :class:`SimPort`."""

    def __init__(self, baud: int = 38400, pace: bool = True):
        self.baud = baud
        self.pace = pace
        self.octet_time = 10.0 / baud if pace else 0.0
        self._ports: list = []
        self._lock = threading.Lock()
        self._busy_until = 0.0
        self._busy_by = None
        self.collisions = 0
        self.frames = 0
        self.log: collections.deque = collections.deque(maxlen=4000)

    def port(self, echo: bool = False, latency: float = 0.0, name: str = "") -> "SimPort":
        port = SimPort(self, echo=echo, latency=latency, name=name)
        with self._lock:
            self._ports.append(port)
        return port

    def detach(self, port: "SimPort"):
        with self._lock:
            if port in self._ports:
                self._ports.remove(port)

    def inject(self, data: bytes):
        """Put raw octets on the line (noise, a foreign tool, a wrong baud)."""
        self._transmit(None, bytes(data))

    def _transmit(self, sender, data: bytes):
        now = time.perf_counter()
        with self._lock:
            collided = False
            if self._busy_until > now and self._busy_by is not sender:
                collided = True
                self.collisions += 1
            if sender is not None and self._busy_by is sender and self._busy_until > now:
                start = self._busy_until        # back-to-back writes queue up
            else:
                start = now
            baud = getattr(sender, "baudrate", None) or self.baud
            octet_time = (10.0 / baud) if self.pace else 0.0
            duration = len(data) * octet_time
            end = start + duration
            if not collided:
                self._busy_until = end
                self._busy_by = sender
            if collided:
                # Both drivers fight: every listener sees garbage.
                data = bytes(b ^ 0xA5 for b in data)
            self.log.append((start, getattr(sender, "name", "noise"), data))
            ports = list(self._ports)
        for port in ports:
            if port is sender and not port.echo:
                continue
            port._arrive(data, start, octet_time, baud)


class SimPort:
    """One station's view of the bus, with pyserial's reading interface."""

    def __init__(self, bus: SimBus, echo: bool = False, latency: float = 0.0,
                 name: str = ""):
        self.bus = bus
        self.echo = echo
        self.latency = latency
        self.name = name
        self.port = name or "SIM"
        self.timeout = 0.004
        self.baudrate = bus.baud
        self._items: collections.deque = collections.deque()   # (visible_at, byte)
        self._cond = threading.Condition()
        self.closed = False
        self.unplugged = False
        self.writes = 0

    # -- bus side ------------------------------------------------------------
    def _arrive(self, data: bytes, start: float, octet_time: float,
                baud: Optional[int] = None):
        if self.baudrate != (baud or self.bus.baud):
            # A UART at the wrong speed samples garbage: framing errors and
            # octets that never line up into a valid frame.
            data = bytes(((b * 7 + 3) & 0xFF) ^ 0x5A for b in data)
        with self._cond:
            for index, byte in enumerate(data):
                on_wire = start + (index + 1) * octet_time
                self._items.append((on_wire + self.latency, byte))
            self._cond.notify_all()

    # -- pyserial interface ----------------------------------------------------
    def _check(self):
        if self.unplugged:
            raise SimSerialError(5, "Input/output error (adapter unplugged)")
        if self.closed:
            raise SimSerialError(9, "port is closed")

    def _visible(self, now: float) -> int:
        count = 0
        for visible_at, _ in self._items:
            if visible_at > now:
                break
            count += 1
        return count

    @property
    def in_waiting(self) -> int:
        self._check()
        with self._cond:
            return self._visible(time.perf_counter())

    def read(self, size: int = 1) -> bytes:
        self._check()
        deadline = time.perf_counter() + (self.timeout or 0.0)
        with self._cond:
            while True:
                now = time.perf_counter()
                count = self._visible(now)
                if count or now >= deadline:
                    break
                wait = deadline - now
                if self._items:
                    wait = min(wait, max(0.0002, self._items[0][0] - now))
                self._cond.wait(wait)
                self._check()
            take = min(count, size)
            out = bytes(self._items.popleft()[1] for _ in range(take))
        return out

    def write(self, data: bytes) -> int:
        self._check()
        self.writes += 1
        self.bus._transmit(self, bytes(data))
        return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        with self._cond:
            self._items.clear()

    def close(self):
        self.closed = True
        self.bus.detach(self)

    def unplug(self):
        """Simulate yanking the USB cable."""
        self.unplugged = True
        self.bus.detach(self)


# ---------------------------------------------------------------------------
# A BACnet MS/TP controller
# ---------------------------------------------------------------------------
class MstpDeviceApp(BacnetSimulator):
    """The application layer of one simulated MS/TP controller."""

    def __init__(self, device: dict, postpone: bool = False,
                 reply_delay: float = 0.0, max_apdu: int = MSTP_MAX_APDU,
                 refuse_rpm: bool = False):
        # Deliberately not calling BacnetSimulator.__init__ (no UDP socket).
        self.port = 0
        self.devices = {device["instance"]: device}
        self.sock = None
        self._running = False
        self._thread = None
        self.requests = 0
        self.write_log = []
        self._lock = threading.Lock()
        self._forward_to = None
        self.postpone = postpone
        self.reply_delay = reply_delay
        self.max_apdu = max_apdu
        self.refuse_rpm = refuse_rpm
        # silent: hear confirmed requests but never answer them (a controller
        # that is busy, crashed mid-request, or whose reply is lost).
        self.silent = False
        self.ignored: list = []         # service choices of unanswered requests
        self._capture: Optional[list] = None
        self.served = collections.Counter()

    @property
    def device(self) -> dict:
        return next(iter(self.devices.values()))

    def _send(self, apdu: bytes, addr=None, device=None):
        if self._capture is not None:
            self._capture.append(bytes(apdu))

    def _i_am(self) -> bytes:
        device = self.device
        return (bytes([0x10, 0x00, 0xC4])
                + struct.pack(">I", (8 << 22) | device["instance"])
                + bytes([0x22]) + struct.pack(">H", self.max_apdu)   # Unsigned 480
                + bytes([0x91, 0x03])                                # no-segmentation
                + bytes([0x22]) + struct.pack(">H", device["vendor_id"]))

    def on_unconfirmed(self, transport, src, apdu, info):
        if len(apdu) >= 2 and apdu[1] == 0x08:
            capture = []
            self._capture = capture
            try:
                self._handle_who_is(apdu, None, None)
            finally:
                self._capture = None
            if capture:          # the device is in range
                self.served["who-is"] += 1
                transport.enqueue_apdu(self._i_am(), BROADCAST_MAC)

    def _dispatch(self, apdu: bytes):
        capture: list = []
        self._capture = capture
        try:
            service = apdu[3] if len(apdu) >= 4 else None
            self.requests += 1
            if service == 0x0C:
                self.served["read"] += 1
                self._handle_read_property(apdu, None, None)
            elif service == 0x0F:
                self.served["write"] += 1
                self._handle_write_property(apdu, None, None)
            elif service == 0x0E:
                self.served["rpm"] += 1
                if self.refuse_rpm:
                    capture.append(bytes([0x60, apdu[2], 0x09]))
                else:
                    self._handle_rpm(apdu, None, None)
            else:
                capture.append(bytes([0x60, apdu[2], 0x09]))   # unrecognized-service
        finally:
            self._capture = None
        if not capture:
            return None
        reply = capture[0]
        if len(reply) > self.max_apdu:
            # Too big for one MS/TP frame and no segmentation: Abort, from the
            # server side (SRV bit set), segmentation-not-supported.
            self.served["aborted"] += 1
            return bytes([0x71, apdu[2], 0x04])
        return reply

    def on_confirmed(self, transport, src, apdu, info):
        if self.silent:
            self.served["ignored"] += 1
            self.ignored.append(apdu[3] if len(apdu) >= 4 else None)
            return NO_REPLY
        reply = self._dispatch(apdu)
        if reply is None:
            return None
        if self.postpone:
            self.served["postponed"] += 1

            def later():
                if self.reply_delay:
                    time.sleep(self.reply_delay)
                transport.enqueue_apdu(reply, src)

            if self.reply_delay:
                threading.Thread(target=later, daemon=True).start()
            else:
                later()
            return POSTPONE
        return reply


class MstpDevice:
    """A simulated MS/TP controller: master node + application."""

    def __init__(self, bus: SimBus, mac: int, device: dict, max_master: int = 127,
                 max_info_frames: int = 1, postpone: bool = False,
                 reply_delay: float = 0.0, refuse_rpm: bool = False,
                 echo: bool = False, latency: float = 0.0):
        self.mac = mac
        self.app = MstpDeviceApp(device, postpone=postpone, reply_delay=reply_delay,
                                 refuse_rpm=refuse_rpm)
        self.port = bus.port(echo=echo, latency=latency, name=f"dev{mac}")
        self.transport = MstpTransport(self.port, mac=mac, max_master=max_master,
                                       max_info_frames=max_info_frames, baud=bus.baud,
                                       latency=latency, application=self.app,
                                       listen_time=0.0, name=f"device {mac}",
                                       polite=False)

    @property
    def instance(self) -> int:
        return self.app.device["instance"]

    # The behaviour switches live on the application; tests set them on the
    # device, as they did on the old two-node slave.
    refuse_rpm = property(lambda self: self.app.refuse_rpm,
                          lambda self, v: setattr(self.app, "refuse_rpm", v))
    postpone = property(lambda self: self.app.postpone,
                        lambda self, v: setattr(self.app, "postpone", v))
    reply_delay = property(lambda self: self.app.reply_delay,
                           lambda self, v: setattr(self.app, "reply_delay", v))
    silent = property(lambda self: self.app.silent,
                      lambda self, v: setattr(self.app, "silent", v))

    def start(self):
        self.transport.start()
        return self

    def stop(self):
        self.transport.stop()


class MstpRouterApp:
    """A BACnet router on the trunk with devices on another network behind it.

    It behaves like the controllers ALC sites are full of, whose Local Access
    port (or MS/TP port) routes to the ARC156 network they sit on:

    * a global Who-Is (DNET 0xFFFF) is forwarded, and each device behind the
      router that is in range answers with an I-Am the router relays onto the
      trunk with SNET/SADR naming the device; a local Who-Is is not forwarded;
    * a confirmed request carrying DNET/DADR is answered with Reply Postponed
      (the far network is slower than Treply_delay), then relayed, and the
      device's reply comes back on the router's next token, with SNET/SADR.
    """

    def __init__(self, network: int, devices: dict, hop_delay: float = 0.03):
        self.network = network
        self.hop_delay = hop_delay
        self.remote = {bytes([sadr]): MstpDeviceApp(device)
                       for sadr, device in devices.items()}
        self.served = collections.Counter()

    def on_unconfirmed(self, transport, src, apdu, info):
        if not (len(apdu) >= 2 and apdu[1] == 0x08 and info.get("dnet") == 0xFFFF):
            return
        self.served["who-is forwarded"] += 1
        for sadr, app in self.remote.items():
            capture: list = []
            app._capture = capture
            try:
                app._handle_who_is(apdu, None, None)
            finally:
                app._capture = None
            if capture:
                transport.enqueue_npdu(
                    encode_npdu(app._i_am(), False, dnet=0xFFFF, dadr=b"",
                                snet=self.network, sadr=sadr), BROADCAST_MAC)

    def on_confirmed(self, transport, src, apdu, info):
        if info.get("dnet") != self.network:
            return bytes([0x60, apdu[2], 0x09])      # not for a network behind us
        app = self.remote.get(bytes(info.get("dadr") or b""))
        if app is None:
            return None                               # no such device: silence
        self.served["routed"] += 1

        def relay():
            time.sleep(self.hop_delay)
            reply = app._dispatch(apdu)
            if reply is not None:
                transport.enqueue_npdu(encode_npdu(reply, False, snet=self.network,
                                                   sadr=bytes(info["dadr"])), src)

        threading.Thread(target=relay, daemon=True).start()
        return POSTPONE


class MstpRouter(MstpDevice):
    """A router node on the trunk (see :class:`MstpRouterApp`)."""

    def __init__(self, bus: SimBus, mac: int, network: int, devices: dict,
                 max_master: int = 127, hop_delay: float = 0.03):
        self.mac = mac
        self.app = MstpRouterApp(network, devices, hop_delay=hop_delay)
        self.port = bus.port(name=f"router{mac}")
        self.transport = MstpTransport(self.port, mac=mac, max_master=max_master,
                                       max_info_frames=4, baud=bus.baud,
                                       application=self.app, listen_time=0.0,
                                       name=f"router {mac}", polite=False)

    @property
    def instance(self) -> int:
        return -1


def sim_devices() -> list[dict]:
    """Independent copies of the simulator's controllers, one per MS/TP node."""
    return [copy.deepcopy(device) for device in _build_devices().values()]


def build_trunk(macs=(3, 5, 9), baud: int = 38400, **device_kwargs):
    """A bus with one simulated controller per MAC; returns ``(bus, devices)``."""
    bus = SimBus(baud=baud)
    templates = sim_devices()
    devices = []
    for index, mac in enumerate(macs):
        device = copy.deepcopy(templates[index % len(templates)])
        if index >= len(templates):
            device["instance"] = device["instance"] + 100 * index
            device["name"] = f"{device['name']}-{index}"
        devices.append(MstpDevice(bus, mac, device, **device_kwargs).start())
    return bus, devices


def build_loopback(mac: int = 1, slave_mac: int = 2, max_master: int = 127):
    """A started bacpro transport and one simulated controller on a shared bus.

    Kept for callers of the old two-node helper; returns ``(transport, device)``.
    """
    bus = SimBus()
    device = MstpDevice(bus, slave_mac, sim_devices()[0], max_master=max_master).start()
    port = bus.port(name="bacpro")
    transport = MstpTransport(port, mac=mac, max_master=max_master, baud=bus.baud,
                              listen_time=0.2)
    transport.start()
    transport.bus = bus
    return transport, device


__all__ = ["SimBus", "SimPort", "SimSerialError", "MstpDevice", "MstpDeviceApp",
           "MstpRouter", "MstpRouterApp",
           "build_trunk", "build_loopback", "sim_devices", "encode_npdu",
           "FRAME_DATA_NOT_EXPECTING_REPLY"]


# ---------------------------------------------------------------------------
# main's in-memory harness (kept for main's MS/TP tests): FakeSerial pairs and
# trunks, and MstpSlaveSim, a scripted device that answers at once or with
# Reply Postponed.  The SimBus/MstpDevice classes above run the real stack as
# the far-end devices; these are the simpler, deterministic fixtures.
# ---------------------------------------------------------------------------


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
        # friendly-bohr's FrameReceiver (clause 9.5.4) replaces the old tuple  [clause not verified]
        # parse_frame; frames with a bad CRC or length are dropped by it.
        receiver = FrameReceiver(this_station=self.mac)
        while self._running:
            try:
                waiting = self.serial.in_waiting
                if not waiting:
                    time.sleep(0.002)
                    for _kind, _value in receiver.poll(time.monotonic()):
                        pass
                    continue
                chunk = self.serial.read(waiting)
            except Exception:
                break
            for kind, frame in receiver.feed(chunk, time.monotonic()):
                if kind == "frame":
                    self._handle_frame(frame.frame_type, frame.dest, frame.src,
                                       frame.data)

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
