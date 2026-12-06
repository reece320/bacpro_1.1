"""Routing tests: a device behind a BACnet router, and a BBMD-relayed device.

The field failure this covers is "answered Who-Is but not ReadProperty".  A
router forwards the broadcast from a device on a downstream network and stamps
the NPCI with that device's source network and MAC.  A plain unicast back to
the router carries no destination network, so the router drops it silently and
the console reports a timeout.  These tests build exactly that topology and
assert that bacpro now addresses the reply correctly.
"""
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
        # A routed device is not at the router's IP: a bare unicast there is
        # answered (or ignored) by the router itself, never by the device, so
        # it must not be in the read plan.  Diagnose still shows it.
        check("no bare unicast rung for a routed device",
              not any(not kw for _s, _d, kw in plan), plan)
        diag_plan, _ = client._send_plan(address, include_direct=True)
        check("diagnose plan still includes the bare unicast for comparison",
              any(not kw for _s, _d, kw in diag_plan), diag_plan)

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


class FakeAlcRouter:
    """An ALC-style router: its own device at the IP, slow VAVs behind it.

    Modelled on the field report (OFBBC router 240032 at the IP, five ZN341A
    VAVs 240668-240672 on ARCNET network 2409, MACs 01-05):

    * a bare unicast for a downstream instance is answered by the router's own
      device with Error class 1 / code 31 (unknown-object);
    * a routed request is answered after ``delay`` seconds (token passing);
    * the router only has ``buffers`` slots for requests in flight and drops
      anything beyond that without a reply.
    """

    NET = 2409
    ROUTER_DEVICE = 240032
    VAVS = {240668: 1, 240669: 2, 240670: 3, 240671: 4, 240672: 5}

    def __init__(self, delay=0.6, buffers=2):
        self.delay = delay
        self.buffers = buffers
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.in_flight = 0
        self.dropped = 0
        self.peak = 0
        self.bare_for_vav = 0
        self.offline = set()        # instances that answer Who-Is but not reads
        # Replies to this source port are "stolen": on a BMS host the server
        # binds <IP>:47808 and Windows gives it every unicast reply addressed
        # there.  Broadcast I-Am still reaches everyone.
        self.stolen_port = None
        self.lock = threading.Lock()
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _iam(self, instance, mac=None):
        iam = bytes([0x10, 0x00]) + enc.ctx_objid(0, 8, instance)
        iam += enc.ctx_uint(1, 480) + enc.ctx_uint(2, 3) + enc.ctx_uint(3, 24)
        if mac is None:
            return bytes([0x01, 0x00]) + iam
        return bytes([0x01, 0x08]) + struct.pack(">HB", self.NET, 1) + bytes([mac]) + iam

    def _name_ack(self, invoke, instance, mac=None):
        ack = bytes([0x30, invoke, 0x0C]) + enc.ctx_objid(0, 8, instance)
        ack += enc.ctx_uint(1, 77) + bytes([0x3E]) + enc.enc_string(f"device{instance}")
        ack += bytes([0x3F])
        if mac is None:
            return bytes([0x01, 0x00]) + ack
        return bytes([0x01, 0x08]) + struct.pack(">HB", self.NET, 1) + bytes([mac]) + ack

    def _delayed(self, frame, addr):
        time.sleep(self.delay)
        # Free the buffer *before* replying, as a router does.  Freeing it
        # after sendto let the client's next request (sent the moment this
        # reply arrived) land first and be counted as an overflow -- a race in
        # this fake that Windows' thread scheduling exposed.
        with self.lock:
            self.in_flight -= 1
        try:
            self.sock.sendto(bvlc(0x0A, frame), addr)
        except OSError:
            pass

    def _loop(self):
        self.sock.settimeout(0.2)
        by_mac = {mac: inst for inst, mac in self.VAVS.items()}
        while self._running:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            _function, payload = parse_bvlc(data)
            info = npdu_info(payload)
            if not info or not info["apdu"]:
                continue
            apdu = info["apdu"]
            if apdu[0] == 0x10 and len(apdu) > 1 and apdu[1] == 0x08:
                low = high = None
                if len(apdu) > 2:
                    t, c, l, v = enc.read_tag(apdu, 2)
                    low = int.from_bytes(apdu[v:v + l], "big")
                    t, c, l, v2 = enc.read_tag(apdu, v + l)
                    high = int.from_bytes(apdu[v2:v2 + l], "big")

                def wanted(i):
                    return low is None or low <= i <= high
                if wanted(self.ROUTER_DEVICE):
                    self.sock.sendto(bvlc(0x0A, self._iam(self.ROUTER_DEVICE)), addr)
                if info["dnet"] in (0xFFFF, self.NET):
                    for inst, mac in self.VAVS.items():
                        if wanted(inst):
                            self.sock.sendto(bvlc(0x0A, self._iam(inst, mac)), addr)
                continue
            if (info["dnet"] == self.NET and info["dadr"]
                    and by_mac.get(info["dadr"][0]) in self.offline):
                continue                  # an offline VAV answers nothing
            if apdu[0] == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0E:
                # No ReadPropertyMultiple here: Reject, unrecognized-service.
                frame = bytes([0x01, 0x00]) + bytes([0x60, apdu[2], 9])
                if info["dnet"] == self.NET and info["dadr"]:
                    frame = (bytes([0x01, 0x08]) + struct.pack(">HB", self.NET, 1)
                             + info["dadr"][:1] + bytes([0x60, apdu[2], 9]))
                self.sock.sendto(bvlc(0x0A, frame), addr)
                continue
            if not (apdu[0] == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0C):
                continue
            if self.stolen_port is not None and addr[1] == self.stolen_port:
                continue                  # the reply would land in the BMS server
            invoke = apdu[2]
            t, c, l, v = enc.read_tag(apdu, 4)
            instance = struct.unpack(">I", apdu[v:v + 4])[0] & 0x3FFFFF
            if info["dnet"] is None:
                if instance == self.ROUTER_DEVICE:
                    self.sock.sendto(bvlc(0x0A, self._name_ack(invoke, instance)), addr)
                else:
                    self.bare_for_vav += 1
                    err = bytes([0x50, invoke, 0x0C]) + enc.enc_enum(1) + enc.enc_enum(31)
                    self.sock.sendto(bvlc(0x0A, bytes([0x01, 0x00]) + err), addr)
                continue
            if info["dnet"] != self.NET or not info["dadr"]:
                continue
            target = by_mac.get(info["dadr"][0])
            if target is None or target != instance or target in self.offline:
                continue
            with self.lock:
                if self.in_flight >= self.buffers:
                    self.dropped += 1
                    continue
                self.in_flight += 1
                self.peak = max(self.peak, self.in_flight)
            threading.Thread(target=self._delayed,
                             args=(self._name_ack(invoke, instance, info["dadr"][0]), addr),
                             daemon=True).start()

    def close(self):
        self._running = False
        try:
            self.sock.close()
        except OSError:
            pass


