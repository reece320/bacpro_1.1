"""MS/TP writes keep the safety rules main enforces for BACnet/IP.

A WriteProperty is sent once.  A write whose frame went on the wire and
whose answer never came (no reply, or the USB link dropped before it) may
have been applied, and the operator is told to read the value back -- it is
never reported as "not sent".  A write that never left the PC (bacpro never
got the token) says so.

The controllers here are bacpro's own MS/TP simulator; what is checked is the
client's bookkeeping and wording, not protocol conformance.
"""
import time

import pytest

from bacnet.client import BacnetError, BacnetTimeout
from bacnet.mstp import MstpClient
from bacnet.mstp_sim import build_loopback

WRITE = 0x0F


@pytest.fixture
def line():
    transport, device = build_loopback(mac=1, slave_mac=2)
    assert transport.wait_for_ring(5.0)
    yield transport, device
    transport.stop()
    device.stop()


def test_a_lost_reply_is_reported_as_possibly_applied_and_sent_once(line):
    transport, device = line
    device.silent = True
    client = MstpClient(transport)
    with pytest.raises(BacnetTimeout) as caught:
        client.write_property(2, 1, 101, 85, 12.5, priority=8, timeout=0.6,
                              retries=3, device=1001)
    text = str(caught.value)
    assert "may have applied" in text and "Read the value back" in text, text
    time.sleep(0.3)
    assert device.app.ignored.count(WRITE) == 1, device.app.ignored


def test_a_write_cut_off_by_a_link_drop_is_possibly_applied(line):
    transport, device = line
    device.silent = True
    client = MstpClient(transport)
    port = transport.serial

    def unplug_once_sent():
        deadline = time.monotonic() + 5
        while not device.app.ignored and time.monotonic() < deadline:
            time.sleep(0.005)
        port.unplug()

    import threading
    threading.Thread(target=unplug_once_sent, daemon=True).start()
    with pytest.raises(BacnetError) as caught:
        client.write_property(2, 1, 101, 85, 12.5, priority=8, timeout=3.0,
                              device=1001)
    text = str(caught.value)
    assert device.app.ignored.count(WRITE) == 1
    assert "may have applied" in text, text
    assert "never asked" not in text and "Nothing was sent" not in text, text


def test_a_write_that_never_got_the_token_says_nothing_was_sent(monkeypatch):
    from bacnet import mstp
    from bacnet.mstp import MstpTransport
    from bacnet.mstp_sim import SimBus

    monkeypatch.setattr(mstp, "JOIN_WAIT", 0.5)

    bus = SimBus()
    port = bus.port(name="bacpro")
    # A ring of one, still listening: bacpro has not been admitted yet.
    transport = MstpTransport(port, mac=1, listen_time=30.0)
    transport.start()
    try:
        client = MstpClient(transport)
        with pytest.raises(BacnetError) as caught:
            client.write_property(2, 1, 101, 85, 12.5, priority=8, timeout=0.5,
                                  device=1001)
        text = str(caught.value)
        assert "may have applied" not in text, text
        assert "Nothing was sent" in text, text
    finally:
        transport.stop()
