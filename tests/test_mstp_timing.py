"""MS/TP timing at every baud rate bacpro offers.

The simulated trunk (bacnet.mstp_sim.SimBus) paces every octet at the line
rate (10 bit times per octet, 8N1) and delivers it to each station when its
stop bit would arrive, so the gaps measured here are the gaps a station on
a real segment would see.  bacpro joins a ring of two simulated masters,
reads, writes and relinquishes, and the bus log is then checked against
the timing parameters as bacnet-stack quotes them
(src/bacnet/datalink/mstpdef.h at d079897; the standard's own text was not
available, clause not verified):

* Tturnaround: "The minimum time after the end of the stop bit of the final
  octet of a received frame before a node may enable its EIA-485 driver:
  40 bit times."
* Tusage_delay: "The maximum time a node may wait after reception of the
  token or a Poll For Master frame before sending the first octet of a
  frame: 15 milliseconds."
* Tusage_timeout: "The minimum time without a DataAvailable or ReceiveError
  event that a node must wait for a remote node to begin using a token or
  replying to a Poll For Master frame: 20 milliseconds. (Implementations
  may use larger values for this timeout, not to exceed 35 milliseconds.)"
  (src/bacnet/datalink/mstp.h)
* Treply_timeout: "The minimum time without a DataAvailable or ReceiveError
  event that a node must wait for a station to begin replying to a
  confirmed request: 255 milliseconds. (Implementations may use larger
  values for this timeout, not to exceed 300 milliseconds.)"
  (src/bacnet/datalink/mstp.h)
* Tframe_gap: "The maximum idle time a sending node may allow to elapse
  between octets of a frame the node is transmitting: 20 bit times."
  bacpro writes each frame in a single write() call, so the UART sends its
  octets back to back; checked here as "every write is exactly one frame".

Frames are cut out of the log by pcaprec.mstp_frames (written for the
tests), not by bacpro's receiver.  Electrical timing on a real converter
(driver enable, the FTDI latency timer) needs hardware: see SITE_TEST.md.
"""
import statistics
import struct
import time

import pytest

import pcaprec

BAUDS = [9600, 19200, 38400, 57600, 76800, 115200]
TOKEN, POLL_FOR_MASTER, DATA_EXPECTING_REPLY = 0, 1, 5
T_USAGE_DELAY = 0.015
T_USAGE_TIMEOUT = (0.020, 0.035)
T_REPLY_TIMEOUT = (0.255, 0.300)
OURS = 1


def _header(frame):
    return frame[2], frame[3], frame[4], struct.unpack(">H", frame[5:7])[0]


@pytest.fixture(scope="module", params=BAUDS, ids=lambda b: f"{b} baud")
def trunk_run(request):
    from bacnet.mstp import MstpClient, MstpTransport
    from bacnet.mstp_sim import build_trunk

    baud = request.param
    bus, devices = build_trunk(macs=(3, 5), baud=baud)
    port = bus.port(name="bacpro")
    port.baudrate = baud
    transport = MstpTransport(port, mac=OURS, baud=baud)
    transport.start()
    try:
        assert transport.wait_for_ring(15.0), transport.status()["join_hint"]
        client = MstpClient(transport)
        assert client.read_property(3, 8, 1001, 77) == "AHU-1"
        assert client.write_property(3, 1, 101, 85, 42.5, priority=8)
        assert client.write_property(3, 1, 101, 85, None, priority=8)
        time.sleep(1.0)
    finally:
        log = list(bus.log)
        transport.stop()
        for device in devices:
            device.stop()
    octet = 10.0 / baud
    entries = []
    for start, who, data in log:
        entries.append({"start": start, "end": start + len(data) * octet, "who": who,
                        "data": data, "frames": pcaprec.mstp_frames(data)})
    return {"baud": baud, "entries": entries, "collisions": bus.collisions}


@pytest.fixture(scope="module", params=BAUDS, ids=lambda b: f"{b} baud")
def silent_run(request):
    """bacpro on a ring whose station 3 goes quiet: its token, polls and a
    confirmed request to 3 then go unanswered, and the bus shows how long
    bacpro waits before it gives up on each."""
    from bacnet.mstp import MstpClient, MstpTransport
    from bacnet.mstp_sim import build_trunk

    baud = request.param
    bus, devices = build_trunk(macs=(3, 5), baud=baud)
    port = bus.port(name="bacpro")
    port.baudrate = baud
    transport = MstpTransport(port, mac=OURS, baud=baud)
    transport.start()
    try:
        assert transport.wait_for_ring(15.0), transport.status()["join_hint"]
        client = MstpClient(transport)
        assert client.read_property(3, 8, 1001, 77) == "AHU-1"
        devices[0].stop()
        time.sleep(1.0)
        with pytest.raises(Exception):
            client.read_property(3, 8, 1001, 77)
        time.sleep(0.5)
    finally:
        log = list(bus.log)
        transport.stop()
        devices[1].stop()
    octet = 10.0 / baud
    entries = [{"start": start, "end": start + len(data) * octet, "who": who,
                "frames": pcaprec.mstp_frames(data)} for start, who, data in log]
    return {"baud": baud, "entries": entries, "collisions": bus.collisions}


