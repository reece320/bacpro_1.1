"""Field routing tests from claude/vigilant-pasteur-20dy6u (1.8.2-1.8.8).

Ported verbatim as the specification for that branch's behaviour:

* an ALC-style router: its own device, slow VAVs, two request buffers, and
  error 31 (unknown-object) when a VAV request reaches it without DNET/DADR
  (89af500);
* dead VAVs must not starve live ones (12256f8);
* bacpro on the PC that runs the BMS server: replies to the shared 47808
  socket go to the other program (23361b3);
* a request never borrows another controller's route; a routed write lands
  on its own controller; a slow VAV is asked once; the adapter for an
  off-subnet host; invoke IDs are never shared (d702117, 66ae41c);
* locate a never-scanned VAV, and accept a late reply (89af500).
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
            if (apdu[0] & 0xF0) == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0E:
                # No ReadPropertyMultiple here: Reject, unrecognized-service.
                frame = bytes([0x01, 0x00]) + bytes([0x60, apdu[2], 9])
                if info["dnet"] == self.NET and info["dadr"]:
                    frame = (bytes([0x01, 0x08]) + struct.pack(">HB", self.NET, 1)
                             + info["dadr"][:1] + bytes([0x60, apdu[2], 9]))
                self.sock.sendto(bvlc(0x0A, frame), addr)
                continue
            if not ((apdu[0] & 0xF0) == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0C):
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
        client.who_is(targets=[addr], timeout=1.2, unicast_only=True)
        # A routed controller that has an AO 1 (the local simulator devices do
        # not); picked explicitly rather than "newest", which ties on Windows.
        target = next(k[2] for k, e in client._routes_for_address(addr)
                      if e.get("snet") is not None)
        try:
            # No instance: the local device.  Whatever it answers ("unknown
            # object" -- it has no AO 1), the pin it leaves must not carry
            # the routed controller's write to the router.
            client.read_property(addr, 1, 1, 85)
        except bc.BacnetError:
            pass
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
            if not info or not info["apdu"] or (info["apdu"][0] & 0xF0) != 0x00:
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
