"""BACnet MS/TP data link layer (ASHRAE 135 clause 9) over RS-485.

Implements a master node: frame codec with CRC-16, token passing, Poll-For-
Master discovery of the successor, and confirmed-request/response exchange.

The transport is deliberately serial-library agnostic: anything with
``read``/``write``/``in_waiting``/``flush`` works, which lets the test suite
drive it over an in-memory bus instead of real hardware.
"""
from __future__ import annotations

import threading
import time
from typing import Optional

# Frame types
FRAME_TOKEN = 0x00
FRAME_POLL_FOR_MASTER = 0x01
FRAME_REPLY_TO_POLL = 0x02
FRAME_TEST_REQUEST = 0x03
FRAME_TEST_RESPONSE = 0x04
FRAME_DATA_EXPECTING_REPLY = 0x05
FRAME_DATA_NOT_EXPECTING_REPLY = 0x06
FRAME_REPLY_POSTPONED = 0x07

PREAMBLE = b"\x55\xff"
BROADCAST_MAC = 0xFF

# ASHRAE 135 clause 9.5.3 timing.  These are what keep a laptop from breaking a
# live trunk: the standard values, not "whatever worked on the bench".
T_NO_TOKEN = 0.5          # silence before any node may regenerate the token
T_SLOT = 0.010            # extra silence per MAC, so two claimers never collide
T_USAGE_TIMEOUT = 0.060   # wait for a polled/token-passed node to start talking
T_REPLY_TIMEOUT = 0.300   # longest we hold the token waiting for a reply (std 255 ms)
N_POLL = 50               # poll one gap address every N_POLL token passes
N_RETRY_TOKEN = 1         # resend a token once before declaring the successor lost
DEFAULT_LISTEN = 2.0      # listen-only time before the node may transmit at all

# Kept for older imports.
T_POLL_TIMEOUT = T_USAGE_TIMEOUT


class MstpError(Exception):
    pass


class MstpTimeout(MstpError):
    pass


# ---------------------------------------------------------------------------
# CRC-16 (BACnet uses the X.25 / CCITT reflected polynomial)
# ---------------------------------------------------------------------------
def _crc_header_step(data: int, crc: int) -> int:
    """One octet of the MS/TP header CRC (BACnet clause 9.4.2)."""
    crc = (crc ^ data) & 0xFF
    crc = (crc ^ (crc << 1) ^ (crc << 2) ^ (crc << 3) ^ (crc << 4)
           ^ (crc << 5) ^ (crc << 6) ^ (crc << 7)) & 0xFFFF
    return ((crc & 0xFE) ^ ((crc >> 8) & 1)) & 0xFF


def _crc_data_step(data: int, crc: int) -> int:
    """One octet of the MS/TP data CRC (BACnet clause 9.4.2)."""
    low = ((crc & 0xFF) ^ data) & 0xFF
    return ((crc >> 8) ^ (low << 8) ^ (low << 3) ^ (low << 12)
            ^ (low >> 4) ^ (low & 0x0F) ^ ((low & 0x0F) << 7)) & 0xFFFF


def crc_header(data: bytes) -> int:
    """8-bit header CRC, returned already complemented (as transmitted)."""
    crc = 0xFF
    for byte in data:
        crc = _crc_header_step(byte, crc)
    return crc ^ 0xFF


def crc_data(data: bytes) -> int:
    """16-bit data CRC, returned already complemented (as transmitted)."""
    crc = 0xFFFF
    for byte in data:
        crc = _crc_data_step(byte, crc)
    return crc ^ 0xFFFF


def crc16(data: bytes) -> int:
    """Alias kept for callers that expect the MS/TP data CRC."""
    return crc_data(data)


def build_frame(frame_type: int, dest: int, src: int, data: bytes = b"") -> bytes:
    length = len(data) + 2
    header = bytes([frame_type, dest & 0xFF, src & 0xFF,
                    (length >> 8) & 0xFF, length & 0xFF])
    header_crc = crc_header(header)
    body = header + bytes([header_crc])
    data_crc = crc_data(data)
    return PREAMBLE + body + data + bytes([data_crc & 0xFF, (data_crc >> 8) & 0xFF])


