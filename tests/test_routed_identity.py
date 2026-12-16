"""A request names a controller, and only that controller may answer it.

Found in the 1.10 audit.  Every controller behind a BACnet router answers from
the router's IP.  When bacpro had no I-Am for the controller yet (a device
opened from the saved inventory after a restart, before any scan), a request
for it went to the router's IP *without* DNET/DADR.  The router's own device
then answered it as itself:

* a write to AO 1 of routed controller 7001 changed AO 1 of the router's own
  device and was reported as written;
* a read of the same point showed the router's value as the controller's.

The fix: a request for a controller bacpro has not located is preceded by a
read of that controller's own Device object.  A device only answers for its own
instance, so the answer proves who is at the far end; "unknown object" (or
silence) means the controller is elsewhere and is looked for with a targeted
Who-Is.  If it cannot be found, nothing is sent.

The router stand-in is bacpro's simulator in router mode, whose own device is
given an AO 1 of its own -- the dangerous case, where the object exists on
both.  The proof is the simulator's write log and priority arrays.
"""
import time

import pytest

import bacnet.client as bc
from bacnet.simulator import BacnetSimulator, _point

from conftest import free_port

ROUTED = 7001          # behind the simulator's router on network 100, MAC 05


@pytest.fixture
def router():
    sim = BacnetSimulator(port=free_port(), router_net=100)
    local = next(i for i, d in sim.devices.items() if not d.get("net"))
    sim.devices[local]["points"].append(
        _point(1, 1, "Router's own AO 1", "Same object id as the VAV's", 10.0, 98))
    sim.local_device = local
    sim.start()
    time.sleep(0.15)
    yield sim
    sim.stop()


@pytest.fixture
def fresh_client():
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    yield client
    client.close()


def _slot8(sim, inst):
    pts = [p for p in sim.devices[inst]["points"]
           if p["type"] == 1 and p["instance"] == 1]
    return (pts[0].get("prio") or [None] * 16)[7] if pts else None


def test_unscanned_routed_write_never_lands_on_the_router(router, fresh_client):
    addr = ("127.0.0.1", router.port)
    try:
        fresh_client.write_property(addr, 1, 1, 85, 66.5, priority=8, device=ROUTED)
        written = True
    except bc.BacnetError:
        written = False
    assert _slot8(router, router.local_device) is None, \
        "the write landed on the router's own device"
    if written:
        assert _slot8(router, ROUTED) == 66.5
        fresh_client.write_property(addr, 1, 1, 85, None, priority=8, device=ROUTED)


def test_unscanned_routed_read_never_shows_the_routers_value(router, fresh_client):
    addr = ("127.0.0.1", router.port)
    value = fresh_client.read_property(addr, 1, 1, 85, device=ROUTED)
    vav = next(p for p in router.devices[ROUTED]["points"]
               if p["type"] == 1 and p["instance"] == 1)
    assert value != 10.0, "the router's own AO 1 was shown as the controller's"
    assert value == pytest.approx(vav["pv"], abs=5.0)
    assert fresh_client.is_routed(addr, ROUTED)


def test_unlocatable_controller_is_refused_before_anything_is_written(router,
                                                                     fresh_client):
    addr = ("127.0.0.1", router.port)
    before = len(router.write_log)
    with pytest.raises(bc.BacnetError, match="not been located"):
        fresh_client.write_property(addr, 1, 1, 85, 12.0, priority=8, device=424242)
    assert len(router.write_log) == before
    assert _slot8(router, router.local_device) is None


def test_the_routers_own_device_is_still_reachable(router, fresh_client):
    addr = ("127.0.0.1", router.port)
    value = fresh_client.read_property(addr, 1, 1, 85, device=router.local_device)
    assert value == pytest.approx(10.0)
    assert not fresh_client.is_routed(addr, router.local_device)
