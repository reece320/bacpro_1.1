"""MS/TP frames against bacnet-stack's own frame encoder and Receive Frame
state machine (CONFORMANCE MSTP-8, MSTP-9 and MSTP-11).

bacnet-stack's bacserv cannot be made to send an over-long standard frame,
pause inside a frame or postpone its reply, so these rules had only bacpro's
own tests.  Here the frames, and the verdict on frames bacpro receives, come
from bacnet-stack's mstp.c and crc.c: tests/mstp_frame_oracle.c is compiled
against the same bacnet-stack tree bacserv is built from (the pinned commit
in CI) and driven line by line, with virtual time for the silences.

* MSTP-8: up to 501 data octets bacpro's frames are bacnet-stack's, byte for
  byte.  Past 501 bacnet-stack sends no standard data frame (it switches to
  the extended, COBS-encoded type), and bacpro refuses to build one.  A
  standard frame longer than 501 octets, whose CRCs bacnet-stack's receiver
  accepts, is refused by bacpro, which then reads the next frame.
* MSTP-9: a silence inside a frame.  bacnet-stack and bacpro get the same
  octets at the same moments and must report the same frames.  bacnet-stack
  uses Tframe_abort = 95 ms by default and bacpro 100 ms (both within the
  100 ms the bacnet-stack header quotes), so the silences tested are 20 ms
  and 150 ms, on either side of both.
* MSTP-11: bacpro asks a station whose answers are frames bacnet-stack
  built; its requests are read with bacnet-stack's receiver and decoded
  with bacpypes3.  The station answers Reply Postponed, and when it next
  holds the token, sends a forged answer from another station and then its
  own.  bacpro must take the one from the station it asked.

POSIX only, like tests/test_interop_mstp_stack.py: Windows CI has no
bacnet-stack build, so tests/conftest.py leaves this file out there.  The
bacnet-stack tree is $BACPRO_BACNET_STACK_SRC, or the tree that
$BACPRO_BACSERV_MSTP was built in.  Clause numbers: clause not verified.
"""
from __future__ import annotations

import os
import random
import shutil
import subprocess
import threading
import time

import pytest

import testenv  # first: a private data folder for this run

from bacnet import mstp
from bacnet.mstp import (
    FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY,
    FRAME_POLL_FOR_MASTER, FRAME_REPLY_POSTPONED, FRAME_REPLY_TO_POLL,
    FRAME_TEST_REQUEST, FRAME_TEST_RESPONSE, FRAME_TOKEN, FrameReceiver,
    MstpClient, MstpTransport, build_frame,
)
from bacnet.mstp_sim import make_trunk

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# bacnet-stack, through tests/mstp_frame_oracle.c
# ---------------------------------------------------------------------------
def _bacnet_stack_tree() -> str:
    tree = os.environ.get("BACPRO_BACNET_STACK_SRC", "")
    if not tree:
        bacserv = os.environ.get("BACPRO_BACSERV_MSTP", "")
        if bacserv:
            tree = os.path.dirname(os.path.dirname(os.path.abspath(bacserv)))
    return tree


@pytest.fixture(scope="module")
def oracle_exe(tmp_path_factory) -> str:
    tree = _bacnet_stack_tree()
    header = os.path.join(tree, "src", "bacnet", "datalink", "mstp.h")
    library = os.path.join(tree, "apps", "lib", "libbacnet.a")
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not tree or not os.path.isfile(header) or not os.path.isfile(library):
        testenv.pytest_skip("bacnet-stack tree with apps/lib/libbacnet.a not found: "
                            "set BACPRO_BACNET_STACK_SRC or BACPRO_BACSERV_MSTP")
    if not compiler:
        testenv.pytest_skip("no C compiler (gcc or cc) to build the bacnet-stack oracle")
    exe = str(tmp_path_factory.mktemp("mstp-oracle") / "mstp_frame_oracle")
    subprocess.run([compiler, "-O1", "-I", os.path.join(tree, "src"),
                    os.path.join(HERE, "mstp_frame_oracle.c"), library, "-o", exe],
                   check=True, capture_output=True, text=True, timeout=120)
    return exe