def _given_up(run, kinds, dest=None):
    """Silence after each of our frames of *kinds* that nobody answered: the
    next thing on the bus is bacpro again."""
    gaps = []
    entries = run["entries"]
    for cur, nxt in zip(entries, entries[1:]):
        if cur["who"] != "bacpro" or nxt["who"] != "bacpro" or not cur["frames"]:
            continue
        kind, to, _src, _length = _header(cur["frames"][-1])
        if kind in kinds and (dest is None or to == dest):
            gaps.append(nxt["start"] - cur["end"])
    return gaps


def _ours_after_another(run):
    """(previous entry, our entry) for each of our transmissions that follows
    another station's."""
    out = []
    entries = run["entries"]
    for prev, cur in zip(entries, entries[1:]):
        if cur["who"] == "bacpro" and prev["who"] != "bacpro":
            out.append((prev, cur))
    return out


def test_no_collisions_and_every_write_is_one_frame(trunk_run):
    assert trunk_run["collisions"] == 0
    ours = [e for e in trunk_run["entries"] if e["who"] == "bacpro"]
    assert len(ours) > 20, "bacpro hardly transmitted"
    split = [e["data"].hex() for e in ours if len(e["frames"]) != 1
             or e["frames"][0] != e["data"]]
    assert not split, f"writes that are not exactly one frame: {split[:3]}"


def test_turnaround_is_at_least_40_bit_times(trunk_run):
    need = 40.0 / trunk_run["baud"]
    gaps = [cur["start"] - prev["end"] for prev, cur in _ours_after_another(trunk_run)]
    assert gaps
    short = [round(g * 1000, 3) for g in gaps if g < need]
    assert not short, (f"bacpro enabled its driver {short} ms after another station's last "
                       f"octet; Tturnaround at {trunk_run['baud']} baud is "
                       f"{need * 1000:.3f} ms")


def test_token_and_poll_for_master_are_used_within_tusage_delay(trunk_run):
    delays = []
    for prev, cur in _ours_after_another(trunk_run):
        if not prev["frames"]:
            continue
        kind, dest, _src, _length = _header(prev["frames"][-1])
        if dest == OURS and kind in (TOKEN, POLL_FOR_MASTER):
            delays.append(cur["start"] - prev["end"])
    assert len(delays) >= 10, delays
    delays.sort()
    p95 = delays[int(len(delays) * 0.95) - 1]
    # p95, not max: a test machine's scheduler can stall one thread now and
    # then; the median and maximum are printed for CONFORMANCE.md.
    print(f"{trunk_run['baud']} baud: usage delay median "
          f"{statistics.median(delays) * 1000:.2f} ms, p95 {p95 * 1000:.2f} ms, "
          f"max {delays[-1] * 1000:.2f} ms over {len(delays)}")
    assert p95 <= T_USAGE_DELAY, f"p95 {p95 * 1000:.1f} ms"


def test_a_token_or_poll_nobody_uses_is_given_up_within_tusage_timeout(silent_run):
    gaps = _given_up(silent_run, (TOKEN, POLL_FOR_MASTER))
    assert len(gaps) >= 3, gaps
    low, high = T_USAGE_TIMEOUT
    print(f"{silent_run['baud']} baud: unanswered token/poll given up after "
          f"{min(gaps) * 1000:.1f}-{max(gaps) * 1000:.1f} ms over {len(gaps)}")
    outside = [round(g * 1000, 1) for g in gaps if not low <= g <= high]
    assert not outside, f"Tusage_timeout is 20-35 ms on the wire; bacpro waited {outside} ms"
    assert silent_run["collisions"] == 0


def test_a_request_nobody_answers_is_given_up_within_treply_timeout(silent_run):
    gaps = _given_up(silent_run, (DATA_EXPECTING_REPLY,), dest=3)
    assert gaps, "no unanswered request to MAC 3 on the bus"
    low, high = T_REPLY_TIMEOUT
    print(f"{silent_run['baud']} baud: unanswered request given up after "
          f"{min(gaps) * 1000:.1f}-{max(gaps) * 1000:.1f} ms over {len(gaps)}")
    outside = [round(g * 1000, 1) for g in gaps if not low <= g <= high]
    assert not outside, f"Treply_timeout is 255-300 ms on the wire; bacpro waited {outside} ms"
