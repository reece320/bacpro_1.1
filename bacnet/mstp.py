"""BACnet MS/TP data link layer (ASHRAE 135 clause 9) over RS-485.

Implements a master node: the clause 9.3 frame codec (header CRC-8, data
CRC-16), the clause 9.5.6 master state machine (token passing, Poll-For-Master
successor discovery, lost-token recovery by time slot, Reply Postponed), and
confirmed-request/response exchange.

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

# Largest Data field of a standard (non-COBS) frame, clause 9.3.  An NPDU this
# size carries an APDU of 480 octets, which is why MS/TP's max-APDU is 480.
MAX_DATA = 501

# Clause 9.5.3 timing, in seconds.  Where the standard gives a range the value
# sits inside it with room for a USB RS-485 adapter's latency.
T_NO_TOKEN = 0.500           # silence after which the token is presumed lost
T_SLOT = 0.010               # per-address slot when claiming a lost token
T_USAGE_TIMEOUT = 0.060      # 20-100 ms: successor must start using the token
T_REPLY_TIMEOUT = 0.300      # 255-300 ms: reply (or Reply Postponed) deadline
T_FRAME_ABORT = 0.100        # 60 bit times-100 ms: gap that aborts a frame
N_POLL = 50                  # token passes between maintenance Poll-For-Master
N_RETRY_TOKEN = 1
N_MIN_OCTETS = 4             # octets that prove another node is transmitting
N_MAX_INFO_FRAMES = 1

# Kept for callers that imported the old names.
T_POLL_TIMEOUT = T_USAGE_TIMEOUT

MSTP_BAUD_RATES = (9600, 19200, 38400, 57600, 76800, 115200)


class MstpError(Exception):
    pass


class MstpTimeout(MstpError):
    pass


# ---------------------------------------------------------------------------
# CRCs (clause 9.4 / Annex G).  Verified against the bacnet-stack unit test:
# a Token from 0x05 to 0x10 has header CRC register 0x73, transmitted as 0x8C,
# and CRC-16 is the X.25 polynomial (check value 0x906E for "123456789").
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
    """Encode one MS/TP frame (ASHRAE 135 clause 9.3).

    Preamble 55 FF, frame type, destination, source, Length (two octets, MSB
    first, the length of the *Data field only*), header CRC, then -- only when
    Length is non-zero -- the data and its CRC-16, least significant octet
    first.  A Token is therefore eight octets: ``55 FF 00 DA SA 00 00 HC``.

    Counting the data CRC in Length, and sending a data CRC on a zero-length
    frame, made every frame unreadable to real MS/TP devices: a controller
    took the CRC for data and the next frame's preamble for the CRC.
    """
    data = bytes(data)
    if len(data) > MAX_DATA:
        raise MstpError(f"MS/TP data field of {len(data)} octets exceeds {MAX_DATA}")
    header = bytes([frame_type & 0xFF, dest & 0xFF, src & 0xFF,
                    (len(data) >> 8) & 0xFF, len(data) & 0xFF])
    frame = PREAMBLE + header + bytes([crc_header(header)])
    if data:
        data_crc = crc_data(data)
        frame += data + bytes([data_crc & 0xFF, (data_crc >> 8) & 0xFF])
    return frame


def parse_frame(buffer: bytes):
    """Parse one frame from the start of *buffer* (clause 9.5.4 receive rules).

    Returns ``(frame_type, dest, src, data, consumed)``, ``None`` while the
    frame is incomplete, or ``(error, dest, src, b"", consumed)`` with error
    ``"bad-crc"`` / ``"bad-length"``.  A bad header CRC resynchronises one octet
    after the preamble, as the receive state machine does; a frame too long
    for a standard data field is skipped whole (its Length is trustworthy
    once the header CRC has passed).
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
    if crc_header(buffer[offset:offset + 5]) != buffer[offset + 5]:
        return ("bad-crc", dest, src, b"", start + 1)
    header_end = offset + 6
    if length == 0:
        return (frame_type, dest, src, b"", header_end)
    end = header_end + length + 2
    if len(buffer) < end:
        return None
    if length > MAX_DATA:
        # A COBS-encoded extended frame (types 32-127) or a corrupt length:
        # either way not something this node can take; skip it whole.
        return ("bad-length", dest, src, b"", end)
    data = buffer[header_end:header_end + length]
    data_crc = buffer[end - 2] | (buffer[end - 1] << 8)
    if crc_data(data) != data_crc:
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


