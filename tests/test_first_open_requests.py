"""The first open of a controller asks for its object count in the same
request as the RPM probe.

Phase 4 bench (docs/audit/BENCH.md): opening a 200-point controller took
three round trips more than v1.9.  One of them was the object count: the
walk first sends a one-property RPM (to recognise a device that silently
ignores RPM, vigilant-pasteur 12ef110), then a separate ReadProperty of
Object_List[0].  The probe now asks for both, and the separate read is only
sent when the probe did not bring the count back.
"""
from __future__ import annotations

# ReadProperty of the Device's Object_List (76) with array index 0.
COUNT_READ = b"\x19\x4c\x29\x00"


def _fresh(server, addr):
    key = server._dev_key(addr, 1001)
    server.RPM_WORKS.discard(key)
    server.RPM_UNSUPPORTED.discard(key)
    server.RPM_STRIKES.pop(key, None)
    server.CACHE.clear()
    return key


def _spy(bsim):
    seen = []
    real = bsim._handle_read_property

    def spy(apdu, addr, route):
        seen.append(bytes(apdu))
        return real(apdu, addr, route)

    bsim._handle_read_property = spy
    return seen


def test_the_probe_brings_the_object_count_back(server, bsim):
    addr = ("127.0.0.1", bsim.port)
    _fresh(server, addr)
    seen = _spy(bsim)
    data = server.load_device(addr, 1001, refresh=True)
    points = [o for o in data["objects"] if o["type"] != 8]
    assert points and all(o.get("present_value") is not None for o in points)
    assert [a for a in seen if COUNT_READ in a] == [], \
        "the object count was read again after the probe had it"


def test_a_device_without_rpm_still_reads_its_count(server, bsim):
    addr = ("127.0.0.1", bsim.port)
    key = _fresh(server, addr)
    bsim.drop_rpm = True
    try:
        data = server.load_device(addr, 1001, refresh=True)
        points = [o for o in data["objects"] if o["type"] != 8]
        assert points and all(o.get("present_value") is not None for o in points)
    finally:
        bsim.drop_rpm = False
        server.RPM_UNSUPPORTED.discard(key)
        server.RPM_STRIKES.pop(key, None)
