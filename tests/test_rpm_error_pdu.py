"""An Error-PDU in answer to ReadPropertyMultiple is not a refusal of RPM
(vigilant 89af500).

Every Error-PDU was worded "Device rejected request: ...", and
server._rpm_rejected classifies failures by words, "reject" among them.  So
an RPM answered with an Error-PDU -- for instance (object, unknown-object)
because one object in the batch has been deleted since the object list was
read -- was treated as the device refusing the service: the batch was
halved, the device's request width was narrowed for the session, a strike
was counted, and a second such batch demoted the device to single reads.

A BACnet Error-PDU and a Reject-PDU are different answers.  The wording now
says "returned error", and the classification goes by what the exception
is: an Error-PDU counts against RPM only when its class is *services*.
"""
import pytest

from bacnet.client import apdu_failure
from bacnet import encoding as enc

PROPS = [77, 85, 111, 117]          # name, present-value, status-flags, units


def _reset(server, key):
    for table in (server.RPM_STRIKES, server.LEARNED_WIDTH):
        table.pop(key, None)
    server.RPM_UNSUPPORTED.discard(key)
    server.RPM_WORKS.discard(key)
    for table in (server._GOOD_BATCH, server.LEARNED_BATCH):
        for k in [k for k in table if k.startswith(key + "|")]:
            table.pop(k, None)


def test_error_pdu_is_worded_as_an_error_not_a_reject():
    # Error-PDU, ReadPropertyMultiple: class object (1), code unknown-object (31).
    err = apdu_failure(bytes([0x50, 0x07, 0x0E]) + enc.enc_enum(1) + enc.enc_enum(31))
    text = str(err).lower()
    assert "reject" not in text, text
    assert "unknown-object" in text and "code 31" in text, text
    assert (err.error_class, err.error_code) == (1, 31)


def test_rpm_error_pdu_for_a_missing_object_does_not_demote_rpm(server, bsim):
    addr = ("127.0.0.1", bsim.port)
    key = server._dev_key(addr, 1001)
    _reset(server, key)
    points = [(p["type"], p["instance"]) for p in bsim.devices[1001]["points"]]
    assert len(points) >= 12
    bsim.rpm_error_if_missing = True
    try:
        # Two batches, each naming one object the device no longer has.
        for batch in (points[:6], points[6:12]):
            gone = (batch[0][0], 4000000 + batch[0][1])
            specs = [(t, i, PROPS) for t, i in batch] + [(gone[0], gone[1], PROPS)]
            out = server.read_many(addr, specs, timeout=1.0, device=1001)
            for obj in batch:
                assert out.get(obj, {}).get(85) is not None, (obj, out.get(obj))
            assert not any(v is not None for v in out.get(gone, {}).values())
        assert key not in server.RPM_UNSUPPORTED, "demoted to single reads"
        assert server.RPM_STRIKES.get(key, 0) == 0, server.RPM_STRIKES.get(key)
        assert key not in server.LEARNED_WIDTH, server.LEARNED_WIDTH.get(key)

        # And RPM is still used for a batch whose objects all exist.
        calls = []
        original = server.link_rpm
        server.link_rpm = lambda *a, **k: calls.append(1) or original(*a, **k)
        try:
            out = server.read_many(addr, [(t, i, PROPS) for t, i in points[:6]],
                                   timeout=1.0, device=1001)
        finally:
            server.link_rpm = original
        assert calls == [1], f"{len(calls)} RPM requests"
        assert all(out[obj].get(85) is not None for obj in points[:6])
    finally:
        bsim.rpm_error_if_missing = False
        _reset(server, key)


def test_rpm_error_of_class_services_still_counts(server):
    """A services-class Error is about the request itself, so it still feeds
    the existing halving/strike logic."""
    err = apdu_failure(bytes([0x50, 0x07, 0x0E]) + enc.enc_enum(5) + enc.enc_enum(29))
    assert server._rpm_rejected(err)
    obj_err = apdu_failure(bytes([0x50, 0x07, 0x0E]) + enc.enc_enum(1) + enc.enc_enum(36))
    assert not server._rpm_rejected(obj_err), "unsupported-object-type is about an object"


@pytest.mark.parametrize("apdu", [
    bytes([0x60, 0x07, 0x09]),                 # Reject, unrecognized-service
    bytes([0x70, 0x07, 0x04]),                 # Abort, segmentation-not-supported
])
def test_reject_and_abort_are_still_refusals(server, apdu):
    assert server._rpm_rejected(apdu_failure(apdu))
