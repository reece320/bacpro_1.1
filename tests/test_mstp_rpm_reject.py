"""N2: an RPM reject over MS/TP is reported as a reject, not a NameError.

MstpClient.read_property_multiple called apdu_failure() without importing it,
so a controller that rejects ReadPropertyMultiple (B-ASC devices need not
implement it) raised NameError instead of the BacnetError the server uses to
fall back to ReadProperty.  The device here is main's MS/TP slave simulator on
a virtual RS-485 line; the reject frame is the one 135 clause 20.1.6 defines
(PDU type 6, invoke ID, reason 9 unrecognized-service).

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import pytest

from bacnet.client import BacnetError
from bacnet.mstp import MstpClient
from bacnet.mstp_sim import build_loopback


@pytest.fixture
def line():
    transport, slave = build_loopback(mac=1, slave_mac=2)
    yield transport, slave
    transport.stop()
    slave.stop()


def test_rpm_reject_is_a_bacnet_error_naming_the_reason(line):
    transport, slave = line
    slave.refuse_rpm = True
    client = MstpClient(transport)
    with pytest.raises(BacnetError) as caught:
        client.read_property_multiple(2, [(8, 1001, [77])], timeout=3.0)
    assert not isinstance(caught.value, NameError)
    assert "unrecognized-service" in str(caught.value)


def test_rpm_still_works_when_not_rejected(line):
    transport, slave = line
    slave.refuse_rpm = False
    client = MstpClient(transport)
    result = client.read_property_multiple(2, [(8, 1001, [77])], timeout=3.0)
    assert (8, 1001) in result
