"""BACnet/IP client: Who-Is discovery and ReadProperty.

The socket is serviced by a single background thread.  Confirmed requests are
matched to their replies by invoke-ID, so callers can issue reads from a thread
pool without racing on recvfrom().
"""
from __future__ import annotations

import functools
import logging
import os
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

# Reject-PDU reason codes (ASHRAE 135 Table 18-9).  The two that matter to a
# commissioning console are 7 (the request was too big -- halve and retry) and
# 9 (the device does not implement the service -- stop asking).
REJECT_REASONS = {
    0: "other",
    1: "buffer-overflow",
    2: "incoherent-parameters",
    3: "invalid-parameter-data-type",
    4: "invalid-tag",
    5: "missing-required-parameter",
    6: "parameter-out-of-range",
    7: "too-many-arguments",
    8: "undefined-enumeration",
    9: "unrecognized-service",
    10: "non-segmented-response-not-supported",
    11: "secure-transport-not-supported",
    12: "security-error",
    13: "addressing-error",
    14: "write-bdt-failed",
    15: "read-bdt-failed",
    16: "register-foreign-device-failed",
    17: "abort-buffer-overflow",
    18: "abort-invalid-apdu-in-this-state",
    19: "abort-preempted-by-higher-priority-task",
    20: "abort-segmentation-not-supported",
    21: "abort-window-size-out-of-range",
    22: "abort-application-exceeded-reply-time",
    23: "abort-out-of-resources",
    24: "abort-tsm-timeout",
    25: "abort-apdu-too-long",
}

# BACnetAbortReason (clause 21): the third octet of an Abort-PDU.
ABORT_REASONS = {
    0: "other",
    1: "buffer-overflow",
    2: "invalid-apdu-in-this-state",
    3: "preempted-by-higher-priority-task",
    4: "segmentation-not-supported",
    5: "security-error",
    6: "insufficient-security",
    7: "window-size-out-of-range",
    8: "application-exceeded-reply-time",
    9: "out-of-resources",
    10: "tsm-timeout",
    11: "apdu-too-long",
}

# BVLC-Result codes (ASHRAE 135 Table 5-1)
BVLC_RESULT_CODES = {
    0x0000: "successful completion",
    0x0010: "write-BDT: incorrect length",
    0x0011: "write-BDT: register foreign device full",
    0x0020: "read-BDT: incorrect length",
    0x0030: "register-foreign-device: incorrect length",
    0x0031: "register-foreign-device: unsupported",
    0x0040: "read-FDT: incorrect length",
    0x0050: "delete-FDT-entry: incorrect length",
    0x0060: "distribute-broadcast: incorrect length",
}

ERROR_CODES = {
    # BACnetErrorCode, ASHRAE 135 clause 21.  Real controllers (ALC, Distech,
    # bacnet-stack...) send these numbers, so the names must match them.
    0: "other",
    2: "configuration in progress",
    3: "device busy",
    5: "file access denied",
    7: "inconsistent parameters",
    9: "invalid data type",
    13: "invalid parameter data type",
    16: "missing required parameter",
    17: "no objects of the specified type",
    18: "no space for object",
    20: "no space to write property",
    25: "operational problem",
    26: "password failure",
    27: "read access denied",
    29: "service request denied",
    30: "timeout",
    31: "unknown object",
    32: "unknown property",
    36: "unsupported object type",
    37: "value out of range",
    40: "write access denied",
    41: "character set not supported",
    42: "invalid array index",
    44: "not a COV property",
    45: "optional functionality not supported",
    46: "invalid configuration data",
    47: "datatype not supported",
    50: "property is not an array",
}

DEFAULT_PORT = 47808
DEMO_PORT = 47809