def apdu_to_npdu(apdu: bytes, expecting_reply: bool = False) -> bytes:
    """NPCI for a local MS/TP APDU.  A confirmed request sets the
    data-expecting-reply bit (clause 6.2.2), which is what entitles the
    responder to answer inside Treply_delay or send Reply Postponed."""
    return bytes([0x01, 0x04 if expecting_reply else 0x00]) + apdu


# ---------------------------------------------------------------------------
# Master node
# ---------------------------------------------------------------------------
class MstpTransport:
    """A BACnet MS/TP master node on one serial port (ASHRAE 135 clause 9.5.6).

    One thread owns the port and runs the master state machine: IDLE, USE_TOKEN,
    WAIT_FOR_REPLY, DONE_WITH_TOKEN, PASS_TOKEN, POLL_FOR_MASTER and NO_TOKEN.
    The rules that keep a tool from disrupting a live trunk:

    * The token is presumed lost only after Tno_token of *silence on the wire*
      (no octet from anyone), plus Tslot per address below ours.  Hearing other
      masters pass the token among themselves is not silence: a node that has
      not been polled yet waits to be polled; it never generates a second
      token.
    * A reply is awaited for Treply_timeout (300 ms), not seconds.  Holding the
      token silently longer lets another master declare it lost and generate a
      second one.
    * Reply Postponed releases the token; the answer arrives later as a Data
      Not Expecting Reply frame when the responder holds the token.
    * Only frames addressed to this node (or broadcast) are taken, and a reply
      must come from the node the request went to.
    """

    def __init__(self, serial_port, mac: int = 1, max_master: int = 127,
                 device_instance: int = 999999, name: str = "bacpro"):
        self.serial = serial_port
        self.mac = mac
        self.max_master = max(1, min(max_master, 127))
        self.device_instance = device_instance
        self.name = name

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._buffer = b""
        self._lock = threading.Lock()

        # Silence timer: the last octet seen on the wire, either direction.
        self._rx_at = time.monotonic()
        self._tx_at = 0.0
        self._rx_octets = 0           # running count, for EventCount checks
        self._partial_at = 0.0

        self._have_token = False
        self._ns = mac                # next station (unknown == TS)
        self._ps = mac                # poll station
        self._token_count = N_POLL    # poll for a successor on the first token
        self._frame_count = 0
        self._sole_master = False
        self._max_info_frames = N_MAX_INFO_FRAMES
        try:
            baud = int(getattr(serial_port, "baudrate", 38400) or 38400)
        except (TypeError, ValueError):
            baud = 38400
        # Tturnaround: 40 bit times between the last octet heard and our first.
        self._turnaround = 40.0 / max(1200, baud)

        self._pending = None          # frame read by a token state for IDLE

        self._requests: list[dict] = []
        self._request_lock = threading.Lock()
        self._iams: list[dict] = []
        self._iam_lock = threading.Lock()
        # Every MAC heard on the wire -> when, and whether it passes the token.
        # A device can be alive on the trunk and still not answer Who-Is.
        self._heard: dict[int, dict] = {}

        self.state = "idle"
        self.stats = {
            "tokens": 0, "frames_sent": 0, "frames_received": 0,
            "crc_errors": 0, "timeouts": 0, "polls": 0,
            "postponed": 0, "tokens_generated": 0, "frames_not_for_us": 0,
            "routed_ignored": 0,
        }

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self._running:
            return
        self._running = True
        self._rx_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)
        with self._request_lock:
            pending = list(self._requests)
            self._requests.clear()
        for request in pending:
            request["error"] = MstpError("MS/TP transport stopped")
            request["event"].set()
        try:
            self.serial.close()
        except Exception:
            pass

    # -- low level I/O -----------------------------------------------------
    def _silence(self) -> float:
        return time.monotonic() - max(self._rx_at, self._tx_at)

    def _pump(self) -> int:
        """Move whatever the port has into the buffer; return octets read."""
        try:
            waiting = getattr(self.serial, "in_waiting", 0)
        except Exception:
            waiting = 0
        if not waiting:
            return 0
        try:
            chunk = self.serial.read(waiting)
        except Exception:
            return 0
        if chunk:
            self._buffer += chunk
            self._rx_at = time.monotonic()
            self._rx_octets += len(chunk)
            if len(self._buffer) > 8192:
                self._buffer = self._buffer[-2048:]
        return len(chunk or b"")

    def _next_frame(self):
        """One complete frame from the buffer, or None.  Applies Tframe_abort."""
        while True:
            parsed = parse_frame(self._buffer)
            if parsed is None:
                if self._buffer and self._buffer.find(PREAMBLE) >= 0:
                    # A frame has started.  If the line has gone quiet in the
                    # middle of it for Tframe_abort, it is never finishing.
                    if time.monotonic() - self._rx_at >= T_FRAME_ABORT:
                        self._buffer = self._buffer[self._buffer.find(PREAMBLE) + 1:]
                        self.stats["crc_errors"] += 1
                        continue
                elif len(self._buffer) > 1:
                    self._buffer = self._buffer[-1:]    # keep a possible 0x55
                return None
            frame_type, dest, src, data, consumed = parsed
            self._buffer = self._buffer[consumed:]
            if frame_type in ("bad-crc", "bad-length"):
                self.stats["crc_errors"] += 1
                continue
            if src == self.mac:
                continue        # our own frame echoed back by the adapter
            self.stats["frames_received"] += 1
            if src != BROADCAST_MAC:
                self._heard[src] = {
                    "at": time.monotonic(),
                    "master": frame_type in (FRAME_TOKEN, FRAME_POLL_FOR_MASTER,
                                             FRAME_REPLY_TO_POLL)
                    or self._heard.get(src, {}).get("master", False)}
            return frame_type, dest, src, data

    def _read_frame(self, timeout: float):
        """Wait up to *timeout* for a frame (used outside the state machine)."""
        deadline = time.monotonic() + timeout
        while True:
            self._pump()
            frame = self._next_frame()
            if frame or time.monotonic() >= deadline:
                return frame
            time.sleep(0.001)

    def _send(self, frame_type: int, dest: int, data: bytes = b""):
        frame = build_frame(frame_type, dest, self.mac, data)
        gap = self._turnaround - (time.monotonic() - self._rx_at)
        if gap > 0:
            time.sleep(gap)
        try:
            self.serial.write(frame)
            self.serial.flush()
        except Exception as exc:  # noqa: BLE001
            raise MstpError(f"serial write failed: {exc}") from exc
        self._tx_at = time.monotonic()
        self.stats["frames_sent"] += 1

    def _next_mac(self, mac: int) -> int:
        return (mac + 1) % (self.max_master + 1)

    # -- IDLE --------------------------------------------------------------
    def _run(self):
        while self._running:
            try:
                self._pump()
                frame, self._pending = self._pending, None
                if frame is None:
                    frame = self._next_frame()
                if frame is not None:
                    self._idle_frame(frame)
                elif self._silence() >= T_NO_TOKEN:
                    self._no_token()
                else:
                    time.sleep(0.001)
                self._expire_requests()
            except Exception:  # noqa: BLE001 - never let the bus thread die
                self.state = "error"
                time.sleep(0.05)

    def _idle_frame(self, frame):
        """IDLE state: react to one frame (clause 9.5.6.2)."""
        frame_type, dest, src, data = frame
        if dest not in (self.mac, BROADCAST_MAC):
            self.stats["frames_not_for_us"] += 1
            return
        if frame_type == FRAME_TOKEN and dest == self.mac:
            self.stats["tokens"] += 1
            self._hold_token("use")
            return
        if frame_type == FRAME_POLL_FOR_MASTER and dest == self.mac:
            self._send(FRAME_REPLY_TO_POLL, src)
            return
        if frame_type == FRAME_TEST_REQUEST and dest == self.mac:
            self._send(FRAME_TEST_RESPONSE, src, data)
            return
        if frame_type in (FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY):
            self._deliver(frame_type, dest, src, data)

    def _deliver(self, frame_type, dest, src, data) -> bool:
        """Hand a data frame to the APDU layer; True if it answered a request."""
        apdu = npdu_to_apdu(data)
        if not apdu:
            return False
        if data[1] & 0x08:
            # Source specifier: this came through a router from another
            # network, and ``src`` is the router's MAC, not the device's.  This
            # client cannot address a routed device, and listing it under the
            # router's MAC would read the router's points as the device's.
            self.stats["routed_ignored"] += 1
            return False
        pdu_type = apdu[0] & 0xF0
        if (frame_type == FRAME_DATA_EXPECTING_REPLY and dest == self.mac
                and pdu_type == 0x00 and len(apdu) >= 4):
            # A confirmed request to us.  This node is a client: answer at once
            # with Reject unrecognized-service rather than leave the requester
            # waiting out its timeout.
            self._send(FRAME_DATA_NOT_EXPECTING_REPLY, src,
                       apdu_to_npdu(bytes([0x60, apdu[2], 9])))
            return False
        return self._handle_apdu(apdu, src, dest)

    # -- token holder: USE_TOKEN .. PASS_TOKEN ------------------------------
    def _hold_token(self, state: str):
        """Run the token-holding states until the token is passed or dropped."""
        self._have_token = True
        self._frame_count = 0
        try:
            while self._running and state != "idle":
                if state == "use":
                    state = self._use_token()
                elif state == "done":
                    state = self._done_with_token()
                elif state == "pass":
                    state = self._pass_token_state()
                elif state == "poll":
                    state = self._poll_for_master_state()
                else:
                    state = "idle"
        finally:
            self._have_token = False
            self.state = "idle"

    def _use_token(self) -> str:
        self.state = "use-token"
        self._expire_requests()
        if self._frame_count >= self._max_info_frames:
            return "done"
        request = self._take_request()
        if request is None:
            self._frame_count = self._max_info_frames
            return "done"
        expecting = request["expecting_reply"] and request["dest"] != BROADCAST_MAC
        frame_type = (FRAME_DATA_EXPECTING_REPLY if expecting
                      else FRAME_DATA_NOT_EXPECTING_REPLY)
        try:
            self._send(frame_type, request["dest"],
                       apdu_to_npdu(request["apdu"], expecting))
        except MstpError as exc:
            self._fail(request, exc)
            return "done"
        self._frame_count += 1
        if not expecting:
            self._finish(request)
            request["event"].set()
            return "done"
        return self._wait_for_reply(request)

    def _wait_for_reply(self, request) -> str:
        """WAIT_FOR_REPLY: Treply_timeout of silence ends it (clause 9.5.6.4)."""
        self.state = "wait-reply"
        while self._running:
            self._pump()
            frame = self._next_frame()
            if frame is None:
                if self._silence() >= T_REPLY_TIMEOUT:
                    self.stats["timeouts"] += 1
                    self._fail(request, MstpTimeout(
                        f"no MS/TP reply from MAC {request['dest']} within "
                        f"{int(T_REPLY_TIMEOUT * 1000)} ms"))
                    self._frame_count = self._max_info_frames
                    return "done"
                time.sleep(0.001)
                continue
            frame_type, dest, src, data = frame
            if dest != self.mac:
                # Another node is talking: possibly a second token.  Drop ours
                # and synchronise with the network; the request stays pending
                # until its own timeout in case the answer still comes.
                self.stats["frames_not_for_us"] += 1
                self._pending = frame
                return "idle"
            if frame_type == FRAME_REPLY_POSTPONED:
                self.stats["postponed"] += 1
                request["postponed"] = True
                return "done"
            if frame_type in (FRAME_DATA_NOT_EXPECTING_REPLY,
                              FRAME_DATA_EXPECTING_REPLY):
                self._deliver(frame_type, dest, src, data)
                return "done"
            if frame_type == FRAME_TEST_RESPONSE:
                return "done"
            self._pending = frame
            return "idle"       # token / poll addressed to us: unexpected
        return "idle"

    def _done_with_token(self) -> str:
        """DONE_WITH_TOKEN (clause 9.5.6.5): send more, pass, or poll."""
        self.state = "done-with-token"
        next_this = self._next_mac(self.mac)
        next_poll = self._next_mac(self._ps)
        if self._frame_count < self._max_info_frames:
            return "use"
        if not self._sole_master and self._ns == self.mac:
            # Next station unknown: look for one.
            self._ps = next_this
            self._send_pfm(self._ps)
            return "poll"
        if self._token_count < N_POLL - 1:
            if self._sole_master and self._ns != next_this:
                # Only master on the wire: keep the token, briefly yield.
                self._frame_count = 0
                self._token_count += 1
                self._idle_wait(0.005)
                return "use"
            self._token_count += 1
            self._send_token()
            return "pass"
        if next_poll == self._ns:
            if self._sole_master:
                self._ps = self._next_mac(self._ns)
                self._send_pfm(self._ps)
                self._ns = self.mac
                self._token_count = 1
                return "poll"
            self._ps = self.mac
            self._send_token()
            self._token_count = 1
            return "pass"
        self._ps = next_poll                          # maintenance poll
        self._send_pfm(self._ps)
        return "poll"

    def _pass_token_state(self) -> str:
        """PASS_TOKEN: the successor must start transmitting within
        Tusage_timeout; retry once, then poll for a new successor."""
        self.state = "pass-token"
        retries = 0
        while self._running:
            self._pump()
            frame = self._next_frame()
            if frame is not None:
                # SawTokenUser.  Counted in whole frames rather than octets so
                # an adapter that echoes our own Token cannot fake it.
                self._pending = frame
                return "idle"
            if self._silence() > T_USAGE_TIMEOUT:
                if retries < N_RETRY_TOKEN:
                    retries += 1
                    self._send_token()
                    continue
                # FindNewSuccessor
                self._ps = self._next_mac(self._ns)
                self._ns = self.mac
                self._token_count = 0
                self._send_pfm(self._ps)
                return "poll"
            time.sleep(0.001)
        return "idle"

    def _poll_for_master_state(self) -> str:
        """POLL_FOR_MASTER: wait Tusage_timeout for Reply To Poll."""
        self.state = "poll-for-master"
        while self._running:
            self._pump()
            frame = self._next_frame()
            if frame is not None:
                frame_type, dest, src, _data = frame
                if dest == self.mac and frame_type == FRAME_REPLY_TO_POLL:
                    self._sole_master = False
                    self._ns = src
                    self._ps = self.mac
                    self._token_count = 0
                    self._send_token()
                    return "pass"
                self._pending = frame
                return "idle"                          # unexpected: drop token
            if self._silence() > T_USAGE_TIMEOUT:
                if self._sole_master:
                    self._frame_count = 0
                    return "use"
                if self._ns != self.mac:
                    self._send_token()                 # DoneWithPFM
                    return "pass"
                next_poll = self._next_mac(self._ps)
                if next_poll != self.mac:
                    self._ps = next_poll               # SendNextPFM
                    self._send_pfm(self._ps)
                    continue
                self._sole_master = True               # DeclareSoleMaster
                self._frame_count = 0
                return "use"
            time.sleep(0.001)
        return "idle"

    def _no_token(self):
        """NO_TOKEN (clause 9.5.6.7): claim the token only in our time slot."""
        self.state = "no-token"
        base = self._rx_octets
        my_slot = T_NO_TOKEN + T_SLOT * self.mac
        while self._running and self._silence() < my_slot:
            self._pump()
            if self._rx_octets - base > N_MIN_OCTETS:
                self.state = "idle"
                return                                 # someone lower spoke
            time.sleep(0.001)
        if not self._running:
            return
        quiet = self._silence()
        ns_slot = T_NO_TOKEN + T_SLOT * (self.mac + 1)
        mm_slot = T_NO_TOKEN + T_SLOT * (self.max_master + 1)
        if quiet < ns_slot or quiet > mm_slot:
            # GenerateToken: we are the lowest address still alive.
            self.stats["tokens_generated"] += 1
            self._ps = self._next_mac(self.mac)
            self._ns = self.mac
            self._token_count = 0
            self._send_pfm(self._ps)
            self._have_token = True
            self._hold_token("poll")
        else:
            self.state = "idle"
            time.sleep(0.001)

    def _send_token(self):
        try:
            self._send(FRAME_TOKEN, self._ns)
        except MstpError:
            pass

    def _send_pfm(self, mac: int):
        self.stats["polls"] += 1
        try:
            self._send(FRAME_POLL_FOR_MASTER, mac)
        except MstpError:
            pass

    def _idle_wait(self, seconds: float):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with self._request_lock:
                if any(not r.get("sent") for r in self._requests):
                    return
            time.sleep(0.001)

    # -- APDU layer ----------------------------------------------------------
    def _handle_apdu(self, apdu: bytes, src: int, dest: int = None) -> bool:
        pdu_type = apdu[0] & 0xF0

        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x00:
            self._record_iam(apdu, src)
            return False

        if pdu_type in (0x20, 0x30, 0x50, 0x60, 0x70) and len(apdu) >= 2:
            if dest is not None and dest != self.mac:
                return False
            invoke = apdu[1]
            with self._request_lock:
                for request in self._requests:
                    if (request.get("invoke") == invoke and request.get("awaiting")
                            and request.get("dest") == src):
                        request["response"] = apdu
                        request["awaiting"] = False
                        self._requests.remove(request)
                        request["event"].set()
                        return True
        return False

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

    def _take_request(self):
        with self._request_lock:
            request = next((r for r in self._requests if not r.get("sent")), None)
            if request is not None:
                request["sent"] = True
                request["sent_at"] = time.monotonic()
                request["awaiting"] = bool(request["expecting_reply"])
                request["invoke"] = (request["apdu"][2]
                                     if len(request["apdu"]) > 2 else None)
        return request

    def _fail(self, request, exc):
        request["error"] = exc
        request["awaiting"] = False
        self._finish(request)
        request["event"].set()

    def _expire_requests(self):
        """A request still awaiting its answer after WAIT_FOR_REPLY ended
        (Reply Postponed, or the token was dropped) is waited for until the
        request's own timeout, then failed."""
        now = time.monotonic()
        expired = []
        with self._request_lock:
            for request in list(self._requests):
                if (request.get("awaiting")
                        and now - request["sent_at"] > request["timeout"]):
                    self._requests.remove(request)
                    expired.append(request)
        for request in expired:
            self.stats["timeouts"] += 1
            if request.get("postponed"):
                message = (f"MAC {request['dest']} postponed its reply and "
                           "never sent it")
            else:
                message = f"no MS/TP reply from MAC {request['dest']}"
            request["error"] = MstpTimeout(message)
            request["awaiting"] = False
            request["event"].set()

    def _finish(self, request):
        with self._request_lock:
            if request in self._requests:
                self._requests.remove(request)

    # -- public API --------------------------------------------------------
    def request(self, apdu: bytes, dest: int, expecting_reply: bool = True,
                timeout: float = 3.0) -> bytes:
        if not self._running:
            raise MstpError("MS/TP transport is not running")
        request = {
            "apdu": apdu, "dest": dest, "expecting_reply": expecting_reply,
            "timeout": timeout, "event": threading.Event(),
            "response": None, "error": None, "sent": False, "awaiting": False,
            "invoke": None, "postponed": False,
        }
        with self._request_lock:
            self._requests.append(request)
        # Room for a full Poll-For-Master sweep before the token comes round:
        # on a trunk of slaves the first token takes max_master polls to find
        # there is no other master.
        token_wait = T_NO_TOKEN + (self.max_master + 1) * (T_USAGE_TIMEOUT + 0.01)
        if not request["event"].wait(timeout + token_wait):
            self._finish(request)
            if request.get("sent"):
                raise MstpTimeout(f"no MS/TP reply from MAC {dest}")
            raise MstpTimeout("MS/TP request timed out waiting for the token")
        if request["error"]:
            raise request["error"]
        return request["response"] or b""

    def who_is(self, low: Optional[int] = None, high: Optional[int] = None,
               timeout: float = 3.0) -> list[dict]:
        from . import encoding as enc

        apdu = bytes([0x10, 0x08])
        if low is not None and high is not None:
            # Range limits are context-tagged Unsigned (clause 16.10.1), not
            # object identifiers: an objid made device 1000 read as 33,555,432.
            apdu += enc.ctx_uint(0, int(low)) + enc.ctx_uint(1, int(high))
        with self._iam_lock:
            self._iams.clear()
        # Asked three times over the window: MS/TP does not retry a broadcast,
        # so one corrupted frame used to hide a device for the whole scan.
        started = time.monotonic()
        for burst in range(3 if timeout >= 1.0 else 1):
            pause = started + burst * timeout / 3.0 - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            self.request(apdu, BROADCAST_MAC, expecting_reply=False, timeout=timeout)
        time.sleep(max(0.0, started + timeout - time.monotonic()))
        with self._iam_lock:
            records = list(self._iams)
        # By instance *and* MAC: two devices sharing an instance is a fault the
        # operator has to see, not a repeat to drop.
        unique = {}
        for record in records:
            unique.setdefault((record["device_instance"], record["mac"]), record)
        return list(unique.values())

    def heard(self, within: float = 60.0) -> list[dict]:
        """MACs heard on the trunk lately, lowest first."""
        now = time.monotonic()
        return [{"mac": mac, "master": seen["master"]}
                for mac, seen in sorted(dict(self._heard).items())
                if now - seen["at"] <= within]

    def status(self) -> dict:
        return {
            "running": self._running,
            "mac": self.mac,
            "max_master": self.max_master,
            "state": self.state,
            "have_token": self._have_token,
            "next_station": self._ns,
            "sole_master": self._sole_master,
            "heard": self.heard(),
            "stats": dict(self.stats),
        }