def test_alc_router_all_vavs_readable():
    print("\n-- ALC router: five slow VAVs behind one router, read concurrently --")
    from concurrent.futures import ThreadPoolExecutor
    router = FakeAlcRouter(delay=0.6, buffers=2)
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", router.port)
    try:
        found = client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        ids = sorted(d["device_instance"] for d in found)
        check("router and all five VAVs answer Who-Is",
              ids == sorted([router.ROUTER_DEVICE] + list(router.VAVS)), ids)

        # Read every device the way a scan does: all at once, with a short,
        # router-derived timeout.  Before the fix two or three VAVs came back
        # "unreadable" here -- their slot was dropped by the router, the rung's
        # share of the timeout expired, and the bare-unicast rung returned the
        # router's own "unknown object" error.
        def read(inst):
            try:
                return inst, client.read_property(addr, 8, inst, 77, timeout=0.3,
                                                  retries=1, device=inst)
            except Exception as exc:  # noqa: BLE001
                return inst, exc
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = dict(pool.map(read, [router.ROUTER_DEVICE] + list(router.VAVS)))
        for inst in [router.ROUTER_DEVICE] + list(router.VAVS):
            check(f"device {inst} is readable", results[inst] == f"device{inst}",
                  results[inst])
        check("no bare unicast was aimed at a VAV", router.bare_for_vav == 0,
              router.bare_for_vav)
        check("the router was never flooded past its buffers",
              router.dropped == 0, f"dropped={router.dropped} peak={router.peak}")
    finally:
        client.close()
        router.close()