def parse_iam(apdu: bytes):
    """Decode an I-Am APDU into ``(instance, max_apdu, segmentation, vendor)``.

    ASHRAE 135 clause 16.9.2 defines I-Am as

        I-Am-Request ::= SEQUENCE {
            deviceIdentifier        [0] BACnetObjectIdentifier,
            maxAPDULengthAccepted   [1] Unsigned,
            segmentationSupported   [2] Segmentation,
            vendorID                [3] Unsigned }

    so the object identifier arrives as a tagged 4-octet value.  In practice it
    is seen as application tag 12 (octet 0xC4, what bacpypes3 and most gateways
    send) or as context tag 0 (octet 0x0C, the literal clause 16.9.2 form).
    Reading four raw octets from apdu[2] folds the tag octet into the object
    identifier: 0xC4020003 decodes as object type 784 instead of device type 8,
    the frame is thrown away, and *no real device is ever discovered*.  That was
    the bug behind "bacpro finds nothing on any site".

    The three trailing fields are seen in the wild both context-tagged (as the
    standard specifies) and application-tagged (bacpypes and several gateways
    do this), so they are decoded by tag rather than by fixed offset.
    """
    if len(apdu) < 6:
        return None
    pos = 2
    first = apdu[pos]
    # The device identifier carries one tag octet before its four value octets.
    # Two encodings exist in the wild: application tag 12 (0xC4, used by
    # bacpypes3 and many gateways) and context tag 0 (0x0C, as clause 16.9.2
    # specifies).  Both must be skipped; reading from apdu[2] instead of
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


def parse_complex_ack(apdu: bytes) -> dict:
    """Decode a ReadProperty ComplexACK into {object_type, object_instance,
    property, value}."""
    offset = 3
    tag, context, length, offset = enc.read_tag(apdu, offset)
    obj_raw = struct.unpack(">I", apdu[offset:offset + 4])[0]
    offset += 4
    tag, context, length, offset = enc.read_tag(apdu, offset)
    prop_id = apdu[offset]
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


def encode_rpm(invoke: int, specs) -> bytes:
    """Build a ReadPropertyMultiple Confirmed-Request.

    ``specs`` is ``[(obj_type, instance, [prop_id | (prop_id, index), ...]), ...]``.
    Every property listed for one object travels in a single request, which is
    the whole point: a B-BC with 3,000 points otherwise costs three round trips
    per point instead of one.
    """
    apdu = bytes([0x00, 0x05, invoke, RPM_SERVICE])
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


class BacnetTimeout(BacnetError):
    pass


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


