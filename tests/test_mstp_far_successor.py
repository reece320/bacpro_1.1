"""safety-review's MS/TP rule on the adopted stack: a next master far away.

With bacpro at MAC 1 and the only other master at MAC 60, bacpro must find
it by Poll For Master (one poll per token pass, working up from MAC 2) and
then keep the token circulating with it.  The other master is a scripted
node that answers Poll For Master and hands the token straight back.  This
checks bacpro's own state machine against a node it did not write; it is
not evidence of conformance on its own.
"""
import threading
import time

from bacnet.mstp import (FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL, FRAME_TOKEN,
                         FrameReceiver, MstpTransport, build_frame)
from bacnet.mstp_sim import make_bus


class ScriptNode:
    """A master at *mac* that answers Poll For Master and returns the token."""

    def __init__(self, port, mac):
        self.port = port
        self.mac = mac
        self.seen = []
        self.polled_by_pass = []
        self.running = True
        self._rx = FrameReceiver(this_station=mac)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while self.running:
            chunk = self.port.read(self.port.in_waiting or 1)
            if not chunk:
                time.sleep(0.001)
                continue
            for kind, frame in self._rx.feed(chunk, time.monotonic()):
                if kind != "frame":
                    continue
                self.seen.append((frame.frame_type, frame.dest, frame.src))
                if frame.dest != self.mac:
                    continue
                if frame.frame_type == FRAME_POLL_FOR_MASTER:
                    self.port.write(build_frame(FRAME_REPLY_TO_POLL, frame.src, self.mac))
                elif frame.frame_type == FRAME_TOKEN:
                    self.port.write(build_frame(FRAME_TOKEN, frame.src, self.mac))


def test_finds_a_successor_59_addresses_away_and_passes_it_the_token():
    ours, far = make_bus()
    node = ScriptNode(far, 60)
    transport = MstpTransport(ours, mac=1, max_master=127, listen_time=0.1)
    transport.start()
    try:
        deadline = time.time() + 15
        while time.time() < deadline and transport.status().get("next_station") != 60:
            time.sleep(0.05)
        assert transport.status().get("next_station") == 60, transport.status()
        before = sum(1 for f in node.seen if f[0] == FRAME_TOKEN and f[1] == 60)
        time.sleep(0.5)
        after = sum(1 for f in node.seen if f[0] == FRAME_TOKEN and f[1] == 60)
        assert after - before > 3, (before, after)
    finally:
        transport.stop()
        node.running = False


def test_while_searching_it_sends_at_most_one_poll_between_tokens():
    """Poll For Master goes out one address per token pass, never a burst
    that would hold the line while the ring waits."""
    ours, other = make_bus()
    node = ScriptNode(other, 60)
    transport = MstpTransport(ours, mac=1, max_master=127, listen_time=0.1)
    transport.start()
    try:
        deadline = time.time() + 15
        while time.time() < deadline and transport.status().get("next_station") != 60:
            time.sleep(0.05)
    finally:
        transport.stop()
        node.running = False
    # Between two tokens bacpro sent to MAC 60, at most one poll to others.
    run = 0
    worst = 0
    after_first_token = False
    for ftype, dest, src in node.seen:
        if src != 1:
            continue
        if ftype == FRAME_TOKEN and dest == 60:
            after_first_token = True
            worst = max(worst, run)
            run = 0
        elif ftype == FRAME_POLL_FOR_MASTER and after_first_token:
            run += 1
    assert worst <= 1, worst