def test_dead_vavs_do_not_starve_live_ones():
    print("\n-- two dead VAVs on the trunk must not block the three live ones --")
    from concurrent.futures import ThreadPoolExecutor
    router = FakeAlcRouter(delay=0.2, buffers=2)
    router.offline = {240671, 240672}
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", router.port)
    try:
        client.who_is(targets=[addr], timeout=1.0, unicast_only=True)

        def read(inst):
            started = time.time()
            try:
                value = client.read_property(addr, 8, inst, 77, retries=1, device=inst)
            except Exception as exc:  # noqa: BLE001
                value = exc
            return inst, value, time.time() - started

        # Each dead VAV gets several reads queued, the way a scan's fallback
        # would; the live VAVs' reads are issued alongside them.
        work = [240671, 240672] * 4 + [240668, 240669, 240670]
        with ThreadPoolExecutor(max_workers=len(work)) as pool:
            results = list(pool.map(read, work))
        live = [r for r in results if r[0] in (240668, 240669, 240670)]
        check("every live VAV is read", all(r[1] == f"device{r[0]}" for r in live),
              [(r[0], r[1]) for r in live])
        slowest = max(r[2] for r in live)
        print(f"    slowest live read {slowest:.2f}s")
        check("live VAVs are not held up behind the dead ones",
              slowest < 7.5, f"{slowest:.1f}s")
    finally:
        client.close()
        router.close()


def test_bms_host_replies_reach_bacpro():
    print("\n-- bacpro on the BMS server: replies to 47808 go to the server --")
    router = FakeAlcRouter(delay=0.05, buffers=4)
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    recv = next(e for e in client.socks if e["role"] == "recv")
    router.stolen_port = recv["sock"].getsockname()[1]
    addr = ("127.0.0.1", router.port)
    try:
        found = client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        check("Who-Is still discovers the VAVs",
              {d["device_instance"] for d in found} >= set(router.VAVS),
              sorted(d["device_instance"] for d in found))
        plan, _ = client._send_plan(addr, 240668)
        check("reads leave from bacpro's own socket first",
              plan and plan[0][0] is not recv["sock"],
              [s.getsockname() for s, _d, _k in plan])
        for inst in (240668, 240672, router.ROUTER_DEVICE):
            try:
                value = client.read_property(addr, 8, inst, 77, device=inst)
            except Exception as exc:  # noqa: BLE001
                value = exc
            check(f"device {inst} is readable on a BMS host", value == f"device{inst}",
                  value)
    finally:
        client.close()
        router.close()


def test_requests_never_borrow_another_controllers_route():
    print("\n-- a request is only ever addressed with its own controller's route --")
    router = FakeAlcRouter(delay=0.05, buffers=4)
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", router.port)
    try:
        client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        # A controller behind the router (not "the newest route": on Windows
        # several I-Ams can share a timestamp, so that may be the router).
        vav = next(k[2] for k, e in client._routes_for_address(addr)
                   if e.get("snet") is not None)
        # A request with no device instance at a router address means the
        # router's own device.  It used to pin a direct route onto whichever
        # VAV had answered Who-Is last.
        value = client.read_property(addr, 0, router.ROUTER_DEVICE, 77)
        check("a request with no instance reaches the router's own device",
              value == f"device{router.ROUTER_DEVICE}", value)
        pinned = {k[2] for k, v in client._routes.items() if v.get("winner")}
        check("its route is pinned to the router, not to a VAV",
              vav not in pinned, pinned)
        try:
            value = client.read_property(addr, 8, vav, 77, device=vav)
        except Exception as exc:  # noqa: BLE001
            value = exc
        check("the VAV still reads afterwards", value == f"device{vav}", value)

        before = router.bare_for_vav
        try:
            client.read_property(addr, 2, 1, 85, device=240999)
            refused = False
        except bc.BacnetError as exc:
            refused = "not been located" in str(exc)
        check("a controller that cannot be located is refused, not guessed",
              refused)
        check("nothing was sent to the router on its behalf",
              router.bare_for_vav == before, router.bare_for_vav - before)
    finally:
        client.close()
        router.close()


