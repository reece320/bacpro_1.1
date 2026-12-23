"""BACnet MS/TP data link layer (ASHRAE 135 clause 9) for USB / RS-485 adapters.  [clause not verified]

Layers, bottom up:

* the frame codec and CRCs (clause 9.3, Annex G);  [clause not verified]
* :class:`FrameReceiver` -- the byte-level Receive Frame state machine
  (clause 9.5.4): preamble hunt, header CRC, data CRC, Tframe_abort;  [clause not verified]
* :class:`MstpTransport` -- the Master Node state machine (clause 9.5.6):  [clause not verified]
  token passing, Poll For Master maintenance, token loss and regeneration,
  Reply Postponed -- plus a request queue, reply matching and the adapter
  diagnostics a commissioning engineer needs;
* :class:`MstpClient` -- ReadProperty / ReadPropertyMultiple / WriteProperty
  with the same calling convention and error wording as the BACnet/IP client.

Getting the frame layout exactly right matters more than anything else here:
the Length field counts the data octets only, and a frame with no data (Token,
Poll For Master, Reply To Poll For Master) has *no* data CRC.  The reference
vector from Annex G -- a Token from station 0x05 to 0x10 -- is  [clause not verified]
``55 FF 00 10 05 00 00 8C`` and the test suite pins it.

The transport is serial-library agnostic: anything with ``read``/``write``/
``in_waiting`` (pyserial, or the in-memory RS-485 bus in ``mstp_sim``) works.
"""
from __future__ import annotations

import collections
import struct
import threading
import time
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# Frame types (clause 9.3)  [clause not verified]
# ---------------------------------------------------------------------------
FRAME_TOKEN = 0x00
FRAME_POLL_FOR_MASTER = 0x01
FRAME_REPLY_TO_POLL = 0x02
FRAME_TEST_REQUEST = 0x03
FRAME_TEST_RESPONSE = 0x04
FRAME_DATA_EXPECTING_REPLY = 0x05
FRAME_DATA_NOT_EXPECTING_REPLY = 0x06
FRAME_REPLY_POSTPONED = 0x07
# Frame types 32..127 carry COBS-encoded data with a 32-bit CRC (135-2016
# addendum bj).  They exist only for NPDUs over 501 octets; bacpro never asks
# for one (it advertises a 480-octet max APDU), so they are consumed to stay
# in sync and otherwise ignored.
FRAME_EXT_DATA_EXPECTING_REPLY = 0x20
FRAME_EXT_DATA_NOT_EXPECTING_REPLY = 0x21
COBS_FIRST_TYPE = 32
COBS_LAST_TYPE = 127

FRAME_NAMES = {
    FRAME_TOKEN: "Token",
    FRAME_POLL_FOR_MASTER: "Poll For Master",
    FRAME_REPLY_TO_POLL: "Reply To Poll For Master",
    FRAME_TEST_REQUEST: "Test Request",
    FRAME_TEST_RESPONSE: "Test Response",
    FRAME_DATA_EXPECTING_REPLY: "BACnet Data Expecting Reply",
    FRAME_DATA_NOT_EXPECTING_REPLY: "BACnet Data Not Expecting Reply",
    FRAME_REPLY_POSTPONED: "Reply Postponed",
}

PREAMBLE = b"\x55\xff"
BROADCAST_MAC = 0xFF
MAX_MASTER_MAC = 127
MAX_DATA_LENGTH = 501           # largest data field of a standard frame
MAX_RECEIVE_LENGTH = 2048       # largest Length we will consume (COBS frames)
MSTP_MAX_APDU = 480             # Max_APDU_Length_Accepted on MS/TP
MAX_APDU_CODE_480 = 0x03        # the octet's low nibble for 480 octets

# ---------------------------------------------------------------------------
# Timing (clause 9.5.3), in seconds  [clause not verified]
# ---------------------------------------------------------------------------
T_NO_TOKEN = 0.500
T_SLOT = 0.010
T_USAGE_DELAY = 0.015
T_USAGE_TIMEOUT = 0.020         # standard minimum; implementations "not to exceed 35 ms"
T_USAGE_TIMEOUT_MAX = 0.095
T_REPLY_DELAY = 0.250
# Treply_timeout is 255 ms minimum, "not to exceed 300 milliseconds" (the
# standard's text as bacnet-stack src/bacnet/datalink/mstp.h quotes it;
# clause not verified).  Our timer fires up to one receive poll (READ_TIMEOUT)
# late, so it is set below 300 ms: 270 ms plus the adapter's receive latency
# (the reply's first octet reaches us that much later), at most 290 ms.  On
# the wire that is 270-275 ms (tests/test_mstp_timing.py measures it).
T_REPLY_TIMEOUT = 0.270
T_REPLY_TIMEOUT_MAX = 0.290
T_FRAME_ABORT = 0.100           # 60 bit times minimum, 100 ms maximum
T_TURNAROUND_BITS = 40
N_POLL = 50
N_RETRY_TOKEN = 1
N_MIN_OCTETS = 4

# bacpro-specific behaviour
LISTEN_TIME = 1.0               # listen before transmitting: catch a MAC clash
READ_TIMEOUT = 0.004            # serial read wait when the line is quiet
USB_OUT_LATENCY = 0.001         # one USB frame between write() and the wire
ECHO_WINDOW = 0.250             # an echo arrives this soon after transmission
SOLE_REST_AFTER = 4.0           # an idle sole master falls silent after this ...
SOLE_REST = T_NO_TOKEN + T_SLOT * (MAX_MASTER_MAC + 1) + 0.1   # ... for this long
GARBLE_MIN_OCTETS = 8           # undecodable octets that make bacpro hold off
GARBLE_HOLDOFF = 5.0            # ... until the line has been free of them this long
RING_TIMEOUT = 3.0              # no token for this long: out of the ring
TOKEN_WAIT = 15.0               # how long a request may wait for the token
JOIN_WAIT = 25.0                # ...before bacpro was ever admitted to the ring
POSTPONED_MIN_WAIT = 3.0        # a postponed reply gets at least this long
RECONNECT_INTERVAL = 1.0

# Master node states
INITIALIZE = "initialize"
IDLE = "idle"
USE_TOKEN = "use-token"
WAIT_FOR_REPLY = "wait-for-reply"
DONE_WITH_TOKEN = "done-with-token"
PASS_TOKEN = "pass-token"
NO_TOKEN = "no-token"
POLL_FOR_MASTER = "poll-for-master"
ANSWER_DATA_REQUEST = "answer-data-request"

POSTPONE = object()             # application sentinel: "reply later"
NO_REPLY = object()             # application sentinel: send nothing (simulators)


class MstpError(Exception):
    pass


class MstpFrameTooLong(MstpError, ValueError):
    """More data than one standard MS/TP frame carries (an MstpError, and a
    ValueError for callers that treat it as a bad argument)."""


class MstpTimeout(MstpError):
    pass


class MstpReplyLost(MstpTimeout):
    """The request went on the wire and no usable answer came back.

    The device may have acted on it.  ``link_failed`` is True when the cause
    was bacpro's own adapter or link (unplugged, MAC clash) rather than
    silence from the device.
    """

    def __init__(self, message: str, link_failed: bool = False):
        super().__init__(message)
        self.link_failed = link_failed


class _LinkLost(Exception):
    """The serial port failed; ``cause`` is the original exception."""

    def __init__(self, detail: str, cause: Optional[BaseException] = None):
        super().__init__(detail)
        self.cause = cause


# ---------------------------------------------------------------------------
# CRCs (clause 9.4.2 / Annex G)  [clause not verified]
# ---------------------------------------------------------------------------
def _crc_header_step(data: int, crc: int) -> int:
    """One octet of the MS/TP header CRC (Annex G.1).  [clause not verified]"""
    crc = (crc ^ data) & 0xFF
    crc = (crc ^ (crc << 1) ^ (crc << 2) ^ (crc << 3) ^ (crc << 4)
           ^ (crc << 5) ^ (crc << 6) ^ (crc << 7)) & 0xFFFF
    return ((crc & 0xFE) ^ ((crc >> 8) & 1)) & 0xFF


def _crc_data_step(data: int, crc: int) -> int:
    """One octet of the MS/TP data CRC (Annex G.2).  [clause not verified]"""
    low = ((crc & 0xFF) ^ data) & 0xFF
    return ((crc >> 8) ^ (low << 8) ^ (low << 3) ^ (low << 12)
            ^ (low >> 4) ^ (low & 0x0F) ^ ((low & 0x0F) << 7)) & 0xFFFF


# A step depends only on (crc ^ data), so one entry per octet value is the
# whole table.  (A 256 x 256 table took 65,536 steps, about 30 ms, at every
# start; tests/test_mstp_crc_table.py checks every pair against the step.)
_HEADER_TABLE = [_crc_header_step(i, 0) for i in range(256)]
# The data CRC's step is (crc >> 8) ^ f((crc ^ data) & 0xFF): one table of f.
_DATA_TABLE = [_crc_data_step(i, 0) for i in range(256)]


def crc_header(data: bytes) -> int:
    """8-bit header CRC, already complemented (the octet that is transmitted)."""
    crc = 0xFF
    table = _HEADER_TABLE
    for byte in data:
        crc = table[crc ^ byte]
    return crc ^ 0xFF


def crc_data(data: bytes) -> int:
    """16-bit data CRC, already complemented (sent least significant octet first)."""
    crc = 0xFFFF
    table = _DATA_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc ^ 0xFFFF


def crc16(data: bytes) -> int:
    """Alias kept for callers that expect the MS/TP data CRC."""
    return crc_data(data)


# ---------------------------------------------------------------------------
# Frame codec
# ---------------------------------------------------------------------------
class Frame:
    """One received (or decoded) MS/TP frame."""

    __slots__ = ("frame_type", "dest", "src", "data", "raw", "time", "foreign_mark")

    def __init__(self, frame_type, dest, src, data=b"", raw=b"", time=0.0):
        self.frame_type = frame_type
        self.dest = dest
        self.src = src
        self.data = data
        self.raw = raw
        self.time = time
        self.foreign_mark = 0

    @property
    def name(self) -> str:
        return FRAME_NAMES.get(self.frame_type, f"type {self.frame_type}")

    def __repr__(self) -> str:
        return (f"Frame({self.name}, {self.src}->{self.dest}, "
                f"{len(self.data)} octets)")


def build_frame(frame_type: int, dest: int, src: int, data: bytes = b"") -> bytes:
    """Encode one MS/TP frame exactly as clause 9.3 lays it out.  [clause not verified]

    ``55 FF | type dest src lenHi lenLo | headerCRC | data... | crcLo crcHi``

    Length counts the data octets only; when it is zero the data field *and*
    the data CRC are absent.
    """
    # Each of these is one octet on the wire.  Never mask: 258 & 0xFF is MAC
    # 2, another station, and a write would land on it.
    for name, octet in (("frame type", frame_type), ("destination MAC", dest),
                        ("source MAC", src)):
        if not isinstance(octet, int) or not 0 <= octet <= 255:
            raise ValueError(f"MS/TP {name} must be 0-255, got {octet!r}")
    data = bytes(data or b"")
    if len(data) > MAX_DATA_LENGTH and not (COBS_FIRST_TYPE <= frame_type <= COBS_LAST_TYPE):
        raise MstpFrameTooLong(f"MS/TP data field is limited to {MAX_DATA_LENGTH} "
                               f"octets (got {len(data)})")
    length = len(data)
    header = bytes([frame_type & 0xFF, dest & 0xFF, src & 0xFF,
                    (length >> 8) & 0xFF, length & 0xFF])
    frame = PREAMBLE + header + bytes([crc_header(header)])
    if length:
        crc = crc_data(data)
        frame += data + bytes([crc & 0xFF, (crc >> 8) & 0xFF])
    return frame