class Oracle:
    """One bacnet-stack receive state machine, plus its frame encoder."""

    def __init__(self, exe: str):
        self.proc = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, bufsize=1)
        self.lock = threading.Lock()

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(5)

    def ask(self, line: str) -> list[str]:
        with self.lock:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
            out = []
            while True:
                answer = self.proc.stdout.readline()
                assert answer, "the bacnet-stack oracle stopped"
                answer = answer.strip()
                if answer == "ok":
                    return out
                assert not answer.startswith("error"), answer
                out.append(answer)

    def config(self, station: int = 255, buffer: int = 1600) -> int:
        (answer,) = self.ask(f"config {station} {buffer}")
        return int(answer.split()[1])

    def frame(self, frame_type: int, dest: int, src: int, data: bytes = b""):
        (answer,) = self.ask(f"frame {frame_type} {dest} {src} {data.hex() or '-'}")
        text = answer.split()[1]
        return None if text == "none" else bytes.fromhex(text)

    def long_frame(self, frame_type: int, dest: int, src: int, data: bytes) -> bytes:
        (answer,) = self.ask(f"long {frame_type} {dest} {src} {data.hex() or '-'}")
        return bytes.fromhex(answer.split()[1])

    @staticmethod
    def _events(lines: list[str]) -> list[tuple]:
        events = []
        for line in lines:
            word, *rest = line.split()
            if word == "valid":
                ftype, dest, src, length = (int(x) for x in rest[:4])
                data = bytes.fromhex(rest[4]) if len(rest) > 4 else b""
                assert len(data) == length
                events.append(("frame", ftype, dest, src, data))
            elif word == "invalid":
                events.append(("invalid",))
            else:
                events.append((word, *rest))
        return events

    def at(self, ms: int) -> list[tuple]:
        return self._events(self.ask(f"at {int(ms)}"))

    def rx(self, octets: bytes) -> list[tuple]:
        return self._events(self.ask(f"rx {octets.hex()}")) if octets else []


@pytest.fixture
def oracle(oracle_exe):
    peer = Oracle(oracle_exe)
    yield peer
    peer.close()


def _bacpro_events(events: list) -> list[tuple]:
    """bacpro's receiver events in the oracle's terms."""
    out = []
    for kind, value in events:
        if kind == "frame":
            out.append(("frame", value.frame_type, value.dest, value.src, value.data))
        else:
            out.append(("invalid",))
    return out


def _timed(oracle: Oracle, steps) -> tuple[list, list]:
    """Feed (milliseconds, octets) steps to bacnet-stack and to bacpro."""
    oracle.config(255, 1600)
    receiver = FrameReceiver()
    theirs, ours = [], []
    for ms, octets in steps:
        theirs += oracle.at(ms)
        theirs += oracle.rx(octets)
        ours += receiver.poll(ms / 1000.0)
        ours += receiver.feed(octets, ms / 1000.0)
    return theirs, _bacpro_events(ours)


def _data(n: int, seed: int) -> bytes:
    return bytes(random.Random(seed).randrange(256) for _ in range(n))


# ---------------------------------------------------------------------------
# MSTP-8: at most 501 data octets in a standard frame
# ---------------------------------------------------------------------------
FRAMES = ([(t, 0) for t in (FRAME_TOKEN, FRAME_POLL_FOR_MASTER, FRAME_REPLY_TO_POLL,
                            FRAME_REPLY_POSTPONED)]
          + [(t, n) for t in (FRAME_TEST_REQUEST, FRAME_TEST_RESPONSE,
                              FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY)
             for n in (0, 1, 17, 480, 501)])


@pytest.mark.parametrize("frame_type,length", FRAMES)
def test_bacpro_frames_are_bacnet_stack_frames_byte_for_byte(oracle, frame_type, length):
    for dest, src in ((2, 1), (255, 5), (0, 127), (127, 0)):
        data = _data(length, seed=frame_type * 1000 + length + dest)
        assert build_frame(frame_type, dest, src, data) == \
            oracle.frame(frame_type, dest, src, data), (frame_type, length, dest, src)