# ---------------------------------------------------------------------------
# MS/TP client (mirrors BacnetClient's read/write API)
# ---------------------------------------------------------------------------
class MstpClient:
    def __init__(self, transport: MstpTransport):
        self.transport = transport
        self._invoke = 0

    def _next_invoke(self) -> int:
        self._invoke = (self._invoke % 255) + 1
        return self._invoke

    # ``device`` is accepted for parity with BacnetClient.  On MS/TP a MAC is
    # one device, so there is no route to choose; the server passes it on
    # every call, and without it every MS/TP read and write raised TypeError.
    def read_property(self, mac: int, obj_type: int, instance: int,
                      prop_id: int, array_index: Optional[int] = None,
                      timeout: float = 3.0, retries: int = 1, device=None):
        from . import encoding as enc
        from .client import (MSTP_SEGS_APDU, BacnetError, BacnetTimeout,
                             apdu_failure, confirmed_header, parse_complex_ack)

        last_error = None
        for _ in range(retries + 1):
            invoke = self._next_invoke()
            apdu = confirmed_header(invoke, 0x0C, MSTP_SEGS_APDU)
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
                return parse_complex_ack(response)["value"]
            if pdu_type in (0x50, 0x60, 0x70):
                raise apdu_failure(response)
            last_error = BacnetError(f"unexpected APDU type 0x{pdu_type:02X}")
        raise last_error or BacnetTimeout("MS/TP read timed out")

    def identify(self, macs, timeout: float = 1.0) -> list[dict]:
        """Ask nodes that did not answer Who-Is who they are.

        Reads the Device object by the wildcard instance 4194303, which means
        "whatever your instance is" (clause 12.11.1).  Same records as Who-Is.
        """
        from .client import BacnetError
        from .constants import PROPERTIES

        found = []
        for mac in macs:
            try:
                value = self.read_property(mac, 8, 4194303,
                                           PROPERTIES["object-identifier"],
                                           timeout=timeout, retries=0)
            except (BacnetError, MstpError):
                continue
            if (isinstance(value, dict) and value.get("type") == 8
                    and value.get("instance") != 4194303):
                found.append({"device_instance": value["instance"],
                              "max_apdu": None, "segmentation": None,
                              "vendor_id": None, "mac": mac,
                              "address": f"MS/TP {mac}", "port": 0,
                              "transport": "mstp"})
        return found

    def read_property_multiple(self, mac: int, specs, timeout: float = 4.0,
                               retries: int = 0, device=None):
        """ReadPropertyMultiple over MS/TP.

        MS/TP frames are capped at 501 octets, so a large response would have to
        be segmented and this client does not implement segmentation.  Rather
        than return a half-parsed answer it raises, and the caller falls back to
        ReadProperty -- which is exactly what a commissioning tool should do on
        a bus that cannot carry the big response.
        """
        from .client import (MSTP_SEGS_APDU, BacnetError, BacnetTimeout,
                             encode_rpm, parse_rpm_ack)

        last_error = None
        for _ in range(retries + 1):
            invoke = self._next_invoke()
            apdu = encode_rpm(invoke, specs, MSTP_SEGS_APDU)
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
            if pdu_type in (0x50, 0x60, 0x70):
                # Same wording as the IP client, so the server can tell "RPM is
                # not implemented" (reason 9) from "that request was too big".
                raise apdu_failure(response)
            last_error = BacnetError(f"unexpected APDU type 0x{pdu_type:02X}")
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
        """WriteProperty, sent exactly once: a write is never repeated, since
        a lost SimpleACK does not mean the write was not applied."""
        from . import encoding as enc
        from .client import (MSTP_SEGS_APDU, BacnetError, BacnetTimeout,
                             apdu_failure, confirmed_header)

        invoke = self._next_invoke()
        apdu = confirmed_header(invoke, 0x0F, MSTP_SEGS_APDU)
        apdu += enc.ctx_objid(0, obj_type, instance)
        apdu += enc.ctx_uint(1, prop_id)
        if array_index is not None:
            apdu += enc.ctx_uint(2, array_index)
        apdu += enc.encode_write_value(obj_type, value)
        if priority is not None:
            apdu += enc.ctx_uint(4, priority)
        try:
            response = self.transport.request(apdu, mac, True, timeout)
        except MstpTimeout as exc:
            if "waiting for the token" in str(exc):
                raise BacnetTimeout(f"{exc}. Nothing was sent, so nothing was "
                                    "written.") from exc
            raise BacnetTimeout(
                f"{exc}. The write was sent once and its reply was lost: the "
                "device may have applied it. Read the value back before "
                "writing again.") from exc
        except MstpError as exc:
            raise BacnetTimeout(str(exc)) from exc
        if not response:
            raise BacnetError("no MS/TP write response")
        pdu_type = response[0] & 0xF0
        if pdu_type == 0x20:
            return True
        raise apdu_failure(response)