class FrameReceiver:
    """The Receive Frame state machine (clause 9.5.4), fed whole chunks.  [clause not verified]

    ``feed(chunk, now)`` returns a list of events: ``("frame", Frame)`` or
    ``("invalid", reason)``.  Octets are attributed as they arrive: once a
    frame's source address octet is seen, its octets count as *own* (source
    equals ``this_station``: our echo or a MAC clash) or *foreign*.  The
    master state machine's EventCount uses foreign octets only, which is what
    keeps an echoing adapter from looking like a token user.
    """

    IDLE, PREAMBLE, HEADER, DATA, SKIP = range(5)

    def __init__(self, this_station: Optional[int] = None,
                 frame_abort: float = T_FRAME_ABORT,
                 max_length: int = MAX_RECEIVE_LENGTH):
        self.this_station = this_station
        self.frame_abort = frame_abort
        self.max_length = max_length
        self.state = self.IDLE
        self._raw = bytearray()
        self._header = bytearray()
        self._data = bytearray()
        self._length = 0
        self._skip = 0              # octets of a too-long frame still to skip
        self._pending = 0           # octets of this frame not yet attributed
        self._own = None            # True / False once the source octet is in
        self.last_octet: Optional[float] = None
        # counters
        self.octets = 0
        self.foreign_octets = 0
        self.own_octets = 0
        self.frames = 0
        self.header_crc_errors = 0
        self.data_crc_errors = 0
        self.aborts = 0
        self.too_long = 0
        self.noise = 0

    @property
    def busy(self) -> bool:
        return self.state != self.IDLE

    def reset(self):
        self._attribute_pending()
        self.state = self.IDLE
        self._raw.clear()
        self._header.clear()
        self._data.clear()
        self._own = None

    # -- attribution -------------------------------------------------------
    def _count(self, n: int = 1):
        if self._own is None:
            self._pending += n
        elif self._own:
            self.own_octets += n
        else:
            self.foreign_octets += n

    def _attribute_pending(self, own: Optional[bool] = False):
        if self._pending:
            if own:
                self.own_octets += self._pending
            else:
                self.foreign_octets += self._pending
            self._pending = 0

    # -- state machine ---------------------------------------------------------
    def _timeout(self, now: float) -> list:
        events = []
        if self.state != self.IDLE and self.last_octet is not None \
                and now - self.last_octet > self.frame_abort:
            if self.state in (self.HEADER, self.DATA, self.SKIP):
                self.aborts += 1
                events.append(("invalid", "frame abort"))
            self.reset()
        return events

    def poll(self, now: float) -> list:
        return self._timeout(now)

    def feed(self, chunk: bytes, now: float) -> list:
        events = self._timeout(now) if chunk else []
        for byte in chunk:
            self.octets += 1
            state = self.state
            if state == self.IDLE:
                if byte == 0x55:
                    self.state = self.PREAMBLE
                    self._raw = bytearray(b"\x55")
                    self._own = None
                    self._pending = 1
                else:
                    self.noise += 1
                    self.foreign_octets += 1
            elif state == self.PREAMBLE:
                if byte == 0xFF:
                    self.state = self.HEADER
                    self._raw.append(byte)
                    self._header = bytearray()
                    self._pending += 1
                elif byte == 0x55:
                    # RepeatedPreamble1: the earlier 0x55 was noise.
                    self.foreign_octets += 1
                    self.noise += 1
                else:
                    self._pending += 1
                    self._attribute_pending()
                    self.noise += 2
                    self.state = self.IDLE
            elif state == self.HEADER:
                self._raw.append(byte)
                self._header.append(byte)
                index = len(self._header)
                if index == 3:          # source address octet
                    self._own = self.this_station is not None and byte == self.this_station
                    self._pending += 1
                    self._attribute_pending(self._own)
                else:
                    self._count()
                if index == 6:
                    if crc_header(bytes(self._header[:5])) != self._header[5]:
                        self.header_crc_errors += 1
                        events.append(("invalid", "header CRC"))
                        self.reset()
                        continue
                    self._length = (self._header[3] << 8) | self._header[4]
                    if self._length == 0:
                        events.append(("frame", self._finish(b"", now)))
                    elif self._length > self._limit(self._header[0]):
                        # FrameTooLong: skip the data and its CRC whole, so
                        # nothing inside them is read as a frame (as
                        # bacnet-stack's SKIP_DATA state does).
                        self.too_long += 1
                        self.state = self.SKIP
                        self._skip = self._length + 2
                    else:
                        self.state = self.DATA
                        self._data = bytearray()
            elif state == self.SKIP:
                self._count()
                self._skip -= 1
                if self._skip <= 0:
                    events.append(("invalid", "frame too long"))
                    self.reset()
            else:   # DATA (data octets followed by two CRC octets)
                self._raw.append(byte)
                self._data.append(byte)
                self._count()
                if len(self._data) == self._length + 2:
                    data = bytes(self._data[:self._length])
                    frame_type = self._header[0]
                    if COBS_FIRST_TYPE <= frame_type <= COBS_LAST_TYPE:
                        # COBS frames carry their own CRC-32K inside the
                        # encoded data; consume them whole to stay in step.
                        events.append(("frame", self._finish(bytes(self._data), now)))
                        continue
                    crc = self._data[-2] | (self._data[-1] << 8)
                    if crc_data(data) != crc:
                        self.data_crc_errors += 1
                        events.append(("invalid", "data CRC"))
                        self.reset()
                        continue
                    events.append(("frame", self._finish(data, now)))
        if chunk:
            self.last_octet = now
        return events

    def _limit(self, frame_type: int) -> int:
        """The most data octets a frame of *frame_type* may carry: 501 for a
        standard frame, the receive buffer for an extended (COBS) one."""
        if COBS_FIRST_TYPE <= frame_type <= COBS_LAST_TYPE:
            return self.max_length
        return min(MAX_DATA_LENGTH, self.max_length)

    def _finish(self, data: bytes, now: float) -> Frame:
        header = self._header
        frame = Frame(header[0], header[1], header[2], data, bytes(self._raw), now)
        self.frames += 1
        self.state = self.IDLE
        self._raw = bytearray()
        self._own = None
        frame.foreign_mark = self.foreign_octets
        return frame


def parse_frame(buffer: bytes) -> Optional[Frame]:
    """Decode the first complete, valid frame in *buffer* (a test convenience)."""
    receiver = FrameReceiver()
    for kind, value in receiver.feed(bytes(buffer), 0.0):
        if kind == "frame":
            return value
    return None


# ---------------------------------------------------------------------------
# NPDU helpers (clause 6.2)  [clause not verified]
# ---------------------------------------------------------------------------
def encode_npdu(apdu: bytes, expecting_reply: bool = False,
                dnet: Optional[int] = None, dadr: Optional[bytes] = None,
                hop: int = 255, snet: Optional[int] = None,
                sadr: Optional[bytes] = None) -> bytes:
    """An NPDU (clause 6.2): DNET/DLEN/DADR, then SNET/SLEN/SADR, then the  [clause not verified]
    hop count, which is present only with a destination specifier.

    DNET 0xFFFF with an empty DADR is the global broadcast every router
    forwards; a DNET with a DADR reaches one device behind a router.
    """
    control = 0x04 if expecting_reply else 0x00
    body = b""
    has_dest = dnet is not None and dadr is not None
    if has_dest:
        control |= 0x20
        body = struct.pack(">HB", int(dnet) & 0xFFFF, len(dadr)) + bytes(dadr)
    if snet is not None and sadr is not None:
        control |= 0x08
        body += struct.pack(">HB", int(snet) & 0xFFFF, len(sadr)) + bytes(sadr)
    if has_dest:
        body += bytes([hop & 0xFF])
    return bytes([0x01, control]) + body + bytes(apdu)


def parse_npdu(npdu: bytes) -> Optional[dict]:
    """Split an NPDU into its routing information and APDU.

    Field order is fixed by clause 6.2.2: DNET/DLEN/DADR, then SNET/SLEN/SADR,  [clause not verified]
    then the hop count (present only with a destination specifier).
    """
    if len(npdu) < 2 or npdu[0] != 0x01:
        return None
    control = npdu[1]
    offset = 2
    info = {"dnet": None, "dadr": None, "snet": None, "sadr": None,
            "expecting_reply": bool(control & 0x04), "network_message": None,
            "apdu": b""}
    if control & 0x20:
        if offset + 3 > len(npdu):
            return None
        info["dnet"] = struct.unpack(">H", npdu[offset:offset + 2])[0]
        dlen = npdu[offset + 2]
        offset += 3
        if offset + dlen > len(npdu):
            return None
        info["dadr"] = bytes(npdu[offset:offset + dlen])
        offset += dlen
    if control & 0x08:
        if offset + 3 > len(npdu):
            return None
        info["snet"] = struct.unpack(">H", npdu[offset:offset + 2])[0]
        slen = npdu[offset + 2]
        offset += 3
        if offset + slen > len(npdu):
            return None
        info["sadr"] = bytes(npdu[offset:offset + slen])
        offset += slen
    if control & 0x20:
        offset += 1                     # hop count
    if control & 0x80:
        if offset >= len(npdu):
            return None
        info["network_message"] = npdu[offset]
        return info
    if offset >= len(npdu):
        return None
    info["apdu"] = bytes(npdu[offset:])
    return info


def npdu_to_apdu(npdu: bytes) -> Optional[bytes]:
    info = parse_npdu(npdu)
    if not info or info["network_message"] is not None:
        return None
    return info["apdu"] or None


def apdu_to_npdu(apdu: bytes, expecting_reply: bool = False) -> bytes:
    return encode_npdu(apdu, expecting_reply)


def mstp_apdu(apdu: bytes) -> bytes:
    """Rewrite a Confirmed-Request header for MS/TP.

    The IP encoders advertise a 1476-octet max APDU.  On MS/TP the most a
    frame can carry is 480, and that is what a station on MS/TP must say it
    accepts (clause 20.1.2.5).  The octet is ``max-segments | max-APDU``.  [clause not verified]
    """
    if len(apdu) >= 2 and (apdu[0] & 0xF0) == 0x00:
        # Clear segmented-response-accepted too: these requests take no segments.
        return bytes([apdu[0] & 0xF0, (apdu[1] & 0x70) | MAX_APDU_CODE_480]) + apdu[2:]
    return apdu


# ---------------------------------------------------------------------------
# Transport internals
# ---------------------------------------------------------------------------
class _Pending:
    __slots__ = ("dest", "invoke", "event", "sent_event", "response", "error",
                 "sent_at", "postponed", "cancelled", "taken", "label", "attempted")

    def __init__(self, dest: int, invoke: Optional[int], label: str = ""):
        self.dest = dest
        self.invoke = invoke
        self.event = threading.Event()
        self.sent_event = threading.Event()
        self.response: Optional[bytes] = None
        self.error: Optional[Exception] = None
        self.sent_at: Optional[float] = None
        self.postponed = False
        self.cancelled = False
        self.taken = False          # popped by the bus thread: about to be sent
        self.attempted = False      # handed to the serial port (it may be on the wire)
        self.label = label

    def fail(self, error: Exception):
        if not self.event.is_set():
            self.error = error
            self.event.set()
        self.sent_event.set()


