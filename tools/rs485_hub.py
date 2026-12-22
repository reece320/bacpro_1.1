"""A virtual RS-485 trunk made of pseudo-terminals (Linux / macOS).

Every station gets a serial port of its own (``/dev/pts/N``) that it opens
exactly like a USB converter -- with pyserial, with termios, with any BACnet
or Modbus stack.  The hub joins them into one half-duplex, multi-drop line:

* octets one station writes reach every other station once they have been on
  the wire (``len / baud * 10`` seconds), never the sender itself, unless
  that port is set to echo like a converter with its receiver always on;
* each station's baud rate (and parity) is read back from its own port
  settings, and octets sent with one setting and received with another are
  re-sampled bit by bit as a UART would (framing errors read as 0x00), so
  baud-rate detection and wrong-setting behaviour meet realistic garbage;
* an optional receive latency per port models a USB converter that holds
  octets before handing them to the PC (an FTDI chip's latency timer);
* two stations driving the line at once are counted as a collision, and the
  octets of both are garbled.

It exists to test bacpro against independent implementations -- the
open-source bacnet-stack, pymodbus, vendor simulators -- over the same
operating-system serial path a real converter uses.  See tools/interop_mstp.py.

Usage as a library::

    hub = Rs485Hub(["bacpro", "dev2", "dev5"], latency={"bacpro": 0.002})
    hub.start()
    hub.path("dev2")     # -> "/dev/pts/7": give this to the device stack
    ...
    hub.stop()

Usage from the shell (prints one port per station, runs until Ctrl-C)::

    python tools/rs485_hub.py bacpro dev2 dev5
"""
from __future__ import annotations

import array
import fcntl
import heapq
import os
import select
import struct
import sys
import termios
import threading
import time
import tty

# struct termios2 (asm-generic): 4 tcflag_t, c_line, c_cc[19], ispeed, ospeed
_TCGETS2 = 0x802C542A if sys.platform.startswith("linux") else None
_TERMIOS2 = "IIIIB19sII"

_SPEEDS = {getattr(termios, f"B{rate}"): rate for rate in
           (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400)
           if hasattr(termios, f"B{rate}")}


def port_baud(fd: int) -> int | None:
    """The baud rate the station configured on its end of the pty."""
    if _TCGETS2 is not None:
        try:
            buf = array.array("B", b"\0" * struct.calcsize(_TERMIOS2))
            fcntl.ioctl(fd, _TCGETS2, buf, True)
            fields = struct.unpack(_TERMIOS2, buf.tobytes())
            if fields[-1]:
                return int(fields[-1])
        except OSError:
            pass
    try:
        return _SPEEDS.get(termios.tcgetattr(fd)[5])
    except termios.error:
        return None


# Linux ptys refuse PARENB (EINVAL) or clear it, so the parity a station set
# cannot be read back from termios.  pyserial reports it here instead, as it
# applies its settings (see _track_pyserial_parity); the octets between two
# stations of different parity are then garbled the way a UART would.
_PARITY: dict = {}


def _track_pyserial_parity():
    try:
        import serial.serialposix as sp
    except ImportError:
        return
    if getattr(sp.Serial, "_hub_tracks_parity", False):
        return
    original = sp.Serial._reconfigure_port

    def reconfigure(self, *args, **kwargs):
        wanted = str(self._parity or "N")[:1]
        try:
            result = original(self, *args, **kwargs)
        except termios.error:
            # A pty refuses PARENB outright (EINVAL), where a USB serial
            # driver accepts it: apply the rest, keep the parity on record.
            if wanted == "N":
                raise
            self._parity = "N"
            try:
                result = original(self, *args, **kwargs)
            finally:
                self._parity = wanted
        try:
            _PARITY[os.path.realpath(self.port)] = wanted
        except Exception:  # noqa: BLE001
            pass
        return result

    sp.Serial._reconfigure_port = reconfigure
    sp.Serial._hub_tracks_parity = True


