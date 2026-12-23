"""BACnet/IP client: Who-Is discovery and ReadProperty.

The socket is serviced by a single background thread.  Confirmed requests are
matched to their replies by invoke-ID, so callers can issue reads from a thread
pool without racing on recvfrom().
"""
from __future__ import annotations

import functools
import ipaddress
import logging
import queue
import random
import socket
import struct
import threading
import time
from typing import Iterable, Optional

from . import encoding as enc
from . import netinfo

log = logging.getLogger(__name__)

BVLC_TYPE = 0x81
BVLC_RESULT = 0x00
BVLC_WRITE_BDT = 0x01
BVLC_READ_BDT = 0x02
BVLC_READ_BDT_ACK = 0x03
BVLC_FORWARDED_NPDU = 0x04
BVLC_REGISTER_FOREIGN_DEVICE = 0x05
BVLC_READ_FDT = 0x06
BVLC_READ_FDT_ACK = 0x07
BVLC_DELETE_FDT = 0x08
BVLC_DISTRIBUTE_BROADCAST = 0x09
BVLC_UNICAST = 0x0A
BVLC_BROADCAST = 0x0B

# Reject / abort / error enumerations live in errors.py, generated from the
# standard.  Reject reason 7 (too-many-arguments) means "halve and retry";
# 9 (unrecognized-service) means the device does not implement the service.
from .errors import (ABORT_REASONS, ERROR_CLASSES, ERROR_CODES,  # noqa: E402,F401
                     REJECT_REASONS, abort_text, error_text, reject_text)

# BVLC-Result codes, as bacnet-stack's bvlc.h and Wireshark name them.  Each NAK
# only says that the BBMD refused, never why.  [clause not verified]
BVLC_RESULT_CODES = {
    0x0000: "successful completion",
    0x0010: "the BBMD refused to write its broadcast distribution table",
    0x0020: "the BBMD refused to read out its broadcast distribution table",
    0x0030: "the BBMD refused the foreign device registration",
    0x0040: "the BBMD refused to read out its foreign device table",
    0x0050: "the BBMD refused to delete the entry; it may not be in the table",
    0x0060: "the BBMD refused to distribute the broadcast",
}


DEFAULT_PORT = 47808
DEMO_PORT = 47809

# Confirmed-Request header (clause 20.1.2).  Octet 0 carries the PDU type and  [clause not verified]
# the segmented-response-accepted (SA) bit; without SA a conformant device
# never segments and answers a reply that does not fit in one APDU with
# Abort segmentation-not-supported -- so a whole object list or a wide
# ReadPropertyMultiple was refused by every real controller.  Octet 1 gives
# the maximum segments accepted (B'110' = 64) and the maximum APDU accepted
# (B'0101' = 1476 octets, the B/IP maximum).
MAX_SEGMENTS_ACCEPTED = 64
SEGMENT_WINDOW = 16          # largest actual-window-size this client grants
CONFIRMED_REQUEST = 0x02     # PDU type 0, SA = 1
MAX_SEGS_MAX_APDU = (0b110 << 4) | 0b0101


# MS/TP: no segmented replies (the MS/TP client does not reassemble), and
# max-APDU code 3 = 480 octets, the most a 501-octet MS/TP frame can carry.
MSTP_SEGS_APDU = 0b0011


SUBSCRIBE_COV = 5            # confirmed service choice (bacpypes3 ConfirmedServiceChoice)
UNCONFIRMED_COV = 2          # unconfirmed service choice


def confirmed_header(invoke: int, service: int,
                     segs_apdu: int = MAX_SEGS_MAX_APDU) -> bytes:
    """The four octets that open every Confirmed-Request APDU we send.

    Octet 1 is the PDU type with the segmented-response-accepted bit set only
    when *segs_apdu* advertises segments (clause 20.1.2.4).  [clause not verified]"""
    pdu = CONFIRMED_REQUEST if segs_apdu & 0x70 else 0x00
    return bytes([pdu, segs_apdu & 0x7F, invoke & 0xFF, service & 0xFF])


def _malformed_is_value_error(parse):
    """Make *parse* raise only ValueError on a malformed frame.

    The tag and value readers check their own bounds; this is the backstop, so
    a frame they did not foresee still fails as "malformed" (ValueError, which
    a segmented reassembly also reads as "need more octets") rather than as an
    IndexError or struct.error that a caller does not expect."""
    import functools

    @functools.wraps(parse)
    def wrapper(*args, **kwargs):
        try:
            return parse(*args, **kwargs)
        except (IndexError, struct.error) as exc:
            raise ValueError(f"malformed {parse.__name__} input: {exc}") from exc
    return wrapper


@_malformed_is_value_error
def parse_iam(apdu: bytes):
    """Decode an I-Am APDU into ``(instance, max_apdu, segmentation, vendor)``.

    ASHRAE 135 clause 16.9.2 (ASN.1 in clause 21) defines I-Am as  [clause not verified]

        I-Am-Request ::= SEQUENCE {
            iAmDeviceIdentifier     BACnetObjectIdentifier,
            maxAPDULengthAccepted   Unsigned,
            segmentationSupported   BACnetSegmentation,
            vendorID                Unsigned16 }

    The fields are untagged in the ASN.1, so on the wire every one is
    *application* tagged: the object identifier arrives as application tag 12
    (octet 0xC4, what bacpypes3 and every conformant device sends).  A few
    hand-rolled stacks send context tag 0 (octet 0x0C) instead.
    Reading four raw octets from apdu[2] folds the tag octet into the object
    identifier: 0xC4020003 decodes as object type 784 instead of device type 8,
    the frame is thrown away, and *no real device is ever discovered*.  That was
    the bug behind "bacpro finds nothing on any site".

    The three trailing fields are application-tagged in the standard; a few
    stacks context-tag them, so they are decoded by tag rather than by fixed
    offset.  maxAPDULengthAccepted is a length in octets (1476), not the 4-bit
    size code of a confirmed-request header.
    """
    if len(apdu) < 6:
        return None
    pos = 2
    first = apdu[pos]
    # The device identifier carries one tag octet before its four value octets.
    # Two encodings exist in the wild: application tag 12 (0xC4, the standard
    # form) and context tag 0 (0x0C, some hand-rolled stacks).  Both must be
    # skipped; reading from apdu[2] instead of
    # apdu[3] folds the tag octet into the object identifier and every real
    # device is discarded -- the bug that made bacpro find nothing on site.
    if (first & 0xF8) == 0xC0 or (first & 0xF8) == 0x08:
        length = first & 0x07
        if length != 4 or pos + 5 > len(apdu):
            return None
        raw = struct.unpack(">I", apdu[pos + 1:pos + 5])[0]
        pos += 5
    else:
        # Untagged form: four raw octets.  Not standard, but some hand-rolled
        # stacks (including bacpro's own simulator before 1.2.3) emit it, and
        # accepting it costs nothing.
        if pos + 4 > len(apdu):
            return None
        raw = struct.unpack(">I", apdu[pos:pos + 4])[0]
        pos += 4
    if (raw >> 22) != 8:                  # device object
        return None
    instance = raw & 0x3FFFFF

    values = []
    if len(apdu) - pos == 4 and apdu[pos] <= 0x05:
        # Legacy hand-rolled layout: three bare values, no tag headers, always
        # exactly four octets.  Only seen from very old builds of our own
        # simulator; accept it so a stale peer does not vanish from the list.
        return (instance, apdu[pos], apdu[pos + 1],
                struct.unpack(">H", apdu[pos + 2:pos + 4])[0])

    while pos < len(apdu) and len(values) < 3:
        try:
            tag, _context, length, value_at = enc.read_tag(apdu, pos)
        except ValueError:
            break
        chunk = apdu[value_at:value_at + length]
        if _context and length in (6, 7):  # opening / closing tag: skip it
            pos = value_at
            continue
        if tag in (1, 2, 3, 9) and length:  # unsigned / enumerated
            values.append(int.from_bytes(chunk, "big"))
        pos = value_at + length

    while len(values) < 3:
        values.append(None)
    max_apdu, segmentation, vendor = values
    return instance, max_apdu, segmentation, vendor


@_malformed_is_value_error
def parse_complex_ack(apdu: bytes) -> dict:
    """Decode a ReadProperty ComplexACK into {object_type, object_instance,
    property, value}."""
    if len(apdu) < 3 or apdu[2] != 0x0C:
        raise ValueError("not a ReadProperty-ACK")
    offset = 3
    tag, context, length, offset = enc.read_tag(apdu, offset)
    if not (context and tag == 0 and length == 4) or offset + 4 > len(apdu):
        raise ValueError("ReadProperty-ACK without an object identifier")
    obj_raw = struct.unpack(">I", apdu[offset:offset + 4])[0]
    offset += 4
    tag, context, length, offset = enc.read_tag(apdu, offset)
    if not (context and tag == 1 and 1 <= length <= 4) or offset + length > len(apdu):
        raise ValueError("ReadProperty-ACK without a property identifier")
    # The property identifier is an Unsigned of 1-4 octets: property 300 is
    # 0x01 0x2C.  Reading one octet labelled it property 1.
    prop_id = int.from_bytes(apdu[offset:offset + length], "big")
    offset += length
    if offset < len(apdu):
        tag2, ctx2, len2, off2 = enc.read_tag(apdu, offset)
        if ctx2 and tag2 == 2:
            offset = off2 + len2
    value = enc.decode_property_value(apdu, offset)
    return {
        "object_type": obj_raw >> 22,
        "object_instance": obj_raw & 0x3FFFFF,
        "property": prop_id,
        "value": value,
    }


RPM_SERVICE = 0x0E
PROP_OBJECT_NAME = 77


def enc_object_name() -> int:
    """Object_Name: required on every object, so a safe reachability probe."""
    return PROP_OBJECT_NAME


def encode_rpm(invoke: int, specs, segs_apdu: int = MAX_SEGS_MAX_APDU) -> bytes:
    """Build a ReadPropertyMultiple Confirmed-Request.

    ``specs`` is ``[(obj_type, instance, [prop_id | (prop_id, index), ...]), ...]``.
    Every property listed for one object travels in a single request, which is
    the whole point: a B-BC with 3,000 points otherwise costs three round trips
    per point instead of one.
    """
    apdu = confirmed_header(invoke, RPM_SERVICE, segs_apdu)
    # No opening tag around the body.  ReadPropertyMultiple-Request is a
    # SEQUENCE whose only element is an untagged SEQUENCE OF, so the service
    # data starts straight at the first ReadAccessSpecification.  Wrapping it
    # in context tag 0 (which our own simulator tolerated) makes a real device
    # reject the whole request -- bacpypes3 answers error 31.
    for obj_type, instance, props in specs:
        apdu += enc.ctx_objid(0, obj_type, instance)
        apdu += enc.ctx_opening(1)
        for prop in props:
            if isinstance(prop, (tuple, list)):
                prop_id, index = prop[0], prop[1]
            else:
                prop_id, index = prop, None
            apdu += enc.ctx_uint(0, prop_id)
            if index is not None:
                apdu += enc.ctx_uint(1, index)
        apdu += enc.ctx_closing(1)
    return apdu


def _tag_at(data: bytes, pos: int):
    """Return ``(tag, is_context, length, value_offset, next_offset)``."""
    tag, context, length, voff = enc.read_tag(data, pos)
    if context and length in (6, 7):      # opening / closing carry no payload
        return tag, context, length, voff, voff
    if voff + length > len(data):
        raise ValueError(f"tag {tag} needs {length} octets, {len(data) - voff} left")
    return tag, context, length, voff, voff + length


def _decode_value_at(data: bytes, pos: int):
    """Decode one encoded value starting at *pos*; return ``(value, next_pos)``."""
    tag, context, length, voff, nxt = _tag_at(data, pos)
    value = enc.decode_property_value(data, pos)
    if not (context and length == 6):        # primitive: length is known
        return value, nxt
    depth = 1
    p = voff
    while p < len(data):
        t, c, l, v, n = _tag_at(data, p)
        if c and l == 6:
            depth += 1
        elif c and l == 7:
            depth -= 1
            if depth == 0:
                return value, n
        p = n
    raise ValueError("unterminated constructed value")


@_malformed_is_value_error
def parse_cov_notification(payload: bytes) -> dict:
    """Decode the service data of a COV notification.

    Raises ``ValueError`` when it is cut short or not laid out as one: a value
    from half a notification must not reach the screen.
    """
    def number(pos, tag_number):
        tag, context, length, voff, nxt = _tag_at(payload, pos)
        if not context or tag != tag_number or not 1 <= length <= 4 or nxt > len(payload):
            raise ValueError(f"expected context tag {tag_number} in a COV notification")
        return int.from_bytes(payload[voff:voff + length], "big"), nxt

    process_id, pos = number(0, 0)
    device, pos = number(pos, 1)
    monitored, pos = number(pos, 2)
    remaining, pos = number(pos, 3)
    tag, context, length, _voff, pos = _tag_at(payload, pos)
    if not (context and tag == 4 and length == 6):
        raise ValueError("COV notification has no list of values")
    values = {}
    while True:
        tag, context, length, _voff, nxt = _tag_at(payload, pos)
        if context and tag == 4 and length == 7:
            break
        prop, pos = number(pos, 0)
        tag, context, length, _voff, nxt = _tag_at(payload, pos)
        index = None
        if context and tag == 1:
            index, pos = number(pos, 1)
        tag, context, length, _voff, _nxt = _tag_at(payload, pos)
        if not (context and tag == 2 and length == 6):
            raise ValueError("COV notification has a property without a value")
        value, pos = enc._decode_value(payload, pos)
        if index is None:
            values[prop] = value
        if pos < len(payload):
            tag, context, length, _voff, _nxt = _tag_at(payload, pos)
            if context and tag == 3 and length < 6:         # its priority
                _priority, pos = number(pos, 3)
    if device >> 22 != 8:
        raise ValueError("COV notification does not name a device")
    return {"process_id": process_id, "device": device & 0x3FFFFF,
            "object_type": monitored >> 22, "object_instance": monitored & 0x3FFFFF,
            "time_remaining": remaining, "values": values}


