"""Stopping the demo network ends its reader thread quietly.

stop() closed the socket and set it to None while the reader thread was
between two calls on it, so the thread sometimes died with
"AttributeError: 'NoneType' object has no attribute 'recvfrom'" instead of
ending.  Harmless to the operator, but an exception in a thread is a defect,
and it showed up as a warning in the test suite.
"""
import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402,F401

from conftest import free_port  # noqa: E402


def test_stopping_while_frames_arrive_never_raises_in_the_reader_thread(monkeypatch):
    """The window is between the loop's check of the socket and its next
    call on it, so the loop must be busy: a sender keeps it turning."""
    from bacnet.simulator import BacnetSimulator
    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda args: raised.append(args.exc_value))
    who_is = bytes([0x81, 0x0B, 0x00, 0x08, 0x01, 0x20, 0x10, 0x08])
    for _ in range(30):
        sim = BacnetSimulator(port=free_port())
        sim.start()
        stop = threading.Event()

        def blast(port=sim.port):
            tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            while not stop.is_set():
                try:
                    tx.sendto(who_is, ("127.0.0.1", port))
                except OSError:
                    pass
            tx.close()
        sender = threading.Thread(target=blast, daemon=True)
        sender.start()
        time.sleep(0.02)
        sim.stop()
        stop.set()
        sender.join(2)
    time.sleep(0.6)            # every reader leaves its 0.25 s wait
    assert not raised, [repr(e) for e in raised[:3]]


class _StopsOnNextWait:
    """The simulator's socket, except that its next settimeout() stops the
    simulator first: stop() landing between the loop's check of the socket
    and its recvfrom(), which is where the suite saw the AttributeError."""

    def __init__(self, sim):
        self._real, self._sim, self.fired = sim.sock, sim, False

    def settimeout(self, value):
        self._real.settimeout(value)
        if not self.fired:
            self.fired = True
            self._sim.stop()

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_a_stop_between_the_check_and_the_read_ends_the_thread_quietly(monkeypatch):
    from bacnet.simulator import BacnetSimulator

    class Probe(BacnetSimulator):
        def _loop(self):
            # In the loop's own thread, before it first touches the socket.
            self.proxy = _StopsOnNextWait(self)
            self.sock = self.proxy
            super()._loop()

    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda args: raised.append(args.exc_value))
    sim = Probe(port=free_port())
    sim.start()
    sim._thread.join(3)
    assert not sim._thread.is_alive(), "the reader thread did not end"
    assert sim.proxy.fired, "the loop never came round to the socket"
    assert not raised, [repr(e) for e in raised[:3]]