_track_pyserial_parity()


def port_parity(fd: int, path: str = "") -> str:
    """"N", "E" or "O": the parity the station set on its end of the pty."""
    recorded = _PARITY.get(os.path.realpath(path)) if path else None
    if recorded in ("N", "E", "O"):
        return recorded
    try:
        cflag = termios.tcgetattr(fd)[2]
    except termios.error:
        return "N"
    if not cflag & termios.PARENB:
        return "N"
    return "O" if cflag & termios.PARODD else "E"


def _parity_bit(octet: int, parity: str) -> int:
    ones = bin(octet).count("1") & 1
    return ones if parity == "E" else ones ^ 1


def _uart(data: bytes, tx_baud: int, tx_parity: str, rx_baud: int, rx_parity: str) -> bytes:
    """What a UART at *rx_baud* / *rx_parity* reads from octets sent at *tx_baud*.

    Simulated bit by bit, as on the wire: the sender's start bit, 8 data bits
    LSB first, parity bit and stop bit, back to back, then idle; the receiver
    waits for a falling edge, samples each bit in its middle at its own rate,
    and checks parity and the stop bit.  A framing or parity error is read as
    0x00 (what Linux hands a program without PARMRK), and the receiver then
    hunts for the next start bit -- which is how real wrong-speed garbage
    looks: mostly 0x00 and a few characteristic patterns, not random bytes.
    """
    bits = []
    for octet in data:
        bits.append(0)
        bits.extend((octet >> i) & 1 for i in range(8))
        if tx_parity != "N":
            bits.append(_parity_bit(octet, tx_parity))
        bits.append(1)
    bits.extend([1] * 24)
    n = len(bits)

    def level(x: float) -> int:
        i = int(x)
        return bits[i] if 0 <= i < n else 1

    step = tx_baud / float(rx_baud)        # one receiver bit, in sender bits
    hunt = min(step, 1.0) / 8.0
    out = bytearray()
    t = 0.0
    while t < n - 1:
        if level(t) == 1:
            t += hunt
            continue
        middle = t + step / 2.0
        if level(middle) != 0:                 # a glitch, not a start bit
            t += hunt
            continue
        value = 0
        for k in range(8):
            value |= level(middle + step * (k + 1)) << k
        position = middle + step * 9
        ok = True
        if rx_parity != "N":
            ok = level(position) == _parity_bit(value, rx_parity)
            position += step
        if level(position) != 1:
            ok = False                         # framing error
        out.append(value if ok else 0)
        t = position + step / 2.0
    return bytes(out)


class _Station:
    def __init__(self, name: str, latency: float, echo: bool):
        self.name = name
        self.latency = latency
        self.echo = echo
        self.master, self.slave = os.openpty()
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        _PARITY.pop(os.path.realpath(self.path), None)
        os.set_blocking(self.master, False)
        self.octets_sent = 0
        self.octets_received = 0
        self.unplugged = False

    def baud(self, default: int) -> int:
        return port_baud(self.slave) or default

    def parity(self) -> str:
        return port_parity(self.slave, self.path)


