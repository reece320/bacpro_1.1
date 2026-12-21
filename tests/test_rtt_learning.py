"""The adaptive timeout learns the device's round trip, not bacpro's own waits.

inventory.RttModel sets a device's timeout to three times the p95 of its
recorded round trips (0.25 s to 5 s).  The server timed each read from
before it called the client, so a sample also held:

* the wait for one of the device's in-flight slots, which a 3,000-point
  load spends most of its time in: at 40 ms the samples were 0.09-0.17 s
  for a 0.04 s round trip;
* the time lost to a dropped datagram: the client waits out its share of
  the timeout, sends again, and the whole of it was recorded as one round
  trip.

So every lost datagram raised the timeout, and the next one cost more:
bench.py's load_3000 with 2 % loss at 40 ms took 5.6 s against v1.9's
1.5 s, one lost reply near the end waiting 3.33 s (two thirds of the
5 s ceiling) before it was asked again.

A sample is now the send-to-reply time of the request that was answered.
"""
import threading
import time

import pytest

from bacnet.simulator import BacnetSimulator

LARGE = 4004


class Dropping(BacnetSimulator):
    """Leaves the next ``drop`` ReadPropertyMultiple requests unanswered."""
    drop = 0

    def _handle_rpm(self, apdu, addr, route=None):
        if self.drop:
            self.drop -= 1
            return None
        return super()._handle_rpm(apdu, addr, route)


@pytest.fixture
def trained(server, bsim_factory):
    sim = bsim_factory(cls=Dropping, large_points=300)
    addr = ("127.0.0.1", sim.port)
    server.load_device(addr, LARGE, refresh=True)
    server.load_device(addr, LARGE, refresh=True)
    key = server._dev_key(addr, LARGE)
    assert server.inv.timeout_for(key, 1.5) == pytest.approx(0.25), \
        "the case needs a controller trained down to the floor"
    first = sim.devices[LARGE]["points"][0]
    return sim, addr, key, [(first["type"], first["instance"], [85])]


def test_a_dropped_reply_is_not_learned_as_a_round_trip(server, trained):
    sim, addr, key, specs = trained
    sim.drop = 1
    started = time.time()
    got = server.read_many(addr, specs, device=LARGE)
    took = time.time() - started
    assert sim.drop == 0 and got, "the case: one request went unanswered, then it was read"
    assert took >= 0.15, f"the read did wait for the lost reply ({took:.3f} s)"
    learned = server.inv.rtt(key).last
    assert learned < 0.1, (f"learned {learned:.3f} s, the read took {took:.3f} s: "
                           "the wait for the lost reply was taken for the round trip")


def test_the_wait_for_an_in_flight_slot_is_not_learned_as_a_round_trip(server, trained):
    sim, addr, key, specs = trained
    client = server.ip_client
    plain, router, _per_device = client._limits()
    limit = router if client.routes_devices(addr) else plain
    gate = client._gate((str(addr[0]), int(addr[1])))
    holding = threading.Event()

    def hold():
        for _ in range(limit):
            gate.acquire(limit, time.time() + 5, "test: every slot taken")
        holding.set()
        time.sleep(0.5)
        for _ in range(limit):
            gate.release()

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    started = time.time()
    try:
        got = server.read_many(addr, specs, device=LARGE)
    finally:
        holder.join(5)
    took = time.time() - started
    assert got and took >= 0.3, f"the case: the read queued for a slot ({took:.3f} s)"
    learned = server.inv.rtt(key).last
    assert learned < 0.1, (f"learned {learned:.3f} s, the read took {took:.3f} s: "
                           "the queue for a slot was taken for the round trip")