@_malformed_is_value_error
def parse_rpm_ack(payload: bytes) -> list[dict]:
    """Decode the service data of a ReadPropertyMultiple-ACK.

    Returns ``[{object_type, object_instance, properties: {pid: value}}]`` plus a
    parallel ``errors`` map, so one bad property (a device that does not
    implement ``description``, say) never discards the rest of the response.
    Raises ``ValueError`` when the buffer is incomplete, which is how a
    segmented response knows it still needs more octets.
    """
    results: list[dict] = []
    pos = 0
    # ReadPropertyMultiple-ACK is a SEQUENCE OF ReadAccessResult with no outer
    # tag, so real devices (bacpypes3, ALC, JCI) start straight at the first
    # object identifier.  Some stacks do wrap the list in context tag 0, so
    # accept the wrapper when it is there but never require it.
    tag, context, length, voff, pos = _tag_at(payload, pos)
    wrapped = bool(context and length == 6)
    if not wrapped:
        pos = 0

    while True:
        if pos >= len(payload):
            if wrapped:
                raise ValueError("truncated RPM-ACK")
            break
        tag, context, length, voff, nxt = _tag_at(payload, pos)
        if context and length == 7:            # closing tag 0 -> done
            pos = nxt
            break
        if not (context and tag == 0 and length == 4):
            raise ValueError(f"unexpected tag {tag} in RPM-ACK")
        obj_raw = struct.unpack(">I", payload[voff:voff + 4])[0]
        pos = nxt
        entry = {"object_type": obj_raw >> 22, "object_instance": obj_raw & 0x3FFFFF,
                 "properties": {}, "errors": {}}

        tag, context, length, voff, pos = _tag_at(payload, pos)   # opening 1
        if not (context and length == 6):
            raise ValueError("RPM-ACK missing list-of-results")
        while True:
            if pos >= len(payload):
                raise ValueError("truncated RPM-ACK result list")
            tag, context, length, voff, nxt = _tag_at(payload, pos)
            if context and length == 7:        # closing 1
                pos = nxt
                break
            # ReadResult is an untagged SEQUENCE, so the standard (and every
            # real device) puts [2] propertyIdentifier first.  A few stacks wrap
            # each result in opening tag 2; accept that too.
            result_wrapped = bool(context and tag == 2 and length == 6)
            if result_wrapped:
                pos = nxt
                tag, context, length, voff, nxt = _tag_at(payload, pos)
            if not (context and tag == 2):
                raise ValueError(f"unexpected tag {tag} in result list")
            prop_id = int.from_bytes(payload[voff:voff + length], "big")
            pos = nxt
            index = None
            tag, context, length, voff, nxt = _tag_at(payload, pos)
            if context and tag == 3 and length != 7:
                index = int.from_bytes(payload[voff:voff + length], "big")
                pos = nxt
                tag, context, length, voff, nxt = _tag_at(payload, pos)

            key = prop_id if index is None else (prop_id, index)
            if context and tag == 4:                       # property value
                value, pos = _decode_value_at(payload, pos)
                entry["properties"][key] = value
            elif context and tag == 5:                     # property error
                pos = nxt
                error_class = error_code = None
                seen = []
                while True:
                    tag, context, length, voff, nxt = _tag_at(payload, pos)
                    if context and length == 7:
                        pos = nxt
                        break
                    # Error ::= SEQUENCE { errorClass [0], errorCode [1] }, but
                    # many stacks (bacpypes3 included) send both as plain
                    # application-tagged Enumerated, so take them in order.
                    if length and tag in (0, 1, 9):
                        seen.append(int.from_bytes(payload[voff:voff + length], "big"))
                    pos = nxt
                if len(seen) >= 2:
                    error_class, error_code = seen[0], seen[1]
                elif seen:
                    error_class = seen[0]
                entry["errors"][key] = (error_class, error_code)
            else:
                raise ValueError(f"unexpected tag {tag} in property result")

            if result_wrapped:
                tag, context, length, voff, nxt = _tag_at(payload, pos)  # closing 2
                if not (context and length == 7):
                    raise ValueError("unterminated property result")
                pos = nxt
        results.append(entry)
    return results


class BacnetError(Exception):
    def __init__(self, message: str, error_class: Optional[int] = None,
                 error_code: Optional[int] = None):
        super().__init__(message)
        self.error_class = error_class
        self.error_code = error_code
        # The device refused for lack of buffers or resources, not because of
        # what was asked (the adaptive in-flight limit backs off on it).
        self.overloaded = False


def apdu_failure(apdu: bytes) -> "BacnetError":
    """Plain-language error for an Error, Reject or Abort APDU (any data link)."""
    pdu_type = apdu[0] & 0xF0 if apdu else None
    reason = apdu[2] if len(apdu) > 2 else None
    if pdu_type == 0x50:
        return BacnetClient._parse_error(apdu)
    failure = None
    if pdu_type == 0x60:
        failure = BacnetError(f"Request rejected by device ({reject_text(reason)})")
        failure.overloaded = reason == 1            # buffer-overflow
    if pdu_type == 0x70:
        failure = BacnetError(f"Request aborted by device ({abort_text(reason)})")
        failure.overloaded = reason in (1, 9)       # buffer-overflow, out-of-resources
    return failure or BacnetError(f"unexpected APDU type 0x{(pdu_type or 0):02X}")


# BVLC-Result "Distribute-Broadcast-To-Network NAK": nothing waits for it.
BVLC_DISTRIBUTE_NAK = b"\x00\x60"


class BacnetNotLocated(BacnetError):
    """The controller a request names could not be found where it was sent.

    Nothing was sent to it.  Never treat this as "the device answered".
    """


class BacnetTimeout(BacnetError):
    pass


class BacnetWriteUnconfirmed(BacnetTimeout):
    """A write went out once and its reply was lost: the device may have
    applied it.  A write that was never sent is any other error."""


# Receive buffer for the sockets that collect I-Am replies.  A Who-Is on a
# large site makes hundreds of controllers answer within the same few tens of
# milliseconds; the default buffer (208 KB on Linux, far less on Windows) drops
# the overflow.  250 controllers answering together came back as 242-247 found
# in six runs out of seven with the default, and 250 every time with 4 MB.
RECV_BUFFER = 4 * 1024 * 1024


