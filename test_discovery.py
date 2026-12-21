"""Device-instance discovery tests.

Covers the Who-Is device-instance-range path end to end:

  * the range parser (single id, ranges, mixed lists, clamping, merging)
  * the on-the-wire encoding of the Who-Is range parameters, verified against
    bacpypes3 as an independent oracle (clause 16.10.1 says context-tagged
    UNSIGNED, minimum octets -- not an object identifier)
  * a live scan against the built-in simulator proving that a single id and a
    range really do narrow the reply set

Run:  PYTHONPATH=. python3 test_discovery.py

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import time

from bacnet import encoding as enc
from bacnet import netinfo
from bacnet.client import BacnetClient
from bacnet.simulator import BacnetSimulator
from server import instance_in_ranges, parse_instance_ranges

PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


def test_parser():
    print("== range parser ==")
    check("empty input means no filter", parse_instance_ranges("") == [])
    check("whitespace only means no filter", parse_instance_ranges("   ") == [])
    check("single id", parse_instance_ranges("1001") == [(1001, 1001)])
    check("hyphen range", parse_instance_ranges("1001-1050") == [(1001, 1050)])
    check("double-dot range", parse_instance_ranges("1001..1050") == [(1001, 1050)])
    check("colon range", parse_instance_ranges("1001:1050") == [(1001, 1050)])
    check("reversed range is normalised", parse_instance_ranges("1050-1001") == [(1001, 1050)])
    check("mixed list", parse_instance_ranges("1001, 2000-2010") == [(1001, 1001), (2000, 2010)])
    check("semicolons also separate",
          parse_instance_ranges("1001;2000-2010") == [(1001, 1001), (2000, 2010)])
    check("overlapping ranges merge",
          parse_instance_ranges("1001-1010,1005-1020") == [(1001, 1020)])
    check("adjacent ranges merge",
          parse_instance_ranges("1001-1010,1011-1020") == [(1001, 1020)])
    check("garbage is ignored", parse_instance_ranges("abc,,--") == [])
    check("negative clamps to zero", parse_instance_ranges("-5") == [(0, 0)])
    check("above the instance space clamps",
          parse_instance_ranges("9999999") == [(4194302, 4194302)])

    check("membership inside a range", instance_in_ranges(1005, [(1001, 1010)]))
    check("membership outside a range", not instance_in_ranges(1011, [(1001, 1010)]))
    check("membership with no filter", instance_in_ranges(7, []))


def test_encoding():
    print("== Who-Is range encoding ==")
    low, high = 1001, 1050
    apdu = bytes([0x10, 0x08]) + enc.ctx_uint(0, low) + enc.ctx_uint(1, high)

    check("service choice is Who-Is", apdu[:2] == b"\x10\x08", apdu[:2].hex())
    check("low limit is context tag 0", apdu[2] >> 4 == 0 and apdu[2] & 0x08, hex(apdu[2]))
    check("high limit is context tag 1", apdu[5] >> 4 == 1 and apdu[5] & 0x08, hex(apdu[5]))
    check("low limit uses minimum octets (2)", apdu[2] & 0x07 == 2, hex(apdu[2]))
    check("encoded frame matches the spec", apdu.hex() == "10080a03e91a041a", apdu.hex())

    # Independent oracle: bacpypes3 declares these as Unsigned(_context=0/1).
    try:
        from bacpypes3.apdu import UnconfirmedRequestPDU, WhoIsRequest

        pdu = UnconfirmedRequestPDU()
        pdu.apduType = 1
        pdu.apduService = 8
        pdu.pduData = bytearray(apdu[2:])
        decoded = WhoIsRequest.decode(pdu)
        check("bacpypes3 decodes our low limit",
              decoded.deviceInstanceRangeLowLimit == low,
              decoded.deviceInstanceRangeLowLimit)
        check("bacpypes3 decodes our high limit",
              decoded.deviceInstanceRangeHighLimit == high,
              decoded.deviceInstanceRangeHighLimit)
    except ImportError:
        testenv.skip("bacpypes3 not installed (oracle check)")

    # A one-octet limit must not grow: 7 -> 0x09 0x07.
    check("single-octet limit", enc.ctx_uint(0, 7).hex() == "0907", enc.ctx_uint(0, 7).hex())
    check("three-octet limit",
          enc.ctx_uint(1, 4194302).hex() == "1b3ffffe", enc.ctx_uint(1, 4194302).hex())


def test_live_scan():
    print("== live scan against the simulator ==")
    sim = BacnetSimulator(port=47831)
    sim.start()
    client = BacnetClient(port=47821, demo_target=False)
    target = [("127.0.0.1", 47831)]
    time.sleep(0.3)
    try:
        every = sorted(d["device_instance"] for d in
                       client.who_is(targets=target, timeout=1.2))
        check("unfiltered scan sees all three", every == [1001, 2002, 3003], every)

        # The simulator must emit a standard I-Am.  When it emitted a malformed
        # one, a broken decoder still passed every test while real devices were
        # invisible on site -- so check the fields, not just the instance.
        first = client.who_is(targets=target, timeout=1.2)[0]
        # maxAPDULengthAccepted is a length in octets (16.9.2), not the 4-bit
        # size code of a confirmed-request header.
        check("I-Am carries the right max APDU", first.get("max_apdu") == 1476,
              first.get("max_apdu"))
        check("I-Am carries the right segmentation", first.get("segmentation") == 3,
              first.get("segmentation"))
        check("I-Am carries the right vendor id", first.get("vendor_id") == 999,
              first.get("vendor_id"))

        one = sorted(d["device_instance"] for d in
                     client.who_is(targets=target, ranges=[(1001, 1001)], timeout=1.2))
        check("single id returns only that device", one == [1001], one)

        missing = sorted(d["device_instance"] for d in
                         client.who_is(targets=target, ranges=[(1002, 1002)], timeout=1.2))
        check("unknown id returns nothing", missing == [], missing)

        block = sorted(d["device_instance"] for d in
                       client.who_is(targets=target, ranges=[(2000, 3000)], timeout=1.2))
        check("range returns only devices inside it", block == [2002], block)

        pair = sorted(d["device_instance"] for d in
                      client.who_is(targets=target,
                                    ranges=[(1001, 1001), (3003, 3003)], timeout=1.2))
        check("two ranges in one scan", pair == [1001, 3003], pair)

        legacy = sorted(d["device_instance"] for d in
                        client.who_is(targets=target, low=1001, high=1001, timeout=1.2))
        check("legacy low/high arguments still work", legacy == [1001], legacy)
    finally:
        sim.stop()
        client.close()


def test_scan_latency():
    """A scan must not sit out its whole timeout once the network is quiet."""
    print("\n== scan latency ==")
    sim = BacnetSimulator(port=47833)
    sim.start()
    client = BacnetClient(port=47823, demo_target=False)
    time.sleep(0.3)
    try:
        start = time.time()
        found = client.who_is(targets=[("127.0.0.1", 47833)], timeout=5.0)
        elapsed = time.time() - start
        check("finds the devices", len(found) == 3, len(found))
        check("returns well before a 5 s timeout", elapsed < 3.0, round(elapsed, 2))

        start = time.time()
        empty = client.who_is(targets=[("127.0.0.1", 47839)], timeout=1.5)
        elapsed = time.time() - start
        check("empty scan finds nothing", empty == [], empty)
        check("empty scan still waits out the timeout", elapsed >= 1.4, round(elapsed, 2))
    finally:
        sim.stop()
        client.close()


def test_netinfo():
    """Adapter enumeration drives the directed-broadcast destinations."""
    print("\nAdapter enumeration")
    adapters = netinfo.list_adapters()
    check("adapters enumerated", isinstance(adapters, list))
    check("loopback excluded", all(not a["loopback"] for a in adapters))
    for adapter in adapters:
        check(f"{adapter['ip']} has a netmask", bool(adapter["netmask"]))
        check(f"{adapter['ip']} prefix in range", 0 < adapter["prefix"] <= 32,
              adapter["prefix"])
        # broadcast must be the top address of the adapter's own subnet
        check(f"{adapter['ip']} broadcast is subnet top",
              adapter["broadcast"].rsplit(".", 1)[0] ==
              adapter["network"].rsplit(".", 1)[0] or adapter["prefix"] < 24,
              f"{adapter['network']}/{adapter['prefix']} -> {adapter['broadcast']}")
    broadcasts = netinfo.directed_broadcasts(adapters)
    check("directed broadcasts unique", len(broadcasts) == len(set(broadcasts)))
    check("limited broadcast never used as directed",
          "255.255.255.255" not in broadcasts)
    check("find_adapter round-trips", (not adapters) or
          netinfo.find_adapter(adapters[0]["ip"]) is not None)


def test_down_adapter_is_not_dropped():
    """psutil calls real adapters 'down' on Windows Server; they must still count."""
    print("\nAdapter robustness")
    from bacnet import netinfo as _netinfo

    fake = [
        {"name": "mgmt", "ip": "10.0.0.5", "netmask": "255.255.255.0",
         "prefix": 24, "network": "10.0.0.0", "broadcast": "10.0.0.255",
         "loopback": False, "up": True},
        {"name": "bacnet", "ip": "172.20.4.9", "netmask": "255.255.252.0",
         "prefix": 22, "network": "172.20.4.0", "broadcast": "172.20.7.255",
         "loopback": False, "up": False},          # wrongly reported down
    ]
    broadcasts = _netinfo.directed_broadcasts(fake)
    check("a down-flagged adapter still yields its directed broadcast",
          "172.20.7.255" in broadcasts, broadcasts)
    check("both subnets are covered", len(broadcasts) == 2, broadcasts)

    # /22 mask must not be truncated to a /24 broadcast.
    check("/22 broadcast is the subnet top", "172.20.7.255" in broadcasts, broadcasts)

    # And the client must at least *attempt* a sender on that adapter.  The
    # fake addresses do not exist on this machine, so the bind fails; what is
    # being checked is that the adapter was not filtered out before the bind.
    from bacnet import BacnetClient as _Client
    from bacnet import client as _client_mod
    original = _client_mod.netinfo.list_adapters
    attempted = []
    real_bind = _Client._bind_sender

    def recording_bind(self, adapter):
        attempted.append(adapter.get("ip"))
        return real_bind(self, adapter)

    _client_mod.netinfo.list_adapters = lambda: fake
    _Client._bind_sender = recording_bind
    try:
        client = _Client(port=0, demo_target=False, timeout=0.5)
        try:
            check("a down-flagged adapter is still attempted",
                  "172.20.4.9" in attempted, attempted)
            check("every adapter with an address is attempted",
                  set(attempted) >= {"10.0.0.5", "172.20.4.9"}, attempted)
        finally:
            client.close()
    finally:
        _Client._bind_sender = real_bind
        _client_mod.netinfo.list_adapters = original


def test_socket_layout():
    """The receiver/sender split is what makes discovery work on a multi-NIC PC."""
    print("\nSocket layout")
    import socket as _socket
    import struct
    import time
    from bacnet import BacnetClient

    # A free port chosen at run time, so the test never fights a running
    # bacpro or another BACnet tool for 47808 on the build machine.
    probe = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    probe.bind(("", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    client = BacnetClient(port=free_port, demo_target=False, timeout=1.0)
    try:
        roles = [entry["role"] for entry in client.socks]
        check("a wildcard receiver exists", "recv" in roles, roles)
        receiver = next(e for e in client.socks if e["role"] == "recv")
        check("receiver is bound to the wildcard address", receiver["ip"] == "",
              receiver["ip"])
        check("every socket is read from",
              len(client._threads) == len(client.socks), len(client._threads))

        senders = [e for e in client.socks if e["role"] == "send"]
        check("senders are pinned to an adapter",
              all(e["ip"] for e in senders), [e["ip"] for e in senders])
        check("senders use an ephemeral port",
              all(e["port"] != 47808 for e in senders),
              [e["port"] for e in senders])

        check("a loopback sender exists",
              any(e.get("loopback") for e in client.socks),
              [e["role"] for e in client.socks])

        # A controller answers with an I-Am.  Prove the receiver hears one that
        # arrived on a different socket.  Broadcast loopback is not guaranteed
        # on every platform (Windows does not deliver a locally sent limited
        # broadcast back to a local socket), so the delivery check uses
        # loopback unicast and the broadcast is checked for a clean send.
        def iam_frame(instance):
            apdu = (bytes([0x10, 0x00]) + struct.pack(">I", (8 << 22) | instance)
                    + bytes([0x05, 0x00]) + struct.pack(">H", 999))
            npdu = bytes([0x01, 0x00]) + apdu
            return bytes([0x81, 0x0B]) + struct.pack(">H", len(npdu) + 4) + npdu

        dev = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        dev.setsockopt(_socket.SOL_SOCKET, _socket.SO_BROADCAST, 1)
        try:
            sent = True
            try:
                # The loopback broadcast, not 255.255.255.255: the limited
                # broadcast put a fake I-Am for device 4242 on the LAN of
                # whoever ran the suite.  127.255.255.255 is still a
                # broadcast to the kernel (EACCES without SO_BROADCAST).
                dev.sendto(iam_frame(4242), ("127.255.255.255", receiver["port"]))
            except OSError as exc:
                sent = False
                detail = str(exc)
            check("broadcast I-Am can be sent", sent,
                  "" if sent else detail)
            dev.sendto(iam_frame(4243), ("127.0.0.1", receiver["port"]))
            time.sleep(0.5)
            instances = [r["device_instance"] for r in client.iams()]
            check("I-Am reaches the receiver", 4243 in instances, instances)
        finally:
            dev.close()

        # A Who-Is aimed at loopback must leave from a loopback source.  On
        # Windows a socket bound to the LAN address cannot reach 127.0.0.1 at
        # all, which is why the demo network found nothing there.
        listener = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(3.0)
        try:
            port = listener.getsockname()[1]
            client.who_is(targets=[("127.0.0.1", port)], timeout=0.6,
                          auto_broadcast=False)
            try:
                _data, source = listener.recvfrom(2048)
                check("loopback target leaves from a loopback source",
                      source[0] == "127.0.0.1", source)
            except _socket.timeout:
                check("loopback target leaves from a loopback source", False,
                      "no datagram arrived")
        finally:
            listener.close()

        # Switching adapters must not lose the receiver.  Re-binding while the
        # old receiver still held the port used to fall back to an ephemeral
        # port, which silently kills broadcast discovery for the rest of the
        # session.
        before_port = next(e["port"] for e in client.socks if e["role"] == "recv")
        check("receiver took the requested port", before_port == free_port,
              (before_port, free_port))
        pinned = senders[0]["ip"] if senders else ""
        if pinned:
            client.set_local_ip(pinned)
            check("adapter switch keeps the receiver",
                  any(e["role"] == "recv" for e in client.socks),
                  [e["role"] for e in client.socks])
            after_port = next(e["port"] for e in client.socks if e["role"] == "recv")
            check("adapter switch keeps the receiver port",
                  after_port == before_port, (before_port, after_port))
            check("adapter switch restarts one thread per socket",
                  len(client._threads) == len(client.socks),
                  (len(client._threads), len(client.socks)))
            client.set_local_ip("")
            check("switching back keeps the receiver port",
                  next(e["port"] for e in client.socks if e["role"] == "recv")
                  == before_port, before_port)
    finally:
        client.close()



def test_ipconfig_parser():
    """The Windows fallback must work on a localised install, not just English.

    Windows translates the ipconfig labels, so a parser that matches on
    "Subnet Mask" finds nothing on a German or French build and silently
    degrades to a /24 assumption -- which is the wrong directed broadcast on
    the /22 and /16 subnets that plant networks use.
    """
    print("\nWindows ipconfig fallback")
    import subprocess
    import types

    english = """
