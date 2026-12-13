"""Routing tests: a device behind a BACnet router, and a BBMD-relayed device.

The field failure this covers is "answered Who-Is but not ReadProperty".  A
router forwards the broadcast from a device on a downstream network and stamps
the NPCI with that device's source network and MAC.  A plain unicast back to
the router carries no destination network, so the router drops it silently and
the console reports a timeout.  These tests build exactly that topology and
assert that bacpro now addresses the reply correctly.
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import socket
import struct
import threading
import time

import bacnet.client as bc
from bacnet import encoding as enc

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def bvlc(function, payload):
    return bytes([0x81, function]) + struct.pack(">H", len(payload) + 4) + payload


def parse_bvlc(data):
    return data[1], data[4:]


def npdu_info(npdu):
    return bc.BacnetClient._parse_npdu_full(npdu)


class FakeRouter:
    """Pretends to be a router with device 1001 on network 77.

    It forwards the I-Am (with SNET=77, SADR=the device MAC) and then only
    answers a ReadProperty that carries DNET=77 and that same DADR.
    """

    def __init__(self, network=77, mac=b"\x0a\x00\x03\xe9"):
        self.network = network
        self.mac = mac
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.bare_unicasts = 0
        self.routed_unicasts = 0
        self._running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        self.sock.settimeout(0.2)
        while self._running:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            function, payload = parse_bvlc(data)
            info = npdu_info(payload)
            if not info or not info["apdu"]:
                continue
            apdu = info["apdu"]
            if apdu[0] == 0x10 and len(apdu) > 1 and apdu[1] == 0x08:
                # Who-Is: answer as the router would, with routing in the NPCI.
                iam = bytes([0x10, 0x00]) + enc.ctx_objid(0, 8, 1001)
                iam += enc.ctx_uint(1, 480) + enc.ctx_uint(2, 3)
                iam += enc.ctx_uint(3, 999)
                npdu = bytes([0x01, 0x08]) + struct.pack(">HB", self.network,
                                                        len(self.mac)) + self.mac + iam
                self.sock.sendto(bvlc(0x0A, npdu), addr)
                continue
            if apdu[0] == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0C:
                if info["dnet"] == self.network and info["dadr"] == self.mac:
                    self.routed_unicasts += 1
                    invoke = apdu[2]
                    ack = bytes([0x30, invoke, 0x0C])
                    ack += enc.ctx_objid(0, 8, 1001) + enc.ctx_uint(1, 77)
                    ack += bytes([0x3E]) + enc.enc_string("Routed-Device")
                    ack += bytes([0x3F])
                    self.sock.sendto(bvlc(0x0A, bytes([0x01, 0x00]) + ack), addr)
                else:
                    self.bare_unicasts += 1
                    # A real router drops this without a reply.
                continue

    def close(self):
        self._running = False
        try:
            self.sock.close()
        except OSError:
            pass


def test_npdu_roundtrip():
    print("\n-- NPCI routing encode/decode --")
    npdu = bc.BacnetClient._npdu(b"\x10\x08", expecting_reply=True,
                                 dnet=77, dadr=b"\x0a\x00\x03\xe9", snet=0)
    info = npdu_info(npdu)
    check("destination specifier round-trips", info["dnet"] == 77, info["dnet"])
    check("destination MAC round-trips", info["dadr"] == b"\x0a\x00\x03\xe9")
    check("expecting-reply bit survives routing",
          bool(npdu[1] & 0x04), bin(npdu[1]))
    check("APDU is intact", info["apdu"] == b"\x10\x08", info["apdu"])

    plain = bc.BacnetClient._npdu(b"\x10\x08")
    check("unrouted NPDU is two bytes of header", plain == b"\x01\x00\x10\x08",
          plain.hex())

    # A truncated NPCI must be rejected, not parsed into nonsense.
    check("truncated destination specifier is rejected",
          npdu_info(b"\x01\x20\x00\x4d") is None)
    check("network-layer message is not an APDU",
          npdu_info(b"\x01\x80\x00") is None)


def test_routed_discovery_and_read():
    print("\n-- device behind a router --")
    router = FakeRouter()
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        client.who_is(targets=[("127.0.0.1", router.port)], timeout=1.0)
        iams = [i for i in client.iams() if i["device_instance"] == 1001]
        check("the router's I-Am is recorded", len(iams) >= 1, iams)
        if not iams:
            return
        iam = iams[0]
        check("I-Am carries the source network", iam.get("snet") == 77, iam)
        check("I-Am carries the source MAC",
              iam.get("sadr") == b"\x0a\x00\x03\xe9", iam)

        address = (iam["address"], iam["port"])
        route = client.route_for(address)
        check("route is learned from the I-Am", route.get("snet") == 77, route)

        plan, _pinned = client._send_plan(address)
        first = plan[0][2]
        check("the first rung is the routed unicast",
              first.get("dnet") == 77, first)
        check("a bare unicast is still available as a fallback",
              any(not kw for _s, _d, kw in plan), plan)

        # This is the whole point: the read must succeed where it used to time out.
        started = time.time()
        value = client.read_property(address, 8, 1001, 77, timeout=1.5)
        elapsed = time.time() - started
        check("ReadProperty through the router succeeds", value == "Routed-Device",
              value)
        check("it answers on the first rung, without waiting out a timeout",
              elapsed < 1.0, f"{elapsed:.2f}s")
        check("the router saw a routed unicast", router.routed_unicasts >= 1,
              router.routed_unicasts)
        check("no bare unicast was needed", router.bare_unicasts == 0,
              router.bare_unicasts)

        report = client.diagnose(address, 1001)
        check("diagnose reports a working route", report["working"] is not None,
              report)
        check("diagnose lists every rung", len(report["results"]) >= 2,
              len(report["results"]))
        check("diagnose explains the routing",
              "network 77" in client.explain(address), client.explain(address))
    finally:
        client.close()
        router.close()


class FakeBbmd:
    """Relays an I-Am via BVLC-Forwarded-NPDU and answers only via the BBMD."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.forwarded_replies = 0
        self.direct_replies = 0
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self.sock.settimeout(0.2)
        while self._running:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            function, payload = parse_bvlc(data)
            info = npdu_info(payload)
            if not info or not info["apdu"]:
                continue
            apdu = info["apdu"]
            if apdu[0] == 0x10 and len(apdu) > 1 and apdu[1] == 0x08:
                # The device is 10.9.9.9:47808 on the BBMD's own network.
                origin = socket.inet_aton("10.9.9.9") + struct.pack(">H", 47808)
                iam = bytes([0x10, 0x00]) + enc.ctx_objid(0, 8, 2002)
                iam += enc.ctx_uint(1, 480) + enc.ctx_uint(2, 3)
                iam += enc.ctx_uint(3, 999)
                # The device is on network 88 behind the BBMD, so the NPCI
                # carries SNET/SADR just as a router's would.
                npdu = (bytes([0x01, 0x08])
                        + struct.pack(">HB", 88, 4) + b"\x0a\x00\x03\xea"
                        + iam)
                frame = bvlc(0x04, origin + npdu)
                self.sock.sendto(frame, addr)
                continue
            if apdu[0] == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0C:
                # Only a request that arrives at the BBMD addressed to the
                # device's 6-byte address can be delivered.
                if info["dnet"] == 88 and info["dadr"] == b"\x0a\x00\x03\xea":
                    self.forwarded_replies += 1
                    invoke = apdu[2]
                    ack = bytes([0x30, invoke, 0x0C])
                    ack += enc.ctx_objid(0, 8, 2002) + enc.ctx_uint(1, 77)
                    ack += bytes([0x3E]) + enc.enc_string("Relayed-Device")
                    ack += bytes([0x3F])
                    self.sock.sendto(bvlc(0x0A, bytes([0x01, 0x00]) + ack), addr)
                else:
                    self.direct_replies += 1
                continue

    def close(self):
        self._running = False
        try:
            self.sock.close()
        except OSError:
            pass


