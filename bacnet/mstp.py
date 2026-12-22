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
from collections import deque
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
T_SEGMENT = 2.0              # clause 5.4.4: at least this long between segments
MAX_SEGMENTS = 64            # what MSTP_SEGS_APDU advertises
SEGMENT_WINDOW = 16          # largest actual-window-size granted
GLOBAL_NETWORK = 0xFFFF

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


def apdu_to_npdu(apdu: bytes, expecting_reply: bool = False,
                 route: Optional[tuple] = None) -> bytes:
    """NPCI for an MS/TP APDU.  A confirmed request sets the
    data-expecting-reply bit (clause 6.2.2), which is what entitles the
    responder to answer inside Treply_delay or send Reply Postponed.

    ``route`` is ``(network, mac)`` for a device beyond a router on this trunk;
    an empty mac is a broadcast on that network."""
    control = 0x04 if expecting_reply else 0x00
    if route is None:
        return bytes([0x01, control]) + apdu
    net, mac = route
    return (bytes([0x01, control | 0x20, net >> 8, net & 0xFF, len(mac)])
            + bytes(mac) + b"\xff" + apdu)


def npdu_source(npdu: bytes) -> Optional[tuple]:
    """``(network, mac)`` of a device beyond a router, ``None`` for a local one."""
    if len(npdu) < 2 or not npdu[1] & 0x08:
        return None
    offset = 2
    if npdu[1] & 0x20:
        offset += 3 + npdu[4]
    if len(npdu) < offset + 3 or len(npdu) < offset + 3 + npdu[offset + 2]:
        return None
    return ((npdu[offset] << 8) | npdu[offset + 1],
            bytes(npdu[offset + 3:offset + 3 + npdu[offset + 2]]))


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

    With ``listen_only`` the node never transmits: it does not claim or accept
    the token and does not answer a poll, so it cannot disturb a live trunk.  It
    still decodes everything it hears.
    """

    def __init__(self, serial_port, mac: int = 1, max_master: int = 127,
                 device_instance: int = 999999, name: str = "bacpro",
                 listen_only: bool = False):
        self.serial = serial_port
        self.listen_only = listen_only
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
        # (mac, device instance) -> (network, mac) beyond a router, or None for
        # a device on this trunk.  Learned from every I-Am.
        self._routes: dict[tuple, Optional[tuple]] = {}
        # Time between two tokens to the same node: how long the trunk takes to
        # go round.
        self._loop_mac: Optional[int] = None
        self._loop_at = 0.0
        self._loops: deque = deque(maxlen=20)
        self._started_at = time.monotonic()

        self.state = "idle"
        self.stats = {
            "tokens": 0, "frames_sent": 0, "frames_received": 0,
            "crc_errors": 0, "timeouts": 0, "polls": 0,
            "postponed": 0, "tokens_generated": 0, "frames_not_for_us": 0,
            "segments": 0,
        }

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self._running:
            return
        self._running = True
        self._rx_at = self._started_at = time.monotonic()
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
            if src == self.mac and not self.listen_only:
                continue        # our own frame echoed back by the adapter
            self.stats["frames_received"] += 1
            if frame_type == FRAME_TOKEN:
                self._time_token(dest)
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

    def _time_token(self, dest: int):
        now = time.monotonic()
        if dest == self._loop_mac:
            self._loops.append(now - self._loop_at)
        elif self._loop_mac is not None and now - self._loop_at < 10.0:
            return
        else:
            self._loops.clear()          # that node left the trunk: watch another
        self._loop_mac, self._loop_at = dest, now

    def _send(self, frame_type: int, dest: int, data: bytes = b""):
        if self.listen_only:
            raise MstpError("listen-only: nothing is transmitted")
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
                if self.listen_only:
                    self.state = "listening"
                    if frame is None:
                        time.sleep(0.001)
                    else:
                        self._overhear(frame)
                    continue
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

    def _overhear(self, frame):
        """Listen-only: note any I-Am that goes past, and nothing else."""
        frame_type, _dest, src, data = frame
        if frame_type in (FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY):
            apdu = npdu_to_apdu(data)
            if apdu and len(apdu) >= 2 and apdu[:2] == b"\x10\x00":
                self._record_iam(apdu, src, npdu_source(data))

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
        # Set when this came through a router: ``src`` is then the router's MAC.
        source = npdu_source(data)
        pdu_type = apdu[0] & 0xF0
        if (frame_type == FRAME_DATA_EXPECTING_REPLY and dest == self.mac
                and pdu_type == 0x00 and len(apdu) >= 4):
            # A confirmed request to us.  This node is a client: answer at once
            # with Reject unrecognized-service rather than leave the requester
            # waiting out its timeout.
            self._send(FRAME_DATA_NOT_EXPECTING_REPLY, src,
                       apdu_to_npdu(bytes([0x60, apdu[2], 9]), route=source))
            return False
        return self._handle_apdu(apdu, src, dest, source)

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
                       apdu_to_npdu(request["apdu"], expecting,
                                    request.get("route")))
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
                    if request.get("route"):
                        # The device is on another network: the router still has
                        # to ask it.  Not every router says Reply Postponed, so
                        # let the request run to its own timeout.
                        self._frame_count = self._max_info_frames
                        return "done"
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
    def _handle_apdu(self, apdu: bytes, src: int, dest: int = None,
                     source: Optional[tuple] = None) -> bool:
        pdu_type = apdu[0] & 0xF0

        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x00:
            self._record_iam(apdu, src, source)
            return False

        if pdu_type in (0x20, 0x30, 0x50, 0x60, 0x70) and len(apdu) >= 2:
            if dest is not None and dest != self.mac:
                return False
            invoke = apdu[1]
            with self._request_lock:
                for request in self._requests:
                    if (request.get("invoke") == invoke and request.get("awaiting")
                            and request.get("dest") == src
                            and request.get("route") == source):
                        if pdu_type == 0x30 and apdu[0] & 0x08:
                            apdu = self._segment(request, apdu)
                            if apdu is None:
                                return True          # more to come
                        request["response"] = apdu
                        request["awaiting"] = False
                        self._requests.remove(request)
                        request["event"].set()
                        return True
        return False

    def _segment(self, request: dict, apdu: bytes) -> Optional[bytes]:
        """One segment of a ComplexACK (clause 5.4.4); the whole ACK once the
        last has arrived, ``None`` until then.  Called with the request lock held.

        Same rules as the IP client: acknowledge the first segment, the end of
        each window and the last one, and answer one out of order with a
        negative SegmentACK naming the last good one.  The SegmentACK waits for
        the token like any other frame, ahead of the queued requests.
        """
        if len(apdu) < 5:
            return None
        self.stats["segments"] += 1
        more = bool(apdu[0] & 0x04)
        invoke, seq, proposed, service = apdu[1], apdu[2], apdu[3], apdu[4]
        held = request.get("segments")
        if held is None:
            if seq != 0:
                return None
            held = request["segments"] = {
                "data": bytearray(), "count": 0, "start": 0,
                "window": max(1, min(proposed or 1, SEGMENT_WINDOW))}
        # Each segment restarts the clock.
        request["sent_at"] = request["segment_at"] = time.monotonic()
        request["timeout"] = max(request["timeout"], T_SEGMENT)

        good = seq == held["count"] & 0xFF
        if good:
            held["data"] += apdu[5:]
            held["count"] += 1
        last = (held["count"] - 1) & 0xFF
        done = good and not more
        if (not good or done or held["count"] == 1
                or (last - held["start"]) & 0xFF >= held["window"]):
            held["start"] = last
            self._requests.insert(0, {
                "apdu": bytes([0x40 if good else 0x42, invoke, last, held["window"]]),
                "dest": request["dest"], "route": request.get("route"),
                "expecting_reply": False, "timeout": T_SEGMENT,
                "event": threading.Event(), "sent": False, "awaiting": False})
        if done:
            return bytes([0x30, invoke, service]) + bytes(held["data"])
        if held["count"] >= MAX_SEGMENTS:
            return bytes([0x70, invoke, 1])          # Abort buffer-overflow
        return None

    def _record_iam(self, apdu: bytes, src: int, source: Optional[tuple] = None):
        # Share the IP decoder: an I-Am is an I-Am whichever link it arrived
        # on, and the tag octet before the object identifier must be skipped.
        from .client import parse_iam

        parsed = parse_iam(apdu)
        if not parsed:
            return
        instance, max_apdu, segmentation, vendor = parsed
        with self._iam_lock:
            self._routes[(src, instance)] = source
            self._iams.append({
                "snet": source[0] if source else None,
                "sadr": source[1] if source else None,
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
            if request.get("route"):
                message = (f"no reply from network {request['route'][0]} through "
                           f"the router at MAC {request['dest']}")
            elif request.get("postponed"):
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
                timeout: float = 3.0, route: Optional[tuple] = None) -> bytes:
        if not self._running:
            raise MstpError("MS/TP transport is not running")
        if self.listen_only:
            raise MstpError("MS/TP is connected in listen-only mode, which never "
                            "transmits. Reconnect without it to scan or read.")
        request = {
            "apdu": apdu, "dest": dest, "expecting_reply": expecting_reply,
            "timeout": timeout, "event": threading.Event(),
            "response": None, "error": None, "sent": False, "awaiting": False,
            "invoke": None, "postponed": False, "route": route,
        }
        with self._request_lock:
            self._requests.append(request)
        # Room for a full Poll-For-Master sweep before the token comes round:
        # on a trunk of slaves the first token takes max_master polls to find
        # there is no other master.
        token_wait = T_NO_TOKEN + (self.max_master + 1) * (T_USAGE_TIMEOUT + 0.01)
        limit = timeout + token_wait
        deadline = time.monotonic() + limit
        while not request["event"].wait(max(0.0, deadline - time.monotonic())):
            progress = request.get("segment_at", 0.0) + limit
            if progress > time.monotonic():
                deadline = progress          # a long reply is still arriving
                continue
            self._finish(request)
            if request.get("sent"):
                raise MstpTimeout(f"no MS/TP reply from MAC {dest}")
            raise MstpTimeout("MS/TP request timed out waiting for the token")
        if request["error"]:
            raise request["error"]
        return request["response"] or b""

    def who_is(self, low: Optional[int] = None, high: Optional[int] = None,
               timeout: float = 3.0, networks=None,
               global_broadcast: bool = True) -> list[dict]:
        """Who-Is on this trunk and, through its routers, beyond it.

        A plain broadcast stops at a router; one addressed to the global network
        (DNET 0xFFFF) is passed on.  ``networks`` are asked by number as well, for
        a router that does not forward the global one."""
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
        # The middle one is a plain local broadcast, for devices that ignore a
        # request carrying a network number.
        beyond = [(int(net), b"") for net in networks or []]
        everyone = [(GLOBAL_NETWORK, b"")] if global_broadcast else [None]
        started = time.monotonic()
        for burst in range(3 if timeout >= 1.0 else 1):
            pause = started + burst * timeout / 3.0 - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            for route in ([None] if burst == 1 else everyone + beyond):
                self.request(apdu, BROADCAST_MAC, expecting_reply=False,
                             timeout=timeout, route=route)
        time.sleep(max(0.0, started + timeout - time.monotonic()))
        with self._iam_lock:
            records = list(self._iams)
        # By instance *and* address: two devices sharing an instance is a fault
        # the operator has to see, not a repeat to drop.
        unique = {}
        for record in records:
            unique.setdefault((record["device_instance"], record["mac"],
                               record["snet"], record["sadr"]), record)
        return list(unique.values())

    def heard(self, within: float = 60.0) -> list[dict]:
        """MACs heard on the trunk lately, lowest first."""
        now = time.monotonic()
        with self._iam_lock:
            instance = {mac: inst for (mac, inst), route in self._routes.items()
                        if route is None}
        return [{"mac": mac, "master": seen["master"], "instance": instance.get(mac)}
                for mac, seen in sorted(dict(self._heard).items())
                if now - seen["at"] <= within]

    def route_to(self, mac: int, instance: int) -> Optional[tuple]:
        """Where *instance* is, reached through *mac*: ``None`` on this trunk,
        ``(network, mac)`` beyond a router.  Raises ``KeyError`` if never seen."""
        with self._iam_lock:
            return self._routes[(mac, instance)]

    def set_route(self, mac: int, instance: int, route: Optional[tuple]) -> None:
        with self._iam_lock:
            self._routes[(mac, instance)] = route

    def free_mac(self) -> Optional[int]:
        """The lowest address nobody has been heard using.  A slave is only
        heard when a master talks to it, so this is a suggestion."""
        used = {node["mac"] for node in self.heard(within=600.0)}
        return next((mac for mac in range(1, 128) if mac not in used), None)

    def advice(self) -> Optional[str]:
        """What the wire looks like, in words, when it does not look right."""
        frames, bad = self.stats["frames_received"], self.stats["crc_errors"]
        if time.monotonic() - self._started_at < 3.0:
            return None
        if not self._rx_octets:
            return ("Nothing heard. Check the wiring, the adapter and that the "
                    "trunk is powered.")
        if not frames:
            return ("Data heard but no valid frames. Usually the wrong baud rate, "
                    "or the + and \u2212 wires swapped.")
        if bad > 5 and bad > 0.05 * frames:
            return (f"{bad} damaged frames against {frames} good ones. Check "
                    "termination, bias, shielding and for two devices on one MAC.")
        return None

    def status(self) -> dict:
        loops = list(self._loops)
        return {
            "listen_only": self.listen_only,
            "free_mac": self.free_mac(),
            "advice": self.advice(),
            "token_loop_ms": (round(1000 * sum(loops) / len(loops))
                              if loops else None),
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
        self._route_lock = threading.Lock()

    def _next_invoke(self) -> int:
        self._invoke = (self._invoke % 255) + 1
        return self._invoke

    def _route(self, mac: int, device) -> Optional[tuple]:
        """How to address *device* at *mac*: ``None`` on the trunk itself,
        ``(network, mac)`` beyond the router at that MAC.

        A router and everything behind it share one MAC, so a read or write for
        an instance never seen there (the tool was restarted, say) must not just
        be sent: it would reach the router's own points.  Ask who has it first.
        """
        from .client import BacnetError

        if device is None:
            return None
        device = int(device)
        try:
            return self.transport.route_to(mac, device)
        except KeyError:
            pass
        with self._route_lock:
            for net in (GLOBAL_NETWORK, None):
                try:
                    return self.transport.route_to(mac, device)
                except KeyError:
                    pass
                from . import encoding as enc
                self.transport.request(
                    bytes([0x10, 0x08]) + enc.ctx_uint(0, device)
                    + enc.ctx_uint(1, device), BROADCAST_MAC,
                    expecting_reply=False, timeout=1.0,
                    route=None if net is None else (net, b""))
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    try:
                        return self.transport.route_to(mac, device)
                    except KeyError:
                        time.sleep(0.01)
            # Nobody claims it.  A device with I-Am switched off still knows its
            # own name; anything else at this MAC is not the one we were asked for.
            found = self.identify([mac])
            if found and found[0]["device_instance"] != device:
                raise BacnetError(
                    f"Device {device} was not found at MS/TP MAC {mac}, which is "
                    f"device {found[0]['device_instance']}. Scan again.")
            self.transport.set_route(mac, device, None)
            return None

    def _find(self, mac: int, device) -> Optional[tuple]:
        from .client import BacnetTimeout
        try:
            return self._route(mac, device)
        except MstpError as exc:
            raise BacnetTimeout(str(exc)) from exc

    # ``device`` picks between a node on the trunk and the devices behind it.
    def read_property(self, mac: int, obj_type: int, instance: int,
                      prop_id: int, array_index: Optional[int] = None,
                      timeout: float = 3.0, retries: int = 1, device=None):
        from . import encoding as enc
        from .client import (MSTP_SEGS_APDU, BacnetError, BacnetTimeout,
                             apdu_failure, confirmed_header, parse_complex_ack)

        route = self._find(mac, device)
        last_error = None
        for _ in range(retries + 1):
            invoke = self._next_invoke()
            apdu = confirmed_header(invoke, 0x0C, MSTP_SEGS_APDU)
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            try:
                response = self.transport.request(apdu, mac, True, timeout,
                                                  route=route)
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
                self.transport.set_route(mac, value["instance"], None)
                found.append({"device_instance": value["instance"],
                              "snet": None, "sadr": None,
                              "max_apdu": None, "segmentation": None,
                              "vendor_id": None, "mac": mac,
                              "address": f"MS/TP {mac}", "port": 0,
                              "transport": "mstp"})
        return found

    def read_property_multiple(self, mac: int, specs, timeout: float = 4.0,
                               retries: int = 0, device=None):
        """ReadPropertyMultiple over MS/TP.  A reply too long for one 501-octet
        frame arrives in segments, which the transport puts back together."""
        from .client import (MSTP_SEGS_APDU, BacnetError, BacnetTimeout,
                             apdu_failure, encode_rpm, parse_rpm_ack)

        route = self._find(mac, device)
        last_error = None
        for _ in range(retries + 1):
            invoke = self._next_invoke()
            apdu = encode_rpm(invoke, specs, MSTP_SEGS_APDU)
            try:
                response = self.transport.request(apdu, mac, True, timeout,
                                                  route=route)
            except MstpError as exc:
                last_error = BacnetTimeout(str(exc))
                continue
            if not response:
                last_error = BacnetTimeout("empty MS/TP response")
                continue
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

        route = self._find(mac, device)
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
            response = self.transport.request(apdu, mac, True, timeout, route=route)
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