Windows IP Configuration

Ethernet adapter Plant:

   Connection-specific DNS Suffix  . : corp.local
   IPv4 Address. . . . . . . . . . . : 172.20.4.9
   Subnet Mask . . . . . . . . . . . : 255.255.252.0
   Default Gateway . . . . . . . . . : 172.20.4.1

Wireless LAN adapter Wi-Fi:

   Media State . . . . . . . . . . . : Media disconnected
   Connection-specific DNS Suffix  . :

Ethernet adapter Management:

   IPv4 Address. . . . . . . . . . . : 10.0.0.5
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 10.0.0.1
"""

    german = """
Windows-IP-Konfiguration

Ethernet-Adapter Ethernet:

   Verbindungsspezifisches DNS-Suffix . . . :
   IPv4-Adresse  . . . . . . . . . . . . : 172.20.4.9
   Subnetzmaske  . . . . . . . . . . . . : 255.255.252.0
   Standardgateway . . . . . . . . . . . : 172.20.4.1
"""

    original = subprocess.run

    def parse(text):
        subprocess.run = lambda *a, **k: types.SimpleNamespace(stdout=text)
        try:
            return netinfo._from_ipconfig()
        finally:
            subprocess.run = original

    got = parse(english)
    by_ip = {a["ip"]: a for a in got}
    check("English ipconfig yields both real adapters",
          set(by_ip) == {"172.20.4.9", "10.0.0.5"}, list(by_ip))
    check("disconnected adapter is skipped", "0.0.0.0" not in by_ip)
    check("real /22 mask is read, not assumed /24",
          by_ip["172.20.4.9"]["prefix"] == 22, by_ip["172.20.4.9"]["prefix"])
    check("/22 directed broadcast is the subnet top",
          by_ip["172.20.4.9"]["broadcast"] == "172.20.7.255",
          by_ip["172.20.4.9"]["broadcast"])
    check("gateway is not mistaken for a netmask",
          by_ip["10.0.0.5"]["netmask"] == "255.255.255.0",
          by_ip["10.0.0.5"]["netmask"])

    de = parse(german)
    check("localised ipconfig still yields the adapter", len(de) == 1, de)
    check("localised mask parsed correctly",
          de and de[0]["prefix"] == 22, de and de[0]["prefix"])
    check("localised broadcast correct",
          de and de[0]["broadcast"] == "172.20.7.255", de and de[0]["broadcast"])


def test_host_machine_port_busy():
    """bacpro on the BMS host: the server already owns UDP 47808.

    This is the case that matters when bacpro is installed on the machine that
    hosts the BACnet server.  The receiver cannot have 47808, so it falls back
    to an ephemeral port.  Discovery must still work, because a device answers
    the source address of the Who-Is -- which is now that ephemeral port.
    """
    print("\nHost machine with UDP 47808 already taken")
    import socket

    sim = BacnetSimulator(port=47841)
    sim.start()
    # Occupy the port bacpro will ask for.  47808 is the real-world case, but
    # this sandbox sometimes already has it, so fall back to any free port:
    # the code path being tested (bind fails -> ephemeral fallback) is identical.
    blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    wanted = 47808
    try:
        blocker.bind(("0.0.0.0", wanted))
    except OSError:
        blocker.close()
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("0.0.0.0", 0))
        wanted = blocker.getsockname()[1]
    client = BacnetClient(port=wanted, demo_target=False)
    time.sleep(0.3)
    try:
        check("client fell back off the busy port", client.bind_fallback is True)
        check("client is listening on an ephemeral port",
              client.local_port != wanted and client.local_port > 0,
              client.local_port)
        found = sorted(d["device_instance"] for d in
                       client.who_is(targets=[("127.0.0.1", 47841)], timeout=1.5))
        check("discovery still works while the port is held", found == [1001, 2002, 3003],
              found)
        if found:
            value = client.read_property(("127.0.0.1", 47841), 0, 101, 85)
            check("read works through the fallback socket",
                  isinstance(value, float), value)
    finally:
        client.close()
        blocker.close()
        sim.stop()


def test_demo_isolation():
    """A real-site scan must never include the simulated building."""
    print("\nDemo network isolation")
    from bacnet.client import BacnetClient as _Client
    sim = BacnetSimulator(port=47851)
    sim.start()
    time.sleep(0.3)
    try:
        # demo_target False: the simulator is running but must not be scanned.
        quiet = _Client(port=47852, demo_target=False)
        try:
            found = quiet.who_is(targets=[], timeout=0.8, auto_broadcast=False)
            check("no demo devices leak into a real scan", found == [], found)
        finally:
            quiet.close()

        # demo_target True: the demo building is included on purpose.
        loud = _Client(port=47853, demo_target=True)
        loud.demo_port = 47851          # the simulator started above
        try:
            found = sorted(d["device_instance"] for d in
                           loud.who_is(targets=[], timeout=1.2,
                                       auto_broadcast=False))
            check("demo scan finds the simulated building",
                  found == [1001, 2002, 3003], found)
        finally:
            loud.close()
    finally:
        sim.stop()


def test_iam_decoding():
    """I-Am must decode whichever tag form the peer used.

    This is the regression test for the bug that made bacpro find nothing on
    any real site: the decoder read four raw octets from apdu[2], swallowing
    the tag octet, so 0xC4020003 looked like object type 784 and every real
    I-Am was discarded.  The frames below are the real ones -- the first is
    byte-for-byte what bacpypes3 0.1.0 sends for device 777.
    """
    print("== I-Am decoding ==")
    import struct
    from bacnet.client import parse_iam

    objid = struct.pack(">I", (8 << 22) | 777)

    real = bytes.fromhex("1000c40200030922040091002203e7")
    check("bacpypes3 I-Am decodes to device 777", parse_iam(real) == (777, 1024, 0, 999),
          parse_iam(real))

    ctx = (bytes.fromhex("1000") + b"\x0c" + objid
           + b"\x19\x04" + b"\x29\x00" + b"\x3a" + struct.pack(">H", 999))
    check("context-tagged I-Am decodes", parse_iam(ctx) == (777, 4, 0, 999), parse_iam(ctx))

    legacy = bytes.fromhex("1000") + objid + bytes([4, 0]) + struct.pack(">H", 999)
    check("legacy untagged I-Am still decodes", parse_iam(legacy) == (777, 4, 0, 999),
          parse_iam(legacy))

    not_device = bytes.fromhex("1000c4") + struct.pack(">I", (5 << 22) | 3) + b"\x22\x04\x00"
    check("non-device object is rejected", parse_iam(not_device) is None)
    check("truncated I-Am is rejected", parse_iam(b"\x10\x00\xc4\x02") is None)

    # The exact old failure mode, asserted directly so it can never come back.
    raw = struct.unpack(">I", real[2:6])[0]
    check("the old fixed-offset read would have failed", (raw >> 22) != 8, raw >> 22)


def test_real_stack_interop():
    """Discover a device built by a *different* BACnet stack.

    Every earlier discovery test talked to bacpro's own simulator, so both
    sides shared the same (wrong) idea of what an I-Am looks like.  This test
    stands up a real bacpypes3 device and asks bacpro to find it -- the check
    that would have caught the I-Am bug before it ever reached a site.
    """
    print("== interop with a real bacpypes3 device ==")
    try:
        import asyncio
        import socket
        import threading
        from bacpypes3.app import Application, NormalLinkLayer_ipv4
        from bacpypes3.local.device import DeviceObject
        from bacpypes3.pdu import IPv4Address
    except Exception as exc:  # pragma: no cover - optional dependency
        testenv.skip(f"bacpypes3 not available ({exc})")
        return

    port = _free_udp_port()
    ready = threading.Event()
    holder = {}

    def run():
        async def main():
            dev = DeviceObject(
                objectIdentifier=("device", 4242),
                objectName="InteropDev",
                vendorIdentifier=999,
                maxApduLengthAccepted=1024,
                segmentationSupported="segmentedBoth",
            )
            app = Application.from_object_list([dev])
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("0.0.0.0", port))
            addr = IPv4Address(f"0.0.0.0:{port}")
            ll = NormalLinkLayer_ipv4(addr, bind_socket=sock)
            app.link_layers[dev.objectIdentifier] = ll
            app.nsap.bind(ll, address=addr)
            holder["app"] = app
            ready.set()
            await asyncio.sleep(30)

        loop = asyncio.new_event_loop()
        holder["loop"] = loop
        try:
            loop.run_until_complete(main())
        except Exception:
            ready.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    if not ready.wait(15):
        check("real stack came up", False, "timeout")
        return
    time.sleep(0.5)

    client = BacnetClient(timeout=2.0)
    try:
        devices = client.who_is(targets=[("127.0.0.1", port)])
    finally:
        client.close()

    found = [d for d in devices if d["device_instance"] == 4242]
    check("a real bacpypes3 device is discovered", bool(found), devices)
    if found:
        check("its vendor id survives the round trip", found[0]["vendor_id"] == 999, found[0])
        check("its max APDU survives the round trip", found[0]["max_apdu"] == 1024, found[0])

    # ReadPropertyMultiple is the bulk path the console uses for every device.
    # It has its own encoding rules (no outer opening tag, untagged ReadResult)
    # and a real stack rejects the request outright if they are wrong.
    client = BacnetClient(timeout=2.0)
    try:
        rpm = client.read_property_multiple(
            ("127.0.0.1", port), [(8, 4242, [77, 120, 121, 62])])
    except Exception as exc:
        rpm = {"error": str(exc)}
    finally:
        client.close()
    entry = rpm.get((8, 4242)) if isinstance(rpm, dict) else None
    check("ReadPropertyMultiple is accepted by a real stack", entry is not None, rpm)
    if entry:
        props = entry["properties"]
        check("RPM returns object-name", props.get(77) == "InteropDev", props)
        check("RPM returns vendor-identifier", props.get(120) == 999, props)
        check("RPM returns max-apdu", props.get(62) == 1024, props)

    app = holder.get("app")
    if app is not None:
        try:
            app.close()
        except Exception:
            pass


def _free_udp_port():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def test_rpm_encoding():
    """Our ReadPropertyMultiple request must match a real stack byte for byte."""
    print("== ReadPropertyMultiple encoding ==")
    from bacnet.client import encode_rpm

    ours = encode_rpm(1, [(8, 777, [77, 70])])
    # Header: type 0 with SA set (segmented replies accepted), 64 segments /
    # 1476 octets, invoke, service (135 20.1.2), then the service body.
    check("RPM header is a confirmed request", ours[:3] == bytes([0x02, 0x65, 0x01]), ours[:3].hex())
    check("RPM service choice is 0x0E", ours[3] == 0x0E, hex(ours[3]))
    check("RPM body has no outer opening tag", ours[4] != 0x0E, hex(ours[4]))

    try:
        from bacpypes3.apdu import ReadPropertyMultipleRequest, ReadAccessSpecification
        from bacpypes3.basetypes import PropertyReference
        from bacpypes3.primitivedata import ObjectIdentifier
    except Exception as exc:  # pragma: no cover
        testenv.skip(f"bacpypes3 not available ({exc})")
        return

    spec = ReadAccessSpecification(
        objectIdentifier=ObjectIdentifier(("device", 777)),
        listOfPropertyReferences=[PropertyReference(propertyIdentifier=77),
                                  PropertyReference(propertyIdentifier=70)])
    oracle = bytes(ReadPropertyMultipleRequest(
        listOfReadAccessSpecifications=[spec]).encode().pduData)
    check("RPM matches bacpypes3 byte for byte", ours[4:] == oracle,
          f"ours={ours[4:].hex()} oracle={oracle.hex()}")


def test_scan_by_ip():
    """Scanning a controller by its IP address (directed, unicast-only)."""
    print("\nScan by device IP")
    import server as S
    from bacnet import BacnetSimulator

    check("single IP parses", S.parse_targets("192.168.1.10") == [("192.168.1.10", 47808)])
    check("IP with port parses", S.parse_targets("192.168.1.10:47809") == [("192.168.1.10", 47809)])
    check("last-octet range expands", len(S.parse_targets("192.168.1.10-20")) == 11)
    check("reversed full range expands", len(S.parse_targets("192.168.1.20-192.168.1.10")) == 11)
    check("/24 expands to hosts", len(S.parse_targets("192.168.1.0/24")) == 254)
    check("huge block is capped", len(S.parse_targets("10.0.0.0/8")) == S.MAX_TARGET_HOSTS)
    check("duplicates collapse", len(S.parse_targets("10.0.0.1, 10.0.0.1 10.0.0.2")) == 2)
    check("typos are reported", S.bad_targets("10.0.0.300, abc, 10.0.0.1") == ["10.0.0.300", "abc"])
    check("host list is a directed scan", S.targeted_by_ip(S.parse_targets("10.0.0.1")))
    check("directed broadcast is still a broadcast",
          not S.targeted_by_ip(S.parse_targets("10.0.5.255")))
    try:
        S._scan_params({"targets": "10.0.0.999"})
        check("typo refused instead of broadcasting", False)
    except ValueError:
        check("typo refused instead of broadcasting", True)

    one = BacnetSimulator(port=47861); one.start()
    router = BacnetSimulator(port=47862, router_net=100); router.start()
    old_demo = S.ip_client.demo_target
    S.ip_client.demo_target = False
    time.sleep(0.4)

    def run(**kw):
        params = S._scan_params(dict(timeout=2, **kw))
        params["report_missing"] = False
        job = S.start_scan(params)
        deadline = time.time() + 30
        while job["finished"] is None and time.time() < deadline:
            time.sleep(0.05)
        return sorted((r["instance"], r["port"]) for r in job["rows"].values())

    try:
        a = run(targets="127.0.0.1:47861")
        check("IP scan finds the controllers at that IP",
              {i for i, _ in a} >= {1001, 2002, 3003}, str(a))
        check("IP scan ignores every other address", all(p == 47861 for _, p in a), str(a))
        b = run(targets="127.0.0.1:47862")
        check("IP scan of a router finds ARCNET devices behind it",
              {7001, 7002, 7003} <= {i for i, _ in b}, str(b))
        c = run(targets="127.0.0.1:47862", instances="7002")
        check("IP + Device ID narrows to one controller", c == [(7002, 47862)], str(c))
        d = run(targets="127.0.0.1:47869")
        check("nothing at that IP finds nothing", d == [], str(d))
    finally:
        S.ip_client.demo_target = old_demo
        one.stop(); router.stop()


def test_scan_by_ip_edges():
    """Device IP edge cases: cost of the cap, validation, broadcast intent."""
    print("\nScan by device IP -- edge cases")
    import server as S
    from bacnet.client import BVLC_BROADCAST, BVLC_UNICAST, BacnetClient as _Client

    # The cap must apply while expanding, not after: list() of a /8 is 16 million
    # objects, and of a /0 exhausts memory before the slice is ever taken.
    for block in ("10.0.0.0/8", "0.0.0.0/0"):
        started = time.time()
        count = len(S.parse_targets(block))
        elapsed = time.time() - started
        check(f"{block} is capped without materialising it",
              count == S.MAX_TARGET_HOSTS and elapsed < 1.0,
              f"{count} hosts in {elapsed:.2f}s")
    started = time.time()
    check("IPv6 block is refused, not expanded",
          S.bad_targets("fe80::/64") == ["fe80::/64"] and time.time() - started < 1.0)
    check("IPv6 host is refused (every socket is IPv4)", S.bad_targets("::1") == ["::1"])

    check("port 0 is refused", S.bad_targets("10.0.0.1:0") == ["10.0.0.1:0"])
    check("port above 65535 is refused",
          S.bad_targets("10.0.0.1:65536") == ["10.0.0.1:65536"])
    check("port 65535 is accepted",
          S.parse_targets("10.0.0.1:65535") == [("10.0.0.1", 65535)])

    # Separators match the console's own validator.
    check("tab-separated list parses",
          S.parse_targets("10.0.0.1\t10.0.0.2") == [("10.0.0.1", 47808), ("10.0.0.2", 47808)])
    check("spaces around a range dash are one range",
          len(S.parse_targets("10.0.0.1 - 10.0.0.5")) == 5)
    check("three-part range is refused",
          S.bad_targets("10.0.0.1-10.0.0.5-10.0.0.9") == ["10.0.0.1-10.0.0.5-10.0.0.9"])

    # Broadcast intent comes from what was typed, never from the expanded hosts.
    def by_ip(raw):
        return S.scan_by_ip(raw, S.parse_targets(raw))

    check("/23 stays unicast although it holds 10.0.0.255 as a host", by_ip("10.0.0.0/23"))
    check("range across a .255 stays unicast", by_ip("10.0.0.250-10.0.1.5"))
    check("a typed x.x.x.255 is a broadcast", not by_ip("10.0.5.255"))
    check("a typed 255.255.255.255 is a broadcast", not by_ip("255.255.255.255"))
    check("one broadcast in the list makes it a site scan",
          not by_ip("10.0.0.5, 10.0.5.255"))
    check("no valid targets is never unicast-only", not S.scan_by_ip("", []))
    real_broadcasts = S.netinfo.directed_broadcasts
    S.netinfo.directed_broadcasts = lambda adapters=None: ["192.168.1.127"]
    try:
        check("a local /25 broadcast (.127) is a broadcast", not by_ip("192.168.1.127"))
        check("a host on that /25 is a device", by_ip("192.168.1.100"))
    finally:
        S.netinfo.directed_broadcasts = real_broadcasts
    check("_scan_params carries the typed intent",
          S._scan_params({"targets": "10.0.0.0/23"})["by_ip"] is True)

    # Filtering: a bare host takes any source port, host:port must match.
    def iam(host, port):
        return {"device_instance": 1, "address": (host, port), "port": port}

    replies = [iam("10.0.0.5", 47808), iam("10.0.0.5", 47809), iam("10.0.0.6", 47809)]
    kept = S.filter_to_targets(replies, S.parse_targets("10.0.0.5, 10.0.0.5:47809"), True)
    check("bare host and host:port together keep both replies",
          sorted(r["port"] for r in kept) == [47808, 47809], kept)
    kept = S.filter_to_targets(replies, S.parse_targets("10.0.0.5:47809"), True)
    check("host:port alone keeps only that port",
          [(r["address"][0], r["port"]) for r in kept] == [("10.0.0.5", 47809)], kept)
    check("a broadcast scan is never filtered",
          S.filter_to_targets(replies, S.parse_targets("10.0.0.5"), False) == replies)

    # Scan engine: a /23 is a directed scan, and replies from outside are dropped.
    calls = []
    fake_iams = [
        {"device_instance": 501, "address": ("10.0.0.255", 47808), "port": 47808,
         "vendor_id": 999, "max_apdu": 480, "segmentation": 0},
        {"device_instance": 502, "address": ("172.16.9.9", 47808), "port": 47808,
         "vendor_id": 999, "max_apdu": 480, "segmentation": 0},
    ]

    def fake_who_is(**kwargs):
        calls.append(kwargs)
        return [dict(record) for record in fake_iams]

    def fake_summary(address, iam):
        raise TimeoutError("no ReadProperty reply")

    original_who_is, original_summary = S.ip_client.who_is, S.read_device_summary
    S.ip_client.who_is, S.read_device_summary = fake_who_is, fake_summary
    try:
        job = S.start_scan(S._scan_params(
            {"transport": "ip", "targets": "10.0.0.0/23", "timeout": 1,
             "reverify": "1", "missing": "0"}))
        deadline = time.time() + 6
        while job["phase"] not in ("done", "cancelled", "failed") and time.time() < deadline:
            time.sleep(0.05)
        check("/23 scan is sent unicast-only", calls and calls[-1]["unicast_only"] is True,
              calls[-1:] and calls[-1]["unicast_only"])
        check("/23 scan skips the re-verify sweep",
              calls and len(calls[-1]["targets"]) == 510, calls[-1:] and len(calls[-1]["targets"]))
        check("/23 scan keeps x.x.0.255 and drops replies from outside",
              sorted(row["instance"] for row in job["rows"].values()) == [501],
              sorted(row["instance"] for row in job["rows"].values()))

        client = S.app.test_client()
        calls.clear()
        response = client.get("/api/discover?targets=10.0.0.999&timeout=1")
        check("/api/discover refuses a typo instead of broadcasting",
              response.status_code == 400 and not calls, (response.status_code, calls))
        response = client.post("/api/scan/start",
                               json={"targets": "127.0.0.1:99999", "timeout": 1})
        check("an out-of-range port is a 400, not a sendto crash",
              response.status_code == 400, (response.status_code, response.get_json()))
        response = client.get("/api/discover?targets=10.0.0.0/23&timeout=1")
        check("/api/discover sends a /23 unicast-only",
              response.status_code == 200 and calls and calls[-1]["unicast_only"] is True,
              (response.status_code, calls[-1:]))
    finally:
        S.ip_client.who_is, S.read_device_summary = original_who_is, original_summary

    # Client: unicast_only never addresses a host as a broadcast and never adds
    # the demo building, even when demo_target is on.
    demo = BacnetSimulator(port=47881); demo.start()
    plain = BacnetSimulator(port=47882); plain.start()
    time.sleep(0.3)
    loud = _Client(port=47883, demo_target=True)
    loud.demo_port = 47881
    functions = []
    real_bvlc = loud._bvlc
    loud._bvlc = lambda function, payload: (functions.append(function),
                                            real_bvlc(function, payload))[1]
    try:
        found = loud.who_is(targets=[("127.0.0.1", 47882)], timeout=1.2,
                            auto_broadcast=False, unicast_only=True)
        check("unicast-only scan leaves the demo building out",
              found and all(d["port"] == 47882 for d in found),
              sorted((d["device_instance"], d["port"]) for d in found))
        functions.clear()
        loud.who_is(targets=[("127.0.0.255", 47999)], timeout=0.4,
                    auto_broadcast=False, global_broadcast=False, unicast_only=True)
        check("a .255 host in a unicast-only scan gets Original-Unicast",
              functions and BVLC_BROADCAST not in functions
              and set(functions) == {BVLC_UNICAST}, functions)
    finally:
        loud.close()
        demo.stop(); plain.stop()


def test_scan_safeguards():
    """Overlapping scans, unsent datagrams, BBMD fallback, MS/TP and the API guard."""
    print("\nScan safeguards")
    import logging
    import threading
    import server as S
    from bacnet.client import BacnetClient as _Client

    # --- client --------------------------------------------------------------
    a = BacnetSimulator(port=47891); a.start()
    b = BacnetSimulator(port=47892); b.start()
    time.sleep(0.3)
    shared = _Client(port=47893, demo_target=False)
    results = {}

    def scan(name, port, delay):
        time.sleep(delay)
        results[name] = shared.who_is(targets=[("127.0.0.1", port)], timeout=1.5,
                                      auto_broadcast=False, unicast_only=True)

    try:
        # The second scan starts while the first is still collecting I-Ams.
        threads = [threading.Thread(target=scan, args=("a", 47891, 0)),
                   threading.Thread(target=scan, args=("b", 47892, 0.2))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        for name, port in (("a", 47891), ("b", 47892)):
            got = results.get(name) or []
            check(f"overlapping scans keep their own answers ({name})",
                  got and all(r["port"] == port for r in got),
                  sorted((r["device_instance"], r["port"]) for r in got))

        real_bvlc = shared._bvlc
        shared._bvlc = lambda function, payload: b"\x00" * 70000     # EMSGSIZE
        try:
            shared.who_is(targets=[("127.0.0.1", 47891)], timeout=0.4,
                          auto_broadcast=False, unicast_only=True)
        finally:
            shared._bvlc = real_bvlc
        stats = getattr(shared, "last_who_is", None) or {}
        check("refused sends are counted, not swallowed",
              stats.get("sent", 0) > 0 and stats.get("failed") == stats.get("sent")
              and bool(stats.get("error")), stats)

        records = []
        handler = logging.Handler()
        handler.emit = records.append
        logger = logging.getLogger("bacnet.client")
        old_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            shared.who_is(targets=S.parse_targets("127.0.1.0/26"), timeout=0.4,
                          auto_broadcast=False, unicast_only=True)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        plans = [r.getMessage() for r in records if r.getMessage().startswith("Who-Is plan")]
        check("a swept block's plan is summarised, not listed",
              plans and "destinations" in plans[-1] and len(plans[-1]) < 400,
              plans[-1:] and plans[-1][:120])
    finally:
        shared.close()
        a.stop(); b.stop()

    # --- scan engine and HTTP ------------------------------------------------
    calls = []
    named = {"device_instance": 601, "address": ("10.9.0.5", 47808), "port": 47808,
             "vendor_id": 999, "max_apdu": 480, "segmentation": 0}
    other = {"device_instance": 602, "address": ("10.9.7.7", 47808), "port": 47808,
             "vendor_id": 999, "max_apdu": 480, "segmentation": 0}

    def fake_who_is(**kwargs):
        calls.append(kwargs)
        S.ip_client.last_who_is = {"sent": 4, "failed": 1,
                                   "error": "10.9.0.5:47808: [Errno 101] Network is unreachable"}
        # Nothing answers directly; through the BBMD the whole remote site does.
        return [dict(named), dict(other)] if kwargs.get("distribute") else []

    def fake_summary(address, iam):
        raise TimeoutError("no ReadProperty reply")

    def run_scan(**source):
        job = S.start_scan(S._scan_params(dict(transport="ip", timeout=1, missing="0", **source)))
        deadline = time.time() + 6
        while job["phase"] not in ("done", "cancelled", "failed") and time.time() < deadline:
            time.sleep(0.05)
        return job

    def flags(entries):
        return [{k: c.get(k) for k in ("unicast_only", "distribute")} for c in entries]

    original = (S.ip_client.who_is, S.read_device_summary,
                S.ip_client.foreign_status, S.mstp_connected)
    S.ip_client.who_is, S.read_device_summary = fake_who_is, fake_summary
    client = S.app.test_client()
    try:
        S.ip_client.foreign_status = lambda: None
        job = run_scan(targets="10.9.0.5")
        check("without a BBMD a silent directed scan is not retried",
              len(calls) == 1, flags(calls))
        check("unsent datagrams are reported in the scan log",
              any(e["kind"] == "warn" and "could not be sent" in e["message"]
                  for e in job["log"]), [e["message"] for e in job["log"]])

        calls.clear()
        S.ip_client.foreign_status = lambda: {"bbmd": "10.9.0.1:47808", "ttl": 300, "age": 1.0}
        job = run_scan(targets="10.9.0.5")
        check("registered with a BBMD, a silent directed scan retries through it",
              len(calls) == 2 and calls[1].get("distribute") is True
              and calls[1].get("unicast_only") is True, flags(calls))
        check("the BBMD retry still keeps only the named address",
              sorted(r["instance"] for r in job["rows"].values()) == [601],
              sorted(r["instance"] for r in job["rows"].values()))
        check("the retry is explained in the scan log",
              any("asking BBMD" in e["message"] for e in job["log"]),
              [e["message"] for e in job["log"]])
        calls.clear()
        response = client.get("/api/discover?targets=10.9.0.5&timeout=1")
        check("/api/discover retries through the BBMD as well",
              response.status_code == 200 and len(calls) == 2
              and calls[1].get("distribute") is True,
              (response.status_code, flags(calls)))
        check("/api/discover keeps only the named address after the retry",
              [d["instance"] for d in (response.get_json() or {}).get("devices", [])] == [601],
              response.get_json())

        # MS/TP: a Device IP would be ignored by a serial broadcast, so refuse it.
        def refused(source):
            try:
                S._scan_params(source)
            except ValueError as exc:
                return "Device IP" in str(exc)
            return False

        check("transport=mstp with a Device IP is refused",
              refused({"transport": "mstp", "targets": "10.9.0.5"}))
        S.mstp_connected = lambda: True
        check("transport=auto with MS/TP connected and a Device IP is refused",
              refused({"transport": "auto", "targets": "10.9.0.5"}))
        check("transport=ip with a Device IP is still fine while MS/TP is connected",
              not refused({"transport": "ip", "targets": "10.9.0.5"}))
        S.mstp_connected = original[3]
        response = client.get("/api/discover?transport=mstp&targets=10.9.0.5")
        check("/api/discover refuses a Device IP for MS/TP",
              response.status_code == 400 and "Device IP" in (response.get_json() or {}).get("error", ""),
              (response.status_code, response.get_json()))
    finally:
        (S.ip_client.who_is, S.read_device_summary,
         S.ip_client.foreign_status, S.mstp_connected) = original

    # --- local API guard -------------------------------------------------------
    check("a plain local request passes", client.get("/api/status").status_code == 200)
    check("a foreign Host is refused (DNS rebinding)",
          client.get("/api/status", headers={"Host": "attacker.example:5001"}).status_code == 403)
    check("a foreign Host cannot load the console either",
          client.get("/", headers={"Host": "attacker.example"}).status_code == 403)
    check("a cross-site request is refused",
          client.get("/api/status", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403)
    check("a foreign Origin is refused",
          client.post("/api/scan/cancel", json={"id": "x"},
                      headers={"Origin": "https://attacker.example"}).status_code == 403)
    check("Origin: null (sandboxed frame) is refused",
          client.post("/api/scan/cancel", json={"id": "x"},
                      headers={"Origin": "null"}).status_code == 403)
    check("the console's own Origin passes",
          client.post("/api/scan/cancel", json={"id": "x"},
                      headers={"Origin": "http://localhost"}).status_code == 404)
    check("GET can no longer start a scan",
          client.get("/api/scan/start?targets=10.9.0.5").status_code != 200)

def test_discovery_speed_and_completeness():
    """Discovery at site scale: silent controllers, late responders, early exit."""
    print("\nDiscovery speed and completeness")
    import socket as _socket
    import server as S
    from bacnet.simulator import BacnetSimulator

    class OneDevice(BacnetSimulator):
        """One controller with its own instance; ``mute`` answers Who-Is only."""

        def __init__(self, port, instance, mute=False, latency=0.0):
            super().__init__(port=port, latency=latency)
            dev = dict(self.devices[1001])
            dev["instance"] = instance
            dev["name"] = f"DEV-{instance}"
            self.devices = {instance: dev}
            self.mute = mute

        def _handle_read_property(self, apdu, addr, route=None):
            if not self.mute:
                return super()._handle_read_property(apdu, addr, route)

        def _handle_rpm(self, apdu, addr, route=None):
            if not self.mute:
                return super()._handle_rpm(apdu, addr, route)

    def fleet(count, first, **kw):
        # Each simulator binds port 0, so the OS picks a unique port.  Fixed
        # blocks (48200+) sit in the ephemeral range, where another socket
        # took 48300 once (friendly-bohr 6741c55 moved them below 32768
        # instead).  Probed "free" ports are not enough: simulators set
        # SO_REUSEADDR, so two handed the same port would share it.
        sims = [OneDevice(0, first + i, **kw) for i in range(count)]
        for sim in sims:
            sim.start()
        return sims

    def scan(sims, limit=40):
        params = S._scan_params({"targets": ", ".join(f"127.0.0.1:{s.port}" for s in sims),
                                 "timeout": 3})
        params["report_missing"] = False
        params["reverify"] = False
        started = time.time()
        job = S.start_scan(params)
        while job["finished"] is None and time.time() - started < limit:
            time.sleep(0.05)
        return job, time.time() - started

    old_demo = S.ip_client.demo_target
    S.ip_client.demo_target = False
    muted = fleet(40, 300000, mute=True)
    healthy = fleet(5, 310000)
    time.sleep(0.4)
    try:
        # 40 controllers that answer Who-Is but ignore reads used to deadlock
        # the shared pool: healthy devices in the same scan, and every device
        # in every later scan, were reported unreadable until a restart.
        job, took = scan(muted + healthy)
        status = {row["instance"]: row["status"] for row in job["rows"].values()}
        check("healthy controllers are identified despite 40 silent ones",
              all(status.get(310000 + i) == "identified" for i in range(5)),
              {k: v for k, v in status.items() if k >= 310000})
        check("the silent ones are reported unreadable",
              sum(1 for k, v in status.items() if k < 310000 and v == "unreadable") == 40,
              sorted(set(status.values())))
        check("40 silent controllers cost one summary budget, not a queue",
              took < 12.0, f"{took:.1f}s")
        try:
            S.EXECUTOR.submit(lambda: 1).result(timeout=5)
            S.READ_POOL.submit(lambda: 1).result(timeout=5)
            responsive = True
        except Exception:  # noqa: BLE001
            responsive = False
        check("the shared pools are still responsive afterwards", responsive)
        job, took = scan(healthy)
        check("a later scan still identifies healthy controllers",
              sum(1 for r in job["rows"].values() if r["status"] == "identified") == 5,
              [r["status"] for r in job["rows"].values()])

        # A Device IP scan ends once every named target has answered.
        job, _ = scan(healthy[:1])
        check("a Device IP scan returns without waiting out the settle window",
              job["presence_ms"] is not None and job["presence_ms"] < 800,
              job["presence_ms"])
    finally:
        for sim in muted + healthy:
            sim.stop()

    fast = fleet(10, 320000)
    late = fleet(10, 330000, latency=1.2)
    time.sleep(0.4)
    targets = [("127.0.0.1", s.port) for s in fast + late]
    try:
        # Devices that answer 1.2 s after the Who-Is (an MS/TP trunk, a remote
        # BBMD) were dropped: the scan stopped at 1.0 s whatever the timeout.
        for label, unicast in (("broadcast scan", False), ("Device IP scan", True)):
            found = S.ip_client.who_is(targets=targets, timeout=3, unicast_only=unicast,
                                       auto_broadcast=False, global_broadcast=False)
            late_ids = {r["device_instance"] for r in found if r["device_instance"] >= 330000}
            check(f"{label}: late responders inside the window are found",
                  len(late_ids) == 10, len(late_ids))
    finally:
        for sim in fast + late:
            sim.stop()

    slow = fleet(10, 340000, latency=2.0)
    spread = fleet(10, 350000, latency=0.3)
    time.sleep(0.4)
    try:
        # Repeat I-Ams from the retry bursts must not keep resetting the quiet
        # timer: that made a spread-out site sit out the whole timeout. (This
        # runs first: the 2 s devices below still answer earlier bursts late.)
        started = time.time()
        found = S.ip_client.who_is(targets=[("127.0.0.1", s.port) for s in spread],
                                   timeout=6, auto_broadcast=False,
                                   global_broadcast=False)
        took = time.time() - started
        check("repeat I-Ams do not hold the scan open", len(found) == 10 and took < 4.5,
              f"{len(found)} in {took:.2f}s")
        found = S.ip_client.who_is(targets=[("127.0.0.1", s.port) for s in slow],
                                   timeout=6, auto_broadcast=False,
                                   global_broadcast=False)
        check("raising the timeout finds devices that answer after 2 s",
              len(found) == 10, len(found))
    finally:
        for sim in slow + spread:
            sim.stop()
        S.ip_client.demo_target = old_demo

    # The I-Am storm of a large site overflows a default receive buffer.
    # Linux clamps the request to net.core.rmem_max and reports twice the
    # clamped value.  Where the OS caps it below 1 MiB (208 KiB on a stock
    # Ubuntu runner) an enlarged buffer therefore reads back as twice the
    # cap, and one left alone as the default (rmem_default, at most the
    # cap), so the check still tells them apart instead of being skipped.
    recv = next((e for e in S.ip_client.socks if e.get("role") == "recv"), None)
    check("the client has an I-Am receive socket", recv is not None,
          [e.get("role") for e in S.ip_client.socks])
    if recv is not None:
        cap = None
        try:
            with open("/proc/sys/net/core/rmem_max") as fh:
                cap = int(fh.read().strip())
        except (OSError, ValueError):
            pass
        want = 1024 * 1024 if cap is None else min(1024 * 1024, 2 * cap)
        size = recv["sock"].getsockopt(_socket.SOL_SOCKET, _socket.SO_RCVBUF)
        check("the I-Am receive buffer is enlarged", size >= want,
              f"{size} (want >= {want}; rmem_max {cap})")


def main():
    test_parser()
    test_encoding()
    test_iam_decoding()
    test_rpm_encoding()
    test_real_stack_interop()
    test_live_scan()
    test_scan_latency()
    test_netinfo()
    test_down_adapter_is_not_dropped()
    test_ipconfig_parser()
    test_host_machine_port_busy()
    test_demo_isolation()
    test_socket_layout()
    test_scan_by_ip()
    test_scan_by_ip_edges()
    test_scan_safeguards()
    test_discovery_speed_and_completeness()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