def test_bbmd_relayed_device():
    print("\n-- device relayed by a BBMD --")
    bbmd = FakeBbmd()
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        client.who_is(targets=[("127.0.0.1", bbmd.port)], timeout=1.0)
        iams = [i for i in client.iams() if i["device_instance"] == 2002]
        check("the forwarded I-Am is recorded", len(iams) >= 1, iams)
        if not iams:
            return
        iam = iams[0]
        check("the origin address is the device, not the BBMD",
              iam["address"] == "10.9.9.9", iam)
        check("the BBMD is remembered as the way back",
              iam.get("via") == ("127.0.0.1", bbmd.port), iam)

        address = (iam["address"], iam["port"])
        plan, _pinned = client._send_plan(address)
        check("the first rung sends to the BBMD",
              plan[0][1] == ("127.0.0.1", bbmd.port), plan[0][1])
        check("that rung addresses the device's network and MAC",
              plan[0][2].get("dnet") == 88
              and plan[0][2].get("dadr") == b"\x0a\x00\x03\xea", plan[0][2])

        value = client.read_property(address, 8, 2002, 77, timeout=1.5)
        check("ReadProperty through the BBMD succeeds", value == "Relayed-Device",
              value)
        check("the BBMD received the addressed request",
              bbmd.forwarded_replies >= 1, bbmd.forwarded_replies)
        check("the explanation names the BBMD",
              "BBMD" in client.explain(address), client.explain(address))
    finally:
        client.close()
        bbmd.close()


