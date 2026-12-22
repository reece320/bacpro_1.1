"""Balanced: requests in flight per controller follow how well it copes.

Decision A kept Balanced at 4 per controller, which costs nearly half the
speed of a large point list on a slow link.  On 22 Dec 2026 the owner chose
an adaptive limit instead: start at 4, rise to at most 8 while the replies are
clean, and return to 4 as soon as the controller shows strain:

* a reply was lost, or came only on a retry;
* the controller aborted for lack of buffers or resources;
* replies slow down as the limit rises: the controller is only queuing.

Gentle, Fast and controllers behind a router are unchanged.

The controllers here are scripted: they count the requests they hold at once
and never look at bacpro's own counters.
"""
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import bacnet.client as bc


class Controller:
    """Answers ReadProperty with REAL 21.5 after ``delay`` seconds.

    ``serial``: works on one request at a time (the rest queue).
    ``drop``: a function (request number) -> True to lose it.
    ``abort_over``: abort (out of resources) when it holds more than this.
    """

    def __init__(self, delay=0.02, serial=False, drop=None, abort_over=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.address = self.sock.getsockname()
        self.delay, self.serial, self.drop = delay, serial, drop
        self.abort_over = abort_over
        self.held = 0
        self.history = []           # requests held, at each arrival
        self.count = 0
        self._free_at = 0.0
        self._lock = threading.Lock()
        self._run = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self._run:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            apdu = data[6:]
            if not apdu or apdu[0] & 0xF0 != 0x00:
                continue
            invoke = apdu[2]
            with self._lock:
                self.count += 1
                if self.drop and self.drop(self.count):
                    self.history.append(("lost", self.held))
                    continue
                self.held += 1
                self.history.append(("read", self.held))
                now = time.monotonic()
                if self.abort_over and self.held > self.abort_over:
                    reply = bytes([0x71, invoke, 9])        # Abort, server, out-of-resources
                    self.history.append(("abort", self.held))
                else:
                    # ComplexACK, ReadProperty, AI 1 present-value, REAL 21.5
                    reply = (bytes([0x30, invoke, 0x0C]) + bytes.fromhex("0c00000001")
                             + bytes.fromhex("1955") + bytes.fromhex("3e4441ac00003f"))
                start = max(now, self._free_at) if self.serial else now
                due = start + self.delay
                self._free_at = due
            threading.Timer(due - now, self._reply, (reply, addr)).start()

    def _reply(self, reply, addr):
        with self._lock:
            self.held -= 1
        npdu = bytes([0x01, 0x00]) + reply
        try:
            self.sock.sendto(bytes([0x81, 0x0A]) + (len(npdu) + 4).to_bytes(2, "big")
                             + npdu, addr)
        except OSError:
            pass

    def peak(self, since=0):
        return max(n for kind, n in self.history[since:] if kind == "read")

    def close(self):
        self._run = False
        self.sock.close()


@pytest.fixture
def rig():
    client = bc.BacnetClient(port=0, timeout=0.6, demo_target=False)
    made = []

    def make(**kw):
        made.append(Controller(**kw))
        return made[-1]
    yield client, make
    for controller in made:
        controller.close()
    client.close()


def _read(client, controller, total, timeout=0.6, retries=2):
    def one(_):
        try:
            return client.read_property(controller.address, 0, 1, 85,
                                        timeout=timeout, retries=retries)
        except bc.BacnetError as exc:
            return exc
    with ThreadPoolExecutor(16) as pool:
        return list(pool.map(one, range(total)))


def test_it_starts_at_4_and_rises_to_8_on_a_controller_that_copes(rig):
    client, make = rig
    controller = make()
    values = _read(client, controller, 150)
    assert values == [21.5] * 150
    assert controller.peak() == 8, controller.peak()
    # The limit may rise once 4 replies are back; 4 + 3 requests came first.
    assert max(n for _k, n in controller.history[:7]) <= 4, "it starts at 4"


def test_a_lost_reply_brings_it_back_to_4_at_once_and_holds_it_there(rig):
    client, make = rig
    controller = make(drop=lambda n: n == 90)
    _read(client, controller, 89)
    assert controller.peak() == 8
    # The one lost request is asked again; what follows is held to 4.
    assert _read(client, controller, 1) == [21.5]
    mark = len(controller.history)
    assert _read(client, controller, 120) == [21.5] * 120
    assert controller.peak(mark) == 4, controller.peak(mark)


def test_requests_already_queued_obey_the_lower_limit_too(rig):
    """The queue must not keep the limit it saw when it joined."""
    client, make = rig
    controller = make(delay=0.05, drop=lambda n: n == 100)
    _read(client, controller, 300, timeout=0.3)
    lost = next(i for i, (k, _n) in enumerate(controller.history) if k == "lost")
    after = controller.history[lost + 40:]
    assert after and max(n for k, n in after if k == "read") <= 4, after


def test_a_controller_out_of_resources_is_not_pushed_again(rig):
    client, make = rig
    controller = make(abort_over=6)
    _read(client, controller, 200)
    aborts = [i for i, (k, _n) in enumerate(controller.history) if k == "abort"]
    assert aborts, "the limit never rose past what the controller holds"
    late = controller.history[aborts[0] + 30:]
    assert max(n for k, n in late if k == "read") <= 4, late


def test_a_controller_that_only_queues_the_extra_requests_stays_near_4(rig):
    client, make = rig
    controller = make(delay=0.02, serial=True)
    values = _read(client, controller, 160, timeout=2.0)
    assert values == [21.5] * 160
    settled = [n for k, n in controller.history[80:140] if k == "read"]
    assert controller.peak() < 8, "it was pushed to 8 although nothing got faster"
    assert max(settled) <= 4, settled


@pytest.mark.parametrize("pace, limit", [("gentle", 1), ("fast", 8)])
def test_the_other_settings_do_not_adapt(rig, pace, limit):
    client, make = rig
    client.pace = pace
    controller = make()
    _read(client, controller, 80)
    assert controller.peak() == limit


def test_each_controller_has_its_own_limit(rig):
    client, make = rig
    good, weak = make(), make(drop=lambda n: n == 60)
    _read(client, weak, 100)
    _read(client, good, 150)
    assert good.peak() == 8


def test_a_known_router_keeps_the_router_limit(rig):
    client, make = rig
    router = make()
    client.routes_devices = lambda address: True
    _read(client, router, 100)
    assert router.peak() == 2


def test_it_climbs_again_after_the_hold(rig, monkeypatch):
    client, make = rig
    monkeypatch.setattr(bc._Window, "HOLD_SECONDS", 0.3)
    controller = make(drop=lambda n: n == 10)
    _read(client, controller, 30)
    time.sleep(0.35)
    mark = len(controller.history)
    _read(client, controller, 150)
    assert controller.peak(mark) == 8


def test_a_coarse_windows_clock_does_not_look_like_strain(rig, monkeypatch):
    """Before Python 3.13 time.monotonic() on Windows ticks every 15.6 ms.
    Reply times taken with it jumped by a whole tick, which read as a
    controller slowing down: the limit fell back to 4 for no reason."""
    real = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real() // 0.015625 * 0.015625)
    client, make = rig
    for controller in [make() for _ in range(6)]:
        assert _read(client, controller, 150) == [21.5] * 150
        assert controller.peak() == 8