def parse_frame(buffer: bytes):
    """Parse one frame from the start of *buffer*.

    Returns (frame_type, dest, src, data, consumed) or None if incomplete.
    """
    start = buffer.find(PREAMBLE)
    if start < 0:
        return None
    if len(buffer) < start + 8:
        return None
    offset = start + 2
    frame_type = buffer[offset]
    dest = buffer[offset + 1]
    src = buffer[offset + 2]
    length = (buffer[offset + 3] << 8) | buffer[offset + 4]
    header_crc = buffer[offset + 5]
    if crc_header(buffer[offset:offset + 5]) != header_crc:
        return ("bad-crc", dest, src, b"", start + 2)
    if length < 2 or length > 1500:
        return ("bad-length", dest, src, b"", start + 2)
    end = offset + 6 + length
    if len(buffer) < end:
        return None
    data = buffer[offset + 6:end - 2]
    data_crc = buffer[end - 2] | (buffer[end - 1] << 8)
    if data and crc_data(data) != data_crc:
        return ("bad-crc", dest, src, b"", end)
    return (frame_type, dest, src, data, end)


def npdu_to_apdu(npdu: bytes) -> Optional[bytes]:
    if len(npdu) < 3 or npdu[0] != 0x01:
        return None
    offset = 1
    control = npdu[offset]
    offset += 1
    if control & 0x20:
        if offset + 3 > len(npdu):
            return None
        dlen = npdu[offset + 2]
        offset += 3 + dlen + 1
    if control & 0x08:
        if offset + 3 > len(npdu):
            return None
        slen = npdu[offset + 2]
        offset += 3 + slen
    if control & 0x80:
        return None
    return npdu[offset:] if offset < len(npdu) else None


def apdu_to_npdu(apdu: bytes) -> bytes:
    return bytes([0x01, 0x00]) + apdu


