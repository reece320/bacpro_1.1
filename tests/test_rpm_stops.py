"""A controller that answered ReadPropertyMultiple, then stops, still shows
live values.

Found by running vigilant's test_points against this branch in vigilant's
own order: test_written_badge loads device 1001 at 127.0.0.1:47865 with
RPM, then test_device_that_ignores_rpm puts a controller that drops every
RPM at the same address.  Once a device had answered one RPM (RPM_WORKS),
bacpro never checked again: the silent-RPM probe returned early, so after
a cache clear every point loaded with no present value, although the
device answered each plain ReadProperty.  Seen on site when a controller is
replaced at the same address, or a gateway stops passing RPM under load.

The trigger was a batch size the device had answered before: two silent
RPMs of that size were taken to mean "not answering", with no plain read to
check.  Now one plain read decides there too, and a device that has
answered RPM before gets the same confirming one-property RPM as any other
device instead of an exemption: the first silence serves that batch by
single reads and stops trusting RPM; a second demotes it.  One lost RPM
that the confirming RPM answers still demotes nothing
(test_points.test_one_lost_rpm_does_not_demote).
"""
import time


def _load(server, addr):
    server.CACHE.clear()
    started = time.time()
    data = server.load_device(addr, 1001, refresh=True)
    points = [o for o in data["objects"] if o["type"] != 8]
    live = [o for o in points if o.get("present_value") is not None]
    return points, live, time.time() - started


def test_rpm_that_stops_answering_still_reads_live_values(server, bsim):
    addr = ("127.0.0.1", bsim.port)
    key = server._dev_key(addr, 1001)
    for _ in range(2):                       # as test_written_badge does
        points, live, _ = _load(server, addr)
    assert points and len(live) == len(points)
    assert key in server.RPM_WORKS
    assert any(k.startswith(key + "|") and v > 8 for k, v in server._GOOD_BATCH.items()), \
        "the case needs a wide batch size the device has answered before"

    bsim.drop_rpm = True                     # same address, now silent to RPM
    try:
        # What a rescan does first: Who-Is, then the device summary.
        found = server.ip_client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        iam = next(d for d in found if d["device_instance"] == 1001)
        summary = server.read_device_summary(addr, iam)
        assert summary["status"] == "identified", summary.get("detail")
        points, live, took = _load(server, addr)
        assert points, "the point list did not load"
        assert len(live) == len(points), f"{len(live)} of {len(points)} points have a value"
        assert took < 15.0, f"{took:.1f}s"
        assert key not in server.RPM_WORKS, "still trusted for RPM after it went silent"
        assert key in server.RPM_UNSUPPORTED, "silent again within the load: single reads now"

        points, live, took = _load(server, addr)
        assert len(live) == len(points), f"second load: {len(live)} of {len(points)}"
        assert took < 6.0, f"single reads should be quick once known: {took:.1f}s"
    finally:
        bsim.drop_rpm = False
        server.RPM_UNSUPPORTED.discard(key)
        server.RPM_STRIKES.pop(key, None)