class BacnetClient:
    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 4.0,
                 demo_target: bool = True, local_ip: str = ""):
        self.timeout = timeout
        self.demo_target = demo_target
        # Port of the built-in simulator.  Configurable so the demo can be
        # isolated from a real 47808 on the same machine (and so tests can run
        # several simulators without colliding).
        self.demo_port = DEMO_PORT
        self.local_ip = local_ip or ""
        self.port = port
        # Discovery needs two different kinds of socket, and conflating them is
        # why a scan can come back empty on a multi-homed laptop: one wildcard
        # receiver on 47808 (a specific-address socket cannot receive broadcast
        # at all) plus one sender per adapter pinned to that adapter's address
        # (a wildcard sender lets the kernel pick the default-route NIC).  See
        # _open_sockets for the full reasoning.  This is how YABE and CAS
        # Explorer behave.
        self.socks: list[dict] = []
        self.sock = None
        self._open_sockets(self.local_ip, port)

        self._pending: dict[int, dict] = {}
        self._pending_lock = threading.Lock()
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
        self._bvlc_inbox: "queue.Queue" = queue.Queue(maxsize=64)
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
                "name": adapter.get("name") or ip, "role": "send"}

    def set_local_ip(self, local_ip: str) -> int:
        """Re-bind to a different adapter (or back to all of them)."""
        local_ip = local_ip or ""
        if local_ip == self.local_ip:
            return self.local_port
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
        # half TTL and sends from a closed socket for the life of the process.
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
                # A rebind closes the old socket under us; keep serving the new one.
                if not self._running:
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
            # A BBMD relayed this from a device it can reach and we cannot.
            # The origin is the device's real address, but the only way back
            # is through the BBMD, so remember it as the route.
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

        if pdu_type == 0x30 and (apdu[0] & 0x08) and len(apdu) >= 4:
            # Segmented ComplexACK: the service choice is replaced by a sequence
            # number and window size, and the payload arrives over several APDUs.
            self._handle_segment(apdu, addr)
            return

        if pdu_type in (0x20, 0x30, 0x50, 0x60, 0x70) and len(apdu) >= 2:
            invoke = apdu[1]
            with self._pending_lock:
                slot = self._pending.get(invoke)
            if slot is None:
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
                # Reject-PDU (clause 20.1.5): type, original invoke ID, reason.
                # Keeping the reason in the message lets the caller tell a
                # definitive "I do not implement this service" (reason 9) from
                # a recoverable "that request was too big" (reason 7).  It is
                # the *third* octet; reading the second one took the invoke ID
                # for the reason, so the two were told apart at random.
                reason = apdu[2] if len(apdu) > 2 else None
                label = REJECT_REASONS.get(reason, "unknown")
                slot["error"] = BacnetError(
                    f"Request rejected by device (reason {reason}: {label})")
            else:
                slot["error"] = BacnetError("Request aborted by device")
            slot["event"].set()

    def _handle_segment(self, apdu: bytes, addr):
        """Accumulate one segment of a segmented ComplexACK and acknowledge it.

        The last segment is recognised by asking the request's own parser whether
        the buffer is now a complete APDU.  BACnet has no explicit "final
        segment" flag -- the receiver is expected to know the shape of what it
        asked for -- and for RPM the closing tags make that unambiguous.
        """
        invoke, seq, window = apdu[1], apdu[2], apdu[3]
        payload = apdu[4:]
        with self._pending_lock:
            slot = self._pending.get(invoke)
            if slot is None:
                return
            buf = slot.get("segments")
            if buf is None:
                buf = slot["segments"] = {"next": 0, "data": b""}
        if seq == buf["next"]:
            buf["data"] += payload
            buf["next"] = seq + 1
        elif seq > buf["next"]:
            # Out of order: re-acknowledge the last good segment and wait.
            self._send_segment_ack(addr, invoke, buf["next"] - 1, 1, slot.get("route"))
            return

        self._send_segment_ack(addr, invoke, seq, 1, slot.get("route"))

        parser = slot.get("segment_parser")
        if parser is None:
            return
        try:
            result = parser(buf["data"])
        except Exception:  # noqa: BLE001 - incomplete buffer, keep waiting
            return
        slot["value"] = result
        slot["event"].set()

    def _send_segment_ack(self, addr, invoke: int, seq: int, window: int,
                          route=None):
        # SegmentACK: PDU type 4, server bit clear (we are the client),
        # negative-ack clear, then invoke-id / sequence-number / window-size.
        ack = bytes([0x40, invoke & 0xFF, seq & 0xFF, window & 0xFF])
        sock, dest, kwargs = route if route else (self.sock, addr, {})
        try:
            sock.sendto(self._bvlc(BVLC_UNICAST, self._npdu(ack, **kwargs)), dest)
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
            A BBMD relayed the broadcast (BVLC-Forwarded-NPDU).  The device is
            not on our subnet at all; every reply has to go back through the
            BBMD, addressed to the device.
        ``local_port``
            Which of our sockets heard it.  A device that filters on the source
            address of the request only answers that socket.
        """
        key = (addr[0], int(addr[1]), int(info.get("device_instance") or 0))
        entry = {"snet": info.get("snet"), "sadr": info.get("sadr"),
                 "via": tuple(via) if via else None,
                 "local_port": local_port, "seen": time.time()}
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
        """
        try:
            base = (str(address[0]), int(address[1]))
        except (TypeError, IndexError, ValueError):
            return None
        try:
            inst = int(device) if device is not None else 0
        except (TypeError, ValueError):
            inst = 0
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

        With a device instance this is exact.  Without one -- a caller that
        only knows the address -- fall back to the newest route heard from that
        address.  That keeps single-device code (and a plain controller) working
        while still never confusing two devices behind one router when the
        instance *is* known.
        """
        key = self._route_key(address, device)
        if key is None:
            return {}
        with self._route_lock:
            entry = self._routes.get(key)
        if entry is not None:
            return dict(entry)
        if device is not None:
            # A route learned before we knew the instance, keyed by address.
            with self._route_lock:
                entry = self._routes.get(key[:2])
            if entry is not None:
                return dict(entry)
        matches = self._routes_for_address(address)
        return dict(matches[0][1]) if matches else {}

    def _send_plan(self, address, device=None) -> tuple:
        """Ordered list of ``(socket, destination, npdu_kwargs)`` to try.

        The order is deliberate.  A routed or relayed device is tried with its
        routing information first, because a bare unicast to a router is not
        merely suboptimal -- it is dropped without a reply.  A plain device is
        tried on the socket that heard it, then on 47808 (some stacks only
        accept requests sourced from the well-known port), then out of every
        adapter in turn for a multi-homed host.

        Returns ``(plan, pinned)``.  ``pinned`` is true when the first rung is
        the route that last worked for this device, in which case the caller
        gives it the whole timeout instead of an equal share.
        """
        host = str(address[0])
        try:
            port = int(address[1])
        except (TypeError, IndexError, ValueError):
            port = DEFAULT_PORT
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

        # A route that has already carried a confirmed request is worth
        # trusting: trying it first means a write costs one round trip instead
        # of walking the whole ladder.  It stays first only for a few minutes,
        # so a device that moves is re-learned rather than stuck.
        pinned = False
        winner = route.get("winner")
        if winner and time.time() - winner.get("at", 0) < 300:
            add(winner.get("sock"), tuple(winner["dest"]), dict(winner["kwargs"]))
            pinned = bool(plan)

        # Prefer the socket that heard the device.
        preferred = None
        if route.get("local_port"):
            for entry in self.socks:
                if entry.get("port") == route["local_port"]:
                    preferred = entry["sock"]
                    break
        recv = next((e for e in self.socks if e.get("role") == "recv"), None)
        base = preferred or (recv["sock"] if recv else self.sock)

        snet, sadr = route.get("snet"), route.get("sadr")
        via = route.get("via")

        if via:
            # Behind a BBMD: address the device, send to the BBMD.
            add(base, tuple(via), {"dnet": snet, "dadr": sadr, "snet": 0})
            add(base, tuple(via), {"dnet": snet, "dadr": sadr, "snet": 0,
                                   "hop": 1})
        if snet is not None and sadr:
            # Behind a router: the IP is the router, the DNET is where the
            # device lives.
            add(base, (host, port), {"dnet": snet, "dadr": sadr, "snet": 0})
            add(base, (host, port), {"dnet": snet, "dadr": sadr, "snet": 0,
                                     "hop": 1})

        add(base, (host, port), {})
        if port != DEFAULT_PORT:
            add(base, (host, DEFAULT_PORT), {})
        for entry in self.socks:
            if entry.get("role") == "send" and not entry.get("loopback"):
                add(entry["sock"], (host, port), {})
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

    def _transact(self, build_apdu, address, timeout: float, retries: int,
                  label: str, segment_parser=None, device=None):
        """Send a confirmed request, walking the route ladder until one answers.

        Returns the slot value: ``{"ok": True}`` for a SimpleACK, the parsed
        ComplexACK, or ``{"rpm": [...]}`` for ReadPropertyMultiple.  Raises the
        last error if every strategy and retry fails.
        """
        last_error: Optional[Exception] = None
        plan, pinned = self._send_plan(address, device)
        if not plan:
            plan = [(self.sock, tuple(address), {})]
            pinned = False

        for attempt in range(max(0, retries) + 1):
            # The ladder must not multiply the timeout.  A silent device with
            # four candidate routes has to cost the same wall-clock as one with
            # a single route, or a scan of 500 devices becomes unusable.  Each
            # rung gets an equal share of what is left, with a floor so a rung
            # is never so short that a slow-but-alive device is written off.
            # The exception is a pinned rung: it has already answered, so it
            # gets the whole timeout and only falls back to the ladder if it
            # goes quiet.
            deadline = time.time() + timeout
            for index, (sock, dest, kwargs) in enumerate(plan):
                invoke = self._next_invoke()
                slot = {"event": threading.Event(), "value": None,
                        "error": None}
                if segment_parser is not None:
                    slot["segment_parser"] = segment_parser
                # A SegmentACK must leave the way the request did: same
                # socket (the device matches the peer port) and, behind a
                # router, the same DNET/DADR, or the router cannot deliver it.
                slot["route"] = (sock, dest, kwargs)
                with self._pending_lock:
                    self._pending[invoke] = slot

                apdu = build_apdu(invoke)
                npdu = self._npdu(apdu, expecting_reply=True, **kwargs)
                frame = self._bvlc(BVLC_UNICAST, npdu)
                strategy = self._strategy_name(kwargs)
                started = time.time()
                try:
                    sock.sendto(frame, dest)
                except OSError as exc:
                    with self._pending_lock:
                        self._pending.pop(invoke, None)
                    # A rung that could not even send (Windows refuses a
                    # socket bound to one adapter sending to another subnet
                    # or to 127.0.0.1: WinError 10049 / 10051) says nothing
                    # about the device.  It must not replace a timeout from a
                    # rung that did send: the server counts only timeouts as
                    # silence, so an offline device then never went quiet and
                    # every poll walked hundreds of single reads.
                    if not isinstance(last_error, BacnetTimeout):
                        last_error = BacnetError(f"Send failed: {exc}")
                    self._record_attempt(address, strategy, False,
                                         (time.time() - started) * 1000)
                    continue

                remaining = max(0.0, deadline - time.time())
                if pinned and index == 0:
                    wait = remaining
                else:
                    rungs_left = max(1, len(plan) - index)
                    wait = remaining if rungs_left == 1 else max(0.25,
                                                                 remaining / rungs_left)
                if slot["event"].wait(wait):
                    with self._pending_lock:
                        self._pending.pop(invoke, None)
                    self._record_attempt(address, strategy, True,
                                         (time.time() - started) * 1000)
                    if slot["error"]:
                        last_error = slot["error"]
                        # A Reject or Abort is the device answering the service
                        # itself -- definitive for this address, so do not spend
                        # another rung (and another 250 ms) asking the same
                        # question a different way.  A plain Error PDU is left
                        # to walk the ladder: on a routed segment it can mean
                        # "wrong DNET on this rung", which the next rung fixes.
                        message = str(slot["error"]).lower()
                        if "reject" in message or "abort" in message:
                            break
                        continue
                    self._pin_route(address, sock, dest, kwargs, device)
                    result = slot["value"]
                    if isinstance(result, dict) and result.get("ok"):
                        return result
                    return result

                with self._pending_lock:
                    self._pending.pop(invoke, None)
                self._record_attempt(address, strategy, False,
                                     (time.time() - started) * 1000)
                last_error = BacnetTimeout(
                    f"No reply from {address[0]}:{address[1]} for {label} "
                    f"({strategy})"
                )
                if pinned and index == 0:
                    # The pinned route has gone quiet.  Drop it and walk the
                    # full ladder on the next pass rather than trusting it.
                    self._clear_pin(address, device)
                    plan, pinned = self._send_plan(address, device)
                    deadline = time.time() + timeout

        raise last_error or BacnetTimeout(f"{label} timed out")

    def _resolve_route_key(self, address, device=None):
        """The key of the route actually stored for this device/address."""
        key = self._route_key(address, device)
        if key is None:
            return None
        with self._route_lock:
            if key in self._routes:
                return key
            if device is not None and key[:2] in self._routes:
                return key[:2]
        matches = self._routes_for_address(address)
        return matches[0][0] if matches else key

    def _pin_route(self, address, sock, dest, kwargs, device=None) -> None:
        """Remember the rung that just carried a confirmed request."""
        key = self._resolve_route_key(address, device)
        if key is None:
            return
        with self._route_lock:
            entry = self._routes.setdefault(key, {})
            entry["winner"] = {"sock": sock, "dest": tuple(dest),
                               "kwargs": dict(kwargs), "at": time.time()}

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
        plan, _pinned = self._send_plan(address, instance)
        for sock, dest, kwargs in plan:
            invoke = self._next_invoke()
            slot = {"event": threading.Event(), "value": None, "error": None}
            with self._pending_lock:
                self._pending[invoke] = slot
            apdu = bytes([0x00, 0x05, invoke, 0x0C])
            apdu += enc.ctx_objid(0, 8, instance)
            apdu += enc.ctx_uint(1, 77)          # object-name
            frame = self._bvlc(BVLC_UNICAST,
                               self._npdu(apdu, expecting_reply=True, **kwargs))
            started = time.time()
            outcome = "no reply"
            value = None
            try:
                sock.sendto(frame, dest)
                # One second per rung: the operator is watching this run, and
                # a device that is going to answer at all answers in far less.
                if slot["event"].wait(min(1.0, max(0.5, self.timeout))):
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
                "ms": round((time.time() - started) * 1000, 1),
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
        if route.get("via"):
            return ("This device was relayed by a BBMD at %s:%s, so it is not on "
                    "this subnet. Replies must go back through the BBMD."
                    % (route["via"][0], route["via"][1]))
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
                    "requests from port 47808." % tried)
        return ("Answered Who-Is but did not answer ReadProperty. Usually a "
                "firewall dropping unicast UDP 47808, NAT, or a device still "
                "booting.")

    # ------------------------------------------------------------------
    # BBMD / foreign device
    # ------------------------------------------------------------------
    def _bvlc_request(self, bbmd, function: int, payload: bytes,
                      expect: int, timeout: float = 3.0) -> bytes:
        """Send a BVLC request and wait for the matching BVLC reply."""
        self.sock.sendto(self._bvlc(function, payload), bbmd)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                fn, data, _addr = self._bvlc_inbox.get(
                    timeout=max(0.02, deadline - time.time()))
            except queue.Empty:
                break
            if fn == expect:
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
        self.sock.sendto(self._bvlc(BVLC_DISTRIBUTE_BROADCAST, npdu), bbmd)

    def start_foreign_registration(self, bbmd, ttl: int = 300) -> dict:
        """Register and keep the registration alive in the background.

        The registration is renewed every half TTL.  A renewal that fails
        (BBMD unreachable, or it NAKs) is recorded, not hidden: the BBMD drops
        the entry TTL + 30 s after the last success (clause J.5.2.3), and the
        status must say so before then rather than keep reading "registered".
        """
        previous = getattr(self, "_foreign", None)
        # Moving to another BBMD: leave the old one's table, or it keeps
        # forwarding its subnet's broadcasts here for a whole TTL.
        self.stop_foreign_registration(
            unregister=bool(previous) and tuple(previous["bbmd"]) != tuple(bbmd))
        result = self.register_foreign_device(bbmd, ttl)
        if not result["ok"]:
            return result
        now = time.time()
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
                    foreign["renewed_at"] = time.time()
                    foreign["renewals"] += 1
                    foreign["last_error"] = None
                else:
                    foreign["last_error"] = f"BBMD refused the renewal: {reply['message']}"

        self._foreign_thread = threading.Thread(target=renew, daemon=True,
                                                name="bacpro-fd-renew")
        self._foreign_thread.start()
        return result

    def _own_address_towards(self, bbmd) -> tuple:
        """The (ip, port) a BBMD sees this client's BVLC requests come from."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(tuple(bbmd))
            ip = probe.getsockname()[0]
        finally:
            probe.close()
        return ip, self.sock.getsockname()[1]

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
        now = time.time()
        since = now - foreign["renewed_at"]
        return {
            "bbmd": f"{foreign['bbmd'][0]}:{foreign['bbmd'][1]}",
            "ttl": foreign["ttl"],
            "age": round(now - foreign["registered_at"], 1),
            "renewed_age": round(since, 1),
            "renewals": foreign["renewals"],
            # The BBMD keeps an entry for TTL + 30 s (clause J.5.2.3).
            "expires_in": round(max(0.0, foreign["ttl"] + 30 - since), 1),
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
            label = ERROR_CODES.get(error_code, f"code {error_code}")
            return BacnetError(
                f"Device rejected request: {label} (class {error_class}, code {error_code})",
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

        ASHRAE 135 clause 16.10.1 defines those parameters as context-tagged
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
            return senders[0]["sock"]

        for entry in ([] if unicast_only else senders):
            sock = entry["sock"]
            # Limited broadcast still helps on a flat, single-subnet job, and
            # sending it from every adapter means a multi-homed laptop reaches
            # all of its subnets rather than only the default-route one.
            plan.append((sock, ("255.255.255.255", DEFAULT_PORT)))
            own = entry.get("broadcast")
            if own and own != "255.255.255.255":
                plan.append((sock, (own, DEFAULT_PORT)))

        # Extra broadcasts the operator typed, plus anything the caller passed.
        extra = []
        for addr in ([] if unicast_only else list(broadcasts or [])):
            if addr:
                extra.append((addr, DEFAULT_PORT))
        for addr in (netinfo.directed_broadcasts()
                     if auto_broadcast and not unicast_only else []):
            candidate = (addr, DEFAULT_PORT)
            if candidate not in extra:
                extra.append(candidate)
        for dest in extra:
            if dest not in [d for _, d in plan]:
                plan.append((senders[0]["sock"], dest))

        for dest in explicit:
            plan.append((sender_for(str(dest[0])), dest))

        # Also fire the Who-Is from the receiving socket itself.  A device is
        # free to answer the BVLC source port of the request, and that port is
        # this receiver -- so the reply is delivered even when 47808 is held by
        # the site's own BACnet software (the normal case on a BAS server) and
        # even when Windows Firewall blocks unsolicited inbound 47808, because
        # a reply to an outbound datagram is permitted by the stateful filter.
        receiver_entry = next((e for e in sockets if e.get("role") == "recv"), None)
        if receiver_entry:
            for _sock, dest in list(plan):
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
                return (str(host), DEFAULT_PORT)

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
                                if not unicast_only and (host == "255.255.255.255"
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
        start = time.time()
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
        while time.time() < deadline:
            time.sleep(0.02)
            with self._iam_lock:
                fresh = self._iams[processed:]
                processed = len(self._iams)
            for record in fresh:
                ident = (record.get("device_instance"), record.get("address"),
                         record.get("port"))
                if ident not in seen_keys:
                    seen_keys.add(ident)
                    last_new = time.time()
                answered.add(_endpoint(record.get("address"), record.get("port")))
            now = time.time()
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
    def _next_invoke(self) -> int:
        with self._pending_lock:
            for _ in range(255):
                self._invoke = (self._invoke % 255) + 1
                if self._invoke not in self._pending:
                    return self._invoke
        return random.randint(1, 255)

    def read_property(self, address: tuple, obj_type: int, instance: int,
                      prop_id: int, array_index: Optional[int] = None,
                      timeout: Optional[float] = None, retries: int = 1,
                      device: Optional[int] = None):
        timeout = self.timeout if timeout is None else timeout

        def build(invoke):
            apdu = bytes([0x00, 0x05, invoke, 0x0C])  # Confirmed-Request, ReadProperty
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            return apdu

        result = self._transact(
            build, address, timeout, retries,
            f"ReadProperty {obj_type}:{instance} property {prop_id}",
            device=device)
        return result["value"] if isinstance(result, dict) else result

    def read_property_multiple(self, address: tuple, specs,
                               timeout: Optional[float] = None, retries: int = 0,
                               device: Optional[int] = None):
        """Read many properties in one request (Clause 15.7 ReadPropertyMultiple).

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
    def write_property(self, address: tuple, obj_type: int, instance: int,
                       prop_id: int, value, priority=None,
                       array_index=None, timeout=None, retries: int = 0,
                       device: Optional[int] = None):
        """Write a property.  ``value=None`` relinquishes the priority slot."""
        timeout = self.timeout if timeout is None else timeout

        def build(invoke):
            apdu = bytes([0x00, 0x05, invoke, 0x0F])
            apdu += enc.ctx_objid(0, obj_type, instance)
            apdu += enc.ctx_uint(1, prop_id)
            if array_index is not None:
                apdu += enc.ctx_uint(2, array_index)
            apdu += enc.encode_write_value(obj_type, value)
            if priority is not None:
                apdu += enc.ctx_uint(4, priority)
            return apdu

        self._transact(build, address, timeout, retries,
                       f"WriteProperty {obj_type}:{instance} property {prop_id}",
                       device=device)
        return True