def test_plain_device_unchanged():
    print("\n-- a plain device on the local subnet --")
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        plan, _pinned = client._send_plan(("192.0.2.10", 47808))
        check("first rung is a direct unicast", plan[0][2] == {}, plan[0][2])
        check("it targets the address that answered",
              plan[0][1] == ("192.0.2.10", 47808), plan[0][1])
        same_socket = [(id(sk), d) for sk, d, _k in plan
                       if d == ("192.0.2.10", 47808)]
        check("the same socket is never asked twice for the same destination",
              len(same_socket) == len(set(same_socket)), same_socket)
        check("the fallback explanation is honest about the guesswork",
              "firewall" in client.explain(("192.0.2.10", 47808)),
              client.explain(("192.0.2.10", 47808)))
    finally:
        client.close()


def test_zero_length_dadr_encoding():
    print("\n-- broadcast to a downstream network (ARCNET / MS-TP behind a router) --")
    # A zero-length DADR is the *only* form a router forwards downstream: it
    # means "broadcast on that network".  Truthiness-testing the DADR used to
    # drop the destination specifier and silently turn it into a local broadcast.
    glob = bc.BacnetClient._npdu(b"\x10\x08", expecting_reply=False,
                                 dnet=0xFFFF, dadr=b"", hop=255)
    info = npdu_info(glob)
    check("global broadcast keeps the destination specifier",
          info is not None and info["dnet"] == 0xFFFF, info)
    check("global broadcast carries a zero-length DADR",
          info is not None and info["dadr"] == b"", info)
    check("global broadcast is not mistaken for a local one",
          bool(glob[1] & 0x20), bin(glob[1]))

    remote = bc.BacnetClient._npdu(b"\x10\x08", expecting_reply=False,
                                   dnet=100, dadr=b"", hop=255)
    rinfo = npdu_info(remote)
    check("remote broadcast encodes DNET 100", rinfo["dnet"] == 100, rinfo)
    check("remote broadcast carries a zero-length DADR", rinfo["dadr"] == b"", rinfo)

    # A routed unicast still needs its real DADR.
    uni = bc.BacnetClient._npdu(b"\x10\x08", dnet=100, dadr=b"\x05", hop=255)
    uinfo = npdu_info(uni)
    check("routed unicast keeps its MAC", uinfo["dadr"] == b"\x05", uinfo)


