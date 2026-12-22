"""Record real exchanges and hand them to tshark (Wireshark's dissectors).

Capturing on a loopback adapter needs privileges a CI runner does not have,
so the exchanges are recorded in the middle instead: a UDP or TCP relay on
loopback that forwards every byte unchanged and keeps a copy, or the byte
log of a serial line.  The records are written as a classic pcap file:

* BACnet/IP and Modbus RTU as IPv4/UDP datagrams (LINKTYPE_RAW, 101),
* Modbus TCP as IPv4/TCP segments with a handshake and consistent
  sequence numbers, so tshark reassembles them as it would a capture,
* MS/TP as LINKTYPE_BACNET_MS_TP (165), one frame per record, split out of
  the serial byte stream here (not by bacpro's own receiver).

tshark then dissects the file with its own BVLL/NPDU/APDU, Modbus/TCP,
Modbus RTU and MS/TP dissectors: an independent decoder.
"""
from __future__ import annotations

import os
import select
import shutil
import socket
import struct
import subprocess
import threading
import time

LINKTYPE_RAW = 101
LINKTYPE_MSTP = 165


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def _ip(proto: int, src: str, dst: str, payload: bytes, ident: int) -> bytes:
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), ident & 0xFFFF, 0x4000,
                         64, proto, 0, socket.inet_aton(src), socket.inet_aton(dst))
    header = header[:10] + struct.pack("!H", _checksum(header)) + header[12:]
    return header + payload


def udp_packet(src, dst, payload: bytes, ident: int = 0) -> bytes:
    """An IPv4/UDP datagram from ``src`` (host, port) to ``dst``."""
    udp = struct.pack("!HHHH", src[1], dst[1], 8 + len(payload), 0) + payload
    pseudo = (socket.inet_aton(src[0]) + socket.inet_aton(dst[0])
              + struct.pack("!BBH", 0, 17, len(udp)))
    csum = _checksum(pseudo + udp) or 0xFFFF
    udp = udp[:6] + struct.pack("!H", csum) + udp[8:]
    return _ip(17, src[0], dst[0], udp, ident)


class TcpFlow:
    """IPv4/TCP segments of one connection, sequence numbers kept right."""

    def __init__(self, client, server):
        self.ends = {"c": client, "s": server}
        self.seq = {"c": 1000, "s": 50000}
        self.ident = 1

    def _segment(self, side, flags, payload=b""):
        src = self.ends[side]
        dst = self.ends["s" if side == "c" else "c"]
        other = "s" if side == "c" else "c"
        ack = self.seq[other] if flags & 0x10 else 0
        tcp = struct.pack("!HHIIBBHHH", src[1], dst[1], self.seq[side], ack,
                          5 << 4, flags, 65535, 0, 0) + payload
        pseudo = (socket.inet_aton(src[0]) + socket.inet_aton(dst[0])
                  + struct.pack("!BBH", 0, 6, len(tcp)))
        tcp = tcp[:16] + struct.pack("!H", _checksum(pseudo + tcp)) + tcp[18:]
        self.ident += 1
        return _ip(6, src[0], dst[0], tcp, self.ident)

    def handshake(self):
        """SYN, SYN-ACK, ACK; a SYN takes one sequence number."""
        self.seq["c"] -= 1
        self.seq["s"] -= 1
        out = [self._segment("c", 0x02)]
        self.seq["c"] += 1
        out.append(self._segment("s", 0x12))
        self.seq["s"] += 1
        out.append(self._segment("c", 0x10))
        return out

    def data(self, side, payload: bytes):
        packet = self._segment(side, 0x18, payload)
        self.seq[side] += len(payload)
        return packet


class Pcap:
    def __init__(self, linktype: int):
        self.linktype = linktype
        self.records: list[tuple[float, bytes]] = []

    def add(self, data: bytes, at: float | None = None):
        self.records.append((time.time() if at is None else at, data))

    def save(self, path: str):
        with open(path, "wb") as fh:
            fh.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, self.linktype))
            for at, data in self.records:
                sec = int(at)
                usec = int((at - sec) * 1e6)
                fh.write(struct.pack("<IIII", sec, usec, len(data), len(data)) + data)


def mstp_frames(stream: bytes) -> list[bytes]:
    """Whole MS/TP frames (preamble to last CRC octet) in a serial stream.

    Header: 55 FF type dest src len(2) hcrc; then, when len > 0, len data
    octets and a two-octet data CRC.  Octets between frames are skipped.
    """
    out = []
    pos = 0
    while True:
        start = stream.find(b"\x55\xff", pos)
        if start < 0 or start + 8 > len(stream):
            return out
        length = struct.unpack(">H", stream[start + 5:start + 7])[0]
        end = start + 8 + (length + 2 if length else 0)
        if end > len(stream):
            return out
        out.append(stream[start:end])
        pos = end


class UdpTap:
    """A loopback UDP relay: clients send to ``port``; each datagram goes on
    to ``upstream`` unchanged and the answers come back to the client that
    sent last.  ``log`` holds ``(time, "c2s" | "s2c", client, payload)``."""

    def __init__(self, upstream):
        self.upstream = upstream
        self.front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.front.bind(("127.0.0.1", 0))
        self.port = self.front.getsockname()[1]
        self.back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.back.bind(("127.0.0.1", 0))
        self.client = None
        self.log: list = []
        self._running = True
        self._thread = threading.Thread(target=self._run, name="udp-tap", daemon=True)
        self._thread.start()

    def _run(self):
        while self._running:
            try:
                ready, _, _ = select.select([self.front, self.back], [], [], 0.05)
            except (OSError, ValueError):
                return
            for sock in ready:
                try:
                    data, addr = sock.recvfrom(65535)
                except OSError:
                    continue
                if sock is self.front:
                    self.client = addr
                    self.log.append((time.time(), "c2s", addr, data))
                    self.back.sendto(data, self.upstream)
                elif self.client:
                    self.log.append((time.time(), "s2c", self.client, data))
                    self.front.sendto(data, self.client)

    def pcap(self) -> Pcap:
        """The exchange as the client saw it: client <-> 127.0.0.1:port."""
        cap = Pcap(LINKTYPE_RAW)
        server = ("127.0.0.1", self.port)
        for n, (at, way, client, data) in enumerate(list(self.log)):
            src, dst = (client, server) if way == "c2s" else (server, client)
            cap.add(udp_packet(src, dst, data, n), at)
        return cap

    def stop(self):
        self._running = False
        self._thread.join(timeout=2)
        self.front.close()
        self.back.close()


