"""One confirmed request, one transaction (from claude/vigilant-pasteur-20dy6u
d702117 and 89af500, plus the 1.10 audit).

* An invoke ID is reserved the moment it is handed out, so two threads can
  never be given the same one, and with all 255 in use a request waits for
  one to free up instead of taking a random, possibly shared, ID.
* A reply to an earlier attempt that lands after its share of the timeout
  still completes the request (on an MS/TP trunk that is the normal case),
  instead of being dropped and waited out a second time.
* A write is sent on exactly one rung, pinned or not.
"""
import socket
import struct
import threading
import time

import bacnet.client as bc
from bacnet import encoding as enc
from bacnet.simulator import BacnetSimulator

from conftest import free_port


def _bvlc(payload):
    return bytes([0x81, 0x0A]) + struct.pack(">H", len(payload) + 4) + payload


class SlowDevice:
    """A plain B/IP device that answers every confirmed request after delay."""

    def __init__(self, delay):
        self.delay = delay
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.requests = 0
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self.sock.settimeout(0.2)
        while self._running:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            info = bc.BacnetClient._parse_npdu_full(data[4:])
            if not info or not info["apdu"] or (info["apdu"][0] & 0xF0) != 0x00:
                continue
            self.requests += 1
            ack = bytes([0x30, info["apdu"][2], 0x0C]) + enc.ctx_objid(0, 8, 5)
            ack += enc.ctx_uint(1, 77) + bytes([0x3E]) + enc.enc_string("Slow")
            ack += bytes([0x3F])

            def later(frame=_bvlc(bytes([0x01, 0x00]) + ack), to=addr):
                time.sleep(self.delay)
                try:
                    self.sock.sendto(frame, to)
                except OSError:
                    pass
            threading.Thread(target=later, daemon=True).start()

    def close(self):
        self._running = False
        self.sock.close()


def test_invoke_ids_are_reserved_and_never_shared():
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        ids = [client._next_invoke() for _ in range(255)]
        assert len(set(ids)) == 255
        got = {}
        thread = threading.Thread(target=lambda: got.update(id=client._next_invoke()))
        thread.start()
        time.sleep(0.2)
        assert "id" not in got, "with every ID in use the request must wait"
        with client._pending_lock:
            client._pending.pop(ids[100], None)
        thread.join(3)
        assert got.get("id") == ids[100]
    finally:
        with client._pending_lock:
            client._pending.clear()
        client.close()


def test_a_reserved_id_accepts_no_reply():
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        invoke = client._next_invoke()
        ack = bytes([0x20, invoke, 0x0F])
        client._process_npdu(bytes([0x01, 0x00]) + ack, ("127.0.0.1", 47808))
        with client._pending_lock:
            slot = client._pending.get(invoke)
        assert slot is not None and slot["value"] is None
    finally:
        with client._pending_lock:
            client._pending.clear()
        client.close()


def test_late_reply_to_an_earlier_attempt_completes_the_read():
    device = SlowDevice(delay=0.7)
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        started = time.time()
        value = client.read_property(("127.0.0.1", device.port), 8, 5, 77,
                                     timeout=0.5, retries=1)
        elapsed = time.time() - started
        assert value == "Slow"
        assert elapsed < 1.0, f"waited out the retry: {elapsed:.2f}s"
    finally:
        client.close()
        device.close()


def test_a_write_is_sent_on_one_rung_even_unpinned():
    client = bc.BacnetClient(port=free_port(), timeout=1.0, demo_target=False)
    extra = client._bind_sender({"ip": "127.0.0.1", "broadcast": None, "name": "x"})
    extra["role"] = "send"
    client.socks.append(extra)
    threading.Thread(target=client._recv_loop, args=(extra["sock"],),
                     daemon=True).start()
    sim = BacnetSimulator(port=free_port(), latency=0.8)
    sim.start()
    time.sleep(0.2)
    addr = ("127.0.0.1", sim.port)
    try:
        plan, pinned = client._send_plan(addr)
        assert len(plan) >= 2 and not pinned

        def build(invoke):
            return (bc.confirmed_header(invoke, 0x0F) + enc.ctx_objid(0, 2, 101)
                    + enc.ctx_uint(1, 85) + enc.encode_write_value(2, 21.0)
                    + enc.ctx_uint(4, 8))
        before = len(sim.write_log)
        client._transact(build, addr, 1.0, 0, "WriteProperty 2:101", write=True)
        time.sleep(1.0)
        assert len(sim.write_log) - before == 1, sim.write_log[before:]
    finally:
        client.close()
        sim.stop()