def test_arcnet_simulator_router():
    print("\n-- simulator: three controllers on an ARCNET segment behind a router --")
    from bacnet.simulator import BacnetSimulator

    sim = BacnetSimulator(port=0, router_net=100)
    sim.start()
    port = sim.port
    client = bc.BacnetClient(port=0, timeout=1.5, demo_target=False)
    target = [("127.0.0.1", port)]
    try:
        time.sleep(0.2)
        plain = client.who_is(targets=target, timeout=1.2, global_broadcast=False)
        plain_ids = sorted(d["device_instance"] for d in plain)
        check("a plain local Who-Is does not reach ARCNET devices",
              all(i < 7000 for i in plain_ids), plain_ids)

        glob = client.who_is(targets=target, timeout=1.2, global_broadcast=True)
        glob_ids = sorted(d["device_instance"] for d in glob)
        check("a global broadcast reaches the ARCNET devices",
              {7001, 7002, 7003}.issubset(set(glob_ids)), glob_ids)
        by_id = {d["device_instance"]: d for d in glob}
        check("the ARCNET I-Am carries network 100",
              by_id.get(7001, {}).get("snet") == 100, by_id.get(7001))
        check("each ARCNET device has its own MAC",
              len({by_id.get(i, {}).get("sadr") for i in (7001, 7002, 7003)}) == 3,
              {i: by_id.get(i, {}).get("sadr") for i in (7001, 7002, 7003)})

        net100 = client.who_is(targets=target, timeout=1.2, global_broadcast=False,
                               networks=[100])
        check("a remote broadcast onto net 100 also reaches them",
              {7001, 7002, 7003}.issubset(
                  {d["device_instance"] for d in net100}),
              sorted(d["device_instance"] for d in net100))
        net200 = client.who_is(targets=target, timeout=1.2, global_broadcast=False,
                               networks=[200])
        check("a remote broadcast onto the wrong network reaches none of them",
              not ({7001, 7002, 7003} & {d["device_instance"] for d in net200}),
              sorted(d["device_instance"] for d in net200))

        # The route-key collision: all three answer from the router's IP, so a
        # read must be keyed by instance or the last I-Am wins for everyone.
        addr = ("127.0.0.1", port)
        name = client.read_property(addr, 8, 7001, 77, device=7001)
        check("routed read of device 7001 resolves its own name",
              name == "ARCNET-AHU-1", name)
        name2 = client.read_property(addr, 8, 7002, 77, device=7002)
        check("routed read of device 7002 resolves its own name",
              name2 == "ARCNET-AHU-2", name2)

        v = client.read_property(addr, 0, 3, 85, device=7001)
        check("routed present-value reads a real number",
              isinstance(v, (int, float)) and v > 0, v)
        units = client.read_property(addr, 0, 3, 117, device=7001)
        check("routed units reads Pa (53)", units == 53, units)

        # Write isolation: writing 7002 must not touch 7001.
        before = client.read_property(addr, 1, 1, 85, device=7001)
        client.write_property(addr, 1, 1, 85, 55.5, priority=8, device=7002)
        written = client.read_property(addr, 1, 1, 85, device=7002)
        after = client.read_property(addr, 1, 1, 85, device=7001)
        check("routed write lands on the addressed device", written == 55.5, written)
        check("routed write leaves the neighbouring device untouched",
              abs(after - before) < 3.0, (before, after))
        client.write_property(addr, 1, 1, 85, None, priority=8, device=7002)
        relinquished = client.read_property(addr, 1, 1, 85, device=7002)
        check("routed relinquish drops the override",
              relinquished != 55.5, relinquished)
    finally:
        client.close()
        sim.stop()