def test_past_501_octets_neither_sends_a_standard_frame(oracle):
    data = _data(502, seed=8)
    # bacnet-stack carries a longer NPDU only in the extended (COBS) types ...
    assert oracle.frame(FRAME_DATA_EXPECTING_REPLY, 2, 1, data)[2] == 0x20
    assert oracle.frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data)[2] == 0x21
    assert oracle.frame(FRAME_TEST_REQUEST, 2, 1, data) is None
    # ... and bacpro, which does not send extended frames, refuses.
    for frame_type in (FRAME_DATA_EXPECTING_REPLY, FRAME_DATA_NOT_EXPECTING_REPLY,
                       FRAME_TEST_REQUEST):
        with pytest.raises(mstp.MstpFrameTooLong):
            build_frame(frame_type, 2, 1, data)


@pytest.mark.parametrize("length", [502, 512, 1000])
def test_a_standard_frame_over_501_octets_is_refused_though_its_crcs_are_good(oracle, length):
    data = _data(length, seed=length)
    long_one = oracle.long_frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data)
    token = oracle.frame(FRAME_TOKEN, 1, 2)
    # bacnet-stack's receiver, given room, finds both CRCs good ...
    oracle.config(255, 1600)
    assert oracle.rx(long_one + token) == [
        ("frame", FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data),
        ("frame", FRAME_TOKEN, 1, 2, b"")]
    # ... bacpro refuses the frame for its length and reads the next one.
    receiver = FrameReceiver()
    assert _bacpro_events(receiver.feed(long_one + token, 0.0)) == [
        ("invalid",), ("frame", FRAME_TOKEN, 1, 2, b"")]
    assert receiver.too_long == 1 and receiver.data_crc_errors == 0


def test_a_501_octet_frame_is_read_by_both(oracle):
    data = _data(501, seed=501)
    frame = oracle.frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data)
    oracle.config(255, 1600)
    assert oracle.rx(frame) == [("frame", FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data)]
    assert _bacpro_events(FrameReceiver().feed(frame, 0.0)) == [
        ("frame", FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, data)]


# ---------------------------------------------------------------------------
# MSTP-9: Tframe_abort
# ---------------------------------------------------------------------------
def _frame_without_0x55(oracle: Oracle) -> bytes:
    """A 20-octet data frame with no 0x55 after its preamble, so octets read
    as noise after an abort can never start a frame of their own."""
    for seed in range(1000):
        frame = oracle.frame(FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, _data(20, seed))
        if 0x55 not in frame[2:]:
            return frame
    raise AssertionError("no frame without 0x55 found")


@pytest.mark.parametrize("split,where", [(1, "preamble"), (4, "header"), (7, "header CRC"),
                                         (12, "data"), (29, "data CRC")])
@pytest.mark.parametrize("silence_ms", [20, 150])
def test_a_silence_inside_a_frame_is_handled_as_bacnet_stack_handles_it(
        oracle, split, where, silence_ms):
    # The rule allows 60 bit times, up to 100 ms.  The silences are outside
    # the band between bacnet-stack's choice and bacpro's.
    assert oracle.config() == 95 and mstp.T_FRAME_ABORT == 0.100
    assert silence_ms < 95 or silence_ms > 100
    frame = _frame_without_0x55(oracle)
    token = oracle.frame(FRAME_TOKEN, 1, 2)
    theirs, ours = _timed(oracle, [(0, frame[:split]),
                                   (silence_ms, frame[split:]),
                                   (silence_ms + 1, token)])
    data_frame = ("frame", FRAME_DATA_NOT_EXPECTING_REPLY, 2, 1, frame[8:28])
    token_frame = ("frame", FRAME_TOKEN, 1, 2, b"")
    if silence_ms < 95:
        expected = [data_frame, token_frame]
    elif where == "preamble":
        # Only 0x55 had arrived: no frame had begun, so nothing to report.
        expected = [token_frame]
    else:
        expected = [("invalid",), token_frame]
    assert theirs == expected, (where, silence_ms, theirs)
    assert ours == theirs, (where, silence_ms, ours)


# ---------------------------------------------------------------------------
# MSTP-11: Reply Postponed, and the reply must come from the station asked
# ---------------------------------------------------------------------------
def _read_property_ack(invoke: int, value: float) -> bytes:
    """NPDU (version 1, no options) + bacpypes3's ReadProperty-ACK APDU."""
    from bacpypes3.apdu import ReadPropertyACK
    from bacpypes3.constructeddata import Any
    from bacpypes3.primitivedata import ObjectIdentifier, Real

    ack = ReadPropertyACK(objectIdentifier=ObjectIdentifier("analog-value,1"),
                          propertyIdentifier=85, propertyValue=Any(Real(value)))
    ack.apduInvokeID = invoke
    apdu = ack.encode()
    apdu.apduSeg = False
    apdu.apduMor = False
    return b"\x01\x00" + bytes(apdu.encode().pduData)


