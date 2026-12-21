"""tools/bench.py's rig answers through its loss and latency wrapper.

The rig puts each simulator's socket behind a wrapper that drops and counts
datagrams.  It swapped ``sim.sock`` after start(); since the simulator's
loop keeps its own socket and ends when ``sim.sock`` is replaced (7e5de89,
so stop() cannot race it), the simulator stopped reading at once, every
bench and soak request timed out, and the rig counted 0 datagrams in.  The
benchmark then measured a dead simulator, not bacpro.

The Who-Is here is written out byte by byte (BVLC Original-Unicast-NPDU,
NPDU version 1, unconfirmed Who-Is with no range); clause not verified.
"""
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import bench  # noqa: E402

WHO_IS = bytes([0x81, 0x0A, 0x00, 0x08, 0x01, 0x00, 0x10, 0x08])


def _ask(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(3)
    try:
        s.sendto(WHO_IS, ("127.0.0.1", port))
        data, _ = s.recvfrom(2048)
        return data
    finally:
        s.close()


def test_the_rig_answers_a_who_is_and_counts_it():
    rig = bench.Rig({"kind": "bacnet", "count": 1, "latency_ms": 0, "loss_pct": 0})
    try:
        reply = _ask(rig.ports[0])
    finally:
        stats = rig.stop()
    assert reply[:1] == b"\x81", reply.hex()
    # Unconfirmed request PDU, service 0 (I-Am).
    assert b"\x10\x00" in reply, reply.hex()
    assert stats["datagrams_in"] >= 1, stats
    assert stats["datagrams_out"] >= 1, stats


def test_the_rig_answers_with_latency():
    rig = bench.Rig({"kind": "bacnet", "count": 1, "latency_ms": 40, "loss_pct": 0})
    try:
        reply = _ask(rig.ports[0])
    finally:
        stats = rig.stop()
    assert b"\x10\x00" in reply, reply.hex()
    assert stats["datagrams_in"] >= 1 and stats["max_in_flight"] >= 1, stats