def _server_reset(server):
    """Forget everything a previous load taught the server about devices."""
    for name in ("RPM_UNSUPPORTED", "RPM_WORKS", "LEARNED_BATCH", "LEARNED_AT",
                 "LEARNED_WIDTH", "MAX_APDU", "CACHE", "MERGED_UNSUPPORTED",
                 "RPM_STRIKES", "NO_VALUE_TYPES", "_GOOD_BATCH", "_LIVENESS"):
        getattr(server, name).clear()
    server.inv._BREAKERS.clear()
    server.inv._RTT.clear()


def _routed_router(port, no_rpm=(), dead=()):
    """The simulator's router, with only the three ARCNET controllers behind
    it.  Like a real router it drops a request that carries no DNET, so the
    controllers can only be reached by addressing them properly.  ``no_rpm``
    controllers reject ReadPropertyMultiple; ``dead`` ones answer Who-Is (the
    router does) but never a read."""
    from bacnet.simulator import BacnetSimulator

    class Router(BacnetSimulator):
        def __init__(self):
            super().__init__(port=port, router_net=100)
            self.no_rpm = set(no_rpm)
            self.dead = set(dead)
            self.rpm_seen = {}

        def _who(self, route):
            dev = self._target_device(route)
            return dev["instance"] if dev else None

        def _handle_read_property(self, apdu, addr, route=None):
            inst = self._who(route)
            if inst is None or inst in self.dead:
                return
            return super()._handle_read_property(apdu, addr, route)

        def _handle_rpm(self, apdu, addr, route=None):
            inst = self._who(route)
            self.rpm_seen[inst] = self.rpm_seen.get(inst, 0) + 1
            if inst is None or inst in self.dead:
                return
            if inst in self.no_rpm:
                # Reject, reason 9: unrecognized-service (no RPM at all).
                self._send(bytes([0x60, apdu[2], 9]), addr, self._target_device(route))
                return
            return super()._handle_rpm(apdu, addr, route)

    return Router()


def _point_count(data):
    return sum(1 for o in data["objects"] if o["type"] != 8)


def test_routed_devices_load_through_the_server():
    """Three controllers answer from one router IP.  Every point-list load
    used to key the route by address alone, so only the last controller to
    answer a Who-Is could be opened; the others timed out."""
    print("\n-- server: point lists of controllers behind one router --")
    import server
    port = 48710
    sim = _routed_router(port)
    sim.start()
    old_demo = server.ip_client.demo_target
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", port)
    try:
        time.sleep(0.3)
        _server_reset(server)
        server.ip_client.who_is(targets=[addr], timeout=1.5)
        for inst in (7001, 7002, 7003):
            server.CACHE.clear()
            started = time.time()
            try:
                data = server.load_device(addr, inst, refresh=True)
                count, valued = _point_count(data), sum(
                    1 for o in data["objects"]
                    if o["type"] != 8 and o.get("present_value") is not None)
                error = None
            except Exception as exc:  # noqa: BLE001
                count, valued, error = 0, 0, str(exc)
            took = time.time() - started
            check(f"routed controller {inst} loads all nine points",
                  count == 9 and valued == 9, error or (count, valued))
            check(f"routed controller {inst} loads in under 3 s", took < 3.0,
                  f"{took:.2f}s")
            name = server.safe_read(addr, 8, inst, 77)
            check(f"controller {inst} answers as itself",
                  isinstance(name, str) and name.startswith("ARCNET-"), name)

        key = f"ip:{addr}/7002"
        check("RTT is learned per routed controller",
              key in server.inv._RTT, sorted(server.inv._RTT))

        client = server.app.test_client()
        before = server.link_read(addr, 1, 1, 85, device=7001)
        res = client.post("/api/write", json={
            "address": f"127.0.0.1:{port}", "object_type": 1, "instance": 1,
            "value": 66.5, "priority": 8, "device_instance": 7002,
        })
        check("a write to a routed controller succeeds", res.status_code == 200,
              (res.status_code, res.get_json()))
        written = server.link_read(addr, 1, 1, 85, device=7002)
        after = server.link_read(addr, 1, 1, 85, device=7001)
        check("the write lands on the controller it names", written == 66.5, written)
        check("its neighbour behind the same router is untouched",
              after is not None and abs(after - before) < 3.0, (before, after))

        res = client.get("/api/priority", query_string={
            "address": f"127.0.0.1:{port}", "object_type": 1, "instance": 1,
            "device": 7002})
        arr = (res.get_json() or {}).get("priority_array") or []
        check("the priority array is read from the named controller",
              res.status_code == 200 and len(arr) == 16 and arr[7] == 66.5,
              (res.status_code, arr[:9]))
        client.post("/api/write", json={
            "address": f"127.0.0.1:{port}", "object_type": 1, "instance": 1,
            "relinquish": True, "priority": 8, "device_instance": 7002,
        })
    finally:
        server.ip_client.demo_target = old_demo
        sim.stop()