def test_routed_write_lands_on_its_own_controller():
    print("\n-- a write to a routed controller changes that controller only --")
    from bacnet.simulator import BacnetSimulator
    sim = BacnetSimulator(port=0, router_net=100)
    sim.start()
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", sim.port)
    try:
        time.sleep(0.2)
        client.who_is(targets=[addr], timeout=1.2)
        # A routed controller that has an AO 1 (the local simulator devices do
        # not); picked explicitly rather than "newest", which ties on Windows.
        target = next(k[2] for k, e in client._routes_for_address(addr)
                      if e.get("snet") is not None)
        client.read_property(addr, 1, 1, 85)          # no instance: local device
        client.write_property(addr, 1, 1, 85, 66.5, priority=8, device=target)

        def slot8(inst):
            pts = [p for p in sim.devices[inst]["points"]
                   if p["type"] == 1 and p["instance"] == 1]
            return (pts[0].get("prio") or [None] * 16)[7] if pts else None
        landed = {inst: slot8(inst) for inst in sim.devices if slot8(inst) is not None}
        check("the write landed on the addressed controller and nowhere else",
              list(landed) == [target], landed)
        client.write_property(addr, 1, 1, 85, None, priority=8, device=target)
    finally:
        client.close()
        sim.stop()


def test_slow_vav_gets_each_request_once():
    print("\n-- a slow routed controller is asked once, not twice --")
    router = FakeAlcRouter(delay=1.6, buffers=8)
    processed = {"n": 0}
    original = router._delayed

    def count(frame, addr):
        processed["n"] += 1
        return original(frame, addr)
    router._delayed = count
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", router.port)
    try:
        client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        value = client.read_property(addr, 8, 240668, 77, device=240668, retries=0)
        check("a VAV answering in 1.6 s is read", value == "device240668", value)
        check("it processed the request exactly once", processed["n"] == 1,
              processed["n"])
    finally:
        client.close()
        router.close()


def test_adapter_choice_for_off_subnet_hosts():
    print("\n-- requests to another subnet leave from the adapter the OS routes by --")
    client = bc.BacnetClient.__new__(bc.BacnetClient)

    class Sock:
        def __init__(self, ip):
            self.ip = ip
    client.socks = [
        {"role": "recv", "sock": Sock("0.0.0.0")},
        # An unconfigured second NIC sorts first, exactly as on site.
        {"role": "send", "ip": "169.254.10.20", "netmask": "255.255.0.0",
         "sock": Sock("169.254.10.20")},
        {"role": "send", "ip": "192.168.168.80", "netmask": "255.255.255.0",
         "sock": Sock("192.168.168.80")},
    ]
    check("an on-subnet host uses its own adapter",
          client._sender_for("192.168.168.103").ip == "192.168.168.80")
    client._os_source_ip = lambda host: "192.168.168.80"
    check("an off-subnet host uses the adapter the OS routes it by",
          client._sender_for("10.20.30.40").ip == "192.168.168.80")
    client._os_source_ip = lambda host: None
    check("with no usable adapter there is no guess (the receiver is used)",
          client._sender_for("10.20.30.40") is None)