# ---------------------------------------------------------------------------
# Master node
# ---------------------------------------------------------------------------
class MstpTransport:
    """A BACnet MS/TP master node on one serial port.

    Joining someone else's live RS-485 trunk is the most dangerous thing this
    tool does, so the node follows the clause 9 rules that keep a token ring
    intact rather than shortcuts that only work on a bench:

    * **Listen before joining.**  For ``listen_time`` seconds nothing is sent.
      The node learns which masters are on the bus and checks that nobody
      already uses its MAC.  A duplicate MAC is refused outright: two nodes
      answering the same token corrupt every frame on the trunk.
    * **Only regenerate a token on a silent line.**  The node takes the token
      unasked only after ``T_NO_TOKEN + T_SLOT * MAC`` of complete silence.  On
      a live bus the token circulates constantly, so the node simply waits to
      be polled into the ring.  (It used to claim the token after 0.6 s
      without a token *addressed to it*: a second token on a working trunk.)
    * **Never hold the token waiting.**  A confirmed request waits at most
      ``T_REPLY_TIMEOUT`` for the answer, and a Reply-Postponed releases the
      token at once.  A late answer still arrives -- the device sends it when
      it next holds the token -- and is matched to the request then.  Holding
      the token for a 3 s timeout made every other master regenerate it.
    * **One poll-for-master per token pass**, every ``N_POLL`` passes, as the
      standard says.  Polling a run of 32 addresses on every pass added
      seconds of dead time to each rotation, and dropped the token entirely
      when the next master was more than 32 addresses away.
    * **Echo-tolerant.**  Some USB adapters echo transmitted bytes; frames we
      sent ourselves are recognised and ignored, so the echo is never taken
      for a duplicate MAC or a reply.
    """

    def __init__(self, serial_port, mac: int = 1, max_master: int = 127,
                 device_instance: int = 999999, name: str = "bacpro",
                 listen_time: float = DEFAULT_LISTEN, max_info_frames: int = 1):
        self.serial = serial_port
        self.mac = int(mac)
        self.max_master = max(1, min(int(max_master), 127))
        if not 0 <= self.mac <= 127:
            raise ValueError("MS/TP master MAC must be 0-127")
        if self.mac > self.max_master:
            raise ValueError("MAC must not be above Max Master")
        self.device_instance = device_instance
        self.name = name
        self.listen_time = max(0.0, float(listen_time))

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._buffer = b""

        self._have_token = False
        self._joined = False             # listen phase over, may transmit
        self._last_rx = 0.0              # last octet heard on the line
        self._ns: Optional[int] = None   # next station (None = unknown)
        self._ps = (self.mac + 1) % (self.max_master + 1)  # next gap address to poll
        self._token_count = 0
        self._info_frames = 0
        self._max_info_frames = max(1, int(max_info_frames))
        self._sent_recent: list = []     # (frame bytes, time) for echo suppression

        self._requests: list[dict] = []
        self._request_lock = threading.Lock()
        self._iams: list[dict] = []
        self._iam_lock = threading.Lock()

        self.masters_seen: set = set()
        self.fault: Optional[str] = None
        self.state = "idle"
        self.stats = {
            "tokens": 0, "frames_sent": 0, "frames_received": 0,
            "crc_errors": 0, "timeouts": 0, "polls": 0, "postponed": 0,
            "echoes": 0,
        }

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self._running:
            return
        self._running = True
        self._last_rx = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        self._fail_all(MstpError("MS/TP transport stopped"))
        try:
            self.serial.close()
        except Exception:
            pass

    def wait_joined(self, timeout: float) -> bool:
        """Block until the listen phase is over (or the node faulted)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._joined or self.fault:
                break
            time.sleep(0.02)
        return self._joined and not self.fault

    # -- low level I/O -----------------------------------------------------
    def _read_bytes(self, timeout: float) -> bytes:
        deadline = time.time() + timeout
        chunk = b""
        while time.time() < deadline:
            try:
                waiting = getattr(self.serial, "in_waiting", 0)
            except Exception:
                waiting = 0
            if waiting:
                try:
                    chunk += self.serial.read(waiting)
                except Exception:
                    break
                self._last_rx = time.time()
                continue
            if chunk:
                break
            time.sleep(0.002)
        return chunk

    def _read_frame(self, timeout: float):
        """Next valid frame that is not the echo of our own transmission."""
        deadline = time.time() + timeout
        while True:
            parsed = parse_frame(self._buffer)
            if parsed:
                frame_type, dest, src, data, consumed = parsed
                self._buffer = self._buffer[consumed:]
                if frame_type in ("bad-crc", "bad-length"):
                    self.stats["crc_errors"] += 1
                    continue
                if src == self.mac and self._is_echo(frame_type, dest, src, data):
                    self.stats["echoes"] += 1
                    continue
                return frame_type, dest, src, data
            if time.time() >= deadline:
                return None
            self._buffer += self._read_bytes(min(0.01, max(0.0, deadline - time.time())) or 0.002)
            if len(self._buffer) > 4096:
                self._buffer = self._buffer[-1024:]

    def _is_echo(self, frame_type, dest, src, data) -> bool:
        raw = build_frame(frame_type, dest, src, data)
        now = time.time()
        self._sent_recent = [(f, t) for f, t in self._sent_recent if now - t < 1.0]
        for index, (frame, _t) in enumerate(self._sent_recent):
            if frame == raw:
                del self._sent_recent[index]
                return True
        return False

    def _send(self, frame_type: int, dest: int, data: bytes = b""):
        if self.fault:
            raise MstpError(self.fault)
        frame = build_frame(frame_type, dest, self.mac, data)
        try:
            self.serial.write(frame)
            self.serial.flush()
        except Exception as exc:  # noqa: BLE001
            raise MstpError(f"serial write failed: {exc}") from exc
        self._sent_recent.append((frame, time.time()))
        del self._sent_recent[:-16]
        self.stats["frames_sent"] += 1

    # -- main loop -----------------------------------------------------------
    def _run(self):
        started = time.time()
        self.state = "listening"
        while self._running:
            try:
                frame = self._read_frame(0.01)
                if frame:
                    self._handle_frame(frame)
                if self.fault:
                    self.state = "fault"
                    time.sleep(0.05)
                    continue

                now = time.time()
                if not self._joined:
                    if now - started >= self.listen_time:
                        self._joined = True
                        self.state = "waiting-for-token"
                    continue

                silence = T_NO_TOKEN + T_SLOT * self.mac
                if not self._have_token and now - self._last_rx > silence:
                    # The line is dead: no master is running the ring.  Clause
                    # 9.5.6 NO_TOKEN -> POLL_FOR_MASTER: we may generate it.
                    self._take_token()

                if self._have_token:
                    self._use_token()
            except Exception:  # noqa: BLE001 - never let the bus thread die
                self.state = "error"
                self._have_token = False
                time.sleep(0.05)

    def _take_token(self):
        self._have_token = True
        self._info_frames = 0
        self.stats["tokens"] += 1
        self.state = "use-token"

    def _handle_frame(self, frame):
        frame_type, dest, src, data = frame
        self.stats["frames_received"] += 1

        if src == self.mac:
            # Not our echo (that was filtered), so another node owns our MAC.
            self._set_fault(f"MAC {self.mac} is already used by another device on "
                            "this trunk. Pick a free MAC address.")
            return
        if frame_type in (FRAME_TOKEN, FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL):
            self.masters_seen.add(src)

        if dest not in (self.mac, BROADCAST_MAC):
            return
        if not self._joined:
            # Listen-only: answer nothing, the ring will poll us again later.
            return

        if frame_type == FRAME_TOKEN and dest == self.mac:
            self._take_token()
            return
        if frame_type == FRAME_POLL_FOR_MASTER and dest == self.mac:
            self._send(FRAME_REPLY_TO_POLL, src)
            return
        if frame_type == FRAME_TEST_REQUEST and dest == self.mac:
            self._send(FRAME_TEST_RESPONSE, src, data)
            return
        if frame_type == FRAME_REPLY_POSTPONED and dest == self.mac:
            with self._request_lock:
                for request in self._requests:
                    if request.get("awaiting") and request["dest"] == src:
                        request["postponed"] = True
            self.stats["postponed"] += 1
            return
        if frame_type in (FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY):
            apdu = npdu_to_apdu(data)
            if apdu:
                self._handle_apdu(apdu, src)

    def _handle_apdu(self, apdu: bytes, src: int):
        pdu_type = apdu[0] & 0xF0

        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x00:
            self._record_iam(apdu, src)
            return

        if pdu_type in (0x20, 0x30, 0x50, 0x60, 0x70) and len(apdu) >= 2:
            invoke = apdu[1]
            with self._request_lock:
                for request in self._requests:
                    if (request.get("invoke") == invoke and request.get("awaiting")
                            and request["dest"] == src):
                        request["response"] = apdu
                        request["awaiting"] = False
                        request["event"].set()
                        return

    def _record_iam(self, apdu: bytes, src: int):
        # Share the IP decoder: an I-Am is an I-Am whichever link it arrived
        # on, and the tag octet before the object identifier must be skipped.
        from .client import parse_iam

        parsed = parse_iam(apdu)
        if not parsed:
            return
        instance, max_apdu, segmentation, vendor = parsed
        with self._iam_lock:
            self._iams.append({
                "device_instance": instance,
                "max_apdu": max_apdu,
                "segmentation": segmentation,
                "vendor_id": vendor,
                "mac": src,
                "address": f"MS/TP {src}",
                "port": 0,
                "transport": "mstp",
            })

    def _set_fault(self, message: str):
        if self.fault:
            return
        self.fault = message
        self._have_token = False
        self.state = "fault"
        self._fail_all(MstpError(message))

    def _fail_all(self, error: Exception):
        with self._request_lock:
            pending = list(self._requests)
            self._requests.clear()
        for request in pending:
            if not request["event"].is_set():
                request["error"] = error
                request["event"].set()

    # -- token use ------------------------------------------------------------
    def _use_token(self):
        """Send at most ``max_info_frames`` frames, then pass the token on."""
        while self._info_frames < self._max_info_frames and self._running:
            with self._request_lock:
                request = next((r for r in self._requests if not r.get("sent")), None)
                if request is not None:
                    request["sent"] = True
                    request["awaiting"] = request["expecting_reply"]
                    request["sent_at"] = time.time()
            if request is None:
                break
            self._info_frames += 1
            frame_type = (FRAME_DATA_EXPECTING_REPLY if request["expecting_reply"]
                          else FRAME_DATA_NOT_EXPECTING_REPLY)
            try:
                self._send(frame_type, request["dest"], apdu_to_npdu(request["apdu"]))
            except MstpError as exc:
                request["error"] = exc
                request["event"].set()
                self._finish(request)
                continue
            if not request["expecting_reply"]:
                request["event"].set()
                self._finish(request)
                continue
            # Wait for the reply while we hold the token -- but only for the
            # reply window.  A device that needs longer says Reply-Postponed
            # (or simply stays quiet) and answers once it holds the token.
            self.state = "wait-reply"
            deadline = time.time() + T_REPLY_TIMEOUT
            while time.time() < deadline and self._running:
                if request["event"].is_set() or request.get("postponed"):
                    break
                frame = self._read_frame(0.01)
                if frame:
                    self._handle_frame(frame)
                    if self.fault:
                        return
        self._pass_token()

    def _poll(self, address: int) -> bool:
        """One Poll-For-Master; True if ``address`` answered."""
        self.stats["polls"] += 1
        self.state = "poll-for-master"
        self._send(FRAME_POLL_FOR_MASTER, address)
        deadline = time.time() + T_USAGE_TIMEOUT
        while time.time() < deadline:
            frame = self._read_frame(0.005)
            if not frame:
                continue
            ftype, fdest, fsrc, _ = frame
            if ftype == FRAME_REPLY_TO_POLL and fdest == self.mac and fsrc == address:
                self.masters_seen.add(fsrc)
                return True
            self._handle_frame(frame)
        return False

    def _advance(self, address: int) -> int:
        return (address + 1) % (self.max_master + 1)

    def _pass_token(self):
        """Clause 9.5.6 DONE_WITH_TOKEN / PASS_TOKEN, one step per call."""
        self._token_count += 1
        if self._ns is not None and self._token_count % N_POLL != 0:
            if self._send_token(self._ns):
                return
            # The successor is gone: find a new one from the next address.
            self._ps = self._advance(self._ns)
            self._ns = None

        if self._ns is not None:
            # Maintenance poll: one address in the gap between us and NS, so a
            # master that joins the trunk is let into the ring.
            if self._ps == self._ns or self._ps == self.mac:
                self._ps = self._advance(self.mac)
            if self._ps != self._ns and self._ps != self.mac:
                if self._poll(self._ps):
                    self._ns = self._ps
                self._ps = self._advance(self._ps)
            if not self._send_token(self._ns):
                self._ps = self._advance(self._ns)
                self._ns = None
            return

        # Successor unknown.  Poll onwards; the first master that answers is
        # the next station.  A sole master polls one address per pass and
        # keeps the token between polls so its own requests are not delayed.
        if self._ps == self.mac:
            self._ps = self._advance(self.mac)
        if self._poll(self._ps):
            self._ns = self._ps
            self._ps = self._advance(self._ps)
            self._send_token(self._ns)
            return
        self._ps = self._advance(self._ps)
        # Still the token holder (sole master on this trunk).
        self._info_frames = 0
        self.state = "use-token"

    def _send_token(self, ns: int) -> bool:
        """Pass the token and confirm the successor took it."""
        for _attempt in range(N_RETRY_TOKEN + 1):
            try:
                self._send(FRAME_TOKEN, ns)
            except MstpError:
                break
            self._have_token = False
            self.state = "waiting-for-token"
            heard_at = self._last_rx
            deadline = time.time() + T_USAGE_TIMEOUT
            while time.time() < deadline:
                frame = self._read_frame(0.005)
                if frame:
                    self._handle_frame(frame)
                    return True
            if self._last_rx > heard_at + 0.0005 and self._buffer:
                return True                 # activity that is still arriving
            if self._have_token:            # it came straight back to us
                return True
            self._have_token = True         # nobody took it: we still own it
        self.state = "use-token"
        return False

    def _finish(self, request):
        with self._request_lock:
            if request in self._requests:
                self._requests.remove(request)

    # -- public API --------------------------------------------------------
    def request(self, apdu: bytes, dest: int, expecting_reply: bool = True,
                timeout: float = 3.0) -> bytes:
        """Queue one APDU for the next token and wait for the answer.

        ``timeout`` runs from when the frame is actually sent; waiting for the
        token is bounded separately so a busy trunk is not mistaken for a
        silent device.
        """
        if not self._running:
            raise MstpError("MS/TP transport is not running")
        if self.fault:
            raise MstpError(self.fault)
        request = {
            "apdu": apdu, "dest": dest, "expecting_reply": expecting_reply,
            "timeout": timeout, "event": threading.Event(),
            "response": None, "error": None, "sent": False, "awaiting": False,
            "invoke": apdu[2] if len(apdu) > 2 and (apdu[0] & 0xF0) == 0x00 else None,
            "postponed": False, "sent_at": None,
        }
        with self._request_lock:
            self._requests.append(request)
        token_wait = max(5.0, self.listen_time + 3.0)
        queued = time.time()
        while not request["event"].wait(0.02):
            now = time.time()
            sent_at = request.get("sent_at")
            if sent_at is None and now - queued > token_wait:
                self._finish(request)
                raise MstpTimeout(
                    f"MS/TP: never received the token (MAC {self.mac}). No master "
                    "has polled this address -- choose a MAC inside the other "
                    "masters' Max Master range.")
            if sent_at is not None and now - sent_at > timeout:
                self._finish(request)
                self.stats["timeouts"] += 1
                raise MstpTimeout(f"no MS/TP reply from MAC {dest}")
        self._finish(request)
        if request["error"]:
            raise request["error"]
        return request["response"] or b""

    def who_is(self, low: Optional[int] = None, high: Optional[int] = None,
               timeout: float = 3.0) -> list[dict]:
        from . import encoding as enc

        apdu = bytes([0x10, 0x08])
        if low is not None and high is not None:
            # Clause 16.10.1: the limits are context-tagged Unsigned, not
            # object identifiers.
            apdu += enc.ctx_uint(0, int(low)) + enc.ctx_uint(1, int(high))
        with self._iam_lock:
            self._iams.clear()
        self.request(apdu, BROADCAST_MAC, expecting_reply=False, timeout=timeout)
        time.sleep(timeout)
        with self._iam_lock:
            records = list(self._iams)
        unique = {}
        for record in records:
            unique.setdefault(record["device_instance"], record)
        return list(unique.values())

    def status(self) -> dict:
        return {
            "running": self._running,
            "mac": self.mac,
            "max_master": self.max_master,
            "state": self.state,
            "joined": self._joined,
            "fault": self.fault,
            "have_token": self._have_token,
            "next_station": self._ns,
            "masters_seen": sorted(self.masters_seen),
            "stats": dict(self.stats),
        }

# ---------------------------------------------------------------------------
# MS/TP client (mirrors BacnetClient's read/write API)
# ---------------------------------------------------------------------------
class MstpClient:
    """ReadProperty / RPM / WriteProperty over an :class:`MstpTransport`.

    Every method takes the same ``device`` keyword as the IP client.  On MS/TP
    the MAC already names exactly one device, so it is accepted and ignored;
    without it the server's calls raised ``TypeError`` and every direct
    RS-485 point read came back blank and every write failed.
    """

    def __init__(self, transport: MstpTransport):
        self.transport = transport
        self._invoke = 0
        self._invoke_lock = threading.Lock()

    def _next_invoke(self) -> int:
        with self._invoke_lock:
            self._invoke = (self._invoke % 255) + 1
            return self._invoke

    @staticmethod
    def _error_from(response: bytes):
        from .client import BacnetClient, BacnetError, REJECT_REASONS
        pdu_type = response[0] & 0xF0
        if pdu_type == 0x50:
            return BacnetClient._parse_error(response)
        if pdu_type == 0x60:
            reason = response[2] if len(response) > 2 else None
            return BacnetError(f"Request rejected by device (reason {reason}: "
                               f"{REJECT_REASONS.get(reason, 'unknown')}) over MS/TP")
        if pdu_type == 0x70:
            return BacnetError("Request aborted by device over MS/TP")
        return BacnetError(f"unexpected APDU type 0x{pdu_type:02X}")

    def read_property(self, mac: int, obj_type: int, instance: int,
                      prop_id: int, array_index: Optional[int] = None,
                      timeout: float = 3.0, retries: int = 1, device=None):
        from . import encoding as enc
        from .client import BacnetError, BacnetTimeout, parse_complex_ack

        last_error = None
        for _ in range(retries + 1):
            invoke = self._next_invoke()
            apdu = bytes([0x00, 0x05, invoke, 0x0C])
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            try:
                response = self.transport.request(apdu, mac, True, timeout)
            except MstpError as exc:
                last_error = BacnetTimeout(str(exc))
                continue
            if not response:
                last_error = BacnetTimeout("empty MS/TP response")
                continue
            pdu_type = response[0] & 0xF0
            if pdu_type == 0x30:
                if response[0] & 0x08:
                    raise BacnetError("segmented MS/TP response is not supported")
                return parse_complex_ack(response)["value"]
            raise self._error_from(response)
        raise last_error or BacnetTimeout("MS/TP read timed out")

    def read_property_multiple(self, mac: int, specs, timeout: float = 4.0,
                               retries: int = 0, device=None):
        """ReadPropertyMultiple over MS/TP.

        MS/TP frames are capped at 501 octets, so a large response would have to
        be segmented and this client does not implement segmentation.  Rather
        than return a half-parsed answer it raises, and the caller falls back to
        ReadProperty -- which is exactly what a commissioning tool should do on
        a bus that cannot carry the big response.
        """
        from .client import (BacnetError, BacnetTimeout, encode_rpm,
                             parse_rpm_ack)

        last_error = None
        for _ in range(retries + 1):
            invoke = self._next_invoke()
            apdu = encode_rpm(invoke, specs)
            try:
                response = self.transport.request(apdu, mac, True, timeout)
            except MstpError as exc:
                last_error = BacnetTimeout(str(exc))
                continue
            if not response:
                last_error = BacnetTimeout("empty MS/TP response")
                continue
            if response[0] & 0x08:
                raise BacnetError("segmented MS/TP response is not supported")
            pdu_type = response[0] & 0xF0
            if pdu_type == 0x30:
                if len(response) >= 3 and response[2] == 0x0E:
                    entries = parse_rpm_ack(response[3:])
                    return {(e["object_type"], e["object_instance"]): e
                            for e in entries}
                last_error = BacnetError("unexpected service in MS/TP ComplexACK")
                continue
            # Same wording as the IP client, so the server can tell "RPM is
            # not implemented" (reason 9) from "that request was too big".
            raise self._error_from(response)
        raise last_error or BacnetTimeout("MS/TP ReadPropertyMultiple timed out")

    def read_array(self, mac: int, obj_type: int, instance: int,
                   prop_id: int, max_items: int = 512, device=None) -> list:
        count = self.read_property(mac, obj_type, instance, prop_id, array_index=0)
        if not isinstance(count, int):
            return []
        return [self.read_property(mac, obj_type, instance, prop_id, array_index=i)
                for i in range(1, min(count, max_items) + 1)]

    def write_property(self, mac: int, obj_type: int, instance: int,
                       prop_id: int, value, priority: Optional[int] = None,
                       array_index: Optional[int] = None,
                       timeout: float = 3.0, device=None) -> bool:
        from . import encoding as enc
        from .client import BacnetError

        invoke = self._next_invoke()
        apdu = bytes([0x00, 0x05, invoke, 0x0F])
        apdu += enc.ctx_objid(0, obj_type, instance)
        apdu += enc.ctx_uint(1, prop_id)
        if array_index is not None:
            apdu += enc.ctx_uint(2, array_index)
        apdu += enc.encode_write_value(obj_type, value)
        if priority is not None:
            apdu += enc.ctx_uint(4, priority)
        response = self.transport.request(apdu, mac, True, timeout)
        if not response:
            raise BacnetError("no MS/TP write response")
        pdu_type = response[0] & 0xF0
        if pdu_type == 0x20:
            return True
        raise self._error_from(response)