def test_one_controller_does_not_poison_its_neighbours():
    """RPM support, the breaker and learned sizes belong to a controller, not
    to the router's address."""
    print("\n-- server: per-controller capabilities behind one router --")
    import server
    port = 48711
    sim = _routed_router(port, no_rpm={7001})
    sim.start()
    old_demo = server.ip_client.demo_target
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", port)
    try:
        time.sleep(0.3)
        _server_reset(server)
        server.ip_client.who_is(targets=[addr], timeout=1.5)
        data = server.load_device(addr, 7001, refresh=True)
        check("a controller without RPM still loads", _point_count(data) == 9,
              _point_count(data))
        check("that controller is demoted to single reads",
              f"ip:{addr}/7001" in server.RPM_UNSUPPORTED,
              sorted(server.RPM_UNSUPPORTED))
        sim.rpm_seen.clear()
        server.CACHE.clear()
        data = server.load_device(addr, 7002, refresh=True)
        check("its neighbour keeps ReadPropertyMultiple",
              sim.rpm_seen.get(7002, 0) > 0 and
              f"ip:{addr}/7002" not in server.RPM_UNSUPPORTED,
              (sim.rpm_seen, sorted(server.RPM_UNSUPPORTED)))
        check("the neighbour's points all load", _point_count(data) == 9,
              _point_count(data))
    finally:
        server.ip_client.demo_target = old_demo
        sim.stop()

    port = 48712
    sim = _routed_router(port, dead={7001})
    sim.start()
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", port)
    try:
        time.sleep(0.3)
        _server_reset(server)
        server.ip_client.who_is(targets=[addr], timeout=1.5)
        for _attempt in range(3):
            server.CACHE.clear()
            started = time.time()
            try:
                server.load_device(addr, 7001, refresh=True)
                failed = False
            except Exception:  # noqa: BLE001
                failed = True
            took = time.time() - started
        check("a dead controller fails its load", failed)
        check("and fails it quickly", took < 8.0, f"{took:.2f}s")
        for inst in (7002, 7003):
            server.CACHE.clear()
            try:
                count = _point_count(server.load_device(addr, inst, refresh=True))
            except Exception as exc:  # noqa: BLE001
                count = str(exc)
            check(f"controller {inst} still loads beside a dead neighbour",
                  count == 9, count)
    finally:
        server.ip_client.demo_target = old_demo
        sim.stop()


def test_reject_reason_is_reported():
    """A Reject-PDU is [0x60, invoke, reason].  The reason used to be read from
    the invoke-ID byte, so every reject named a meaningless reason."""
    print("\n-- client: Reject-PDU reason --")
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        invoke = 9
        slot = {"event": threading.Event(), "value": None, "error": None}
        with client._pending_lock:
            client._pending[invoke] = slot
        client._process_npdu(bytes([0x01, 0x00, 0x60, invoke, 7]), ("127.0.0.1", 47808))
        err = str(slot.get("error") or "")
        check("the reject names its reason", "reason 7" in err, err)
        check("the invoke ID is not mistaken for the reason", "reason 9" not in err, err)
    finally:
        client.close()