class Rs485Hub:
    def __init__(self, names, baud: int = 38400, latency: dict | None = None,
                 echo: dict | None = None):
        self.default_baud = int(baud)
        self.stations = {}
        for name in names:
            self.stations[name] = _Station(
                name, float((latency or {}).get(name, 0.0)), bool((echo or {}).get(name)))
        self._by_fd = {s.master: s for s in self.stations.values()}
        self._queue: list = []          # (due, seq, station, data)
        self._seq = 0
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._busy_until = 0.0
        self._busy_by: _Station | None = None
        self.collisions = 0
        self.collision_log: list = []     # (time, station, station it talked over)
        self.octets = 0
        self.taps: list = []            # callables(name, data, baud, time)

    def path(self, name: str) -> str:
        return self.stations[name].path

    def unplug(self, name: str):
        """Yank the station's USB cable: its open port now fails with EIO."""
        with self._lock:
            station = self.stations[name]
            self._by_fd.pop(station.master, None)
            for fd in (station.master, station.slave):
                try:
                    os.close(fd)
                except OSError:
                    pass
            station.unplugged = True

    def replug(self, name: str) -> str:
        """Plug it back in: a new port, which may come back under a new name."""
        with self._lock:
            old = self.stations[name]
            station = _Station(name, old.latency, old.echo)
            self.stations[name] = station
            self._by_fd[station.master] = station
            return station.path

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._run, name="rs485-hub", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
        for station in self.stations.values():
            if station.unplugged:
                continue
            for fd in (station.master, station.slave):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _schedule(self, due: float, station: _Station, data: bytes):
        self._seq += 1
        heapq.heappush(self._queue, (due, self._seq, station, data))

    def _on_octets(self, sender: _Station, data: bytes, now: float):
        baud = sender.baud(self.default_baud)
        parity = sender.parity()
        bits = 10.0 if parity == "N" else 11.0     # start, 8 data, [parity], stop
        wire = len(data) * bits / baud
        start = now
        if now < self._busy_until and self._busy_by is not sender:
            self.collisions += 1
            self.collision_log.append((now, sender.name,
                                       self._busy_by.name if self._busy_by else None))
            data = bytes(b ^ 0xA5 for b in data)
        if self._busy_by is sender:
            start = max(now, self._busy_until)
        end = start + wire
        self._busy_until = max(self._busy_until, end)
        self._busy_by = sender
        sender.octets_sent += len(data)
        self.octets += len(data)
        for tap in self.taps:
            try:
                tap(sender.name, data, baud, now)
            except Exception:  # noqa: BLE001
                pass
        # Octets reach the other stations one by one as each leaves the wire
        # (in half-millisecond slices), not as one block once the whole frame
        # has gone: a station timing the silence after it passed the token
        # must see the next station's first octet within a few bit times.
        octet_time = bits / baud
        slice_len = max(1, int(0.0005 / octet_time))
        for station in self.stations.values():
            if (station is sender and not station.echo) or station.unplugged:
                continue
            rx_baud = station.baud(self.default_baud)
            rx_parity = station.parity()
            payload = data if (rx_baud, rx_parity) == (baud, parity) else \
                _uart(data, baud, parity, rx_baud, rx_parity)
            scale = len(data) / max(1, len(payload))
            for offset in range(0, len(payload), slice_len):
                piece = payload[offset:offset + slice_len]
                arrived = start + (offset + len(piece)) * scale * octet_time
                self._schedule(arrived + station.latency, station, piece)

    def _deliver_due(self, now: float):
        while self._queue and self._queue[0][0] <= now:
            _due, _seq, station, data = heapq.heappop(self._queue)
            try:
                os.write(station.master, data)
                station.octets_received += len(data)
            except OSError:
                pass        # nobody has the port open: octets fall on the floor

    def _run(self):
        while self._running:
            fds = list(self._by_fd)
            now = time.perf_counter()
            timeout = 0.0005
            if self._queue:
                timeout = max(0.0, min(timeout, self._queue[0][0] - now))
            try:
                ready, _, _ = select.select(fds, [], [], timeout)
            except (OSError, ValueError):
                continue            # a station was unplugged mid-select
            now = time.perf_counter()
            for fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    continue
                station = self._by_fd.get(fd)
                if data and station is not None:
                    with self._lock:
                        self._on_octets(station, data, now)
            with self._lock:
                self._deliver_due(time.perf_counter())


def main(argv):
    names = argv or ["bacpro", "device"]
    hub = Rs485Hub(names).start()
    for name in names:
        print(f"{name:12s} {hub.path(name)}")
    print("Virtual RS-485 trunk running; Ctrl-C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        print(f"collisions: {hub.collisions}, octets: {hub.octets}")
        hub.stop()


if __name__ == "__main__":
    main(sys.argv[1:])