class _OutFrame:
    __slots__ = ("frame_type", "dest", "data", "pending")

    def __init__(self, frame_type, dest, data, pending=None):
        self.frame_type = frame_type
        self.dest = dest
        self.data = data
        self.pending = pending


class MstpTransport:
    """A BACnet MS/TP master node on one serial port.

    Parameters
    ----------
    serial_port: an open pyserial ``Serial`` (or compatible object).
    mac: this station's address, 0..127.
    max_master: the highest master address to poll for.
    max_info_frames: frames this node may send per token (default 4).
    baud: line speed, for transmission-time and turnaround arithmetic.
    adapter: the ``info`` dict from :func:`bacnet.rs485.open_port`.
    latency: receive buffering of the adapter in seconds (derived from
        *adapter* when omitted; 0 for in-memory buses).
    reopen: optional callable returning a fresh serial port (or the
        ``(serial, info)`` pair of :func:`bacnet.rs485.open_port`) after the
        adapter was unplugged; the transport retries it once a second.
    application: optional object with ``on_unconfirmed(transport, src, apdu,
        info)`` and ``on_confirmed(transport, src, apdu, info)`` -- how a
        simulated device answers.  bacpro itself has none, and Rejects any
        confirmed request addressed to it.
    polite: bacpro's safeguards for joining a trunk it does not own (stay
        silent on a line it cannot decode, let an idle sole-master token
        lapse now and then).  Simulated devices turn them off to behave like
        plain clause 9 controllers.  [clause not verified]
    """

    def __init__(self, serial_port, mac: int = 1, max_master: int = 127,
                 max_info_frames: int = 4, baud: Optional[int] = None,
                 adapter: Optional[dict] = None, latency: Optional[float] = None,
                 reopen: Optional[Callable] = None, application=None,
                 listen_time: float = LISTEN_TIME, name: str = "bacpro",
                 device_instance: int = 999999, clock: Optional[Callable] = None,
                 polite: bool = True):
        mac = int(mac)
        if not 0 <= mac <= MAX_MASTER_MAC:
            raise ValueError("MS/TP master MAC address must be 0-127")
        max_master = int(max_master)
        # Max_Master decides which stations are polled and handed the token:
        # use it as given or refuse it, never change it quietly.
        if not mac <= max_master <= MAX_MASTER_MAC:
            raise ValueError(f"MS/TP Max_Master must be {mac}-{MAX_MASTER_MAC} "
                             f"(at least this station's MAC {mac}), got {max_master}")
        self.serial = serial_port
        self.mac = mac
        self.max_master = max_master
        self.max_info_frames = max(1, min(int(max_info_frames), 100))
        self.baud = int(baud or getattr(serial_port, "baudrate", 0) or 38400)
        self.adapter = adapter or {}
        self._latency_from_adapter = latency is None and adapter is not None
        if latency is None:
            if adapter is not None:
                from . import rs485
                latency = rs485.effective_latency(adapter)
            else:
                latency = 0.0
        self.latency = float(latency)
        self.name = name
        self.device_instance = device_instance
        self.application = application
        self.listen_time = listen_time
        self.polite = bool(polite)
        self._reopen = reopen
        self._clock = clock or time.perf_counter
        self._configure_timing()

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._rx = FrameReceiver(this_station=mac, frame_abort=self.t_frame_abort)

        # application side
        self._queue: collections.deque = collections.deque()
        self._queue_lock = threading.Lock()
        self._pending: dict = {}
        self._pending_lock = threading.Lock()
        self._invoke_next: dict = {}
        # device instance -> how to reach a device behind a BACnet router on
        # this trunk: {"mac": router MAC, "snet": network, "sadr": address}
        self.routes: dict = {}
        self._listeners: list = []
        self._listeners_lock = threading.Lock()

        # link state
        self.link_state = "idle"        # idle | up | disconnected | reconnecting | stopped
        self.link_error: Optional[str] = None
        self.conflict: Optional[dict] = None
        self._reconnects = 0
        self.echo: Optional[bool] = None
        self._recent_tx: collections.deque = collections.deque(maxlen=16)
        self._tx_without_echo = 0

        self.stats = {
            "tokens": 0, "tokens_passed": 0, "token_retries": 0,
            "tokens_generated": 0, "lost_token": 0, "sole_master": 0,
            "frames_sent": 0, "frames_received": 0, "octets_sent": 0,
            "octets_received": 0, "crc_errors": 0, "header_crc_errors": 0,
            "data_crc_errors": 0, "frame_aborts": 0, "invalid_frames": 0,
            "polls": 0, "poll_replies": 0, "polled": 0, "late_polls": 0,
            "timeouts": 0, "reply_timeouts": 0, "postponed": 0, "replies": 0,
            "echoes": 0, "mac_conflicts": 0, "unexpected_frames": 0,
            "requests_answered": 0, "routed_ignored": 0, "routed_iams": 0,
            "segmented_aborted": 0,
            "late_replies": 0, "cobs_frames": 0, "reconnects": 0,
            "garbled_holdoffs": 0, "sole_rests": 0, "internal_errors": 0,
        }
        self.last_internal_error: Optional[str] = None
        self.stations: dict = {}
        self._last_garbage_at: Optional[float] = None
        self._reset_fsm(self._clock())

    # -- configuration ---------------------------------------------------------
    def _configure_timing(self):
        baud = max(300, self.baud)
        self.octet_time = 10.0 / baud
        self.t_turnaround = T_TURNAROUND_BITS / baud
        # Our own waits stretch to absorb the adapter's buffering.  Tusage_timeout
        # is 20 ms minimum and "not to exceed 35 milliseconds" (the standard's
        # text as bacnet-stack src/bacnet/datalink/mstp.h quotes it; clause not
        # verified).  This timer runs at the PC: our token reaches the wire one
        # latency late and the successor's first octet reaches us one latency
        # late, so 20 ms + 2 x latency + 5 ms is a 25 ms wait on the wire.  The
        # 95 ms cap only bites with a latency timer over 35 ms, which
        # rs485.latency_advice already tells the operator to lower.
        self.t_usage_timeout = min(T_USAGE_TIMEOUT_MAX,
                                   max(0.025, T_USAGE_TIMEOUT + 2 * self.latency + 0.005))
        self.t_reply_timeout = min(T_REPLY_TIMEOUT_MAX, T_REPLY_TIMEOUT + self.latency)
        self.t_frame_abort = T_FRAME_ABORT

    def set_baud(self, baud: int):
        self.baud = int(baud)
        self._configure_timing()

    def _reset_fsm(self, now: float):
        self.state = INITIALIZE
        self.ns = self.mac
        self.ps = self.mac
        self.token_count = N_POLL
        self.frame_count = 0
        self.retry_count = 0
        self.sole_master = False
        self._event_mark = self._rx.foreign_octets if hasattr(self, "_rx") else 0
        self._event_adjust = 0
        self._flag_valid = False
        self._flag_invalid = False
        self._flag_not_for_us = False
        self._frame: Optional[Frame] = None
        self._awaiting: Optional[_Pending] = None
        self._answer_frame: Optional[Frame] = None
        self._last_rx = now
        self._tx_end = now
        self._last_tx = None
        self._started_at = now
        self._listen_until = now + self.listen_time
        self._last_token_at: Optional[float] = None
        self._first_token_at: Optional[float] = None
        self._last_polled_at: Optional[float] = None
        self._rotation: Optional[float] = None
        self._more_input = False
        self._holdoff_counted = False
        self._resting = False
        self._sole_active_since = now
        if not getattr(self, "_reconnecting", False):
            self._joined_since_start = False

    # -- lifecycle ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._running

    def start(self):
        if self._running:
            return
        self._running = True
        self.link_state = "up"
        self._reset_fsm(self._clock())
        self._thread = threading.Thread(target=self._run, name=f"mstp-{self.mac}",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._close_serial()
        self.link_state = "stopped"
        self._fail_all(MstpError("MS/TP link closed"))

    def _close_serial(self):
        try:
            if self.serial is not None:
                self.serial.close()
        except Exception:  # noqa: BLE001
            pass

    # -- I/O ---------------------------------------------------------------------
    def _read_chunk(self) -> bytes:
        ser = self.serial
        try:
            waiting = ser.in_waiting
            if waiting:
                return ser.read(waiting)
            data = ser.read(1)          # blocks up to the port timeout
            if data:
                waiting = ser.in_waiting
                if waiting:
                    data += ser.read(waiting)
            return data or b""
        except Exception as exc:  # noqa: BLE001 - SerialException, OSError, ...
            raise _LinkLost(str(exc) or exc.__class__.__name__, exc) from exc

    def _input_pending(self) -> bool:
        if self._more_input or self._rx.busy:
            return True
        try:
            return bool(self.serial.in_waiting)
        except Exception:  # noqa: BLE001
            return False

    def _transmit(self, raw: bytes):
        now = self._clock()
        # Tturnaround: 40 bit times of silence after the last received octet
        # before driving the line, so the previous sender's driver is off.
        wait = self.t_turnaround - (now - self._last_rx)
        if wait > 0:
            time.sleep(wait)
        control = getattr(self.serial, "bacpro_direction", None)
        try:
            if control is not None:
                control.before_tx(self.serial)
            self.serial.write(raw)
        except Exception as exc:  # noqa: BLE001
            raise _LinkLost(f"write failed: {exc}", exc) from exc
        # No flush(): pyserial's Windows flush() sleeps in 50 ms steps, which
        # alone would blow every MS/TP timing window.  The end of transmission
        # is computed from the line speed instead.
        now = self._clock()
        start = max(now, self._tx_end)
        self._tx_end = start + len(raw) * self.octet_time + USB_OUT_LATENCY
        if control is not None and control.manual:
            # RTS-switched converter: hold the driver on for exactly the
            # frame, then release the line for the reply.
            try:
                control.after_tx(self.serial, self._tx_end, self._clock)
            except Exception as exc:  # noqa: BLE001
                raise _LinkLost(f"RTS control failed: {exc}", exc) from exc
        self._last_tx = now
        self._recent_tx.append((raw, self._tx_end + ECHO_WINDOW + self.latency))
        self.stats["frames_sent"] += 1
        self.stats["octets_sent"] += len(raw)

    def _send(self, frame_type: int, dest: int, data: bytes = b""):
        self._transmit(build_frame(frame_type, dest, self.mac, data))

    def _silence(self, now: float) -> float:
        return now - max(self._last_rx, self._tx_end)

    def _event_count(self) -> int:
        return self._rx.foreign_octets - self._event_mark + self._event_adjust

    def _reset_event_count(self):
        self._event_mark = self._rx.foreign_octets
        self._event_adjust = 0

    # -- main loop -----------------------------------------------------------
    def _run(self):
        from .rs485 import RealtimeHints
        hints = RealtimeHints().enter()
        try:
            while self._running:
                if self.link_state in ("disconnected", "reconnecting"):
                    self._reconnect_step()
                    continue
                try:
                    chunk = self._read_chunk()
                    now = self._clock()
                    if chunk:
                        self._on_rx(chunk, now)
                    else:
                        self._on_tick(now)
                except _LinkLost as exc:
                    self._link_lost(str(exc), exc.cause)
                except Exception as exc:  # noqa: BLE001 - never let the bus thread die
                    self.stats["internal_errors"] += 1
                    self.last_internal_error = f"{exc.__class__.__name__}: {exc}"
                    self.state = IDLE
                    time.sleep(0.01)
        finally:
            hints.exit()

    def _on_rx(self, chunk: bytes, now: float):
        self.stats["octets_received"] += len(chunk)
        self._last_rx = now
        foreign_before = self._rx.foreign_octets
        events = self._rx.feed(chunk, now)
        if self._rx.foreign_octets > foreign_before and not any(
                kind == "frame" for kind, _ in events):
            self._last_garbage_at = now
        count = len(events)
        for index, event in enumerate(events):
            self._more_input = index < count - 1 or self._rx.busy
            self._handle_event(event, now)
            self._fsm(now)
        self._more_input = self._rx.busy
        self._fsm(now)

    def _on_tick(self, now: float):
        for event in self._rx.poll(now):
            self._handle_event(event, now)
            self._fsm(now)
        self._more_input = False
        self._expire_echo_window(now)
        self._fsm(now)

    # -- frame classification -------------------------------------------------
    def _handle_event(self, event, now: float):
        kind, value = event
        if kind == "invalid":
            self.stats["invalid_frames"] += 1
            if value == "header CRC":
                self.stats["header_crc_errors"] += 1
                self.stats["crc_errors"] += 1
            elif value == "data CRC":
                self.stats["data_crc_errors"] += 1
                self.stats["crc_errors"] += 1
            elif value == "frame abort":
                self.stats["frame_aborts"] += 1
            self._flag_invalid = True
            return

        frame: Frame = value
        if (frame.frame_type == FRAME_TOKEN and frame.dest == self.mac
                and self._joined_since_start is False and self.conflict is None):
            # A master only passes the token to a station that answered its
            # Poll For Master.  bacpro has answered none since it started, so
            # another device owns this MAC.  Caught before bacpro ever uses a
            # token, i.e. before it can collide with that device.
            self.stats["mac_conflicts"] += 1
            self._declare_conflict(frame, f"a Token from MAC {frame.src} addressed to "
                                          f"MAC {self.mac}")
        if frame.src == self.mac:
            if self._is_echo(frame):
                self.stats["echoes"] += 1
                self.echo = True
                return
            self._note_conflict(frame, now)
            # A clashing station's octets are real line activity.
            self._event_adjust += len(frame.raw)
        self.stats["frames_received"] += 1
        self._resting = False
        self._note_station(frame, now)
        if COBS_FIRST_TYPE <= frame.frame_type <= COBS_LAST_TYPE:
            self.stats["cobs_frames"] += 1
            self._flag_not_for_us = True
            return
        if frame.dest == self.mac or frame.dest == BROADCAST_MAC:
            self._frame = frame
            self._flag_valid = True
        else:
            self._flag_not_for_us = True

    def _is_echo(self, frame: Frame) -> bool:
        now = frame.time
        for index, (raw, expires) in enumerate(self._recent_tx):
            if raw == frame.raw and now <= expires:
                del self._recent_tx[index]
                return True
        return False

    def _expire_echo_window(self, now: float):
        while self._recent_tx and self._recent_tx[0][1] < now:
            self._recent_tx.popleft()
            if self.echo is None:
                self._tx_without_echo += 1
                if self._tx_without_echo >= 3:
                    self.echo = False

    def _note_conflict(self, frame: Frame, now: float):
        self.stats["mac_conflicts"] += 1
        recent_tx = self._last_tx is not None and now - self._last_tx < 0.5
        if self.conflict is None and (not recent_tx or self.stats["mac_conflicts"] >= 2):
            self._declare_conflict(frame, f"a {frame.name} from MAC {self.mac}")

    def _declare_conflict(self, frame: Frame, evidence: str):
        self.conflict = {
            "mac": self.mac,
            "frame": frame.name,
            "evidence": evidence,
            "time": time.strftime("%H:%M:%S"),
        }
        # Stop transmitting: two stations on one MAC corrupt the whole trunk.
        # Keep listening so the station list still helps pick a free address.
        self.state = IDLE
        self._fail_all(MstpError(self.conflict_message()))

    def conflict_message(self) -> str:
        suggestion = self.suggest_mac()
        hint = f" Try MAC {suggestion}." if suggestion is not None else ""
        evidence = (self.conflict or {}).get("evidence") or f"a frame from MAC {self.mac}"
        return (f"MAC {self.mac} is already used by another device on this trunk "
                f"(heard {evidence}). bacpro has stopped transmitting so it does "
                f"not disrupt the bus. Disconnect and choose a free MAC.{hint}")

    def _note_station(self, frame: Frame, now: float):
        src = frame.src
        if src == BROADCAST_MAC:
            return
        entry = self.stations.get(src)
        if entry is None:
            entry = {"mac": src, "first_seen": now, "frames": 0, "master": False,
                     "next_station": None, "tokens": 0}
            self.stations[src] = entry
        entry["last_seen"] = now
        entry["frames"] += 1
        if frame.frame_type in (FRAME_TOKEN, FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL):
            entry["master"] = True
        if frame.frame_type == FRAME_TOKEN:
            entry["next_station"] = frame.dest
            entry["tokens"] += 1

    # -- master node state machine (clause 9.5.6) -----------------------------  [clause not verified]
    def _fsm(self, now: float):
        for _ in range(16):
            try:
                if not self._step(now):
                    return
            except _LinkLost:
                raise
            now = self._clock()

    def _halted(self) -> bool:
        return self.conflict is not None

    def _listening(self, now: float) -> bool:
        return now < self._listen_until or self._halted()

    def _garbled_line(self, now: float) -> bool:
        """True while the line carries octets of which no frame decodes.

        That is another baud rate, swapped A/B wires or a noisy, unbiased
        line.  Transmitting into it would corrupt a working trunk that bacpro
        simply cannot understand, so bacpro neither creates a token nor keeps
        acting as sole master until it has decoded at least one frame from
        another station, or the noise has stopped for GARBLE_HOLDOFF seconds.
        """
        if not self.polite or self.stats["frames_received"]:
            return False
        if self._rx.foreign_octets < GARBLE_MIN_OCTETS or self._last_garbage_at is None:
            return False
        return now - self._last_garbage_at < GARBLE_HOLDOFF

    def _step(self, now: float) -> bool:   # noqa: C901 - mirrors the standard
        state = self.state
        next_poll = (self.ps + 1) % (self.max_master + 1)
        next_this = (self.mac + 1) % (self.max_master + 1)
        next_next = (self.ns + 1) % (self.max_master + 1)

        if state == INITIALIZE:
            self.ns = self.mac
            self.ps = self.mac
            self.token_count = N_POLL
            self.sole_master = False
            self.state = IDLE
            return True

        if state == IDLE:
            if self._flag_invalid:
                self._flag_invalid = False
                return False
            if self._flag_not_for_us:
                self._flag_not_for_us = False
                return False
            if self._flag_valid:
                frame = self._frame
                self._flag_valid = False
                return self._idle_frame(frame, now)
            if self._silence(now) >= T_NO_TOKEN:
                self._reset_event_count()
                self._flag_invalid = self._flag_valid = self._flag_not_for_us = False
                self.stats["lost_token"] += 1 if self._last_token_at else 0
                self._holdoff_counted = False
                self.state = NO_TOKEN
                return True
            return False

        if state == ANSWER_DATA_REQUEST:
            frame = self._answer_frame
            self._answer_frame = None
            self.state = IDLE
            if frame is not None:
                self._answer(frame)
            return False

        if state == USE_TOKEN:
            out = None if self._halted() else self._next_out()
            if out is None:
                self.frame_count = self.max_info_frames
                self.state = DONE_WITH_TOKEN
                return True
            if out.pending is not None:
                # Set before writing: a write that fails part-way may still
                # have put the frame on the wire.
                out.pending.attempted = True
            self._send(out.frame_type, out.dest, out.data)
            self.frame_count += 1
            self._sole_active_since = now
            if out.pending is not None:
                out.pending.sent_at = self._tx_end
                out.pending.sent_event.set()
            if out.frame_type in (FRAME_DATA_EXPECTING_REPLY, FRAME_TEST_REQUEST) \
                    and out.dest != BROADCAST_MAC:
                self._awaiting = out.pending
                self.state = WAIT_FOR_REPLY
                return False
            self.state = DONE_WITH_TOKEN
            return True

        if state == WAIT_FOR_REPLY:
            if self._flag_invalid or self._flag_not_for_us:
                self._flag_invalid = self._flag_not_for_us = False
                self._reply_failed("the reply was corrupted (CRC error) or "
                                   "addressed elsewhere")
                self.state = DONE_WITH_TOKEN
                return True
            if self._flag_valid:
                frame = self._frame
                self._flag_valid = False
                if frame.dest == self.mac:
                    ftype = frame.frame_type
                    if ftype == FRAME_REPLY_POSTPONED:
                        self.stats["postponed"] += 1
                        if self._awaiting is not None:
                            self._awaiting.postponed = True
                        self._awaiting = None
                        self.state = DONE_WITH_TOKEN
                    elif ftype == FRAME_TEST_RESPONSE:
                        self._awaiting = None
                        self.state = DONE_WITH_TOKEN
                    elif ftype in (FRAME_TOKEN, FRAME_POLL_FOR_MASTER,
                                   FRAME_REPLY_TO_POLL, FRAME_TEST_REQUEST):
                        self.stats["unexpected_frames"] += 1
                        self._reply_failed("the bus lost synchronisation")
                        self.state = IDLE
                    else:
                        self.stats["replies"] += 1
                        self._awaiting = None
                        self._deliver(frame, now)
                        self.state = DONE_WITH_TOKEN
                else:
                    # A broadcast while we hold the token: two tokens exist.
                    self.stats["unexpected_frames"] += 1
                    self._reply_failed("another station transmitted while bacpro "
                                       "held the token")
                    self.state = IDLE
                return True
            if self._silence(now) >= self.t_reply_timeout:
                self.stats["reply_timeouts"] += 1
                self._reply_failed(None)
                self.frame_count = self.max_info_frames
                self.state = DONE_WITH_TOKEN
                return True
            return False

        if state == DONE_WITH_TOKEN:
            if self.sole_master and self._garbled_line(now):
                # Something we cannot decode started talking: stop driving
                # the line until it makes sense (see _garbled_line).
                self.sole_master = False
                self.stats["garbled_holdoffs"] += 1
                self._holdoff_counted = True
                self.state = IDLE
                return False
            if self.polite and self.sole_master and not self._queue \
                    and now - self._sole_active_since > SOLE_REST_AFTER:
                # An idle sole master falls silent for longer than every
                # station's Tno_token slot.  Any master that powered up in the
                # meantime -- possibly at a baud rate bacpro cannot decode --
                # gets the chance to claim the line.  Without this pause
                # bacpro's own polling would keep such a trunk from ever
                # starting.
                self.sole_master = False
                self._resting = True
                self.stats["sole_rests"] += 1
                self.state = IDLE
                return False
            if self.frame_count < self.max_info_frames:
                self.state = USE_TOKEN
                return True
            if not self.sole_master and self.ns == self.mac:
                # NextStationUnknown (addendum 135-2008v-1)
                self.ps = next_this
                self._poll(self.ps)
                self.retry_count = 0
                self.state = POLL_FOR_MASTER
                return False
            if self.token_count < N_POLL - 1:
                if self.sole_master and self.ns != next_this:
                    self.frame_count = 0
                    self.token_count += 1
                    self.stats["sole_master"] += 1
                    self._note_token(now, generated=False)
                    self.state = USE_TOKEN
                    return True
                self.token_count += 1
                self._pass_token(now)
                return False
            if next_poll == self.ns:
                if self.sole_master:
                    # SoleMasterRestartMaintenancePFM
                    self.ps = next_next
                    self._poll(self.ps)
                    self.ns = self.mac
                    self.retry_count = 0
                    self.token_count = 1
                    self.state = POLL_FOR_MASTER
                    return False
                # ResetMaintenancePFM
                self.ps = self.mac
                self.token_count = 1
                self._pass_token(now)
                return False
            # SendMaintenancePFM
            self.ps = next_poll
            self._poll(self.ps)
            self.retry_count = 0
            self.state = POLL_FOR_MASTER
            return False

        if state == PASS_TOKEN:
            if self._silence(now) <= self.t_usage_timeout:
                if self._event_count() > N_MIN_OCTETS:
                    # SawTokenUser
                    self.state = IDLE
                    return True
                return False
            if self.retry_count < N_RETRY_TOKEN:
                self.retry_count += 1
                self.stats["token_retries"] += 1
                self._send(FRAME_TOKEN, self.ns)
                self._reset_event_count()
                return False
            # FindNewSuccessor
            self.ps = next_next
            self._poll(self.ps)
            self.ns = self.mac
            self.retry_count = 0
            self.token_count = 0
            self.state = POLL_FOR_MASTER
            return False

        if state == NO_TOKEN:
            silence = self._silence(now)
            if self._resting:
                if self._event_count() > N_MIN_OCTETS:
                    self._resting = False       # someone else took the line
                    self.state = IDLE
                    return True
                if silence < SOLE_REST and not (self._queue and silence > T_NO_TOKEN
                                                 + T_SLOT * (self.max_master + 1)):
                    return False
                if self._garbled_line(now):
                    return False
                # Nobody claimed the line: carry on as sole master.
                self._resting = False
                self.sole_master = True
                self.frame_count = 0
                self._sole_active_since = now
                self._note_token(now, generated=False)
                self.state = USE_TOKEN
                return True
            my_slot = T_NO_TOKEN + T_SLOT * self.mac
            if silence < my_slot:
                if self._event_count() > N_MIN_OCTETS:
                    self.state = IDLE
                    return True
                return False
            if self._listening(now) and self.stats["octets_received"]:
                # Something was heard but the listen window is still open (a
                # MAC clash may yet show itself): treat it as a missed slot.
                # On a line that has been silent all along there is nothing
                # to wait for, and the slot rules alone arbitrate.
                if self._event_count() > N_MIN_OCTETS:
                    self.state = IDLE
                    return True
                return False
            if self._garbled_line(now):
                # Undecodable traffic: do not add our own frames to it.
                if not self._holdoff_counted:
                    self._holdoff_counted = True
                    self.stats["garbled_holdoffs"] += 1
                if self._event_count() > N_MIN_OCTETS:
                    self.state = IDLE
                    return True
                return False
            ns_slot = T_NO_TOKEN + T_SLOT * (self.mac + 1)
            mm_slot = T_NO_TOKEN + T_SLOT * (self.max_master + 1)
            if silence < ns_slot or silence > mm_slot:
                # GenerateToken
                self.stats["tokens_generated"] += 1
                self._joined_since_start = True
                self.ps = next_this
                self._poll(self.ps)
                self.ns = self.mac
                self.retry_count = 0
                self.token_count = 0
                self.state = POLL_FOR_MASTER
                return False
            if self._event_count() > N_MIN_OCTETS:
                self.state = IDLE
                return True
            return False

        if state == POLL_FOR_MASTER:
            if self._flag_valid:
                frame = self._frame
                self._flag_valid = False
                if frame.dest == self.mac and frame.frame_type == FRAME_REPLY_TO_POLL:
                    # ReceivedReplyToPFM
                    self.sole_master = False
                    self.ns = frame.src
                    self.ps = self.mac
                    self.token_count = 0
                    self._pass_token(now)
                    return False
                self.stats["unexpected_frames"] += 1
                self.state = IDLE
                return True
            if self._silence(now) > self.t_usage_timeout or self._flag_invalid \
                    or self._flag_not_for_us:
                self._flag_invalid = self._flag_not_for_us = False
                if self.sole_master:
                    self.frame_count = 0
                    self.state = USE_TOKEN
                    self._note_token(now, generated=False)
                    return True
                if self.ns != self.mac:
                    # DoneWithPFM
                    self._pass_token(now)
                    return False
                if next_poll != self.mac:
                    # SendNextPFM
                    self.ps = next_poll
                    self._poll(self.ps)
                    self.retry_count = 0
                    return False
                # DeclareSoleMaster
                self.sole_master = True
                self._sole_active_since = now
                self.frame_count = 0
                self._note_token(now, generated=True)
                self.state = USE_TOKEN
                return True
            return False

        self.state = IDLE
        return True

    def _idle_frame(self, frame: Frame, now: float) -> bool:
        ftype = frame.frame_type
        if ftype == FRAME_TOKEN:
            if frame.dest != self.mac:
                return False
            if self._listening(now) or not self._line_quiet():
                return False
            self.stats["tokens"] += 1
            self.frame_count = 0
            self.sole_master = False
            self._note_token(now, generated=False)
            self.state = USE_TOKEN
            return True
        if ftype == FRAME_POLL_FOR_MASTER:
            if frame.dest != self.mac:
                return False
            self.stats["polled"] += 1
            self._last_polled_at = now
            if self._listening(now):
                return False
            if not self._line_quiet():
                # We are too late: the poller has moved on.  Answering now
                # would collide with whatever it sent next.
                self.stats["late_polls"] += 1
                return False
            self._send(FRAME_REPLY_TO_POLL, frame.src)
            self.stats["poll_replies"] += 1
            self._joined_since_start = True
            return False
        if ftype in (FRAME_DATA_NOT_EXPECTING_REPLY,):
            self._deliver(frame, now)
            return False
        if ftype == FRAME_DATA_EXPECTING_REPLY:
            if frame.dest == BROADCAST_MAC:
                return False
            self._answer_frame = frame
            self.state = ANSWER_DATA_REQUEST
            return True
        if ftype == FRAME_TEST_REQUEST:
            if frame.dest == self.mac and not self._halted():
                self._send(FRAME_TEST_RESPONSE, frame.src, frame.data)
            return False
        return False

    def _line_quiet(self) -> bool:
        return not self._input_pending()

    def _poll(self, station: int):
        self.stats["polls"] += 1
        self._send(FRAME_POLL_FOR_MASTER, station)

    def _pass_token(self, now: float):
        self.stats["tokens_passed"] += 1
        self._send(FRAME_TOKEN, self.ns)
        self.retry_count = 0
        self._reset_event_count()
        self.state = PASS_TOKEN

    def _note_token(self, now: float, generated: bool):
        if self._last_token_at is not None and not self.sole_master:
            delta = now - self._last_token_at
            self._rotation = delta if self._rotation is None else \
                self._rotation * 0.8 + delta * 0.2
        if self._first_token_at is None:
            self._first_token_at = now
        self._last_token_at = now

    # -- the application side of the data link --------------------------------
    def _next_out(self) -> Optional[_OutFrame]:
        with self._queue_lock:
            while self._queue:
                out = self._queue.popleft()
                if out.pending is not None:
                    if out.pending.cancelled:
                        continue
                    out.pending.taken = True
                return out
        return None

    def _enqueue(self, out: _OutFrame, front: bool = False):
        with self._queue_lock:
            if front:
                self._queue.appendleft(out)
            else:
                self._queue.append(out)

    def _reply_failed(self, reason: Optional[str]):
        pending = self._awaiting
        self._awaiting = None
        if pending is None or pending.event.is_set():
            return
        if reason is None:
            message = (f"No reply from MAC {pending.dest} within "
                       f"{int(self.t_reply_timeout * 1000)} ms")
        else:
            message = f"No usable reply from MAC {pending.dest}: {reason}"
        self.stats["timeouts"] += 1
        self._forget(pending)
        pending.fail(MstpTimeout(message))

    def _forget(self, pending: _Pending):
        with self._pending_lock:
            if self._pending.get((pending.dest, pending.invoke)) is pending:
                self._pending.pop((pending.dest, pending.invoke), None)

    def _deliver(self, frame: Frame, now: float):
        info = parse_npdu(frame.data)
        if not info or info["network_message"] is not None:
            return
        if info["dnet"] is not None and info["dnet"] != 0xFFFF:
            return                      # for a remote network: we are no router
        apdu = info["apdu"]
        if not apdu:
            return
        pdu_type = apdu[0] & 0xF0
        if pdu_type == 0x10:
            if len(apdu) >= 2 and apdu[1] == 0x00:
                # From a device on this trunk, or -- with SNET/SADR -- relayed
                # by a router on this trunk from a device on another network
                # (an ALC controller's Local Access port routes to its
                # ARC156 / MS/TP network this way).
                self._record_iam(apdu, frame.src, info)
            if self.application is not None:
                try:
                    self.application.on_unconfirmed(self, frame.src, apdu, info)
                except Exception:  # noqa: BLE001
                    pass
            return
        if pdu_type in (0x20, 0x30, 0x40, 0x50, 0x60, 0x70) and len(apdu) >= 2:
            if pdu_type == 0x40:
                return                  # SegmentACK: we never send segments
            invoke = apdu[1]
            with self._pending_lock:
                pending = self._pending.pop((frame.src, invoke), None)
            if pending is None:
                self.stats["late_replies"] += 1
                return
            if pdu_type == 0x30 and apdu[0] & 0x08:
                # A segmented ComplexACK although we said we cannot take one.
                # End the device's transaction so it does not keep retrying.
                self.stats["segmented_aborted"] += 1
                self._enqueue(_OutFrame(FRAME_DATA_NOT_EXPECTING_REPLY, frame.src,
                                        encode_npdu(bytes([0x70, invoke, 0x04]))),
                              front=True)
            pending.response = apdu
            pending.event.set()

    def _record_iam(self, apdu: bytes, src: int, info: Optional[dict] = None):
        from .client import parse_iam
        parsed = parse_iam(apdu)
        if not parsed:
            return
        instance, max_apdu, segmentation, vendor = parsed
        record = {
            "device_instance": instance,
            "max_apdu": max_apdu,
            "segmentation": segmentation,
            "vendor_id": vendor,
            "mac": src,
            "address": f"MS/TP {src}",
            "port": 0,
            "transport": "mstp",
        }
        snet = (info or {}).get("snet")
        if snet is not None and snet != 0xFFFF:
            # Behind a router: requests go to the router's MAC and carry the
            # device's network and address.  Every frame of a routed device
            # is capped at 480 octets by this MS/TP hop.
            sadr = (info or {}).get("sadr") or b""
            record.update(snet=snet, sadr=sadr, router_mac=src,
                          max_apdu=min(int(max_apdu or MSTP_MAX_APDU), MSTP_MAX_APDU))
            self.routes[instance] = {"mac": src, "snet": snet, "sadr": bytes(sadr)}
            self.stats["routed_iams"] += 1
            router = self.stations.get(src)
            if router is not None:
                router["router"] = True
                router.setdefault("networks", set()).add(snet)
        else:
            self.routes.pop(instance, None)
            entry = self.stations.get(src)
            if entry is not None:
                entry["device_instance"] = instance
        with self._listeners_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            listener.append(record)

    def _answer(self, frame: Frame):
        """ANSWER_DATA_REQUEST: reply now, or send Reply Postponed."""
        if self._halted():
            return
        info = parse_npdu(frame.data)
        reply = None
        if info and info["network_message"] is None and info["apdu"]:
            apdu = info["apdu"]
            if (apdu[0] & 0xF0) == 0x00 and len(apdu) >= 3:
                if self.application is not None:
                    try:
                        reply = self.application.on_confirmed(self, frame.src, apdu, info)
                    except Exception:  # noqa: BLE001
                        reply = None
                else:
                    # bacpro is a client: Reject (unrecognized-service) so the
                    # requester is not left waiting out Treply_timeout.
                    reply = bytes([0x60, apdu[2], 0x09])
        if reply is NO_REPLY:
            return
        if reply is POSTPONE or reply is None:
            self._send(FRAME_REPLY_POSTPONED, frame.src)
            return
        npdu = encode_npdu(reply, False,
                           dnet=info.get("snet") if info else None,
                           dadr=info.get("sadr") if info else None)
        self.stats["requests_answered"] += 1
        self._send(FRAME_DATA_NOT_EXPECTING_REPLY, frame.src, npdu)

    def _fail_all(self, error: Exception):
        with self._queue_lock:
            queued = list(self._queue)
            self._queue.clear()
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for out in queued:
            if out.pending is not None:
                out.pending.fail(error)
        for item in pending:
            item.fail(error)
        awaiting = self._awaiting
        self._awaiting = None
        if awaiting is not None:
            awaiting.fail(error)

    # -- link loss and recovery ------------------------------------------------
    def _link_lost(self, detail: str, cause: Optional[BaseException] = None):
        port = self.adapter.get("device") or getattr(self.serial, "port", None) or "the port"
        from .rs485 import explain_io_error
        self.link_error = explain_io_error(port, cause or OSError(detail),
                                           reconnects=self._reopen is not None)
        self._close_serial()
        self.link_state = "reconnecting" if self._reopen else "disconnected"
        self._last_token_at = None      # out of the ring until it is back
        self._fail_all(MstpError(self.link_error))
        self._rx.reset()
        if self._reopen is None:
            self._running = False

    def _reconnect_step(self):
        time.sleep(RECONNECT_INTERVAL)
        if not self._running:
            return
        try:
            serial_port = self._reopen()
        except Exception as exc:  # noqa: BLE001
            self.link_error = (self.link_error or "").split(" Last attempt:")[0] + \
                f" Last attempt: {exc}"
            return
        if serial_port is None:
            return
        if isinstance(serial_port, tuple):
            # (serial, info) straight from rs485.open_port
            serial_port, info = serial_port
            if info:
                self.adapter = info
                if self._latency_from_adapter:
                    # A replugged converter may come back with another
                    # latency timer (e.g. set to 1 ms while it was out).
                    from . import rs485
                    self.latency = float(rs485.effective_latency(info))
                    self._configure_timing()
        self.serial = serial_port
        self._reconnects += 1
        self.stats["reconnects"] += 1
        self.link_state = "up"
        self.link_error = None
        self._rx = FrameReceiver(this_station=self.mac, frame_abort=self.t_frame_abort)
        self._reconnecting = True
        self._reset_fsm(self._clock())
        self._reconnecting = False

    # -- public API ------------------------------------------------------------
    def _check_usable(self):
        if not self._running:
            raise MstpError(self.link_error or "MS/TP transport is not running")
        if self.link_state != "up":
            raise MstpError(self.link_error or "The RS-485 adapter is not connected")
        if self.conflict is not None:
            raise MstpError(self.conflict_message())

    def in_ring(self, now: Optional[float] = None) -> bool:
        now = self._clock() if now is None else now
        if self._last_token_at is None or self.link_state != "up":
            return False
        limit = max(RING_TIMEOUT, 8 * (self._rotation or 0))
        return now - self._last_token_at < limit

    def allocate_invoke(self, dest: int) -> int:
        with self._pending_lock:
            start = self._invoke_next.get(dest, 0)
            for step in range(1, 257):
                invoke = (start + step) % 256
                if (dest, invoke) not in self._pending:
                    self._invoke_next[dest] = invoke
                    return invoke
        raise MstpError(f"256 requests already outstanding to MAC {dest}")

    def _wait_sent(self, pending: _Pending, token_wait: Optional[float]) -> None:
        """Block until *pending* is on the wire; raise if the token never came."""
        if pending.sent_event.wait(self._token_budget(token_wait)):
            return
        with self._queue_lock:
            if not pending.taken:
                pending.cancelled = True
        if pending.cancelled:
            self._forget(pending)
            raise MstpTimeout(self.no_token_message())
        # Popped just as the budget ran out: it is being sent right now.
        pending.sent_event.wait(2.0)

    def _token_budget(self, token_wait: Optional[float]) -> float:
        if token_wait is not None:
            return token_wait
        return TOKEN_WAIT if self._first_token_at is not None else JOIN_WAIT

    def enqueue_apdu(self, apdu: bytes, dest: int, expecting_reply: bool = False):
        """Queue an APDU for the next token without waiting for it to be sent."""
        frame_type = (FRAME_DATA_EXPECTING_REPLY if expecting_reply
                      else FRAME_DATA_NOT_EXPECTING_REPLY)
        self._enqueue(_OutFrame(frame_type, dest, encode_npdu(apdu, expecting_reply)))

    def enqueue_npdu(self, npdu: bytes, dest: int, expecting_reply: bool = False):
        """Queue a ready-made NPDU (routing information included)."""
        frame_type = (FRAME_DATA_EXPECTING_REPLY if expecting_reply
                      else FRAME_DATA_NOT_EXPECTING_REPLY)
        self._enqueue(_OutFrame(frame_type, dest, bytes(npdu)))

    def route_for(self, device: Optional[int], mac: int) -> Optional[dict]:
        """The router hop for *device* if it was heard through MAC *mac*."""
        if device is None:
            return None
        try:
            route = self.routes.get(int(device))
        except (TypeError, ValueError):
            return None
        if route and route["mac"] == int(mac):
            return route
        return None

    def send(self, apdu: bytes, dest: int, token_wait: Optional[float] = None,
             expecting_reply: bool = False, dnet: Optional[int] = None,
             dadr: Optional[bytes] = None) -> float:
        """Queue an unconfirmed APDU; return once it is on the wire."""
        self._check_usable()
        pending = _Pending(dest, None)
        out = _OutFrame(FRAME_DATA_NOT_EXPECTING_REPLY, dest,
                        encode_npdu(apdu, expecting_reply, dnet=dnet, dadr=dadr), pending)
        self._enqueue(out)
        self._wait_sent(pending, token_wait)
        if pending.error:
            raise pending.error
        return pending.sent_at or self._clock()

    def request(self, apdu: bytes, dest: int, expecting_reply: bool = True,
                timeout: float = 3.0, token_wait: Optional[float] = None,
                dnet: Optional[int] = None, dadr: Optional[bytes] = None) -> bytes:
        """Send one APDU.  For a confirmed request, wait for and return the reply.

        A confirmed request's invoke ID is ``apdu[2]``; use
        :meth:`allocate_invoke` to get one that is free for *dest*.  The reply
        timeout runs from the moment the request is on the wire, not from when
        it was queued -- waiting for the token is accounted separately.
        """
        if not expecting_reply:
            self.send(apdu, dest, token_wait, dnet=dnet, dadr=dadr)
            return b""
        self._check_usable()
        if dest == BROADCAST_MAC:
            raise MstpError("a confirmed request cannot be broadcast")
        if not isinstance(dest, int) or not 0 <= dest < BROADCAST_MAC:
            raise MstpError(f"MS/TP station address must be 0-254, got {dest!r}")
        invoke = apdu[2] if len(apdu) > 2 else None
        pending = _Pending(dest, invoke)
        with self._pending_lock:
            self._pending[(dest, invoke)] = pending
        self._enqueue(_OutFrame(FRAME_DATA_EXPECTING_REPLY, dest,
                                encode_npdu(apdu, True, dnet=dnet, dadr=dadr), pending))
        self._wait_sent(pending, token_wait)
        if pending.event.is_set() and pending.error:
            raise self._after_send(pending) from pending.error
        while True:
            sent_at = pending.sent_at or self._clock()
            limit = max(timeout, POSTPONED_MIN_WAIT) if pending.postponed else timeout
            remaining = sent_at + limit - self._clock()
            if remaining <= 0:
                break
            if pending.event.wait(min(remaining, 0.25)):
                break
        if not pending.event.is_set():
            self._forget(pending)
            self.stats["timeouts"] += 1
            raise MstpReplyLost(f"No reply from MAC {dest} within {timeout:.1f} s"
                                + (" (the device postponed its reply)" if pending.postponed
                                   else ""))
        if pending.error:
            raise self._after_send(pending) from pending.error
        return pending.response or b""

    @staticmethod
    def _after_send(pending: _Pending) -> Exception:
        """The error to raise for *pending*: once its frame was handed to the
        port, any failure means the device may have acted on it."""
        error = pending.error
        if not pending.attempted or isinstance(error, MstpReplyLost):
            return error
        return MstpReplyLost(str(error), link_failed=not isinstance(error, MstpTimeout))

    def who_is(self, low: Optional[int] = None, high: Optional[int] = None,
               timeout: float = 3.0, token_wait: Optional[float] = None,
               global_broadcast: bool = True, ranges=None) -> list[dict]:
        """Broadcast Who-Is and collect I-Am replies for *timeout* seconds.

        *global_broadcast* (the default, as for BACnet/IP) addresses the
        Who-Is to DNET 0xFFFF: the devices on this trunk answer it exactly as
        a local one, and every router on the trunk also forwards it to its
        other networks, so devices behind a router -- for example the rest of
        an ALC network behind the controller whose Local Access port the
        laptop is plugged into -- answer through it.
        """
        from . import encoding as enc

        # One Who-Is per instance range (*ranges*, or *low*..*high*), so only
        # the devices asked for answer -- on a routed site that keeps the
        # trunk from carrying every I-Am in the building.
        limits = [(int(lo), int(hi)) for lo, hi in ranges] if ranges else (
            [(int(low), int(high))] if low is not None and high is not None else [None])
        apdus = []
        for limit in limits[:16]:
            apdu = bytes([0x10, 0x08])
            if limit is not None:
                apdu += enc.ctx_uint(0, limit[0]) + enc.ctx_uint(1, limit[1])
            apdus.append(apdu)
        collector: list = []
        with self._listeners_lock:
            self._listeners.append(collector)
        try:
            route = dict(dnet=0xFFFF, dadr=b"") if global_broadcast else {}
            for apdu in apdus[:-1]:
                self.enqueue_npdu(encode_npdu(apdu, False, **route), BROADCAST_MAC)
            sent_at = self.send(apdus[-1], BROADCAST_MAC, token_wait, **route)
            while True:
                remaining = sent_at + timeout - self._clock()
                if remaining <= 0 or not self._running:
                    break
                time.sleep(min(remaining, 0.05))
        finally:
            with self._listeners_lock:
                if collector in self._listeners:
                    self._listeners.remove(collector)
        unique: dict = {}
        for record in collector:
            unique.setdefault(record["device_instance"], record)
        return list(unique.values())

    def wait_for_ring(self, timeout: float) -> bool:
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            if self.in_ring() or not self._running or self.conflict:
                break
            time.sleep(0.05)
        return self.in_ring()

    # -- diagnostics -------------------------------------------------------------
    def masters(self) -> list[int]:
        return sorted(mac for mac, entry in self.stations.items()
                      if entry.get("master") and mac != self.mac)

    def suggest_mac(self) -> Optional[int]:
        """A free MAC directly after a known master: polled soonest."""
        used = set(self.stations) | ({self.mac} if self.conflict else set())
        for master in self.masters():
            candidate = master + 1
            if candidate <= MAX_MASTER_MAC and candidate not in used and candidate != 0:
                return candidate
        for candidate in range(1, MAX_MASTER_MAC + 1):
            if candidate not in used:
                return candidate
        return None

    def no_token_message(self) -> str:
        now = self._clock()
        if self.conflict:
            return self.conflict_message()
        if self.link_state != "up":
            return self.link_error or "The RS-485 adapter is not connected"
        heard = self._rx.foreign_octets
        valid = self.stats["frames_received"]
        masters = self.masters()
        if self._first_token_at is not None:
            return ("MS/TP request waited too long for the token: the trunk is busy or "
                    "the token was lost. Check the station list on the Network view.")
        if heard == 0:
            return ("Nothing has been heard on the RS-485 trunk. Check the wiring "
                    "(D+/A, D-/B and GND), that the devices are powered, and that the "
                    "USB-i485 is in 2-wire (half-duplex) mode.")
        if valid == 0:
            return ("Bytes are arriving but no valid MS/TP frame has been decoded: "
                    f"the baud rate ({self.baud}) is probably wrong, or the A/B wires "
                    "are swapped. bacpro stays silent until it can decode the line.")
        if masters and self.stats["polled"] == 0:
            suggestion = self.suggest_mac()
            hint = f" MAC {suggestion} sits right after a master and would be polled soonest." \
                if suggestion is not None else ""
            return (f"Masters {', '.join(str(m) for m in masters[:12])} are passing the "
                    f"token, but none has polled MAC {self.mac} yet. Their Max_Master may "
                    f"be below {self.mac}, or the gap before MAC {self.mac} is large and "
                    f"polling takes a while.{hint}")
        if self.stats["polled"] and self.stats["tokens"] == 0:
            latency = self.adapter.get("latency_ms")
            extra = f" The adapter latency timer is {latency} ms; set it to 1 ms." \
                if latency and latency > 2 else ""
            return (f"MAC {self.mac} was polled but never received the token: bacpro's "
                    f"reply is probably arriving too late.{extra}")
        return (f"bacpro (MAC {self.mac}) has not been admitted to the token ring yet "
                f"({now - self._started_at:.0f} s).")

    def warnings(self) -> list[str]:
        out = []
        now = self._clock()
        if self.conflict:
            out.append(self.conflict_message())
        if self.link_error and self.link_state != "up":
            out.append(self.link_error)
        for warning in self.adapter.get("warnings") or []:
            out.append(warning)
        uptime = now - self._started_at
        if uptime > 2 and self._rx.foreign_octets >= GARBLE_MIN_OCTETS and \
                self.stats["frames_received"] == 0:
            out.append(f"Bytes are arriving but no valid MS/TP frame was decoded at "
                       f"{self.baud} baud. The baud rate is probably wrong, or A/B are "
                       "swapped. bacpro stays silent so it cannot disturb the trunk.")
        frames = self.stats["frames_received"]
        errors = self.stats["crc_errors"] + self.stats["frame_aborts"]
        if frames > 50 and errors > 0.05 * frames:
            out.append(f"{errors} corrupted frames against {frames} good ones: check "
                       "termination (120 Ω at both ends only), bias, shield and "
                       "ground reference.")
        if self.stats["late_polls"] >= 3:
            out.append(f"{self.stats['late_polls']} Poll For Master frames were answered "
                       "too late to count. Lower the USB adapter's latency timer to 1 ms.")
        return out

    def status(self) -> dict:
        now = self._clock()
        last_token = self._last_token_at
        stations = []
        for mac in sorted(self.stations):
            entry = self.stations[mac]
            stations.append({
                "mac": mac,
                "master": bool(entry.get("master")),
                "next_station": entry.get("next_station"),
                "device_instance": entry.get("device_instance"),
                "router": bool(entry.get("router")),
                "networks": sorted(entry.get("networks") or ()),
                "frames": entry.get("frames", 0),
                "age_s": round(now - entry.get("last_seen", now), 1),
            })
        return {
            "running": self._running,
            "link": self.link_state,
            "error": self.link_error,
            "port": self.adapter.get("device") or getattr(self.serial, "port", None),
            "mac": self.mac,
            "max_master": self.max_master,
            "max_info_frames": self.max_info_frames,
            "baud": self.baud,
            "state": "mac-conflict" if self.conflict else (
                "listening" if now < self._listen_until else
                "garbled-line" if self._garbled_line(now) else self.state),
            "in_ring": self.in_ring(now),
            "have_token": self.state in (USE_TOKEN, WAIT_FOR_REPLY, DONE_WITH_TOKEN),
            "sole_master": self.sole_master,
            "next_station": self.ns,
            "ns": self.ns,
            "poll_station": self.ps,
            "last_token_age_s": round(now - last_token, 2) if last_token else None,
            "token_rotation_ms": round(self._rotation * 1000, 1) if self._rotation else None,
            "joined_after_s": round(self._first_token_at - self._started_at, 2)
            if self._first_token_at else None,
            "echo": self.echo,
            "conflict": self.conflict,
            "suggested_mac": self.suggest_mac() if (self.conflict or not self.in_ring(now))
            else None,
            "latency_ms": self.adapter.get("latency_ms"),
            "latency_source": self.adapter.get("latency_source"),
            "adapter": self.adapter.get("adapter"),
            "novus": bool(self.adapter.get("novus")),
            "carrier_usb_l": bool(self.adapter.get("carrier_usb_l")),
            "family": self.adapter.get("family"),
            "chip": self.adapter.get("chip"),
            "direction": self.adapter.get("direction"),
            "serial_number": self.adapter.get("serial_number"),
            "usage_timeout_ms": round(self.t_usage_timeout * 1000, 1),
            "masters": self.masters(),
            "routed_devices": len(self.routes),
            "stations": stations,
            "queue": len(self._queue),
            "pending": len(self._pending),
            "stats": dict(self.stats),
            "octets_heard": self._rx.foreign_octets,
            "warnings": self.warnings(),
            "join_hint": None if self.in_ring(now) else self.no_token_message(),
            "uptime_s": round(now - self._started_at, 1),
        }


# ---------------------------------------------------------------------------
# Baud-rate detection
# ---------------------------------------------------------------------------
def probe_baud(serial_port, candidates=(38400, 76800, 19200, 9600, 115200, 57600),
               dwell: float = 0.8, clock: Optional[Callable] = None) -> dict:
    """Listen at each candidate speed and report which one carries MS/TP.

    Any trunk with at least one master is never silent for long -- tokens or
    Poll For Master frames circulate continuously -- so a fraction of a second
    per speed is enough.  Returns ``{"baud": best or None, "results": [...]}``.
    Nothing is transmitted.
    """
    clock = clock or time.perf_counter
    results = []
    best = None
    for baud in candidates:
        try:
            serial_port.baudrate = baud
            serial_port.reset_input_buffer()
        except Exception as exc:  # noqa: BLE001
            results.append({"baud": baud, "error": str(exc)})
            continue
        receiver = FrameReceiver()
        deadline = clock() + dwell
        frames = invalid = 0
        sources: set = set()
        while clock() < deadline:
            try:
                waiting = serial_port.in_waiting
                chunk = serial_port.read(waiting or 1)
            except Exception as exc:  # noqa: BLE001
                results.append({"baud": baud, "error": str(exc)})
                break
            for kind, value in receiver.feed(chunk or b"", clock()):
                if kind == "frame":
                    frames += 1
                    sources.add(value.src)
                else:
                    invalid += 1
            if frames >= 6 and invalid == 0:
                break
        result = {"baud": baud, "octets": receiver.octets, "frames": frames,
                  "invalid": invalid, "stations": sorted(sources)}
        results.append(result)
        if frames >= 2 and (best is None or frames > best["frames"]):
            best = result
        if frames >= 6 and invalid == 0:
            break
    return {"baud": best["baud"] if best else None, "results": results}


# ---------------------------------------------------------------------------
# Choosing a MAC address that is admitted quickly
# ---------------------------------------------------------------------------
def survey_line(serial_port, max_time: float = 3.0, min_time: float = 0.4,
                clock: Optional[Callable] = None) -> dict:
    """Listen (without transmitting) and map the token ring.

    Returns ``{"sources": MACs heard, "masters": [...], "next": {master:
    next station}, "polls": {master: [(address, time), ...]}, "rotation":
    seconds or None, "frames", "octets", "ended": time}``.  Stops once every
    master's successor has itself been seen passing the token (a full
    rotation) and *min_time* (and two rotations) have passed, or after
    *max_time*.
    """
    clock = clock or time.perf_counter
    receiver = FrameReceiver()
    started = clock()
    sources: set = set()
    successor: dict = {}
    polls: dict = {}
    token_times: dict = {}
    rotations: list = []
    frames = 0
    while True:
        now = clock()
        if now - started >= max_time:
            break
        rotation = sorted(rotations)[len(rotations) // 2] if rotations else None
        rotation_seen = successor and all(nxt in successor for nxt in successor.values())
        if rotation_seen and now - started >= max(min_time, 2 * (rotation or 0)):
            break
        if now - started >= 2 * min_time and polls and not successor:
            break                       # a sole master: polls, never passes a token
        try:
            waiting = serial_port.in_waiting
            chunk = serial_port.read(waiting or 1)
        except Exception:  # noqa: BLE001
            break
        for kind, frame in receiver.feed(chunk or b"", clock()):
            if kind != "frame":
                continue
            frames += 1
            if frame.src != BROADCAST_MAC:
                sources.add(frame.src)
            if frame.frame_type == FRAME_POLL_FOR_MASTER:
                polls.setdefault(frame.src, []).append((frame.dest, frame.time))
            elif frame.frame_type == FRAME_TOKEN and frame.dest != BROADCAST_MAC:
                successor[frame.src] = frame.dest
                last = token_times.get(frame.src)
                if last is not None:
                    rotations.append(frame.time - last)
                token_times[frame.src] = frame.time
    rotation = sorted(rotations)[len(rotations) // 2] if rotations else None
    return {"sources": sources, "next": successor, "polls": polls,
            "rotation": rotation, "masters": sorted(set(successor) | set(polls)),
            "frames": frames, "octets": receiver.octets, "ended": clock()}


T_PFM_SEARCH = T_USAGE_TIMEOUT + 0.010    # one unanswered Poll For Master, sent by us


def choose_mac(survey: dict, max_master: int = MAX_MASTER_MAC, avoid=(),
               ready_in: float = 0.3, now: Optional[float] = None) -> dict:
    """The free MAC that gets bacpro working on the ring soonest.

    Clause 9.5.6.6: a master counts Npoll (50) token passes, then sweeps the  [clause not verified]
    addresses between itself and its next station and starts counting again
    when the sweep is done.  Most masters send one Poll For Master per token
    visit; some (bacnet-stack among them) sweep the whole gap in one hold of
    the token, so a short survey may hear nothing but that sweep.  So:

    * a sweep the survey saw in progress reaches the next addresses at the
      measured interval: bacpro takes the free address the sweep reaches
      just after bacpro can answer (*ready_in* seconds after the survey,
      with one poll of margin) -- whether or not a token was seen;
    * otherwise the next sweep starts at the address right after the
      master, within 50 rotations: bacpro takes the first free one.

    Joining is only half of it.  A master that has just joined does not know
    its next station (clause 9.5.6.5, NextStationUnknown): it polls the  [clause not verified]
    addresses after its own, one Tusage_timeout each, until a master answers,
    and holds the token -- the whole trunk waits -- while it does.  Joining
    right after the highest master means polling round to the lowest, about
    3 s on a 4-master trunk, so each candidate is ranked by the expected join
    time plus that search.

    Addresses any station was heard from (slaves included) are never chosen.
    """
    used = set(survey.get("sources") or ()) | set(avoid)
    successor = dict(survey.get("next") or {})
    polls = dict(survey.get("polls") or {})
    rotation = survey.get("rotation")
    ended = survey.get("ended")
    span = MAX_MASTER_MAC + 1
    reference = now if now is not None else ended
    known = sorted(set(survey.get("sources") or ()) | set(successor)
                   | set(survey.get("masters") or ()) | set(polls))

    def following(master):
        """The station after *master*: the ring's, else the next one heard."""
        if master in successor:
            return successor[master]
        later = [mac for mac in known if mac != master]
        if not later:
            return master
        return min(later, key=lambda mac: (mac - master) % span)

    def search(mac, nxt):
        """Seconds bacpro spends finding *nxt* after joining at *mac*."""
        silent = sum(1 for i in range(1, (nxt - mac) % span or span)
                     if (mac + i) % span <= max_master)
        return silent * T_PFM_SEARCH

    options = []
    for master in sorted(set(successor) | set(polls)):
        if successor.get(master) == master:
            continue
        nxt = following(master)
        length = (nxt - master) % span or span
        gap = [(master + i) % span for i in range(1, length)]
        gap = [mac for mac in gap if mac <= max_master]
        free = [mac for mac in gap if mac not in used and mac != 0]
        if not free:
            continue
        seen = [(dest, at) for dest, at in polls.get(master, []) if dest in gap]
        interval = None
        if len(seen) >= 2:
            steps = [(b[1] - a[1]) / max(1, gap.index(b[0]) - gap.index(a[0]))
                     for a, b in zip(seen, seen[1:]) if gap.index(b[0]) > gap.index(a[0])]
            interval = sorted(steps)[len(steps) // 2] if steps else None
        if interval is None and rotation:
            interval = rotation + T_USAGE_TIMEOUT + 0.005
        if seen and interval and reference is not None:
            last_dest, last_at = seen[-1]
            elapsed = (reference - last_at) + ready_in
            index = gap.index(last_dest) + int(elapsed // interval) + 2
            if index < len(gap) and elapsed < 3 * interval + ready_in + 0.5:
                # The sweep is under way and has not passed these yet.
                for position in range(index, len(gap)):
                    mac = gap[position]
                    if mac not in used and mac != 0:
                        wait = max(0.0, (position - gap.index(last_dest)) * interval - elapsed)
                        cost = search(mac, nxt)
                        options.append((wait + cost, master, mac, len(gap), wait, cost,
                                        f"master {master} is polling its gap: MAC {mac} "
                                        "comes up next"))
                        break
        if master not in successor:
            continue        # where this master's gap ends is not known
        index = gap.index(free[0])
        expected = (N_POLL * rotation) / 2 if rotation else None
        if expected is not None and interval:
            expected += index * interval
        cost = search(free[0], nxt)
        options.append(((expected + cost) if expected is not None else 1e9 + cost,
                        master, free[0], len(gap), expected, cost,
                        f"first address master {master} polls" if index == 0 else
                        f"first free address master {master} polls"))
    if options:
        _, master, mac, size, expected, cost, reason = min(options)
        return {"mac": mac, "after_master": master, "gap": size, "reason": reason,
                "expected_join_s": round(expected, 1) if expected is not None else None,
                "successor_search_s": round(cost, 2)}
    # A sole master polls every address in turn; any free one will do.
    masters = sorted(set(successor) | set(survey.get("masters") or ()))
    for mac in ([(masters[0] + 1) % span] if masters else []) + list(range(1, max_master + 1)):
        if mac not in used and mac != 0 and mac <= max_master:
            return {"mac": mac, "after_master": masters[0] if masters else None,
                    "gap": None, "expected_join_s": None,
                    "reason": "first free address" if masters else
                              "no master heard: bacpro will start the ring itself"}
    return {"mac": None, "reason": "no free MAC address on this trunk"}


# ---------------------------------------------------------------------------
# MS/TP client (mirrors BacnetClient's read/write API)
# ---------------------------------------------------------------------------
class MstpClient:
    def __init__(self, transport: MstpTransport):
        self.transport = transport

    # -- reply decoding ----------------------------------------------------------
    @staticmethod
    def _decode(response: bytes, mac: int):
        """Return ``("ack", apdu)`` or raise the matching BacnetError."""
        from .client import (ABORT_REASONS, BacnetClient, BacnetError,
                             REJECT_REASONS)

        if not response:
            raise BacnetError(f"Empty reply from MS/TP MAC {mac}")
        pdu_type = response[0] & 0xF0
        if pdu_type in (0x20, 0x30):
            if pdu_type == 0x30 and response[0] & 0x08:
                raise BacnetError(
                    "Request aborted by device (reason 4: segmentation-not-supported): "
                    "the reply needs segmentation, which MS/TP requests here do not "
                    "accept")
            return response
        if pdu_type == 0x50:
            raise BacnetClient._parse_error(response)
        if pdu_type == 0x60:
            reason = response[2] if len(response) > 2 else None
            label = REJECT_REASONS.get(reason, "unknown")
            raise BacnetError(f"Request rejected by device (reason {reason}: {label})")
        if pdu_type == 0x70:
            reason = response[2] if len(response) > 2 else None
            label = ABORT_REASONS.get(reason, "unknown")
            raise BacnetError(f"Request aborted by device (reason {reason}: {label})")
        raise BacnetError(f"Unexpected APDU type 0x{pdu_type:02X} from MS/TP MAC {mac}")

    def _transact(self, mac: int, build, timeout: float, retries: int, label: str,
                  device: Optional[int] = None, write: bool = False):
        """Send one confirmed request and return its reply APDU.

        A *write* is sent exactly once, whatever *retries* says: a lost
        SimpleACK does not mean the write was not applied.
        """
        from .client import BacnetError, BacnetTimeout, BacnetWriteUnconfirmed

        transport = self.transport
        # A device heard through a router on the trunk: address the frame to
        # the router's MAC and the NPDU to the device's network and address.
        route = transport.route_for(device, mac)
        dnet = route["snet"] if route else None
        dadr = route["sadr"] if route else None
        if route:
            label = f"{label} via router, network {dnet}"
        last_error: Optional[Exception] = None
        unsent = ". Nothing was sent, so nothing was written." if write else ""
        attempts = 1 if write else max(0, int(retries)) + 1
        for _attempt in range(attempts):
            invoke = transport.allocate_invoke(mac)
            apdu = mstp_apdu(build(invoke))
            try:
                response = transport.request(apdu, mac, True, timeout,
                                             dnet=dnet, dadr=dadr)
            except MstpReplyLost as exc:
                # The request was on the wire.
                if write:
                    raise BacnetWriteUnconfirmed(
                        f"{label}: {exc}. The write was sent once and its reply was "
                        "lost: the device may have applied it. Read the value back "
                        "before writing again.") from exc
                if exc.link_failed:
                    # bacpro's own link failed: not the device's silence.
                    raise BacnetError(f"Send failed: {label}: {exc}") from exc
                last_error = BacnetTimeout(f"{label}: {exc}")
                continue
            except MstpTimeout as exc:
                # The request never went on the wire (no token in time).
                if write or not transport.in_ring():
                    # The device was not asked, so this must not count
                    # against the device's liveness.
                    raise BacnetError(f"Send failed: {label}: {exc}{unsent}") from exc
                last_error = BacnetTimeout(f"{label}: {exc}")
                continue
            except MstpError as exc:
                # Link down, MAC conflict, closed before sending: retrying
                # cannot help, and the device was never asked.  Same wording
                # as an IP socket error.
                raise BacnetError(f"Send failed: {label}: {exc}{unsent}") from exc
            return self._decode(response, mac)
        raise last_error or BacnetTimeout(f"{label} timed out")

    # -- services ------------------------------------------------------------------
    def read_property(self, mac: int, obj_type: int, instance: int,
                      prop_id: int, array_index: Optional[int] = None,
                      timeout: float = 3.0, retries: int = 1,
                      device: Optional[int] = None):
        from . import encoding as enc
        from .client import (MSTP_SEGS_APDU, BacnetError, confirmed_header,
                             parse_complex_ack)

        def build(invoke):
            apdu = confirmed_header(invoke, 0x0C, MSTP_SEGS_APDU)
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            return apdu

        response = self._transact(
            int(mac), build, timeout, retries,
            f"ReadProperty {obj_type}:{instance} property {prop_id} (MS/TP {mac})",
            device)
        if (response[0] & 0xF0) != 0x30:
            raise BacnetError("ReadProperty answered without a ComplexACK")
        try:
            return parse_complex_ack(response)["value"]
        except Exception as exc:  # noqa: BLE001
            raise BacnetError(f"Malformed ComplexACK: {exc}") from exc

    def read_property_multiple(self, mac: int, specs, timeout: float = 4.0,
                               retries: int = 0, device: Optional[int] = None):
        """ReadPropertyMultiple over MS/TP.

        A response larger than 480 octets would need segmentation, which these
        requests decline; the device then Aborts with segmentation-not-supported
        and the caller halves the batch or falls back to ReadProperty -- exactly
        what a commissioning tool should do on a bus that cannot carry it.
        """
        from .client import MSTP_SEGS_APDU, BacnetError, encode_rpm, parse_rpm_ack

        response = self._transact(int(mac),
                                  lambda invoke: encode_rpm(invoke, specs, MSTP_SEGS_APDU),
                                  timeout, retries,
                                  f"ReadPropertyMultiple (MS/TP {mac})", device)
        if (response[0] & 0xF0) != 0x30 or len(response) < 3 or response[2] != 0x0E:
            raise BacnetError("Malformed ReadPropertyMultiple-ACK over MS/TP")
        try:
            entries = parse_rpm_ack(response[3:])
        except Exception as exc:  # noqa: BLE001
            raise BacnetError(f"Malformed ReadPropertyMultiple-ACK: {exc}") from exc
        return {(e["object_type"], e["object_instance"]): e for e in entries}

    def read_array(self, mac: int, obj_type: int, instance: int,
                   prop_id: int, max_items: int = 512,
                   device: Optional[int] = None) -> list:
        count = self.read_property(mac, obj_type, instance, prop_id, array_index=0,
                                   device=device)
        if not isinstance(count, int):
            return []
        return [self.read_property(mac, obj_type, instance, prop_id, array_index=i,
                                   device=device)
                for i in range(1, min(count, max_items) + 1)]

    def write_property(self, mac: int, obj_type: int, instance: int,
                       prop_id: int, value, priority: Optional[int] = None,
                       array_index: Optional[int] = None,
                       timeout: float = 3.0, retries: int = 0,
                       device: Optional[int] = None) -> bool:
        from . import encoding as enc
        from .client import MSTP_SEGS_APDU, BacnetError, confirmed_header

        def build(invoke):
            apdu = confirmed_header(invoke, 0x0F, MSTP_SEGS_APDU)
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            apdu += enc.encode_write_value(obj_type, value)
            if priority is not None:
                apdu += enc.ctx_uint(4, priority)
            return apdu

        response = self._transact(
            int(mac), build, timeout, 0,
            f"WriteProperty {obj_type}:{instance} property {prop_id} (MS/TP {mac})",
            device, write=True)
        if (response[0] & 0xF0) == 0x20:
            return True
        raise BacnetError("WriteProperty answered without a SimpleACK")