def test_segment_ack_follows_the_request_route():
    """A SegmentACK leaves on the request's socket, to its destination, with
    its DNET/DADR -- a router drops one without, and the device then never
    sends the next segment."""
    print("\n-- SegmentACK through a router --")
    client = bc.BacnetClient(port=47868, demo_target=False)
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.bind(("127.0.0.1", 0))
    router = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    router.bind(("127.0.0.1", 0))
    router.settimeout(1.0)
    try:
        dest = router.getsockname()
        slot = {"event": threading.Event(), "value": None, "error": None,
                "segment_parser": lambda data: (_ for _ in ()).throw(ValueError()),
                "route": (sender, dest, {"dnet": 5, "dadr": b"\x07"})}
        with client._pending_lock:
            client._pending[0x42] = slot
        client._handle_segment(bytes([0x3C, 0x42, 0, 1]) + b"\x00" * 8, dest)
        frame, peer = router.recvfrom(1500)
        check("the ACK came from the request's socket", peer == sender.getsockname(),
              (peer, sender.getsockname()))
        info = client._parse_npdu_full(frame[4:])
        check("the ACK carries the request's DNET 5 / DADR 07",
              info and info.get("dnet") == 5 and bytes(info.get("dadr") or b"") == b"\x07",
              frame.hex())
        check("it is a SegmentACK for invoke 0x42, segment 0",
              info and info["apdu"][:3] == bytes([0x40, 0x42, 0]), frame.hex())
    finally:
        with client._pending_lock:
            client._pending.pop(0x42, None)
        client.close()
        sender.close()
        router.close()


class _UnsendableSocket:
    """A rung bound to an adapter that cannot reach the destination: Windows
    refuses the send with WinError 10049 (or 10051 for another subnet)."""

    def sendto(self, data, dest):
        raise OSError(10049, "The requested address is not valid in its context")


def test_unsendable_rung_does_not_hide_a_timeout():
    """A silent device must end in BacnetTimeout even when another rung of the
    ladder could not send.  The send failure used to replace the timeout, and
    the server, which counts only timeouts as silence, polled an offline
    device for 20 s with ~1,200 requests (seen on Windows)."""
    print("\n-- an unsendable rung beside a silent device --")
    client = bc.BacnetClient(port=47869, demo_target=False)
    silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    silent.bind(("127.0.0.1", 0))
    dest = silent.getsockname()
    bad = _UnsendableSocket()
    try:
        for name, rungs in (("after", [(client.sock, dest, {}), (bad, dest, {})]),
                            ("before", [(bad, dest, {}), (client.sock, dest, {})])):
            client._send_plan = lambda address, device=None, r=rungs: (list(r), False)
            try:
                client.read_property(dest, 8, 1, 85, timeout=0.4, retries=0)
                outcome = "answered"
            except bc.BacnetTimeout:
                outcome = "timeout"
            except Exception as exc:  # noqa: BLE001
                outcome = f"{type(exc).__name__}: {exc}"
            check(f"unsendable rung {name} the silent one: still a timeout",
                  outcome == "timeout", outcome)
        client._send_plan = lambda address, device=None: ([(bad, dest, {})], False)
        try:
            client.read_property(dest, 8, 1, 85, timeout=0.4, retries=0)
            outcome = "answered"
        except bc.BacnetTimeout:
            outcome = "timeout"
        except bc.BacnetError as exc:
            outcome = str(exc)
        check("when no rung can send, the send failure is reported",
              outcome.startswith("Send failed"), outcome)
    finally:
        client.close()
        silent.close()


if __name__ == "__main__":
    test_unsendable_rung_does_not_hide_a_timeout()
    test_segment_ack_follows_the_request_route()
    test_npdu_roundtrip()
    test_routed_discovery_and_read()
    test_bbmd_relayed_device()
    test_plain_device_unchanged()
    test_zero_length_dadr_encoding()
    test_arcnet_simulator_router()
    test_routed_devices_load_through_the_server()
    test_one_controller_does_not_poison_its_neighbours()
    test_reject_reason_is_reported()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