class TcpTap:
    """A loopback TCP relay to ``upstream``.  ``log`` holds
    ``(time, connection number, "c" | "s", client address, chunk)``."""

    def __init__(self, upstream):
        self.upstream = upstream
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.log: list = []
        self._lock = threading.Lock()
        self._running = True
        self._conns = 0
        self._socks: list = []
        threading.Thread(target=self._accept, name="tcp-tap", daemon=True).start()

    def _accept(self):
        self.listener.settimeout(0.1)
        while self._running:
            try:
                front, addr = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            back = socket.create_connection(self.upstream, timeout=5)
            for sock in (front, back):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._socks += [front, back]
            self._conns += 1
            threading.Thread(target=self._pump, args=(self._conns, addr, front, back),
                             daemon=True).start()

    def _pump(self, number, addr, front, back):
        side = {front: "c", back: "s"}
        peer = {front: back, back: front}
        while self._running:
            try:
                ready, _, _ = select.select([front, back], [], [], 0.05)
            except (OSError, ValueError):
                return
            for sock in ready:
                try:
                    data = sock.recv(65535)
                except OSError:
                    data = b""
                if not data:
                    for s in (front, back):
                        try:
                            s.close()
                        except OSError:
                            pass
                    return
                with self._lock:
                    self.log.append((time.time(), number, side[sock], addr, data))
                peer[sock].sendall(data)

    def pcap(self) -> Pcap:
        cap = Pcap(LINKTYPE_RAW)
        flows = {}
        server = ("127.0.0.1", self.port)
        for at, number, side, addr, data in list(self.log):
            flow = flows.get(number)
            if flow is None:
                flow = flows[number] = TcpFlow(addr, server)
                for packet in flow.handshake():
                    cap.add(packet, at - 0.001)
            cap.add(flow.data(side, data), at)
        return cap

    def stop(self):
        self._running = False
        for sock in self._socks + [self.listener]:
            try:
                sock.close()
            except OSError:
                pass


def tshark_path():
    return shutil.which("tshark")


def dissect(cap: Pcap, decode_as: list[str], tmpdir: str,
            name: str = "capture.pcap", prefs: tuple = ()) -> list[dict]:
    """Run tshark over ``cap`` and return one dict per packet:

    ``fields``: field name -> list of shown values (every occurrence),
    ``texts``: the shown text of unnamed items (e.g. "Priority: (Unsigned) 8",
    which the BACnet dissector does not give a field name),
    ``malformed``: tshark marked the packet malformed,
    ``expert``: (severity, message) of each expert item,
    ``protocols``: frame.protocols.

    ``prefs`` are tshark ``-o`` preferences, e.g. "mbtcp.tcp.port:5020": the
    Modbus dissectors tell a request from a response by their port
    preference, not by Decode As.
    """
    import xml.etree.ElementTree as ET

    path = os.path.join(tmpdir, name)
    cap.save(path)
    cmd = ["tshark", "-r", path, "-n", "-T", "pdml"]
    for pref in prefs:
        cmd += ["-o", pref]
    for rule in decode_as:
        cmd += ["-d", rule]
    out = subprocess.run(cmd, capture_output=True, timeout=120, check=True)
    root = ET.fromstring(out.stdout)
    rows = []
    for packet in root.iter("packet"):
        fields: dict = {}
        texts = []
        malformed = False
        expert = []
        for node in packet.iter():
            if node.tag not in ("field", "proto"):
                continue
            fname = node.get("name", "")
            if fname.startswith("_ws.malformed"):
                malformed = True
            if fname == "_ws.expert":
                sev = msg = ""
                for child in node.iter("field"):
                    if child.get("name") == "_ws.expert.severity":
                        sev = child.get("show", "")
                    elif child.get("name") == "_ws.expert.message":
                        msg = child.get("show", "")
                expert.append((sev, msg))
            if node.tag != "field":
                continue
            if fname:
                fields.setdefault(fname, []).append(node.get("show", ""))
            elif node.get("show"):
                texts.append(node.get("show"))
        rows.append({"fields": fields, "texts": texts, "malformed": malformed,
                     "expert": expert,
                     "number": (fields.get("frame.number") or ["?"])[0],
                     "protocols": (fields.get("frame.protocols") or [""])[0]})
    return rows


# Wireshark expert severities (epan/proto.h: PI_COMMENT ... PI_ERROR).
PI_WARN = 0x00600000
PI_ERROR = 0x00800000


def problems(rows: list[dict], allow: tuple = ()) -> list:
    """Malformed packets and expert items of warning or error severity whose
    message does not contain one of ``allow``."""
    bad = []
    for row in rows:
        if row["malformed"]:
            bad.append((row["number"], "malformed", row["protocols"]))
        for severity, message in row["expert"]:
            try:
                level = int(severity, 0)
            except ValueError:
                continue
            if level >= PI_WARN and not any(a in message for a in allow):
                bad.append((row["number"], hex(level), message))
    return bad
