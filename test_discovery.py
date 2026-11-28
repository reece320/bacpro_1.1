"""Device-instance discovery tests.

Covers the Who-Is device-instance-range path end to end:

  * the range parser (single id, ranges, mixed lists, clamping, merging)
  * the on-the-wire encoding of the Who-Is range parameters, verified against
    bacpypes3 as an independent oracle (clause 16.10.1 says context-tagged
    UNSIGNED, minimum octets -- not an object identifier)
  * a live scan against the built-in simulator proving that a single id and a
    range really do narrow the reply set

Run:  PYTHONPATH=. python3 test_discovery.py
"""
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
        print("  SKIP  bacpypes3 not installed (oracle check)")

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
                dev.sendto(iam_frame(4242), ("255.255.255.255", receiver["port"]))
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


def main():
    test_parser()
    test_encoding()
    test_live_scan()
    test_netinfo()
    test_socket_layout()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