def _grow_receive_buffer(sock, size: int = RECV_BUFFER) -> None:
    """Best effort: the OS may cap the value (Linux rmem_max), never fail."""
    for value in (size, size // 4):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, value)
            return
        except (OSError, ValueError):
            continue


def _one_who_is_at_a_time(method):
    """Serialise Who-Is calls on one client.

    Each call clears the shared I-Am list and then reads it back, so two
    overlapping scans (a second browser tab, an API caller) would empty or
    swap each other's results.  The second caller waits instead.
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._who_is_lock:
            return method(self, *args, **kwargs)
    return wrapper


class _Gate:
    """A counting semaphore whose size is given at each acquire.

    The "Network load" setting can change while requests are queued, so the
    limit is read when a request asks for a slot, not fixed at creation.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self.busy = 0
        self.peak = 0

    def acquire(self, limit, deadline: float, label: str = "") -> None:
        """Wait for a slot.  *limit* may be a callable: it is asked each time,
        so a request already queued obeys a limit that has come down since."""
        def size() -> int:
            return max(1, int(limit() if callable(limit) else limit))
        with self._cond:
            while self.busy >= size():
                left = deadline - time.monotonic()
                if left <= 0:
                    raise BacnetTimeout(
                        f"{label or 'Request'} was not sent: the device's "
                        "request queue stayed full. Nothing was sent.")
                self._cond.wait(min(0.5, left))
            self.busy += 1
            self.peak = max(self.peak, self.busy)

    def release(self) -> None:
        with self._cond:
            self.busy = max(0, self.busy - 1)
            # All of them: after a rise there may be room for more than one.
            self._cond.notify_all()


class _Window:
    """How many requests one controller may hold at once, at Balanced.

    It starts at 4 and rises by one after each full round of clean replies,
    to 8.  It returns to 4, and stays there for HOLD_SECONDS, when a request
    goes unanswered, when the controller is out of resources, or when the
    replies slow down as the limit rises: then the controller is only queuing
    the extra requests, and they cost it buffers for no gain.
    """
    START, CEILING = 4, 8
    HOLD_SECONDS = 30.0
    # Slower than this, against the replies at START, is queuing.  A
    # controller that works on one request at a time answers 1.5 times slower
    # at 6 than at 4.  The allowance covers timer and scheduling noise.
    SLOWER, ALLOWANCE = 1.25, 0.008

    def __init__(self):
        self._lock = threading.Lock()
        self.limit = self.START
        self._held_until = 0.0
        self._reset()

    def _reset(self) -> None:
        self._round: list = []
        self._base = None

    def strain(self) -> None:
        with self._lock:
            self._back_off()

    def _back_off(self) -> None:
        self.limit = self.START
        self._held_until = time.monotonic() + self.HOLD_SECONDS
        self._reset()

    def clean(self, seconds: float, full: bool) -> None:
        """A first-time answer took *seconds*; *full* when the limit was in
        use, so that a quiet spell never raises it."""
        with self._lock:
            if not full or time.monotonic() < self._held_until:
                return
            self._round.append(seconds)
            if len(self._round) < self.limit:
                return
            typical = sorted(self._round)[len(self._round) // 2]
            self._round = []
            if self._base is None:
                self._base = typical
            elif (self.limit >= 6
                  and typical > self._base * self.SLOWER + self.ALLOWANCE):
                self._back_off()
                return
            self.limit = min(self.CEILING, self.limit + 1)


class BacnetClient:
    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 4.0,
                 demo_target: bool = True, local_ip: str = "",
                 bacnet_port: Optional[int] = None):
        self.timeout = timeout
        self.demo_target = demo_target
        # Port of the built-in simulator.  Configurable so the demo can be
        # isolated from a real 47808 on the same machine (and so tests can run
        # several simulators without colliding).
        self.demo_port = DEMO_PORT
        self.local_ip = local_ip or ""
        # Two ports, usually the same one.  ``port`` is where the receiver
        # binds (0 = any free port, which some tests use).  ``bacnet_port`` is
        # the UDP port of the site's B/IP network: where Who-Is broadcasts go
        # and what an address without a port means.  The app's "BACnet/IP UDP
        # port" setting moves both (set_port).
        self.port = port
        self.bacnet_port = int(bacnet_port or DEFAULT_PORT)
        # Discovery needs two different kinds of socket, and conflating them is
        # why a scan can come back empty on a multi-homed laptop: one wildcard
        # receiver on 47808 (a specific-address socket cannot receive broadcast
        # at all) plus one sender per adapter pinned to that adapter's address
        # (a wildcard sender lets the kernel pick the default-route NIC).  See
        # _open_sockets for the full reasoning.  This is how YABE and CAS
        # Explorer behave.
        self.socks: list[dict] = []
        self.sock = None
        self._sock_lock = threading.RLock()
        # Set (by the server's port watch) while another program on this PC
        # is bound to our BACnet port: replies to the 47808 receiver may then
        # be delivered to that program, so no request leaves from it.
        self.shared_receiver = False
        self._open_sockets(self.local_ip, port)

        self._pending: dict[int, dict] = {}
        self._pending_lock = threading.Lock()
        # This thread's last answered request: send to reply, in seconds
        # (last_round_trip).
        self._round_trip = threading.local()
        self._iams: list[dict] = []
        self._iam_lock = threading.Lock()
        self._who_is_lock = threading.Lock()
        # {"sent", "failed", "error"} for the most recent Who-Is, so a caller
        # can report datagrams the OS refused instead of reporting "no devices".
        self.last_who_is: Optional[dict] = None
        # What we learned about how to *reach* a device, keyed on the address it
        # answered from.  A device behind a BACnet router answers Who-Is with a
        # source-network/source-address in the NPCI; a plain unicast back to the
        # router is silently dropped because it carries no destination network.
        # That is the "answered Who-Is but not ReadProperty" failure, and it is
        # not a firewall.  _routes remembers the routing so replies can be
        # addressed properly, and _attempts remembers which strategy worked so
        # the console can explain a failure instead of guessing.
        self._routes: dict[tuple, dict] = {}
        self._attempts: dict[tuple, list] = {}
        self._route_lock = threading.Lock()
        # Counts every BVLC frame the socket receives, whether or not it is a
        # reply to anything.  This is what separates "the network is silent"
        # from "the network is busy but nobody answers Who-Is".
        self.rx_frames = 0
        # Frames that are not our own Who-Is echoing back to us.  A broadcast is
        # delivered to the sender's own socket on every OS, so rx_frames alone
        # would always look like "the network is alive".
        self.rx_other = 0
        self._invoke = random.randint(1, 200)
        # Requests in flight, per device and per router (see _gates_for).
        self.pace = "balanced"
        # When set, a callable that returns the pace (the server points it at
        # the "Network load" setting, so a change applies to the next request).
        self.pace_source = None
        self._gates: dict = {}
        self._windows: dict = {}
        # Called with (address, parse_cov_notification's dict) for each
        # UnconfirmedCOVNotification; it decides whether anyone asked for it.
        self.cov_listener = None
        self._gate_lock = threading.Lock()
        self._suspects: dict = {}
        self._source_ips: dict = {}
        self._bvlc_inbox: "queue.Queue" = queue.Queue(maxsize=64)
        self._bvlc_lock = threading.Lock()      # one BVLC request at a time
        self._foreign = None
        self._foreign_thread = None
        self._foreign_stop = None
        self._running = True
        self._threads = []
        for entry in self.socks:
            thread = threading.Thread(target=self._recv_loop, args=(entry["sock"],),
                                      daemon=True)
            thread.start()
            self._threads.append(thread)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _open_sockets(self, local_ip: str, port: int) -> None:
        """Open one wildcard receiver plus one sender per adapter.

        The split matters, and getting it wrong is why a scan can come back
        empty on a laptop with more than one NIC:

        * A socket bound to a *specific* adapter address does not receive
          broadcast datagrams at all -- the kernel only delivers those to a
          socket bound to the wildcard address.  So the receiver must be
          ``0.0.0.0:47808``.
        * A socket bound to the wildcard address sends a broadcast out of
          whichever NIC owns the default route, which on a site laptop is often
          Wi-Fi or a VPN rather than the BACnet port.  So each *sender* is bound
          to one adapter's own address on an ephemeral port, which forces the
          datagram out of that interface.

        YABE and CAS Explorer both work this way.  Every socket is also read
        from, so a device that answers the ephemeral source port directly is
        still heard.
        """
        self.socks = []
        self.bind_fallback = False

        receiver = self._bind_receiver(port)
        if receiver:
            self.socks.append(receiver)

        adapters = netinfo.list_adapters()
        if local_ip:
            chosen = [a for a in adapters if a.get("ip") == local_ip]
            if chosen:
                adapters = chosen
            else:
                # The saved adapter address no longer exists -- the machine was
                # moved to another network, or the setting came from a previous
                # site.  A synthetic entry here would have no broadcast address
                # and no route, leaving the scan with a single limited
                # broadcast out of the wrong NIC.  Use every real adapter
                # instead; discovery matters more than honouring a stale
                # preference.
                self.local_ip = ""
        # Every adapter with an address gets a sender.  Do NOT filter on "up":
        # psutil reports adapters as down on Windows Server while they are
        # passing traffic, and dropping them leaves the scan with only a
        # limited broadcast out of the default-route NIC -- which on a server is
        # usually the management port, not the BACnet VLAN.  A bind to an
        # adapter that really is down simply fails and is skipped by
        # _bind_sender.
        adapters = [a for a in adapters
                    if not a.get("loopback") and a.get("ip")]

        for adapter in adapters:
            entry = self._bind_sender(adapter)
            if entry:
                self.socks.append(entry)

        # A socket bound to a LAN address cannot send to 127.0.0.1 on Windows:
        # the loopback route rejects a source address that does not belong to
        # it, and the datagram is dropped.  The demo network and any explicit
        # 127.x target therefore need their own sender bound to loopback.
        loop = self._bind_sender({"ip": "127.0.0.1", "broadcast": None,
                                  "name": "loopback"})
        if loop:
            loop["loopback"] = True
            self.socks.append(loop)

        if not self.socks:                        # never leave ourselves socketless
            fallback = self._bind_receiver(0)
            if fallback:
                self.socks.append(fallback)

        log.info("discovery sockets: %s",
                 ", ".join(f"{e['role']}:{e['ip'] or '0.0.0.0'}:{e['port']}"
                           f"{'/' + e['broadcast'] if e.get('broadcast') else ''}"
                           for e in self.socks))
        self.sock = self.socks[0]["sock"]
        self.local_port = self.socks[0]["port"]
        self.local_ports = [entry["port"] for entry in self.socks]

    def _bind_receiver(self, port: int):
        """Wildcard socket that actually receives broadcast I-Am replies."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Deliberately NO SO_REUSEADDR.  On UDP it does not mean "recover from
        # TIME_WAIT" the way it does for TCP -- it means "let a second process
        # bind a port that is already in use", after which the kernel hands the
        # incoming datagrams to one socket or the other at random.  Two BACnet
        # tools on one laptop would then each see half the replies, or none, and
        # both would look broken.  A clean EADDRINUSE is far more useful: we fall
        # back to an ephemeral port and tell the operator why discovery is quiet.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        _grow_receive_buffer(sock)
        bound = port
        # A previous receiver can take a moment to disappear after close() (its
        # reader thread has to leave recvfrom() first).  Retry briefly before
        # concluding that another application owns the port -- otherwise a
        # routine adapter switch silently downgrades to an ephemeral port.
        for attempt in range(6):
            try:
                sock.bind(("0.0.0.0", port))
                bound = port
                break
            except OSError:
                if attempt < 5:
                    time.sleep(0.05)
                    continue
                # Still held: another BACnet application owns 47808.  That is
                # normal on the machine that hosts the BMS server, so fall back
                # to an ephemeral port rather than failing to start.
                try:
                    sock.bind(("0.0.0.0", 0))
                    bound = sock.getsockname()[1]
                    self.bind_fallback = True
                except OSError:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    return None
        sock.settimeout(0.25)
        return {"sock": sock, "ip": "", "port": bound, "broadcast": None,
                "name": "all", "role": "recv"}

    def _bind_sender(self, adapter: dict):
        """Per-adapter socket used only for sending, so egress is predictable."""
        ip = adapter.get("ip") or ""
        if not ip:
            return None
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        # A device answers a Who-Is to the port it came from, so the senders
        # take I-Am bursts too.
        _grow_receive_buffer(sock)
        try:
            sock.bind((ip, 0))
        except OSError:
            try:
                sock.close()
            except OSError:
                pass
            return None
        sock.settimeout(0.25)
        return {"sock": sock, "ip": ip, "port": sock.getsockname()[1],
                "broadcast": adapter.get("broadcast"),
                "netmask": adapter.get("netmask"),
                "name": adapter.get("name") or ip, "role": "send"}

    def reclaim_port(self) -> bool:
        """Take the well-known port back once whoever held it has let go.

        While another program owns 47808, bacpro listens on an ephemeral port
        and cannot hear an I-Am that a controller *broadcasts* -- which many
        do -- so a scan can miss controllers.  This is called periodically; as
        soon as the port is free the receiver moves onto it without a restart.
        The ephemeral socket is kept open (as an auxiliary receiver) so that
        replies to requests already in flight from it still arrive.
        (Ported from claude/vigilant-pasteur-20dy6u, 041569a.)
        """
        if not getattr(self, "bind_fallback", False) or not self._running:
            return False
        with self._sock_lock:
            if not self.bind_fallback:
                return False
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                sock.bind(("0.0.0.0", self.port))
            except OSError:
                try:
                    sock.close()
                except OSError:
                    pass
                return False
            _grow_receive_buffer(sock)
            sock.settimeout(0.25)
            for entry in self.socks:
                if entry.get("role") == "recv":
                    entry["role"] = "aux"
            entry = {"sock": sock, "ip": "", "port": self.port, "broadcast": None,
                     "name": "all", "role": "recv"}
            self.socks.insert(0, entry)
            self.sock = sock
            self.local_port = self.port
            self.local_ports = [e["port"] for e in self.socks]
            self.bind_fallback = False
            thread = threading.Thread(target=self._recv_loop, args=(sock,),
                                      daemon=True)
            thread.start()
            self._threads.append(thread)
        log.info("took UDP %s back; broadcast I-Am is heard again", self.port)
        return True

    def use_adapter(self, local_ip: str) -> int:
        """Send from the adapter at *local_ip*, or from every adapter ("").

        Called before each scan, so it also brings the sending sockets up to
        date with the PC's adapters: a USB network adapter plugged in, or an
        address changed, after bacpro started had no socket of its own, and
        a scan of "all adapters" never went out on it.
        """
        local_ip = local_ip or ""
        adapters = netinfo.list_adapters()
        if local_ip and not any(a.get("ip") == local_ip for a in adapters):
            local_ip = ""           # from another site: see _open_sockets
        if local_ip != self.local_ip:
            return self.set_local_ip(local_ip)
        if not local_ip:
            self._sync_senders(adapters)
        return self.local_port

    def _sync_senders(self, adapters: list) -> None:
        """Open a sender for each new adapter address and close the senders of
        addresses the PC no longer has.  The receiver, and every sender whose
        address is unchanged, stay open: requests in flight are not disturbed.
        """
        wanted = {a["ip"]: a for a in adapters if a.get("ip") and not a.get("loopback")}
        if not wanted:
            return                  # nothing was listed: keep what works
        with self._sock_lock:
            if not self._running:
                return
            current = {e["ip"]: e for e in self.socks
                       if e.get("role") == "send" and not e.get("loopback")}
            gone = [e for ip, e in current.items() if ip not in wanted]
            for ip, entry in current.items():
                if ip in wanted:    # same address, perhaps another mask now
                    entry["netmask"] = wanted[ip].get("netmask")
                    entry["broadcast"] = wanted[ip].get("broadcast")
            added = [entry for entry in (self._bind_sender(a) for ip, a in wanted.items()
                                         if ip not in current) if entry]
            if not gone and not added:
                return
            # A new list, not an edit: other threads are walking the old one.
            self.socks = [e for e in self.socks if e not in gone] + added
            self.local_ports = [e["port"] for e in self.socks]
            self._source_ips = {}   # the routing table has changed too
            self._threads = [t for t in self._threads if t.is_alive()]
            for entry in added:
                thread = threading.Thread(target=self._recv_loop, args=(entry["sock"],),
                                          daemon=True)
                thread.start()
                self._threads.append(thread)
            for entry in gone:
                self._release(entry["sock"])
        log.info("network adapters changed: now sending from %s, no longer from %s",
                 [e["ip"] for e in added], [e["ip"] for e in gone])

    def set_local_ip(self, local_ip: str) -> int:
        """Re-bind to a different adapter (or back to all of them)."""
        local_ip = local_ip or ""
        if local_ip == self.local_ip:
            return self.local_port
        return self._rebind_moving_foreign(lambda: self._rebind(local_ip))

    def set_port(self, port: int) -> int:
        """Move to another BACnet/IP UDP port (the "BACnet/IP UDP port" setting).

        The receiver re-binds to the new port, Who-Is broadcasts go to it, and
        an address given without a port means that port.  Devices already
        found keep the address and port they answered from: a request to one
        of them goes exactly where it went before.
        """
        port = int(port)
        if not 1 <= port <= 65535:
            raise ValueError(f"port {port} is out of range")
        if port == self.port and port == self.bacnet_port:
            return self.local_port

        def change():
            self.port = port
            self.bacnet_port = port
            return self._rebind(self.local_ip)
        return self._rebind_moving_foreign(change)

    def _rebind_moving_foreign(self, change) -> int:
        """Run *change* (which closes and re-opens every socket) and move a
        foreign-device registration with it.

        BVLC requests leave from a sender on an ephemeral port, and that port
        is the address in the BBMD's Foreign Device Table.  A re-bind closes
        it, so the entry would point at a dead port until the next renewal,
        half a TTL later, and the BBMD's forwarded broadcasts would be lost
        in between.  The entry is deleted while the old socket still exists,
        and bacpro registers again from the new one.
        """
        foreign = getattr(self, "_foreign", None)
        if foreign:
            bbmd, ttl = tuple(foreign["bbmd"]), int(foreign["ttl"])
            self.stop_foreign_registration(unregister=True)
        with self._sock_lock:
            local = change()
        if foreign:
            try:
                result = self.start_foreign_registration(bbmd, ttl)
            except Exception as exc:  # noqa: BLE001 - reported, never fatal
                result = {"ok": False, "message": str(exc) or type(exc).__name__}
            if not result.get("ok"):
                log.warning("could not register with BBMD %s:%s again after the "
                            "sockets changed: %s", bbmd[0], bbmd[1],
                            result.get("message"))
        return local

    def _rebind(self, local_ip: str) -> int:
        old = list(self.socks)
        old_threads = list(self._threads)
        # Release before re-binding: the receiver owns 47808, and a new
        # receiver cannot claim it while the old socket is still open.  Doing
        # this the other way round makes every adapter switch fall back to an
        # ephemeral port, which silently loses broadcast I-Am.
        for entry in old:
            self._release(entry["sock"])
        # ...and wait for the readers to notice.  A thread parked in recvfrom()
        # keeps the file description alive, so the port stays bound until that
        # call returns; binding the new receiver before then is what makes an
        # adapter switch intermittently land on an ephemeral port.
        for thread in old_threads:
            thread.join(timeout=1.0)
        self.local_ip = local_ip
        self._open_sockets(local_ip, self.port)
        self._threads = []
        for entry in self.socks:
            thread = threading.Thread(target=self._recv_loop, args=(entry["sock"],),
                                      daemon=True)
            thread.start()
            self._threads.append(thread)
        return self.local_port

    @staticmethod
    def _release(sock) -> None:
        """Fully release a socket that a background thread may be blocked on.

        close() alone is not enough on POSIX: a thread parked in recvfrom() holds
        a reference to the file description, so the descriptor is closed but the
        port stays bound until that call returns -- up to one poll timeout later.
        shutdown() wakes the blocked reader first, which lets the bind disappear
        immediately.  Without this a re-bind to the same port intermittently
        fails with EADDRINUSE.
        """
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def close(self):
        # Stop the foreign-device renewal first: left running it wakes every
        # half TTL and sends from a closed socket for the life of the process
        # (friendly-bohr bb27292).
        self.stop_foreign_registration(unregister=False)
        self._running = False
        for entry in list(getattr(self, "socks", [])):
            self._release(entry["sock"])
        for thread in list(getattr(self, "_threads", [])):
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.0)

    # ------------------------------------------------------------------
    # Frame helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _bvlc(function: int, payload: bytes) -> bytes:
        return bytes([BVLC_TYPE, function]) + struct.pack(">H", len(payload) + 4) + payload

    @staticmethod
    def _npdu(apdu: bytes, expecting_reply: bool = False,
              dnet: Optional[int] = None, dadr: Optional[bytes] = None,
              snet: Optional[int] = None, sadr: Optional[bytes] = None,
              hop: int = 255) -> bytes:
        """Wrap an APDU in an NPDU, optionally addressed across a router.

        A BACnet router forwards a broadcast from a device on a downstream
        network and stamps the NPCI with that device's source network and MAC.
        The reply must carry the same information as a *destination* specifier,
        otherwise the router has no idea where to send it and drops it without
        an error -- which the console sees as a timeout.
        """
        control = 0x04 if expecting_reply else 0x00
        body = b""
        # A *zero-length* DADR is meaningful, not absent: DLEN 0 with a DNET is
        # how BACnet says "broadcast on that network" (DNET 0xFFFF = the global
        # broadcast, any other value = a remote broadcast onto that network).
        # That is the only form a router forwards downstream, so it is the only
        # way to find a controller sitting on an ARCNET or MS/TP segment behind
        # a router.  Testing ``dadr`` for truthiness instead of ``is not None``
        # silently dropped the destination specifier and turned a routed
        # broadcast into a local one.
        if dnet is not None and dadr is not None:
            control |= 0x20
            body += struct.pack(">HB", int(dnet) & 0xFFFF, len(dadr))
            body += bytes(dadr) + bytes([hop & 0xFF])
        if snet is not None and sadr:
            control |= 0x08
            body += struct.pack(">HB", int(snet) & 0xFFFF, len(sadr))
            body += bytes(sadr)
        return bytes([0x01, control]) + body + apdu

    @staticmethod
    def _parse_npdu_full(npdu: bytes):
        """Return the APDU plus whatever routing information the NPCI carries."""
        if len(npdu) < 2 or npdu[0] != 0x01:      # NPDU version
            return None
        offset = 1
        control = npdu[offset]
        offset += 1
        info = {"dnet": None, "dadr": None, "snet": None, "sadr": None,
                "hop": None, "apdu": None}
        if control & 0x20:                        # destination specifier
            if offset + 3 > len(npdu):
                return None
            info["dnet"] = struct.unpack(">H", npdu[offset:offset + 2])[0]
            dlen = npdu[offset + 2]
            offset += 3
            if offset + dlen + 1 > len(npdu):
                return None
            info["dadr"] = npdu[offset:offset + dlen]
            offset += dlen
            info["hop"] = npdu[offset]
            offset += 1
        if control & 0x08:                        # source specifier
            if offset + 3 > len(npdu):
                return None
            info["snet"] = struct.unpack(">H", npdu[offset:offset + 2])[0]
            slen = npdu[offset + 2]
            offset += 3
            if offset + slen > len(npdu):
                return None
            info["sadr"] = npdu[offset:offset + slen]
            offset += slen
        if control & 0x80:                        # network-layer message
            return None
        if offset >= len(npdu):
            return None
        info["apdu"] = npdu[offset:]
        return info

    @staticmethod
    def _parse_npdu(npdu: bytes):
        """Return APDU bytes or None if the NPDU carries no APDU."""
        info = BacnetClient._parse_npdu_full(npdu)
        return info["apdu"] if info else None

    # ------------------------------------------------------------------
    # Receive loop
    # ------------------------------------------------------------------
    def _recv_loop(self, sock=None):
        while self._running:
            sock = sock or self.sock
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                # A re-bind closed this socket; its replacement has a reader of
                # its own.  Retrying a closed socket kept this thread alive for
                # the life of the process, waking 50 times a second, and made
                # the re-bind wait a full second for it.
                if not self._running or sock.fileno() == -1:
                    break
                time.sleep(0.02)
                continue
            try:
                # The local port matters: a device that filters on the source
                # address of the request only answers the socket it heard from,
                # so replies have to leave through the same one.
                try:
                    local_port = sock.getsockname()[1]
                except OSError:
                    local_port = None
                self._handle_frame(data, addr, local_port)
            except Exception:
                # A malformed frame must never kill discovery.
                continue

    def _handle_frame(self, data: bytes, addr, local_port=None):
        if len(data) < 4 or data[0] != BVLC_TYPE:
            return
        self.rx_frames += 1
        function = data[1]
        length = struct.unpack(">H", data[2:4])[0]
        payload = data[4:4 + max(0, length - 4)]

        if function == BVLC_FORWARDED_NPDU:
            # A BBMD relays a broadcast on behalf of a remote device: the
            # first six octets are the original source IP and port.
            if len(payload) < 6:
                return
            origin = (socket.inet_ntoa(payload[0:4]),
                      struct.unpack(">H", payload[4:6])[0])
            # A BBMD relayed this broadcast for a device on its network.  The
            # origin is the device's own address and requests go there: a
            # BBMD relays broadcasts, not unicasts, and a request sent to it
            # reaches the BBMD's own device (DEFECTS.md D-20).  The BBMD is
            # kept as ``via`` for a device behind a router, whose requests
            # always carry DNET/DADR.
            self._process_npdu(payload[6:], origin, via=addr,
                               local_port=local_port)
            return

        if function in (BVLC_RESULT, BVLC_READ_BDT_ACK, BVLC_READ_FDT_ACK):
            try:
                self._bvlc_inbox.put_nowait((function, payload, addr))
            except queue.Full:
                pass
            return

        if function in (BVLC_UNICAST, BVLC_BROADCAST, BVLC_DISTRIBUTE_BROADCAST):
            self._process_npdu(payload, addr, local_port=local_port)

    def _process_npdu(self, npdu: bytes, addr, via=None, local_port=None):
        info = self._parse_npdu_full(npdu)
        if not info:
            return
        apdu = info["apdu"]
        if not apdu:
            return
        pdu_type = apdu[0] & 0xF0
        if not (pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x08):
            self.rx_other += 1

        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x00:
            self._handle_iam(apdu, addr, info, via, local_port)
            return

        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == UNCONFIRMED_COV:
            listener = self.cov_listener
            if listener is not None:
                listener(addr, parse_cov_notification(apdu[2:]))
            return

        if pdu_type == 0x30 and (apdu[0] & 0x08):
            # Segmented ComplexACK (clause 20.1.5): sequence number and proposed  [clause not verified]
            # window size sit between the invoke ID and the service-ACK choice,
            # and the service data arrives over several APDUs.
            self._handle_segment(apdu, addr, info)
            return

        if pdu_type in (0x20, 0x30, 0x50, 0x60, 0x70) and len(apdu) >= 2:
            invoke = apdu[1]
            with self._pending_lock:
                slot = self._pending.get(invoke)
            if slot is None:
                return
            if not self._reply_matches(slot, addr, info, apdu):
                return
            if pdu_type == 0x20:  # SimpleACK (WriteProperty success)
                slot["value"] = {"ok": True}
            elif pdu_type == 0x30:
                try:
                    if len(apdu) >= 3 and apdu[2] == RPM_SERVICE:
                        slot["value"] = {"rpm": parse_rpm_ack(apdu[3:])}
                    else:
                        slot["value"] = parse_complex_ack(apdu)
                except Exception as exc:  # noqa: BLE001
                    slot["error"] = BacnetError(f"Malformed ComplexACK: {exc}")
            elif pdu_type == 0x50:
                slot["error"] = self._parse_error(apdu)
            elif pdu_type == 0x60:
                # Reject-PDU (clause 20.1.5): type, original invoke ID, reason.  [clause not verified]
                # Keeping the reason in the message lets the caller tell a
                # definitive "I do not implement this service" (reason 9) from
                # a recoverable "that request was too big" (reason 7).  It is
                # the *third* octet; reading the second one took the invoke ID
                # for the reason, so the two were told apart at random.
                slot["error"] = apdu_failure(apdu)
            else:
                # Abort-PDU (clause 20.1.9): type|server, invoke ID, reason.  [clause not verified]
                slot["error"] = apdu_failure(apdu)
            slot["event"].set()

    @staticmethod
    def _reply_matches(slot: dict, addr, info, apdu: bytes) -> bool:
        """Is this APDU the answer to the request held in *slot*?

        A transaction is identified by the peer *and* the invoke ID (ASHRAE
        135 5.4, clause not verified), not by the invoke ID alone.  Invoke IDs wrap every 255
        requests, and a parallel point load wraps them in seconds, so a late
        reply from device A for an ID that has since been reused for device B
        was accepted as B's value.  The reply must come from the address the
        request went to, carry the routed device's SNET/SADR when the request
        carried DNET/DADR, and (for an ACK or Error) name the same service.
        """
        if slot.get("reserved"):
            return False                       # an ID chosen, not yet sent
        dest = slot.get("dest")
        if dest is None:
            return True                        # a hand-built slot (tests)
        kwargs = slot.get("kwargs") or {}
        if kwargs.get("dnet") is not None:
            if info is None or info.get("snet") != kwargs["dnet"]:
                return False
            if bytes(info.get("sadr") or b"") != bytes(kwargs.get("dadr") or b""):
                return False
        else:
            try:
                if (str(addr[0]), int(addr[1])) != (str(dest[0]), int(dest[1])):
                    return False
            except (TypeError, ValueError, IndexError):
                return False
        pdu_type = apdu[0] & 0xF0 if apdu else 0
        service = slot.get("service")
        if service is not None and pdu_type in (0x20, 0x30, 0x50):
            at = 4 if (pdu_type == 0x30 and apdu[0] & 0x08) else 2
            if len(apdu) > at and apdu[at] != service:
                return False
        return True

    def _handle_segment(self, apdu: bytes, addr, info=None):
        """Receive one segment of a segmented ComplexACK (ASHRAE 135 5.4.4,
        clause not verified).

        Header (clause 20.1.5): type|SEG|MOR, invoke ID, sequence number,  [clause not verified]
        proposed window size, service-ACK choice -- the service choice is
        repeated in *every* segment and is not part of the service data.  The
        last segment is the one with MOR (more-follows) clear.

        Windowing follows the requesting-user state machine: the first segment
        is acknowledged at once with the actual window size, later segments
        are acknowledged at the end of each window and on the last one, and a
        segment out of order is discarded with a negative SegmentACK naming
        the last one received in order.  Every SegmentACK goes back exactly the
        way the request went -- same socket, same destination, same DNET/DADR
        -- or a router cannot deliver it and the server gives up.
        """
        if len(apdu) < 5:
            return
        more = bool(apdu[0] & 0x04)
        invoke, seq, proposed, service = apdu[1], apdu[2], apdu[3], apdu[4]
        payload = apdu[5:]
        with self._pending_lock:
            slot = self._pending.get(invoke)
            if slot is None or not self._reply_matches(slot, addr, info, apdu):
                return
            buf = slot.get("segments")
            if buf is None:
                if seq != 0:
                    return                    # not the start of a response
                window = max(1, min(proposed or 1, SEGMENT_WINDOW))
                buf = slot["segments"] = {"next": 0, "data": bytearray(),
                                          "count": 0, "window": window,
                                          "start": 0, "service": service}
            slot["last_rx"] = time.monotonic()
            expected = buf["next"]
            if seq != expected:
                last = (expected - 1) & 0xFF
                buf["start"] = last
                ack = (invoke, last, buf["window"], True)
                complete = False
            else:
                buf["data"] += payload
                buf["next"] = (seq + 1) & 0xFF
                buf["count"] += 1
                complete = not more
                if buf["count"] == 1 or complete or \
                        ((seq - buf["start"]) & 0xFF) >= buf["window"]:
                    buf["start"] = seq
                    ack = (invoke, seq, buf["window"], False)
                else:
                    ack = None
                if buf["count"] > MAX_SEGMENTS_ACCEPTED:
                    slot["error"] = BacnetError(
                        "Segmented reply exceeded the segments this client accepts")
                    slot["event"].set()
                    return
        if ack:
            self._send_segment_ack(slot, *ack)
        if not complete:
            return
        data = bytes(buf["data"])
        try:
            if buf["service"] == RPM_SERVICE:
                slot["value"] = {"rpm": parse_rpm_ack(data)}
            else:
                slot["value"] = parse_complex_ack(
                    bytes([0x30, invoke, buf["service"]]) + data)
        except Exception as exc:  # noqa: BLE001
            slot["error"] = BacnetError(f"Malformed segmented ComplexACK: {exc}")
        slot["event"].set()

    def _send_segment_ack(self, slot: dict, invoke: int, seq: int, window: int,
                          nak: bool = False):
        """SegmentACK-PDU (clause 20.1.6), sent the way the request went.  [clause not verified]"""
        # PDU type 4, negative-ACK bit, server bit clear (we are the client).
        ack = bytes([0x40 | (0x02 if nak else 0x00), invoke & 0xFF,
                     seq & 0xFF, window & 0xFF])
        kwargs = slot.get("kwargs") or {}
        sock = slot.get("sock") or self.sock
        dest = slot.get("dest")
        if dest is None:
            return
        npdu = self._npdu(ack, dnet=kwargs.get("dnet"), dadr=kwargs.get("dadr"),
                          hop=kwargs.get("hop", 255))
        try:
            sock.sendto(self._bvlc(BVLC_UNICAST, npdu), tuple(dest))
        except OSError:
            pass

    def iams(self) -> list[dict]:
        """Snapshot of the I-Am records seen since the last Who-Is."""
        with self._iam_lock:
            return list(self._iams)

    def _handle_iam(self, apdu: bytes, addr, info=None, via=None,
                    local_port=None):
        parsed = parse_iam(apdu)
        if not parsed:
            return
        instance, max_apdu, segmentation, vendor = parsed
        record = {
            "device_instance": instance,
            "max_apdu": max_apdu,
            "segmentation": segmentation,
            "vendor_id": vendor,
            "address": addr[0],
            "port": addr[1],
        }
        if info:
            if info.get("snet") is not None:
                record["snet"] = info["snet"]
                record["sadr"] = info.get("sadr")
            if info.get("dnet") is not None:
                record["dnet"] = info["dnet"]
                record["dadr"] = info.get("dadr")
        if via:
            record["via"] = tuple(via)
        with self._iam_lock:
            self._iams.append(record)
        route_info = dict(info or {})
        route_info["device_instance"] = instance
        self._learn_route(addr, route_info, via, local_port)

    # ------------------------------------------------------------------
    # Routing: how to actually reach a device that answered Who-Is
    # ------------------------------------------------------------------
    def _learn_route(self, addr, info, via=None, local_port=None) -> None:
        """Remember what the I-Am told us about reaching this device.

        Three facts matter and all three are routinely thrown away by simple
        discovery tools, which is why they then cannot read the device they
        just found:

        ``snet``/``sadr``
            The I-Am came from a BACnet router on behalf of a device on a
            downstream network.  The IP we heard it from is the *router*.  A
            unicast reply must carry DNET/SADR or the router drops it.
        ``via``
            A BBMD relayed the broadcast (BVLC-Forwarded-NPDU).  Requests go
            to the device's originating address, never to the BBMD, whose own
            device would answer them (DEFECTS.md D-20).  For a device behind a
            router the BBMD is tried too, always with DNET/DADR.
        ``local_port``
            Which of our sockets heard it.  A device that filters on the source
            address of the request only answers that socket.
        """
        inst = info.get("device_instance")
        key = (addr[0], int(addr[1]), int(inst) if inst is not None else None)
        entry = {"snet": info.get("snet"), "sadr": info.get("sadr"),
                 "via": tuple(via) if via else None,
                 "local_port": local_port, "seen": time.monotonic()}
        with self._route_lock:
            previous = self._routes.get(key) or self._routes.get(key[:2])
            if previous and previous.get("local_port") and not local_port:
                entry["local_port"] = previous["local_port"]
            # A fresh I-Am updates how to reach the device, but the rung that
            # last carried a confirmed request is still the best guess until it
            # stops answering.
            if previous and previous.get("winner"):
                entry["winner"] = previous["winner"]
            self._routes[key] = entry

    def _route_key(self, address, device=None):
        """Key a route by device instance when we know it, else by address.

        An address is not a device.  Every controller on an ARCNET or MS/TP
        segment behind one router answers from the *router's* IP, so keying the
        learned route on (host, port) alone leaves one entry shared by all of
        them: the last I-Am wins and every read is then addressed to the wrong
        MAC.  The device instance is the only stable identity here.

        "No device named" is its own key (None), never instance 0: device 0
        is a real device, and sharing its key sent a request that named no
        device -- the router's own device -- to controller 0 behind it.
        """
        try:
            base = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return None
        try:
            inst = int(device) if device is not None else None
        except (TypeError, ValueError):
            inst = None
        return base + (inst,)

    def _routes_for_address(self, address):
        """Every learned route that shares this (host, port), newest first."""
        try:
            base = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return []
        with self._route_lock:
            matches = [(key, entry) for key, entry in self._routes.items()
                       if key[:2] == base]
        matches.sort(key=lambda item: item[1].get("seen") or 0, reverse=True)
        return matches

    def route_for(self, address, device=None) -> dict:
        """The learned route for a device (or an address), or an empty dict.

        With a device instance this is exact and *only* exact: the route of a
        different controller is never returned.  Every controller behind one
        router answers from the router's IP, so "the newest route at this
        address" is some other controller -- borrowing it addressed reads, and
        writes, to the wrong one.  An unknown instance gets no route at all
        (``_transact`` proves who answers for it first).

        Without an instance the caller means "the device at this address":
        the device that answers locally (the router's own device behind a
        router), never one of the controllers it routes to.
        """
        key = self._route_key(address, device)
        if key is None:
            return {}
        with self._route_lock:
            entry = self._routes.get(key)
        if entry is not None:
            return dict(entry)
        if device is not None:
            return {}
        key = self._unqualified_key(address)
        if key is None:
            return {}
        with self._route_lock:
            entry = self._routes.get(key)
        return dict(entry) if entry else {}

    def _unqualified_key(self, address):
        """The route meant by a request that names no device instance.

        The device answering locally at the address if there is one; otherwise
        the only device known there.  With several candidates and none local
        there is no safe answer, so there is none.
        """
        matches = self._routes_for_address(address)
        local = [k for k, entry in matches if entry.get("snet") is None]
        if local:
            return local[0]
        if len(matches) == 1:
            return matches[0][0]
        return None

    def routes_devices(self, address) -> bool:
        """Is *address* a router: does any known device answer through it?"""
        return any(entry.get("snet") is not None
                   for _key, entry in self._routes_for_address(address))

    def has_route(self, address, device) -> bool:
        """Is it known how to reach this exact device (I-Am or proven reply)?"""
        if device is None:
            return False
        key = self._route_key(address, device)
        if key is None:
            return False
        with self._route_lock:
            return key in self._routes

    def is_routed(self, address, device) -> bool:
        """Is this device known to sit behind a BACnet router at *address*?"""
        if device is None:
            return False
        key = self._route_key(address, device)
        if key is None:
            return False
        with self._route_lock:
            entry = self._routes.get(key)
        return bool(entry and entry.get("snet") is not None and entry.get("sadr"))

    def _sender_for(self, host: str):
        """This adapter's own sending socket for *host*, or None.

        Loopback targets use the loopback sender; otherwise the adapter whose
        subnet contains the host, else the adapter the operating system itself
        would use to reach the host (its routing table decides, so a device on
        another subnet leaves from the adapter with the gateway).  None when no
        adapter fits; callers then use the shared receiver, whose source
        address the OS picks per datagram.

        "The first adapter" is not a safe guess: on a PC with a second,
        unconfigured NIC it is a 169.254 address nothing can reply to.
        """
        senders = [e for e in self.socks if e.get("role") == "send"]
        if not senders:
            return None
        if host.startswith("127."):
            loop = next((e for e in senders if e.get("loopback")), None)
            return loop["sock"] if loop else None
        real = [e for e in senders if not e.get("loopback")]
        try:
            target = ipaddress.ip_address(host)
            for entry in real:
                mask = entry.get("netmask")
                if entry.get("ip") and mask:
                    net = ipaddress.ip_network(f"{entry['ip']}/{mask}", strict=False)
                    if target in net:
                        return entry["sock"]
        except ValueError:
            pass
        source = self._os_source_ip(host)
        if source:
            match = next((e for e in real if e.get("ip") == source), None)
            if match:
                return match["sock"]
        return None

    def _other_senders(self, host: str, heard) -> list:
        """The adapters' sockets worth trying for *host* after the best ones.

        A reply comes back to the adapter the request left from, so an
        adapter on another network only makes a silent controller cost one
        more datagram per attempt.  Those are left out when it is certain:

        * *host* is on an adapter's own subnet: only the adapters on it;
        * an adapter's own socket heard the device (*heard*): none.

        Otherwise every adapter is tried.  The routing table's choice alone is
        not certain: with two default gateways it may name Wi-Fi for a
        controller only the BACnet adapter's gateway reaches.
        """
        real = [e for e in self.socks
                if e.get("role") == "send" and not e.get("loopback")]
        try:
            target = ipaddress.ip_address(host)
        except ValueError:
            return [e["sock"] for e in real]
        on_link = []
        for entry in real:
            if not (entry.get("ip") and entry.get("netmask")):
                continue
            try:
                net = ipaddress.ip_network(f"{entry['ip']}/{entry['netmask']}", strict=False)
            except ValueError:
                continue
            if target in net:
                on_link.append(entry["sock"])
        if on_link:
            return on_link
        if heard is not None and heard.get("role") == "send":
            return []
        return [e["sock"] for e in real]

    def _os_source_ip(self, host: str):
        """The local address the OS routing table picks for *host*, or None.

        Connecting a UDP socket sends nothing; it only resolves the route.
        Cached for a minute: a point load asks this for every request.
        """
        cache = getattr(self, "_source_ips", None)
        if cache is None:
            cache = self._source_ips = {}
        hit = cache.get(host)
        if hit and time.monotonic() - hit[1] < 60:
            return hit[0]
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect((host, self.bacnet_port))
            source = probe.getsockname()[0]
        except OSError:
            source = None
        finally:
            probe.close()
        cache[host] = (source, time.monotonic())
        return source

    def _send_plan(self, address, device=None, every_source: bool = False) -> tuple:
        """Ordered list of ``(socket, destination, npdu_kwargs)`` to try.

        One rule governs the whole ladder: **every rung reaches the same
        device.**  Only the *source* socket may change from rung to rung (this
        adapter's own socket, the one that heard the device, the well-known
        47808 receiver, then each adapter for a multi-homed host).  The
        destination never does:

        * A B/IP address is an IP address *and* a UDP port (Annex J.1).  The  [clause not verified]
          same host on 47808 is a different BACnet node, so a request for a
          device that answered from :47809 is never re-sent to :47808.
        * A BBMD relays broadcasts only (Annex J.4.5).  A plain unicast sent to  [clause not verified]
          a BBMD is processed by the BBMD itself, and a BBMD that is also a
          controller wrote its own object and reported success.  A relayed
          device is reached at its own B/IP address.
        * Behind a router the IP is the *router's*.  A request without
          DNET/DADR is answered by the router as itself, so a routed device is
          only ever addressed with its DNET/DADR (ASHRAE 135 6.2.2, clause not verified).  Network
          numbers are unique in the internetwork, so a routed request may go
          through the BBMD as well as the router: either way it lands on the
          one device that DNET/DADR names.

        Returns ``(plan, pinned)``.  ``pinned`` is true when the first rung is
        the route that last worked for this device, in which case the caller
        gives it the whole timeout instead of an equal share.

        ``every_source`` (Diagnose only) gives a routed device its routed rung
        from every source socket, so the operator can see which one the reply
        comes back to.
        """
        host = str(address[0])
        try:
            port = int(address[1])
        except (TypeError, IndexError, ValueError):
            port = self.bacnet_port
        route = self.route_for((host, port), device)
        plan: list[tuple] = []
        seen: set = set()

        def add(sock, dest, kwargs):
            if sock is None:
                return
            marker = (id(sock), dest, tuple(sorted(kwargs.items())))
            if marker in seen:
                return
            seen.add(marker)
            plan.append((sock, dest, kwargs))

        snet, sadr = route.get("snet"), route.get("sadr")
        via = route.get("via")
        routed = snet is not None and bool(sadr)
        routing = {"dnet": snet, "dadr": sadr} if routed else {}

        def same_device(dest, kwargs) -> bool:
            if routed:
                return (kwargs.get("dnet") == snet
                        and bytes(kwargs.get("dadr") or b"") == bytes(sadr))
            return tuple(dest) == (host, port) and kwargs.get("dnet") is None

        # A route that has already carried a confirmed request is worth
        # trusting: trying it first means a write costs one round trip instead
        # of walking the whole ladder.  It stays first only for a few minutes,
        # so a device that moves is re-learned rather than stuck.
        recv = next((e for e in self.socks if e.get("role") == "recv"), None)
        shared = recv["sock"] if (recv and self.shared_receiver) else None

        pinned = False
        winner = route.get("winner")
        if (winner and time.monotonic() - winner.get("at", 0) < 300
                and same_device(winner["dest"], winner.get("kwargs") or {})
                and (shared is None or winner.get("sock") is not shared)):
            add(winner.get("sock"), tuple(winner["dest"]), dict(winner["kwargs"]))
            pinned = bool(plan)

        # Source sockets, best first.  This adapter's own socket leads: its
        # address and port belong to bacpro alone, so the reply is certain to
        # reach us.  The shared 47808 receiver is not: on a PC that also runs
        # a BMS server (WebCTRL, Niagara, ...) the server binds <IP>:47808,
        # and Windows hands a unicast reply addressed there to the most
        # specific binding -- the server.  A controller then answered Who-Is
        # (a broadcast, which every listener receives) and "ignored" every
        # read.  After it: the socket that heard the device, the receiver
        # (some stacks only answer requests sourced from 47808), then the
        # other adapters that could reach it (_other_senders).
        #
        # While another program shares the port (``shared_receiver``) the
        # receiver is left out: its replies go to <IP>:47808, which Windows
        # delivers to the program bound to that address.  bacpro never sees
        # them, and that program gets a Complex-ACK under an invoke ID bacpro
        # chose -- one it may match to a request of its own.
        sources = [self._sender_for(host)]
        heard = None
        if route.get("local_port"):
            heard = next((e for e in self.socks
                          if e.get("port") == route["local_port"]), None)
            if heard:
                sources.append(heard["sock"])
        sources.append(recv["sock"] if recv else self.sock)
        sources.extend(self._other_senders(host, heard))
        unique = []
        for sock in sources:
            if sock is not None and all(sock is not u for u in unique):
                unique.append(sock)
        if shared is not None and any(sock is not shared for sock in unique):
            unique = [sock for sock in unique if sock is not shared]
        sources = unique
        base = sources[0] if sources else self.sock

        if routed:
            # One rung per path, from one socket.  A router answers the source
            # address of the request, so the reply comes back to it.  A second
            # rung (another socket, or the old hop-count-1 copy, which every
            # router treats like 255) only made a slow MS/TP or ARCNET
            # controller process every request twice: the first rung got half
            # the time, then the duplicate went out.
            # The BBMD rung is sent to the BBMD, so it leaves from the socket
            # that reaches the BBMD, not the one chosen for the device's own
            # address: on a multi-homed PC those are different adapters, and
            # Windows cannot send to a loopback BBMD from a LAN socket at all.
            via_base = self._sender_for(str(via[0])) if via else None
            for sock in (sources if every_source else [base]):
                if via:
                    # Relayed by a BBMD from a remote network: the BBMD side is
                    # the path that works across NAT; the router's own address
                    # second.
                    add(via_base if (via_base is not None and not every_source) else sock,
                        tuple(via), dict(routing))
                add(sock, (host, port), dict(routing))
            return plan, pinned

        for sock in sources:
            add(sock, (host, port), {})
        return plan, pinned

    def _record_attempt(self, address, strategy: str, ok: bool, ms: float) -> None:
        try:
            key = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return
        with self._route_lock:
            log = self._attempts.setdefault(key, [])
            log.append({"strategy": strategy, "ok": ok, "ms": round(ms, 1)})
            del log[:-12]

    def attempts_for(self, address) -> list:
        try:
            key = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return []
        with self._route_lock:
            return [dict(a) for a in self._attempts.get(key, [])]

    @staticmethod
    def _strategy_name(kwargs: dict) -> str:
        if kwargs.get("dnet") is not None:
            return "routed (DNET %s)" % kwargs["dnet"]
        return "direct unicast"

    # ------------------------------------------------------------------
    # Requests in flight
    #
    # How many confirmed requests may be outstanding on the network at once,
    # by the "Network load" setting (``pace``):
    #
    # * per plain device (one IP:port);
    # * per BACnet router: the router's own device and every controller
    #   behind it share its request buffers.  An ALC router has two; a third
    #   request is dropped without a reply, so a parallel scan used to lose
    #   whole controllers;
    # * per routed controller: an MS/TP or ARCNET controller answers one
    #   request at a time when the token reaches it.
    #
    # At Balanced the plain device's 4 is where it starts: it rises to 8 on a
    # controller that copes and returns to 4 on any strain (_Window).  Gentle,
    # Fast and everything behind a router keep these fixed limits.
    #
    # A routed controller that has just gone silent ("suspect") queues on a
    # router lane of its own, so dead VAVs cannot hold the router's slots
    # while the live ones wait (balanced and fast only: gentle is one request
    # at a time per router, full stop).
    # ------------------------------------------------------------------
    PACE_LIMITS = {
        #            plain device, router, routed controller
        "gentle":   (1, 1, 1),
        "balanced": (4, 2, 1),
        "fast":     (8, 4, 2),
    }
    # An MS/TP or ARCNET controller behind a router waits for the token
    # before it answers; on a busy trunk that is well over a second.  A
    # routed request is never given less than this, or a live controller is
    # reported silent.
    ROUTED_MIN_TIMEOUT = 2.5
    SUSPECT_SECONDS = 60.0
    # Longest a request waits for a free slot before it gives up (it is never
    # sent past the limit).
    QUEUE_SECONDS = 120.0

    def _limits(self) -> tuple:
        return self.PACE_LIMITS[self._pace()]

    def _pace(self) -> str:
        pace = getattr(self, "pace", "balanced")
        source = getattr(self, "pace_source", None)
        if source is not None:
            try:
                pace = source() or pace
            except Exception:  # noqa: BLE001 - a broken setting never unlimits
                pace = "balanced"
        return pace if pace in self.PACE_LIMITS else "balanced"

    def _window(self, address, routed: bool) -> Optional["_Window"]:
        """The adaptive limit for *address*; None where the limit is fixed."""
        if routed or self._pace() != "balanced" or self.routes_devices(address):
            return None
        try:
            key = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return None
        with self._gate_lock:
            return self._windows.setdefault(key, _Window())

    def _gate(self, key) -> "_Gate":
        with self._gate_lock:
            gate = self._gates.get(key)
            if gate is None:
                gate = self._gates[key] = _Gate()
            return gate

    @staticmethod
    def _device_key(address, route):
        try:
            base = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return None
        return base + (route.get("snet"), bytes(route.get("sadr") or b""))

    def _mark_suspect(self, address, route, suspect: bool) -> None:
        key = self._device_key(address, route)
        if key is None:
            return
        with self._gate_lock:
            if suspect:
                self._suspects[key] = time.monotonic() + self.SUSPECT_SECONDS
            else:
                self._suspects.pop(key, None)

    def _acquire_slots(self, address, route, routed: bool, label: str) -> list:
        """Take this request's slots, in a fixed order; return them held."""
        _plain, router, per_device = self._limits()
        try:
            base = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return []
        held = []
        deadline = time.monotonic() + self.QUEUE_SECONDS
        try:
            if routed:
                device_key = self._device_key(address, route)
                gate = self._gate(device_key)
                gate.acquire(per_device, deadline, label)
                held.append(gate)
                # Chosen only once this request is at the head of its
                # device's queue: a controller that timed out meanwhile has
                # become a suspect, and must not take a healthy slot.
                with self._gate_lock:
                    suspect = self._suspects.get(device_key, 0) > time.monotonic()
                if suspect and router > 1:
                    gate, limit = self._gate(base + ("suspect",)), 1
                else:
                    gate, limit = self._gate(base), router
            else:
                gate = self._gate(base)

                def limit():
                    # Asked again at each wake: the window can close, and the
                    # setting can change, while this request is queued.
                    window = self._window(address, False)
                    if window is not None:
                        return window.limit
                    plain, router, _ = self._limits()
                    return router if self.routes_devices(address) else plain
            gate.acquire(limit, deadline, label)
            held.append(gate)
        except BaseException:
            for gate in reversed(held):
                gate.release()
            raise
        return held

    @staticmethod
    def _locatable(exc: Exception) -> bool:
        """Could this failure mean "you asked the router, not the device"?"""
        if isinstance(exc, BacnetTimeout):
            return True
        return (isinstance(exc, BacnetError)
                and getattr(exc, "error_class", None) == 1
                and getattr(exc, "error_code", None) == 31)

    def locate(self, address, device: int, timeout: float = 2.0) -> bool:
        """Ask the host at *address* where device *device* lives.

        For a request aimed at an instance with no I-Am -- a controller opened
        from the saved inventory before any scan, for example.  If it sits
        behind a router at that address, a plain unicast is answered by the
        router's own device, so a Who-Is for exactly that instance goes both
        locally and as a global broadcast through the router (DNET 0xFFFF in
        a unicast to the router: only that router relays it), and the route
        is learned from the I-Am that comes back.
        """
        try:
            host, port, device = str(address[0]), int(address[1]), int(device)
        except (TypeError, IndexError, ValueError):
            return False
        key = (host, port, device)
        apdu = (bytes([0x10, 0x08]) + enc.ctx_uint(0, device)
                + enc.ctx_uint(1, device))
        frames = [self._bvlc(BVLC_UNICAST, self._npdu(apdu, dnet=0xFFFF, dadr=b"")),
                  self._bvlc(BVLC_UNICAST, self._npdu(apdu))]
        recv = next((e for e in self.socks if e.get("role") == "recv"), None)
        sockets = []
        for sock in (self._sender_for(host), recv["sock"] if recv else self.sock):
            if sock is not None and all(sock is not s for s in sockets):
                sockets.append(sock)
        started = time.monotonic()
        deadline = started + timeout
        next_send = started
        while time.monotonic() < deadline:
            if time.monotonic() >= next_send:
                for sock in sockets:
                    for frame in frames:
                        try:
                            sock.sendto(frame, (host, port))
                        except OSError:
                            pass
                next_send = time.monotonic() + max(0.5, timeout / 3.0)
            with self._route_lock:
                entry = self._routes.get(key)
            if entry and (entry.get("seen") or 0) >= started:
                return True
            time.sleep(0.03)
        return False

    def _identify(self, address, device: int, timeout: float) -> None:
        """Prove which controller answers for *device* before addressing it.

        A request for a controller bacpro has no I-Am for would otherwise go
        to the IP without DNET/DADR, and behind a router the router's own
        device answers it as itself -- a write to AO 1 of a VAV changed AO 1
        of the router.  A device only answers for its own Device object, so a
        read of that is safe to send anywhere and its answer proves who is at
        the far end.  Any other outcome means the controller is not there; a
        targeted Who-Is looks for it, and if that finds nothing the request is
        refused before anything is sent.
        """
        if self.routes_devices(address):
            # A known router, and this instance is not one of the devices
            # heard there (its own included).  Ask where it is; never send it
            # a request the router would answer as itself.
            if self.locate(address, device):
                return
            raise BacnetNotLocated(
                f"Device {device} has not been located at {address[0]}:"
                f"{address[1]}, which routes to other controllers, and a "
                "Who-Is for it found nothing. bacpro will not send a request "
                "it cannot address to the right controller, so nothing was "
                "sent. Scan for this device, then try again.")

        def build(invoke):
            return (confirmed_header(invoke, 0x0C) + enc.ctx_objid(0, 8, device)
                    + enc.ctx_uint(1, PROP_OBJECT_NAME))
        try:
            self._transact(build, address, timeout, 0,
                           f"ReadProperty 8:{device} property 77",
                           device=device, identity_only=True)
            return
        except BacnetError as exc:
            if self.has_route(address, device):
                return              # located on the way (an I-Am came back)
            cause = exc
        message = (
            f"Device {device} has not been located at {address[0]}:{address[1]}: "
            f"it did not answer for its own Device object there ({cause}), and "
            "a Who-Is for it found nothing. bacpro will not send a request it "
            "cannot address to the right controller, so nothing was sent. Scan "
            "for this device, then try again.")
        if isinstance(cause, BacnetTimeout):
            raise BacnetTimeout(message)        # silent: it may be offline
        raise BacnetNotLocated(message)

    def _transact(self, build_apdu, address, timeout: float, retries: int,
                  label: str, segment_parser=None, device=None,
                  write: bool = False, identity_only: bool = False,
                  _located: bool = False):
        """One confirmed request to *device* at *address*, safely addressed.

        ``identity_only`` marks a request that touches only the Device object
        of ``device`` itself: any other device answers it with an error, so
        it may be sent before the route is known.  Every other request for a
        known instance waits until bacpro knows how to reach that exact
        controller (``_identify``).  Then the request takes its slots (see
        PACE_LIMITS) and goes out (``_transact_once``).
        """
        if device is not None and not self.has_route(address, device):
            if not identity_only:
                self._identify(address, device, timeout)
            elif not _located and self.routes_devices(address):
                # Even a Device-object read is answered by the router's own
                # device with an error; look for the controller first.
                self.locate(address, device)
        route = self.route_for(address, device)
        routed = route.get("snet") is not None and bool(route.get("sadr"))
        if routed:
            timeout = max(float(timeout), self.ROUTED_MIN_TIMEOUT)
        held = self._acquire_slots(address, route, routed, label)
        window = self._window(address, routed)
        try:
            result = self._transact_once(build_apdu, address, timeout, retries,
                                         label, device=device, write=write)
            if window is not None and held and self._round_trip.clean:
                window.clean(self._round_trip.seconds, held[-1].busy >= window.limit)
            if routed:
                self._mark_suspect(address, route, False)
            return result
        except BacnetError as exc:
            if window is not None and exc.overloaded:
                window.strain()
            if routed:
                # Any answer (even an Error) proves the controller is alive.
                self._mark_suspect(address, route, isinstance(exc, BacnetTimeout))
            if (not identity_only or _located or device is None or write
                    or self.has_route(address, device)
                    or not self._locatable(exc)):
                raise
            for gate in reversed(held):
                gate.release()
            held = []
            # No I-Am for this instance, and the address did not answer for
            # it as itself.  Find out whether it is behind a router there and
            # if so ask once more, addressed with the route just learned.
            if not self.locate(address, device):
                raise
            return self._transact(build_apdu, address, timeout, retries, label,
                                  device=device, identity_only=True,
                                  _located=True)
        finally:
            for gate in reversed(held):
                gate.release()

    def _transact_once(self, build_apdu, address, timeout: float, retries: int,
                       label: str, device=None, write: bool = False):
        """Send a confirmed request, walking the route ladder until one answers.

        Returns the slot value: ``{"ok": True}`` for a SimpleACK, the parsed
        ComplexACK, or ``{"rpm": [...]}`` for ReadPropertyMultiple.  Raises the
        device's Error/Reject/Abort, or a timeout once every rung is spent.

        Any answer from the device ends the transaction (ASHRAE 135 5.4, clause not verified: one
        request, one transaction).  Every rung reaches the same device (see
        ``_send_plan``), so an Error-PDU on one rung is the device's verdict on
        all of them; walking on re-sent a refused write once per rung and made
        every unknown-property cost a round trip per rung.

        ``write`` marks a request with side effects.  Once a route has carried
        a confirmed request it is the only one used, with the whole timeout,
        so a slow device is waited for rather than written to again from a
        second socket.  (``segment_parser`` is accepted for compatibility;
        segmented replies are reassembled by service choice.)
        """
        last_error: Optional[Exception] = None
        self._round_trip.seconds = None
        self._round_trip.clean = False
        plan, pinned = self._send_plan(address, device)
        if not plan:
            plan = [(self.sock, tuple(address), {})]
            pinned = False
        if write:
            # A write goes out exactly once, on one rung: the pinned route
            # when there is one (write_property proves one first), never a
            # second socket on the strength of a slow reply.
            plan = plan[:1]

        # Every request of this transaction -- each rung and each retry --
        # stays registered until the transaction ends, and they all share one
        # event.  A late reply to an earlier attempt is as good as any other:
        # on an MS/TP trunk it is the normal case, and dropping it meant the
        # read waited out a whole retry for an answer it already had.
        answered = threading.Event()
        outstanding: list[tuple] = []        # (invoke, slot, rung, strategy, started)

        def settled():
            return next((o for o in outstanding
                         if o[1]["value"] is not None
                         or o[1]["error"] is not None), None)

        attempts_left = max(0, retries) + 1
        carry = False
        try:
            while attempts_left > 0:
                attempts_left -= 1
                # The ladder must not multiply the timeout.  A silent device with
                # four candidate routes has to cost the same wall-clock as one with
                # a single route, or a scan of 500 devices becomes unusable.  Each
                # rung gets an equal share of what is left, with a floor so a rung
                # is never so short that a slow-but-alive device is written off.
                # The exception is a pinned rung: it has already answered, so it
                # gets the whole timeout and only falls back to the ladder if it
                # goes quiet.
                #
                # Every rung reaches the same device, so a rung whose share ran out
                # keeps listening: its late reply is as good as any other, and a
                # device that takes 1.2 s of a 2 s timeout is not written off just
                # because its first rung was only given 1 s.
                #
                # A pinned rung that went quiet does not start the clock again:
                # the ladder walked after it shares the same deadline.  It used
                # to get a fresh full timeout, so a read asked to take 1.5 s
                # took 3.0 s, and every budget above (the scan's device
                # summary, a poll) ran out on a device that was answering.
                if not carry:
                    deadline = time.monotonic() + timeout
                first = len(outstanding)
                winner = None
                requeue = False
                for index, (sock, dest, kwargs) in enumerate(plan):
                    invoke = self._next_invoke()
                    try:
                        apdu = build_apdu(invoke)
                    except BaseException:
                        # Nothing was sent (a value or an object that cannot
                        # be encoded): give the ID back, or 255 of these leave
                        # none for any request until bacpro restarts.
                        self._free_invoke(invoke)
                        raise
                    slot = {"event": answered, "value": None, "error": None,
                            "sock": sock, "dest": tuple(dest),
                            "kwargs": dict(kwargs),
                            "service": apdu[3] if len(apdu) > 3 else None}
                    with self._pending_lock:
                        self._pending[invoke] = slot

                    npdu = self._npdu(apdu, expecting_reply=True, **kwargs)
                    frame = self._bvlc(BVLC_UNICAST, npdu)
                    strategy = self._strategy_name(kwargs)
                    # Not monotonic(): on Windows that ticks every 15.6 ms
                    # before Python 3.13, and one tick looks like strain to
                    # the adaptive limit (_Window).
                    started = time.perf_counter()
                    try:
                        sock.sendto(frame, dest)
                    except OSError as exc:
                        with self._pending_lock:
                            self._pending.pop(invoke, None)
                        # A rung that could not be sent (an adapter that is
                        # down; on Windows a LAN socket towards 127.0.0.1) says
                        # nothing about the device: never let it replace the
                        # timeout of a rung that did go out.
                        if not isinstance(last_error, BacnetTimeout):
                            last_error = BacnetError(f"Send failed: {exc}")
                        self._record_attempt(address, strategy, False,
                                             (time.perf_counter() - started) * 1000)
                        continue
                    outstanding.append((invoke, slot, (sock, dest, kwargs),
                                        strategy, started))

                    remaining = max(0.0, deadline - time.monotonic())
                    if pinned and index == 0:
                        # The proven rung.  A write keeps the whole timeout (it
                        # is never re-sent elsewhere).  A read leaves a third
                        # for the ladder; its request stays outstanding, so a
                        # late reply on this rung is still taken.
                        wait = remaining if write else remaining * 2 / 3
                    elif index == len(plan) - 1:
                        wait = remaining
                    else:
                        rungs_left = max(1, len(plan) - index)
                        wait = max(0.25, remaining / rungs_left)
                        if carry:
                            wait = min(wait, remaining)
                    if self._wait_reply(answered, [o[1] for o in outstanding],
                                        wait, timeout):
                        winner = settled()
                        if winner is not None:
                            break
                    last_error = BacnetTimeout(
                        f"No reply from {address[0]}:{address[1]} for {label} "
                        f"({strategy})")
                    window = self._window(address, kwargs.get("dnet") is not None)
                    if window is not None:
                        window.strain()     # now, not when the retries are spent
                    if pinned and index == 0:
                        # The pinned route has gone quiet.  Drop it and walk
                        # the full ladder on the next pass rather than trust it.
                        self._clear_pin(address, device)
                        if write:
                            # The write went out on the route that worked and
                            # may have been executed: never re-send it on
                            # another socket on the strength of a lost reply.
                            break
                        requeue = True
                        break

                if winner is None and not requeue and len(outstanding) > first:
                    # The last rung could not be sent, so no rung was given
                    # the rest of the timeout: give it to those that went out.
                    remaining = deadline - time.monotonic()
                    if remaining > 0 and self._wait_reply(
                            answered, [o[1] for o in outstanding], remaining, timeout):
                        winner = settled()
                    if winner is None:
                        last_error = BacnetTimeout(
                            f"No reply from {address[0]}:{address[1]} for {label} "
                            f"({outstanding[-1][3]})")
                if winner is None:
                    winner = settled()       # landed while we were deciding
                if winner is not None:
                    _invoke, slot, (sock, dest, kwargs), strategy, started = winner
                    took = time.perf_counter() - started
                    self._round_trip.seconds = took
                    self._round_trip.clean = len(outstanding) == 1
                    self._record_attempt(address, strategy, True, took * 1000)
                    # The device answered on this rung, so it is reachable
                    # this way whatever it said.
                    self._pin_route(address, sock, dest, kwargs, device,
                                    create=slot["error"] is None)
                    if slot["error"]:
                        raise slot["error"]
                    return slot["value"]
                for _invoke, _slot, _rung, strategy, started in outstanding[first:]:
                    self._record_attempt(address, strategy, False,
                                         (time.perf_counter() - started) * 1000)
                if write:
                    break
                carry = False
                if requeue:
                    plan, pinned = self._send_plan(address, device)
                    if plan:
                        attempts_left += 1      # a stale pin is not an attempt
                        carry = True            # ...nor a new timeout
        finally:
            with self._pending_lock:
                for invoke, *_rest in outstanding:
                    self._pending.pop(invoke, None)

        raise last_error or BacnetTimeout(f"{label} timed out")

    def last_round_trip(self) -> Optional[float]:
        """Send-to-reply time, in seconds, of the request this thread last had
        answered (an Error-PDU is an answer).

        It leaves out what came before that request went out: the wait for an
        in-flight slot, and the wait for an earlier attempt whose datagram was
        lost.  None until a request on this thread is answered, and again from
        the start of each transaction until its answer.
        """
        return getattr(self._round_trip, "seconds", None)

    @staticmethod
    def _wait_reply(event: threading.Event, slots: list, wait: float,
                    segment_timeout: float) -> bool:
        """Wait for a reply; keep waiting while a segmented one is arriving.

        A segmented ComplexACK can legitimately take longer than one APDU
        timeout to arrive in full.  Each segment restarts the clock (the
        segment timeout of clause 5.4), so a long object list is not cut off  [clause not verified]
        mid-transfer while a silent device still times out on schedule.
        """
        if event.wait(wait):
            return True
        while True:
            receiving = [s for s in slots if s.get("segments") is not None]
            if not receiving:
                return event.is_set()
            quiet = time.monotonic() - max(s.get("last_rx", 0) for s in receiving)
            left = max(0.25, segment_timeout) - quiet
            if left <= 0:
                return event.is_set()
            if event.wait(left):
                return True

    def _resolve_route_key(self, address, device=None):
        """The route key a confirmed request for this device belongs to.

        For a known instance that is its own key, created on demand when the
        device sent no I-Am.  Falling back to "the newest route at this
        address" pinned a working rung onto a *different* controller's route,
        after which that controller's requests -- writes included -- went to
        the router directly.  Without an instance it is the local device.
        """
        key = self._route_key(address, device)
        if key is None or device is not None:
            return key
        return self._unqualified_key(address) or key

    def _pin_route(self, address, sock, dest, kwargs, device=None,
                   create: bool = True) -> None:
        """Remember the rung that just carried a confirmed request.

        ``create`` is false when the answer was an Error, Reject or Abort.
        That still proves the rung reaches *something*, so an existing route
        is pinned, but it does not prove *which* device answered: behind a
        router an "unknown object" comes from the router's own device.  So an
        error never creates a route for a device bacpro has not located.
        """
        key = self._resolve_route_key(address, device)
        if key is None:
            return
        with self._route_lock:
            entry = self._routes.get(key)
            if entry is None:
                if not create:
                    return
                entry = self._routes[key] = {}
            entry["winner"] = {"sock": sock, "dest": tuple(dest),
                               "kwargs": dict(kwargs), "at": time.monotonic()}

    def _clear_pin(self, address, device=None) -> None:
        key = self._resolve_route_key(address, device)
        if key is None:
            return
        with self._route_lock:
            entry = self._routes.get(key)
            if entry:
                entry.pop("winner", None)

    def diagnose(self, address, instance: int = 0) -> dict:
        """Try every way of reaching a device and report which one worked.

        This is what the console's Diagnose button calls when a device answers
        Who-Is but not ReadProperty.  It reads Device:Object_Name, which every
        conformant device must have, so a failure is a reachability failure and
        not a property-support quirk.
        """
        route = self.route_for(address, instance)
        results = []
        plan, _pinned = self._send_plan(address, instance, every_source=True)
        for sock, dest, kwargs in plan:
            # Encoded before an ID is taken: a bad instance must not keep one.
            what = enc.ctx_objid(0, 8, instance) + enc.ctx_uint(1, 77)   # object-name
            invoke = self._next_invoke()
            slot = {"event": threading.Event(), "value": None, "error": None,
                    "sock": sock, "dest": tuple(dest), "kwargs": dict(kwargs),
                    "service": 0x0C}
            with self._pending_lock:
                self._pending[invoke] = slot
            apdu = confirmed_header(invoke, 0x0C) + what
            frame = self._bvlc(BVLC_UNICAST,
                               self._npdu(apdu, expecting_reply=True, **kwargs))
            started = time.perf_counter()
            outcome = "no reply"
            value = None
            try:
                sock.sendto(frame, dest)
                # One second per rung: the operator is watching this run, and
                # a device that is going to answer at all answers in far less.
                # A routed rung is the exception: an MS/TP or ARCNET
                # controller waits for the token, so it gets the routed floor.
                rung_wait = min(1.0, max(0.5, self.timeout))
                if kwargs.get("dnet") is not None:
                    rung_wait = self.ROUTED_MIN_TIMEOUT
                if slot["event"].wait(rung_wait):
                    if slot["error"]:
                        outcome = str(slot["error"])
                    else:
                        outcome = "ok"
                        result = slot["value"]
                        value = result.get("value") if isinstance(result, dict) else result
                else:
                    outcome = "timeout"
            except OSError as exc:
                outcome = f"send failed: {exc}"
            finally:
                with self._pending_lock:
                    self._pending.pop(invoke, None)
            results.append({
                "strategy": self._strategy_name(kwargs),
                "destination": f"{dest[0]}:{dest[1]}",
                "source_port": sock.getsockname()[1] if sock else None,
                "routed": kwargs.get("dnet") is not None,
                "outcome": outcome,
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "value": value,
            })
        worked = next((r for r in results if r["outcome"] == "ok"), None)
        return {
            "address": f"{address[0]}:{address[1]}",
            "route": {k: (v.hex() if isinstance(v, bytes) else v)
                      for k, v in route.items() if k != "winner"},
            "results": results,
            "working": worked["strategy"] if worked else None,
        }

    def explain(self, address, device=None) -> str:
        """A one-line, human explanation of why a read failed."""
        route = self.route_for(address, device)
        attempts = self.attempts_for(address)
        via = route.get("via")
        if via and route.get("snet") is not None:
            # _send_plan's routed branch: the BBMD and the router's address,
            # both with DNET/DADR.
            return ("This device sits on BACnet network %s and was relayed by a "
                    "BBMD at %s:%s, so it is not on this subnet. Requests went to "
                    "the BBMD and to %s:%s, addressed to that network, and neither "
                    "was answered." % (route["snet"], via[0], via[1],
                                       address[0], address[1]))
        if via:
            # A BBMD relays broadcasts, not requests (DEFECTS.md D-20), so
            # _send_plan sends straight to the device's own address.
            return ("This device was relayed by a BBMD at %s:%s, so it is not on "
                    "this subnet. Requests go straight to the device at %s:%s, "
                    "not through the BBMD. No answer means that address cannot "
                    "be reached from this PC: check for NAT, a VPN or a firewall "
                    "between them." % (via[0], via[1], address[0], address[1]))
        if route.get("snet") is not None:
            return ("This device sits on BACnet network %s behind a router at "
                    "%s:%s. It answered Who-Is, but the router is not "
                    "forwarding our unicast reply." % (route["snet"],
                                                       address[0], address[1]))
        if attempts:
            tried = ", ".join(sorted({a["strategy"] for a in attempts}))
            return ("Answered Who-Is but ignored every read we sent (%s). "
                    "Usually a firewall on this PC dropping inbound UDP, a NAT "
                    "between the two hosts, or a device that only accepts "
                    "requests from port %s." % (tried, self.bacnet_port))
        return ("Answered Who-Is but did not answer ReadProperty. Usually a "
                "firewall dropping unicast UDP %s, NAT, or a device still "
                "booting." % self.bacnet_port)

    # ------------------------------------------------------------------
    # BBMD / foreign device
    # ------------------------------------------------------------------
    def _bbmd_sock(self, bbmd):
        """The socket for talking to a BBMD: bacpro's own, if one fits.

        Not the shared receiver.  On the PC that also runs a BMS server
        (WebCTRL, Niagara, ...) that server binds <IP>:47808 and the OS hands
        a unicast reply sent there to the most specific binding, so the BBMD's
        BVLC-Result and every Forwarded-NPDU went to the server and bacpro saw
        "no reply".  Registration, renewals, table reads and
        Distribute-Broadcast-To-Network all leave from this one socket, so the
        foreign-device entry stays the address the forwarded broadcasts reach.
        (Ported from claude/vigilant-pasteur-20dy6u, d702117 "M1".)
        """
        try:
            return self._sender_for(str(bbmd[0])) or self.sock
        except (TypeError, IndexError):
            return self.sock

    def _bvlc_request(self, bbmd, function: int, payload: bytes,
                      expect: int, timeout: float = 3.0) -> bytes:
        """Send a BVLC request and wait for the matching BVLC reply.

        BVLC carries no invoke ID, so a reply is matched by what is left: one
        request at a time, nothing left over from an earlier one, and only
        from the BBMD that was asked.
        """
        peer = (socket.gethostbyname(str(bbmd[0])), int(bbmd[1]))
        with self._bvlc_lock:
            while True:
                try:
                    self._bvlc_inbox.get_nowait()
                except queue.Empty:
                    break
            self._bbmd_sock(bbmd).sendto(self._bvlc(function, payload), bbmd)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    fn, data, addr = self._bvlc_inbox.get(
                        timeout=max(0.02, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if fn != expect or (addr[0], int(addr[1])) != peer:
                    continue
                if fn == BVLC_RESULT and data[:2] == BVLC_DISTRIBUTE_NAK:
                    continue        # a scan's broadcast was refused, not this
                return data
        raise BacnetTimeout(f"No BVLC reply (function {expect:#04x}) from {bbmd[0]}:{bbmd[1]}")

    def register_foreign_device(self, bbmd, ttl: int = 300, timeout: float = 3.0) -> dict:
        """Register as a foreign device with a BBMD (BVLC 0x05)."""
        payload = self._bvlc_request(bbmd, BVLC_REGISTER_FOREIGN_DEVICE,
                                     struct.pack(">H", int(ttl)),
                                     BVLC_RESULT, timeout)
        code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 0xFFFF
        return {
            "ok": code == 0,
            "code": code,
            "message": BVLC_RESULT_CODES.get(code, f"result {code}"),
            "bbmd": f"{bbmd[0]}:{bbmd[1]}",
            "ttl": ttl,
        }

    def read_bdt(self, bbmd, timeout: float = 3.0) -> list:
        """Read a BBMD's broadcast distribution table (BVLC 0x02)."""
        payload = self._bvlc_request(bbmd, BVLC_READ_BDT, b"", BVLC_READ_BDT_ACK, timeout)
        entries = []
        for i in range(0, len(payload) - 5, 6):
            entries.append({
                "address": socket.inet_ntoa(payload[i:i + 4]),
                "port": struct.unpack(">H", payload[i + 4:i + 6])[0],
            })
        return entries

    def read_fdt(self, bbmd, timeout: float = 3.0) -> list:
        """Read a BBMD's foreign device table (BVLC 0x06)."""
        payload = self._bvlc_request(bbmd, BVLC_READ_FDT, b"", BVLC_READ_FDT_ACK, timeout)
        entries = []
        for i in range(0, len(payload) - 9, 10):
            entries.append({
                "address": socket.inet_ntoa(payload[i:i + 4]),
                "port": struct.unpack(">H", payload[i + 4:i + 6])[0],
                "ttl": struct.unpack(">H", payload[i + 6:i + 8])[0],
                "remaining": struct.unpack(">H", payload[i + 8:i + 10])[0],
            })
        return entries

    def delete_fdt_entry(self, bbmd, address, port: int, timeout: float = 3.0) -> dict:
        """Delete one foreign-device entry from a BBMD (BVLC 0x08)."""
        payload = socket.inet_aton(address) + struct.pack(">H", int(port))
        data = self._bvlc_request(bbmd, BVLC_DELETE_FDT, payload, BVLC_RESULT, timeout)
        code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 0xFFFF
        return {"ok": code == 0, "code": code,
                "message": BVLC_RESULT_CODES.get(code, f"result {code}")}

    def distribute_broadcast(self, bbmd, npdu: bytes):
        """Ask a BBMD to distribute an NPDU to its broadcast domain."""
        self._bbmd_sock(bbmd).sendto(self._bvlc(BVLC_DISTRIBUTE_BROADCAST, npdu), bbmd)

    # The BBMD keeps an entry for the Time-to-Live plus a fixed 30 s grace
    # period (the standard's text as quoted in bacnet-stack
    # src/bacnet/datalink/bvlc.c; clause not verified).
    FDT_GRACE_S = 30

    def start_foreign_registration(self, bbmd, ttl: int = 300) -> dict:
        """Register and keep the registration alive in the background.

        The registration is renewed every half TTL.  A renewal that fails
        (BBMD unreachable, or it NAKs) is recorded, not hidden: the BBMD drops
        the entry TTL + 30 s after the last success, and the status must say
        so before then rather than keep reading "registered" (friendly-bohr
        bb27292).
        """
        previous = getattr(self, "_foreign", None)
        # Moving to another BBMD: leave the old one's table, or it keeps
        # forwarding its subnet's broadcasts here for a whole TTL.
        self.stop_foreign_registration(
            unregister=bool(previous) and tuple(previous["bbmd"]) != tuple(bbmd))
        result = self.register_foreign_device(bbmd, ttl)
        if not result["ok"]:
            return result
        now = time.monotonic()
        foreign = {"bbmd": bbmd, "ttl": int(ttl), "registered_at": now,
                   "renewed_at": now, "renewals": 0, "last_error": None}
        self._foreign = foreign
        stop = self._foreign_stop = threading.Event()

        def renew():
            interval = max(10.0, int(ttl) / 2.0)
            while not stop.wait(interval):
                try:
                    reply = self.register_foreign_device(bbmd, ttl)
                except Exception as exc:  # noqa: BLE001 - reported in status
                    foreign["last_error"] = str(exc) or type(exc).__name__
                    continue
                if reply["ok"]:
                    foreign["renewed_at"] = time.monotonic()
                    foreign["renewals"] += 1
                    foreign["last_error"] = None
                else:
                    foreign["last_error"] = f"BBMD refused the renewal: {reply['message']}"

        self._foreign_thread = threading.Thread(target=renew, daemon=True,
                                                name="bacpro-fd-renew")
        self._foreign_thread.start()
        return result

    def _own_address_towards(self, bbmd) -> tuple:
        """The (ip, port) a BBMD sees this client's BVLC requests come from.

        BVLC requests leave from _bbmd_sock (M1), so that socket's port is
        the one in the FDT.  Its IP is the local address the OS routes to the
        BBMD from, which a socket bound to 0.0.0.0 does not show.
        """
        sock = self._bbmd_sock(bbmd)
        ip, port = sock.getsockname()[:2]
        if ip in ("0.0.0.0", ""):
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(tuple(bbmd))
                ip = probe.getsockname()[0]
            finally:
                probe.close()
        return ip, port

    def stop_foreign_registration(self, unregister: bool = True) -> Optional[dict]:
        """Stop renewing and, by default, remove this client's FDT entry.

        Without the Delete-Foreign-Device-Table-Entry the BBMD keeps
        forwarding every broadcast on its subnet to this PC until the TTL
        runs out.  Returns the BBMD's answer, or None when not registered.
        """
        stop = getattr(self, "_foreign_stop", None)
        if stop is not None:
            stop.set()
        thread = getattr(self, "_foreign_thread", None)
        foreign = getattr(self, "_foreign", None)
        self._foreign = None
        self._foreign_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=4.0)
        if not unregister or not foreign:
            return None
        try:
            ip, port = self._own_address_towards(foreign["bbmd"])
            result = self.delete_fdt_entry(foreign["bbmd"], ip, port, timeout=2.0)
            result["address"] = f"{ip}:{port}"
            return result
        except Exception as exc:  # noqa: BLE001 - the entry then expires on its own
            return {"ok": False, "message": f"{exc}; the BBMD drops the entry "
                                            f"when its TTL runs out"}

    def foreign_status(self) -> Optional[dict]:
        foreign = getattr(self, "_foreign", None)
        if not foreign:
            return None
        now = time.monotonic()
        since = now - foreign["renewed_at"]
        return {
            "bbmd": f"{foreign['bbmd'][0]}:{foreign['bbmd'][1]}",
            "ttl": foreign["ttl"],
            "age": round(now - foreign["registered_at"], 1),
            "renewed_age": round(since, 1),
            "renewals": foreign["renewals"],
            "expires_in": round(max(0.0, foreign["ttl"] + self.FDT_GRACE_S - since), 1),
            "ok": foreign["last_error"] is None,
            "last_error": foreign["last_error"],
        }

    @staticmethod
    def _parse_error(apdu: bytes) -> BacnetError:
        try:
            offset = 3
            # Skip object-identifier (ctx 0), property (ctx 1) and optional
            # array-index (ctx 2) before the error-class / error-code values.
            while offset < len(apdu):
                tag, context, length, off = enc.read_tag(apdu, offset)
                if not context:
                    break
                offset = off + length
            tag, context, length, offset = enc.read_tag(apdu, offset)
            error_class, offset = enc.decode_app(tag, apdu, offset, length)
            tag, context, length, offset = enc.read_tag(apdu, offset)
            error_code, offset = enc.decode_app(tag, apdu, offset, length)
            # An Error-PDU, not a Reject-PDU: the device ran the service and
            # reports why it failed.  Calling it a rejection made the RPM
            # fallback treat one unknown-object answer as "RPM unsupported".
            return BacnetError(
                f"Device returned error: {error_text(error_class, error_code)}",
                error_class=error_class, error_code=error_code,
            )
        except Exception:
            return BacnetError("Unparseable BACnet error response")

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    @_one_who_is_at_a_time
    def who_is(self, targets: Optional[Iterable[tuple]] = None,
               low: Optional[int] = None, high: Optional[int] = None,
               ranges: Optional[Iterable[tuple]] = None,
               timeout: Optional[float] = None,
               broadcasts: Optional[Iterable[str]] = None,
               auto_broadcast: bool = True,
               networks: Optional[Iterable[int]] = None,
               global_broadcast: bool = True,
               unicast_only: bool = False,
               distribute: Optional[bool] = None) -> list[dict]:
        """Send Who-Is and collect I-Am replies.

        ``unicast_only`` sends the Who-Is to ``targets`` and nowhere else: no
        limited or directed broadcasts, no demo loopback.  That is the "scan
        this IP" case -- a technician who knows the controller's address should
        get an answer from that controller without the whole VLAN hearing the
        request (and without waiting for a hundred other I-Ams).

        ``distribute`` asks a BBMD this client is registered with (as a foreign
        device) to distribute the Who-Is on its subnet.  It defaults to on for a
        broadcast scan and off for ``unicast_only``.  A caller turns it on for a
        unicast scan that found nothing directly: behind NAT or a VPN, the BBMD
        can be the only way to reach the named address.

        ``ranges`` is a list of inclusive (low, high) device-instance ranges.
        Each range is sent as its own Who-Is with the optional
        device-instance-range parameters, so a scan can be narrowed to a single
        controller or a block of ids instead of sweeping the whole network.

        ASHRAE 135 clause 16.10.1 defines those parameters as context-tagged  [clause not verified]
        UNSIGNED values ([0] low limit, [1] high limit) encoded with the minimum
        number of octets -- not as object identifiers.

        ``global_broadcast`` adds a Who-Is with a destination specifier of
        DNET 0xFFFF / DLEN 0, which every BACnet router is required to forward
        onto each of its downstream networks.  Without it, a device on an
        ARCNET (or MS/TP, or Ethernet) segment behind a router never hears the
        Who-Is at all: the plain local broadcast stops at the router, and a
        unicast to the router only ever asks the router's own device.

        ``networks`` adds a remote broadcast per network number, for the sites
        where the router does not forward the global broadcast (some older
        ARCNET bridges do not) and the operator knows the network number.
        """
        timeout = self.timeout if timeout is None else timeout
        if distribute is None:
            distribute = not unicast_only
        request_ranges: list[tuple[int, int]] = []
        if ranges:
            request_ranges.extend((int(lo), int(hi)) for lo, hi in ranges)
        elif low is not None and high is not None:
            request_ranges.append((int(low), int(high)))

        apdus: list[bytes] = []
        if request_ranges:
            for lo, hi in request_ranges:
                apdus.append(bytes([0x10, 0x08]) + enc.ctx_uint(0, lo) + enc.ctx_uint(1, hi))
        else:
            apdus.append(bytes([0x10, 0x08]))

        npdus: list[bytes] = [self._npdu(apdu) for apdu in apdus]

        # Routed variants: the same Who-Is, wrapped with a destination network
        # and a zero-length MAC so a router forwards it downstream.
        remote_nets = []
        for net in (networks or []):
            try:
                net = int(net)
            except (TypeError, ValueError):
                continue
            if 1 <= net <= 0xFFFE and net not in remote_nets:
                remote_nets.append(net)
        if global_broadcast:
            for apdu in apdus:
                npdus.append(self._npdu(apdu, dnet=0xFFFF, dadr=b"", hop=255))
        for net in remote_nets:
            for apdu in apdus:
                npdus.append(self._npdu(apdu, dnet=net, dadr=b"", hop=255))

        # Which socket sends what.  A directed broadcast must leave the adapter
        # that owns that subnet, otherwise the kernel routes it out of whichever
        # NIC has the default gateway -- the original reason a site scan came
        # back empty.
        plan: list[tuple] = []          # (socket, destination)
        sockets = list(self.socks) or [{"sock": self.sock, "ip": self.local_ip,
                                        "broadcast": None, "role": "recv"}]
        # Broadcasts must not go out of the loopback sender.
        senders = [entry for entry in sockets
                   if entry.get("role") == "send" and not entry.get("loopback")]
        loop_sender = next((entry for entry in sockets
                            if entry.get("role") == "send" and entry.get("loopback")),
                           None)
        if not senders:
            senders = [sockets[0]]
        explicit = list(targets or [])
        if self.demo_target and not unicast_only:
            explicit.append(("127.0.0.1", self.demo_port))

        def sender_for(host: str):
            """Pick the socket whose source address can actually reach host."""
            if host.startswith("127.") and loop_sender:
                return loop_sender["sock"]
            return self._sender_for(host) or senders[0]["sock"]

        for entry in ([] if unicast_only else senders):
            sock = entry["sock"]
            # ONE broadcast per adapter.  The adapter's directed broadcast and
            # 255.255.255.255 sent from the same adapter reach exactly the same
            # hosts, so sending both made every controller answer twice -- and
            # an I-Am to a global Who-Is is usually itself a global broadcast
            # that every router copies onto every MS/TP trunk.  The limited
            # broadcast is the fallback when the subnet is unknown.  Sending
            # from every adapter still reaches all of a multi-homed laptop's
            # subnets, not only the default-route one.
            own = entry.get("broadcast")
            if own and own != "255.255.255.255":
                plan.append((sock, (own, self.bacnet_port)))
            else:
                plan.append((sock, ("255.255.255.255", self.bacnet_port)))

        # Extra broadcasts the operator typed, plus anything the caller passed.
        extra = []
        for addr in ([] if unicast_only else list(broadcasts or [])):
            if addr:
                extra.append((addr, self.bacnet_port))
        for addr in (netinfo.directed_broadcasts()
                     if auto_broadcast and not unicast_only else []):
            candidate = (addr, self.bacnet_port)
            if candidate not in extra:
                extra.append(candidate)
        for dest in extra:
            if dest not in [d for _, d in plan]:
                # A directed broadcast must leave the adapter that owns it.
                owner = next((e["sock"] for e in senders
                              if e.get("broadcast") == dest[0]), senders[0]["sock"])
                plan.append((owner, dest))

        broadcast_dests = {dest for _sock, dest in plan}

        for dest in explicit:
            plan.append((sender_for(str(dest[0])), dest))

        # Also fire the Who-Is from the receiving socket itself.  A device is
        # free to answer the BVLC source port of the request, and that port is
        # this receiver -- so the reply is delivered even when 47808 is held by
        # the site's own BACnet software (the normal case on a BAS server) and
        # even when Windows Firewall blocks unsolicited inbound 47808, because
        # a reply to an outbound datagram is permitted by the stateful filter.
        #
        # Only for *unicast* destinations, though: a unicast reaches one host,
        # so the second copy costs one datagram.  Repeating every broadcast
        # from the receiver doubled the I-Am storm on the whole VLAN (and on
        # every trunk behind a router) for no gain -- broadcast I-Ams to 47808
        # reach the receiver anyway, and unicast I-Ams to a sender's port are
        # read on that sender.  (A device that unicasts its I-Am to 47808
        # whatever the Who-Is source port still reaches the receiver; on
        # Windows that needs the inbound firewall rule the installer adds.)
        receiver_entry = next((e for e in sockets if e.get("role") == "recv"), None)
        if receiver_entry:
            for _sock, dest in list(plan):
                if dest in broadcast_dests:
                    continue
                if (receiver_entry["sock"], dest) not in plan:
                    plan.append((receiver_entry["sock"], dest))

        with self._iam_lock:
            self._iams.clear()

        def describe(entry):
            sock, dest = entry
            return (f"{sock.getsockname()[0]}:{sock.getsockname()[1]}"
                    f"->{dest[0]}:{dest[1]}")

        # A swept /22 is ~4,000 entries: log the shape, not every destination.
        if len(plan) <= 16:
            log.info("Who-Is plan: %s", ", ".join(describe(e) for e in plan))
        else:
            log.info("Who-Is plan: %d destinations (%d hosts), first: %s ...",
                     len(plan), len({dest for _, dest in plan}),
                     ", ".join(describe(e) for e in plan[:4]))
        foreign = getattr(self, "_foreign", None)
        stats = {"sent": 0, "failed": 0, "error": None}
        self.last_who_is = stats

        # A Device IP scan names its targets (host and port): once every one
        # of them has answered there is nothing left to wait for.
        def _endpoint(host, port):
            try:
                return (str(host), int(port))
            except (TypeError, ValueError):
                return (str(host), self.bacnet_port)

        expect = ({_endpoint(dest[0], dest[1]) for dest in explicit}
                  if unicast_only and explicit else set())
        answered: set = set()

        def burst(first: bool):
            sent_now = 0
            for npdu in npdus:
                if foreign and distribute:
                    # A foreign device cannot broadcast on the BBMD's subnet; it
                    # asks the BBMD to distribute the Who-Is on its behalf.
                    try:
                        self.distribute_broadcast(foreign["bbmd"], npdu)
                    except OSError:
                        pass
                for sock, dest in plan:
                    host = dest[0]
                    if (not first and unicast_only
                            and _endpoint(host, dest[1]) in answered):
                        # Already answered: a retry is for the hosts that have
                        # not, and asking a /22 again in full is 4,000 frames.
                        continue
                    # unicast_only names devices, and 10.0.0.255 is an ordinary
                    # host inside a /23: it gets an Original-Unicast like the rest.
                    function = (BVLC_BROADCAST
                                if not unicast_only and (dest in broadcast_dests
                                                         or host == "255.255.255.255"
                                                         or host.endswith(".255"))
                                else BVLC_UNICAST)
                    stats["sent"] += 1
                    try:
                        sock.sendto(self._bvlc(function, npdu), dest)
                    except OSError as exc:
                        # Counted, not swallowed: a refused datagram means that
                        # destination was never asked, which is not "no device".
                        stats["failed"] += 1
                        stats["error"] = f"{dest[0]}:{dest[1]}: {exc}"
                        continue
                    sent_now += 1
                    if sent_now % 256 == 0:
                        # Pace a big sweep so the answers arrive spread out
                        # instead of as one burst that overflows a buffer.
                        time.sleep(0.002)

        # UDP broadcast is lossy and devices are slow to answer a cold Who-Is.
        # Every mainstream tool repeats the request; repeated bursts over the
        # timeout window are what turn "found 0" into "found 12" on a busy VLAN.
        #
        # A scan must not sit out the whole timeout once the network has gone
        # quiet, but it must not stop early either.  The rules:
        #
        # * "quiet" is measured from the last *new* device.  Repeat I-Ams from
        #   the retry bursts used to reset it, so a site whose answers were
        #   spread out always ran the full timeout.
        # * The retry burst is always sent before a broadcast scan may finish:
        #   it is what recovers an I-Am lost in the first storm.  It used to be
        #   skipped whenever anything answered the first burst.
        # * The quiet window is half the timeout (capped), so the operator's
        #   timeout setting means something.  It used to be fixed at 0.7 s and
        #   the scan stopped at 1.0 s even with a 6 s timeout, silently losing
        #   every controller that answered after 1.2 s.
        # * A Device IP scan ends as soon as every named host has answered and
        #   the replies have settled (a router's downstream devices follow its
        #   own I-Am).
        # The full timeout is still honoured when nothing answers.
        burst(True)
        bursts = 1
        start = time.monotonic()
        deadline = start + timeout
        gap = max(0.4, timeout / 3.0)
        quiet = min(4.0, max(0.35, timeout / 2.0))
        after_burst = min(0.5, quiet)
        target_grace = min(0.5, quiet)
        next_burst = start + gap
        last_burst = start
        seen_keys: set = set()
        processed = 0
        last_new = start
        while time.monotonic() < deadline:
            time.sleep(0.02)
            with self._iam_lock:
                fresh = self._iams[processed:]
                processed = len(self._iams)
            for record in fresh:
                ident = (record.get("device_instance"), record.get("address"),
                         record.get("port"))
                if ident not in seen_keys:
                    seen_keys.add(ident)
                    last_new = time.monotonic()
                answered.add(_endpoint(record.get("address"), record.get("port")))
            now = time.monotonic()
            if seen_keys:
                if expect and expect <= answered:
                    if now - last_new >= target_grace:
                        break
                elif (bursts >= 2 and now - last_new >= quiet
                      and now - last_burst >= after_burst):
                    break
            if now >= next_burst and now < deadline - 0.15:
                burst(False)
                bursts += 1
                last_burst = now
                next_burst = now + gap

        with self._iam_lock:
            records = list(self._iams)
        if stats["failed"]:
            log.warning("Who-Is: %d of %d datagrams could not be sent (last: %s)",
                        stats["failed"], stats["sent"], stats["error"])

        # De-duplicate by instance + address, keep the first reply.
        unique: dict[tuple, dict] = {}
        for record in records:
            key = (record["device_instance"], record["address"], record["port"])
            unique.setdefault(key, record)
        return list(unique.values())

    # ------------------------------------------------------------------
    # ReadProperty
    # ------------------------------------------------------------------
    def _free_invoke(self, invoke: int) -> None:
        with self._pending_lock:
            self._pending.pop(invoke, None)

    def _next_invoke(self) -> int:
        """A free invoke ID, reserved for the caller.

        Invoke IDs are one octet.  Handing out one that is still pending lets
        a reply complete the wrong request, so the ID is reserved the moment
        it is chosen (two threads can never both take it), and when all 255
        are in use the caller waits for one to free up.  It never falls back
        to a random, possibly shared, ID.
        """
        deadline = time.monotonic() + max(10.0, 3 * float(self.timeout or 0))
        while True:
            with self._pending_lock:
                for _ in range(255):
                    self._invoke = (self._invoke % 255) + 1
                    if self._invoke not in self._pending:
                        self._pending[self._invoke] = {
                            "event": threading.Event(), "value": None,
                            "error": None, "reserved": True}
                        return self._invoke
            if time.monotonic() >= deadline:
                raise BacnetTimeout(
                    "Every request ID is in use (255 requests outstanding); "
                    "nothing was sent.")
            time.sleep(0.01)

    def read_property(self, address: tuple, obj_type: int, instance: int,
                      prop_id: int, array_index: Optional[int] = None,
                      timeout: Optional[float] = None, retries: int = 1,
                      device: Optional[int] = None):
        timeout = self.timeout if timeout is None else timeout
        if device is None and obj_type == 8:
            # A read of a Device object names its own controller.  Using it
            # keeps the request on the right route behind a shared router.
            device = instance

        def build(invoke):
            apdu = confirmed_header(invoke, 0x0C)  # ReadProperty
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            return apdu

        result = self._transact(
            build, address, timeout, retries,
            f"ReadProperty {obj_type}:{instance} property {prop_id}",
            device=device,
            identity_only=(obj_type == 8 and device is not None
                           and int(instance) == int(device)))
        return result["value"] if isinstance(result, dict) else result

    def read_property_multiple(self, address: tuple, specs,
                               timeout: Optional[float] = None, retries: int = 0,
                               device: Optional[int] = None):
        """Read many properties in one request (Clause 15.7 ReadPropertyMultiple).  [clause not verified]

        ``specs`` is ``[(obj_type, instance, [prop_id | (prop_id, index), ...])]``.
        Returns ``{(obj_type, instance): {"properties": {...}, "errors": {...}}}``.
        Raises if the device rejects, aborts or ignores the request -- callers are
        expected to fall back to ReadProperty, because B-ASC-only devices are not
        required to implement RPM.
        """
        timeout = self.timeout if timeout is None else timeout

        result = self._transact(
            lambda invoke: encode_rpm(invoke, specs), address, timeout, retries,
            "ReadPropertyMultiple",
            segment_parser=lambda data: {"rpm": parse_rpm_ack(data)},
            device=device)
        entries = result.get("rpm") if isinstance(result, dict) else None
        if entries is None:
            raise BacnetError("Malformed ReadPropertyMultiple-ACK")
        return {(e["object_type"], e["object_instance"]): e for e in entries}

    def read_array(self, address: tuple, obj_type: int, instance: int,
                   prop_id: int, max_items: int = 512,
                   device: Optional[int] = None) -> list:
        """Read an array property by first reading index 0 (the count)."""
        count = self.read_property(address, obj_type, instance, prop_id,
                                   array_index=0, device=device)
        if not isinstance(count, int):
            return []
        count = min(count, max_items)
        items = []
        for index in range(1, count + 1):
            items.append(self.read_property(address, obj_type, instance, prop_id,
                                            array_index=index, device=device))
        return items

    # ------------------------------------------------------------------
    # WriteProperty
    # ------------------------------------------------------------------
    def subscribe_cov(self, address: tuple, obj_type: int, instance: int,
                      process_id: int, lifetime: Optional[int],
                      device: Optional[int] = None) -> None:
        """Ask for unconfirmed notifications for *lifetime* seconds, or cancel
        them (``lifetime=None``).  Asking again renews, so a retry is safe.
        """
        if lifetime is not None and int(lifetime) < 1:
            # 0 means "for ever": a subscription bacpro might never cancel.
            raise ValueError("a COV subscription needs a lifetime")

        def build(invoke):
            apdu = (confirmed_header(invoke, SUBSCRIBE_COV) + enc.ctx_uint(0, process_id)
                    + enc.ctx_objid(1, obj_type, instance))
            if lifetime is not None:
                apdu += enc.ctx_bool(2, False) + enc.ctx_uint(3, int(lifetime))
            return apdu
        self._transact(build, address, 1.5, 1 if lifetime is not None else 0,
                       f"SubscribeCOV {obj_type}:{instance}", device=device)

    def write_property(self, address: tuple, obj_type: int, instance: int,
                       prop_id: int, value, priority=None,
                       array_index=None, timeout=None, retries: int = 0,
                       device: Optional[int] = None):
        """Write a property.  ``value=None`` relinquishes the priority slot.

        A write is sent exactly once, on a route the device has already
        answered on.  When no route is pinned yet, a ReadProperty of the
        target's Object_Name finds one first (a read is safe to try on several
        sockets; a write is not).  A device that does not answer that read is
        not written at all.  A write whose reply is lost is never re-sent: it
        may already have been executed.
        """
        timeout = self.timeout if timeout is None else timeout
        if prop_id == 85:
            # An invalid Present_Value (NaN, state 0, a typo) is refused
            # before anything -- even the route probe -- goes on the wire.
            problem = enc.write_value_problem(obj_type, value)
            if problem:
                raise ValueError(problem)
        _plan, pinned = self._send_plan(address, device)
        if not pinned:
            try:
                self.read_property(address, obj_type, instance,
                                   enc_object_name(), timeout=timeout,
                                   retries=0, device=device)
            except BacnetTimeout as exc:
                raise BacnetTimeout(
                    f"{exc}. The device did not answer, so nothing was written.")
            except BacnetNotLocated:
                raise       # not found where it was sent: nothing is written
            except BacnetError:
                pass        # it answered (with an error): the route is pinned

        def build(invoke):
            apdu = confirmed_header(invoke, 0x0F)
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            apdu += enc.encode_write_value(obj_type, value)
            if priority is not None:
                apdu += enc.ctx_uint(4, priority)
            return apdu

        try:
            self._transact(build, address, timeout, 0,
                           f"WriteProperty {obj_type}:{instance} property {prop_id}",
                           device=device, write=True)
        except BacnetTimeout as exc:
            raise BacnetWriteUnconfirmed(
                f"{exc}. The write was sent once and its reply was lost: the "
                f"device may have applied it. Read the value back before "
                f"writing again.")
        return True