def test_invoke_ids_are_never_shared():
    print("\n-- request IDs: never handed out twice, waits when all are in use --")
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        ids = [client._next_invoke() for _ in range(255)]
        check("255 requests get 255 different IDs", len(set(ids)) == 255,
              len(set(ids)))
        got = {}

        def take():
            got["id"] = client._next_invoke()
        thread = threading.Thread(target=take)
        thread.start()
        time.sleep(0.2)
        check("with every ID in use, the next request waits", "id" not in got)
        with client._pending_lock:
            client._pending.pop(ids[100], None)
        thread.join(3)
        check("and gets the ID that was freed", got.get("id") == ids[100], got)
    finally:
        with client._pending_lock:
            client._pending.clear()
        client.close()


def test_alc_router_locate_without_scan():
    print("\n-- ALC router: open a VAV that was never scanned --")
    router = FakeAlcRouter(delay=0.2, buffers=4)
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    addr = ("127.0.0.1", router.port)
    try:
        # No Who-Is has run, so there is no route: the first unicast reaches
        # the router, which answers "unknown object".  The client must find
        # the VAV behind it and read it anyway.
        value = client.read_property(addr, 8, 240671, 77, device=240671)
        check("a never-scanned routed VAV is located and read",
              value == "device240671", value)
        check("its route is now known", client.is_routed(addr, 240671),
              client.route_for(addr, 240671))
        value = client.read_property(addr, 8, router.ROUTER_DEVICE, 77,
                                     device=router.ROUTER_DEVICE)
        check("the router's own device still reads directly",
              value == f"device{router.ROUTER_DEVICE}", value)
    finally:
        client.close()
        router.close()


class SlowDevice:
    """A plain BACnet/IP device that answers every read after ``delay``."""

    def __init__(self, delay):
        self.delay = delay
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.requests = 0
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
            info = npdu_info(parse_bvlc(data)[1])
            if not info or not info["apdu"] or info["apdu"][0] != 0x00:
                continue
            self.requests += 1
            invoke = info["apdu"][2]
            ack = bytes([0x30, invoke, 0x0C]) + enc.ctx_objid(0, 8, 5)
            ack += enc.ctx_uint(1, 77) + bytes([0x3E]) + enc.enc_string("Slow") + bytes([0x3F])

            def later(frame=bvlc(0x0A, bytes([0x01, 0x00]) + ack), to=addr):
                time.sleep(self.delay)
                try:
                    self.sock.sendto(frame, to)
                except OSError:
                    pass
            threading.Thread(target=later, daemon=True).start()

    def close(self):
        self._running = False
        try:
            self.sock.close()
        except OSError:
            pass


def test_late_reply_is_accepted():
    print("\n-- a reply that arrives after its rung's share of the timeout --")
    device = SlowDevice(delay=0.7)
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        started = time.time()
        value = client.read_property(("127.0.0.1", device.port), 8, 5, 77,
                                     timeout=0.5, retries=1)
        elapsed = time.time() - started
        check("a late reply to an earlier attempt still completes the read",
              value == "Slow", value)
        check("it completes when that reply lands, not after every retry",
              elapsed < 1.0, f"{elapsed:.2f}s")
    except Exception as exc:  # noqa: BLE001
        check("a late reply to an earlier attempt still completes the read",
              False, exc)
    finally:
        client.close()
        device.close()


if __name__ == "__main__":
    test_npdu_roundtrip()
    test_routed_discovery_and_read()
    test_bbmd_relayed_device()
    test_plain_device_unchanged()
    test_zero_length_dadr_encoding()
    test_arcnet_simulator_router()
    test_alc_router_all_vavs_readable()
    test_dead_vavs_do_not_starve_live_ones()
    test_bms_host_replies_reach_bacpro()
    test_requests_never_borrow_another_controllers_route()
    test_routed_write_lands_on_its_own_controller()
    test_slow_vav_gets_each_request_once()
    test_adapter_choice_for_off_subnet_hosts()
    test_invoke_ids_are_never_shared()
    test_alc_router_locate_without_scan()
    test_late_reply_is_accepted()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