class PostponingStation(threading.Thread):
    """Master 2 on the trunk, every frame built and read by bacnet-stack.

    It answers Poll For Master, answers each confirmed request with Reply
    Postponed, and the next time it holds the token sends a forged answer
    from station 3 (value 99.0) and then its own (value 21.5)."""

    def __init__(self, serial, oracle_exe: str, mac: int = 2):
        super().__init__(daemon=True)
        self.serial = serial
        self.mac = mac
        self.encoder = Oracle(oracle_exe)
        self.receiver = Oracle(oracle_exe)
        self.receiver.config(255, 1600)
        self.stop = threading.Event()
        self.owed = []          # (requester, invoke) answered Reply Postponed
        self.requests = []      # what bacpypes3 decoded from bacpro's requests
        self.sent = []

    def send(self, frame_type, dest, src=None, data=b""):
        frame = self.encoder.frame(frame_type, dest, self.mac if src is None else src, data)
        self.sent.append((frame_type, dest, self.mac if src is None else src))
        self.serial.write(frame)

    def run(self):
        from bacpypes3.apdu import APDU
        from bacpypes3.pdu import PDU

        try:
            while not self.stop.is_set():
                waiting = self.serial.in_waiting
                if not waiting:
                    time.sleep(0.002)
                    continue
                for event in self.receiver.rx(self.serial.read(waiting)):
                    if event[0] != "frame" or event[2] != self.mac:
                        continue
                    _, ftype, _, src, data = event
                    if ftype == FRAME_POLL_FOR_MASTER:
                        self.send(FRAME_REPLY_TO_POLL, src)
                    elif ftype == FRAME_DATA_EXPECTING_REPLY:
                        assert data[0] == 0x01 and data[1] == 0x04, data[:2].hex()
                        request = APDU.decode(PDU(data[2:]))
                        self.requests.append((src, type(request).__name__,
                                              request.apduService, request.apduInvokeID))
                        self.send(FRAME_REPLY_POSTPONED, src)
                        self.owed.append((src, request.apduInvokeID))
                    elif ftype == FRAME_TOKEN:
                        time.sleep(0.005)
                        while self.owed:
                            requester, invoke = self.owed.pop(0)
                            self.send(FRAME_DATA_NOT_EXPECTING_REPLY, requester, src=3,
                                      data=_read_property_ack(invoke, 99.0))
                            self.send(FRAME_DATA_NOT_EXPECTING_REPLY, requester,
                                      data=_read_property_ack(invoke, 21.5))
                        self.send(FRAME_TOKEN, src)
        finally:
            self.encoder.close()
            self.receiver.close()


def test_reply_postponed_then_only_the_station_asked_is_believed(oracle_exe):
    testenv.pytest_importorskip("bacpypes3")
    trunk, (ours, theirs) = make_trunk(2)
    station = PostponingStation(theirs, oracle_exe)
    station.start()
    transport = MstpTransport(ours, mac=1, max_master=2)
    transport.start()
    try:
        time.sleep(0.8)         # bacpro listens, then polls for master 2
        value = MstpClient(transport).read_property(2, 2, 1, 85, retries=0)
    finally:
        transport.stop()
        station.stop.set()
        station.join(5)
    # bacpypes3 read bacpro's request as a confirmed ReadProperty (service 12).
    assert station.requests and all(r[:3] == (1, "ConfirmedRequestPDU", 12)
                                    for r in station.requests), station.requests
    sent = [s for s in station.sent if s[0] in (FRAME_REPLY_POSTPONED,
                                                FRAME_DATA_NOT_EXPECTING_REPLY)]
    assert sent[:3] == [(FRAME_REPLY_POSTPONED, 1, 2),
                        (FRAME_DATA_NOT_EXPECTING_REPLY, 1, 3),
                        (FRAME_DATA_NOT_EXPECTING_REPLY, 1, 2)], sent
    assert transport.stats["postponed"] >= 1
    assert value == 21.5, "bacpro took the answer forged from station 3"
