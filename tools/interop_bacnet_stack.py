"""bacpro against bacnet-stack on a private network made of Linux namespaces.

Real network adapters, real broadcasts and real routing, with nothing able to
leave the machine: every scenario makes its own namespaces, runs bacpro and
bacnet-stack's programs inside them, and removes them again.  bacpro is driven
through the HTTP API the console uses.

    10.77.0.0/24   bacpro (.10), a device (.21), bacnet-stack's command-line
                   client (.50), its BACnet/IP to MS/TP router (.30)
    10.88.0.0/24   bacpro's second adapter (.10), a device (.22)
    10.99.0.0/24   behind an IP router: a BBMD (.40), a device (.41)

Scenarios (each prints its checks and fails if one does):

    ip       scan on both adapters, points, writes, refusals, COV
    router   controllers on MS/TP behind the router; the router lost and back
    bbmd     foreign device registration, tables, a BBMD restart, a BBMD pair
    lost     a write whose request, or whose reply, is lost
    mstp     bacpro on the MS/TP trunk itself; a controller hangs, one is
             unplugged (needs no namespaces)

    sudo python tools/interop_bacnet_stack.py ip --bip DIR --mstp BACSERV

DIR is bacnet-stack's bin folder built with ``make BACDL=bip BBMD=full`` for
server, readprop and router-mstp.  BACSERV is bacserv built with BACDL=mstp.
Linux only; all but ``mstp`` need root, iproute2 and dumpcap.
tests/test_interop_bacnet_stack.py runs it and has tshark read the captures.
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACPRO, SECOND = "10.77.0.10", "10.88.0.10"
DEVICE, DEVICE2, CLIENT, ROUTER = "10.77.0.21", "10.88.0.22", "10.77.0.50", "10.77.0.30"
BBMD, FAR = "10.99.0.40", "10.99.0.41"
HOSTS = {  # namespace: [(adapter, subnet, address)]
    "bpro": [("eth0", "a", BACPRO), ("eth1", "b", SECOND)],
    "dev": [("eth0", "a", DEVICE)], "dev2": [("eth0", "b", DEVICE2)],
    "cli": [("eth0", "a", CLIENT)], "rtr": [("eth0", "a", ROUTER)],
    "bbmd": [("eth0", "c", BBMD)], "far": [("eth0", "c", FAR)],
}
GATEWAY = {"a": "10.77.0.1", "b": "10.88.0.1", "c": "10.99.0.1"}
SCENARIOS = ("ip", "router", "bbmd", "lost", "mstp")
PV, NAME = 85, 77
TYPES = {0: "analog input", 1: "analog output", 2: "analog value", 3: "binary input",
         4: "binary output", 5: "binary value", 13: "multi-state input",
         14: "multi-state output", 19: "multi-state value", 45: "integer value",
         48: "positive integer value"}


# -- the network ------------------------------------------------------------

def _ip(*args, check=True):
    proc = subprocess.run(["ip", *args], capture_output=True, text=True)
    if check and proc.returncode:
        raise RuntimeError(f"ip {' '.join(args)}: {proc.stderr.strip()}")


def network_up(prefix: str) -> None:
    hub = prefix + "hub"
    for name in ["hub", *HOSTS]:
        _ip("netns", "add", prefix + name)
        _ip("-n", prefix + name, "link", "set", "lo", "up")
    for net, address in GATEWAY.items():
        _ip("-n", hub, "link", "add", "br" + net, "type", "bridge")
        _ip("-n", hub, "addr", "add", address + "/24", "dev", "br" + net)
        _ip("-n", hub, "link", "set", "br" + net, "up")
    subprocess.run(["ip", "netns", "exec", hub, "sh", "-c",
                    "echo 1 > /proc/sys/net/ipv4/ip_forward"], check=True)
    for name, adapters in HOSTS.items():
        for dev, net, address in adapters:
            # Made inside the hub's namespace, so the machine's own network
            # never sees an interface of the lab.
            port = f"{name}{net}"
            _ip("-n", hub, "link", "add", port, "type", "veth", "peer", "name", dev,
                "netns", prefix + name)
            _ip("-n", hub, "link", "set", port, "master", "br" + net, "up")
            _ip("-n", prefix + name, "addr", "add", address + "/24", "brd", "+", "dev", dev)
            _ip("-n", prefix + name, "link", "set", dev, "up")
        _ip("-n", prefix + name, "route", "add", "default", "via", GATEWAY[adapters[0][1]])


def network_down(prefix: str) -> None:
    for name in [*HOSTS, "hub"]:
        pids = subprocess.run(["ip", "netns", "pids", prefix + name],
                              capture_output=True, text=True).stdout.split()
        for pid in pids:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (OSError, ValueError):
                continue
        _ip("netns", "del", prefix + name, check=False)


# -- one scenario, inside bacpro's namespace --------------------------------

class Lab:
    def __init__(self, args):
        self.args, self.prefix, self.work = args, args.prefix, args.workdir
        self.checks: list = []
        self.procs: dict = {}
        self.wire: list = []        # (time, station, octets) on the MS/TP trunk
        self.hub = None
        self.captures = ""

    def check(self, passed, what, detail="") -> bool:
        self.checks.append({"ok": bool(passed), "what": what,
                            "detail": "" if passed else str(detail)[:1500]})
        print(("  ok    " if passed else "  FAIL  ") + what
              + ("" if passed else f"\n        {str(detail)[:1500]}"), flush=True)
        return bool(passed)

    # programs
    def _where(self, host, command):
        return (["ip", "netns", "exec", self.prefix + host] if host else []) + command

    def start(self, key, host, command, **env):
        folder = os.path.join(self.work, key)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "log"), "a") as log:
            self.procs[key] = subprocess.Popen(
                self._where(host, command), cwd=folder, env=dict(os.environ, **env),
                stdout=log, stderr=subprocess.STDOUT)

    def stop(self, key, sig=signal.SIGTERM):
        proc = self.procs.pop(key)
        proc.send_signal(sig)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def device(self, host, instance, **env):
        self.start(host, host, [os.path.join(self.args.bip, "bacserv"), str(instance)],
                   BACNET_IFACE="eth0", **env)

    def capture(self, *adapters):
        # dumpcap gives up root's file access, so it cannot write into a
        # folder only another user may enter; close() moves the files.
        self.captures = tempfile.mkdtemp(prefix="bacpro-capture-")
        files = [os.path.join(self.captures, dev + ".pcap") for dev in adapters]
        for dev, path in zip(adapters, files):
            self.start("capture-" + dev, "", ["dumpcap", "-q", "-P", "-f", "udp", "-i", dev,
                                              "-w", path])
        deadline = time.monotonic() + 15
        while not all(os.path.exists(path) for path in files):
            if time.monotonic() > deadline:
                raise RuntimeError("dumpcap did not start: see capture-*/log")
            time.sleep(0.1)
        time.sleep(0.3)

    def client_reads(self, instance, obj_type, number, prop=PV) -> str:
        """The value as bacnet-stack's own command-line client reads it."""
        proc = subprocess.run(
            self._where("cli", [os.path.join(self.args.bip, "bacrp"), str(instance),
                                str(obj_type), str(number), str(prop)]),
            capture_output=True, text=True, timeout=20, cwd=self.work,
            env=dict(os.environ, BACNET_IFACE="eth0"))
        return (proc.stdout + proc.stderr).strip().strip('"')

    def trunk(self, *stations, baud):
        import uart_shim
        from rs485_hub import Rs485Hub
        self.hub = Rs485Hub(list(stations), baud=baud).start()
        self.hub.taps.append(lambda name, data, rate, when:
                             self.wire.append((when, name, bytes(data))))
        self.shim = uart_shim.build()
        self.baud = baud

    def controller(self, mac, host=""):
        self.start(f"m{mac}", host, [self.args.mstp, str(100100 + mac)],
                   BACNET_IFACE=self.hub.path(f"m{mac}"), BACNET_MSTP_MAC=str(mac),
                   BACNET_MSTP_BAUD=str(self.baud), BACNET_MAX_MASTER="127",
                   BACNET_MAX_INFO_FRAMES="1", LD_PRELOAD=self.shim)

    def router(self):
        self.start("rtr", "rtr", [os.path.join(self.args.bip, "router-mstp")],
                   BACNET_IFACE="eth0", BACNET_IP_NET="1", BACNET_MSTP_NET="2",
                   BACNET_MSTP_IFACE=self.hub.path("rtr"), BACNET_MSTP_MAC="1",
                   BACNET_MSTP_BAUD=str(self.baud), LD_PRELOAD=self.shim)

    def wait_for_ring(self, stations, seconds=30) -> bool:
        """Until each station has passed the token lately (type 0 frames)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(0.5)
            now = self.wire[-1][0] if self.wire else 0
            passing = {name for when, name, data in self.wire[-400:]
                       if now - when < 2 and data[:3] == b"\x55\xff\x00"}
            if set(stations) <= passing:
                return True
        return False

    # bacpro
    def app(self):
        import server
        self.http = server.app.test_client()

    def get(self, url):
        reply = self.http.get(url)
        return reply.status_code, reply.get_json() or {}

    def post(self, url, **body):
        reply = self.http.post(url, json=body)
        return reply.status_code, reply.get_json() or {}

    def scan(self, query="") -> dict:
        _status, body = self.get("/api/discover?timeout=2" + query)
        return {d["instance"]: d for d in body.get("devices") or []}

    def load(self, address, instance) -> list:
        status, body = self.get(f"/api/device?address={address}&instance={instance}&refresh=1")
        points = body.get("objects") or []
        self.check(status == 200 and {p["type"] for p in points} >= set(TYPES),
                   f"{instance}: every point type is listed", (status, body))
        lacking = [(p["type"], p["instance"]) for p in points if p["type"] in TYPES
                   and (p.get("present_value") is None or not p.get("name"))]
        self.check(not lacking, f"{instance}: every point has a name and a value", lacking)
        return points

    def slots(self, point):
        _status, body = self.get("/api/priority?address={address}&object_type={object_type}"
                                 "&instance={instance}&device={device_instance}".format(**point))
        return body.get("priority_array")

    def value(self, point):
        return self.post("/api/read", **point)[1].get("value")

    def write_and_release(self, address, device, obj_type, value):
        """Priority 8, read back, relinquish; no other slot may change."""
        point = dict(address=address, object_type=obj_type, instance=1, device_instance=device)
        before = self.slots(point)
        wrote = self.post("/api/write", value=value, priority=8, **point)
        held, now = self.slots(point), self.value(point)
        freed = self.post("/api/write", relinquish=True, priority=8, **point)
        after = self.slots(point)
        good = (wrote[0] == freed[0] == 200 and before and held and _same(held[7], value)
                and _same(now, value) and held[:7] + held[8:] == before[:7] + before[8:]
                and after == before)
        self.check(good, f"{device} {TYPES[obj_type]}: priority 8 written, read back and "
                         "released, other slots untouched", (wrote, held, now, freed, after))

    def writes_on_the_trunk(self, value_tag=b"\x0f") -> int:
        """WriteProperty requests in data-expecting-reply frames from bacpro."""
        import pcaprec
        frames = pcaprec.mstp_frames(b"".join(d for _t, n, d in self.wire if n == "bacpro"))
        # preamble 2, type, dst, src, len 2, crc, then NPDU 01 04 and the APDU
        return sum(f[2] == 5 and f[8:10] == b"\x01\x04" and f[13:14] == value_tag
                   for f in frames)

    def close(self):
        for key in list(self.procs):
            if key.startswith("capture-"):
                time.sleep(0.5)
                self.stop(key, signal.SIGINT)
        if self.captures:
            for name in os.listdir(self.captures):
                shutil.copyfile(os.path.join(self.captures, name), os.path.join(self.work, name))
            shutil.rmtree(self.captures)
        for key in list(self.procs):
            self.stop(key)
        if self.hub:
            self.hub.stop()
            with open(os.path.join(self.work, "trunk.pickle"), "wb") as fh:
                pickle.dump(self.wire, fh)


def _same(got, want) -> bool:
    try:
        return abs(float(got) - float(want)) < 0.01
    except (TypeError, ValueError):
        return False


def _denied(body) -> bool:
    """The device's own error, so the write did reach it.  (An input in
    service cannot be written.)"""
    return "write access denied" in str(body.get("error")).lower().replace("-", " ")


def scenario_ip(lab: Lab):
    lab.device("dev", 100201)
    lab.device("dev2", 100202)
    lab.device("bbmd", 100204)
    time.sleep(1.5)
    lab.app()
    lab.capture("eth0", "eth1")
    found = lab.scan()
    lab.check({100201, 100202} <= set(found), "a scan finds the device on each adapter",
              sorted(found))
    lab.check(100204 not in found, "a device on another subnet is not found by broadcast",
              sorted(found))
    lab.check(set(lab.scan("&instances=100202-100203")) == {100202},
              "a scan for an instance range finds only that range")
    lab.check(set(lab.scan(f"&targets={BBMD}")) == {100204},
              "a scan by IP address reaches a device on another subnet")

    points = lab.load(DEVICE, 100201)
    for obj_type in sorted(TYPES):
        mine = next((p for p in points if p["type"] == obj_type), {})
        name = lab.client_reads(100201, obj_type, 1, NAME)
        shown = lab.client_reads(100201, obj_type, 1)
        want = {"active": 1, "inactive": 0}.get(shown, shown)
        lab.check(mine.get("name") == name and _same(mine.get("present_value"), want),
                  f"{TYPES[obj_type]}: name and value are what bacnet-stack's client reads",
                  (mine.get("name"), mine.get("present_value"), name, shown))
    for obj_type, value in ((1, 42.5), (4, 1), (14, 2)):
        lab.write_and_release(DEVICE, 100201, obj_type, value)

    for obj_type, value in ((2, 21.5), (5, 1), (19, 2), (45, -1234), (48, 1234)):
        point = dict(address=DEVICE, object_type=obj_type, instance=1, device_instance=100201)
        asked = lab.post("/api/write", value=value, priority=8, **point)
        untouched = not _same(lab.value(point), value)
        done = lab.post("/api/write", value=value, priority=8,
                        confirm_no_priority_array=True, **point)
        seen = lab.client_reads(100201, obj_type, 1)
        lab.check(asked[0] == 409 and untouched and done[0] == 200
                  and _same({"active": 1}.get(seen, seen), value),
                  f"{TYPES[obj_type]} without a priority array: written only once confirmed",
                  (asked, untouched, done, seen))

    output = dict(address=DEVICE, object_type=1, instance=1, device_instance=100201)
    status, body = lab.post("/api/write", value=5.0, priority=8, **dict(output, object_type=0))
    audit = body.get("audit") or {}
    lab.check(status == 502 and audit.get("outcome") == "failed"
              and not audit.get("may_have_applied") and _denied(body),
              "a write the device refuses is failed, not unconfirmed", (status, body))
    status, body = lab.post("/api/read", **dict(output, instance=999))
    lab.check(status != 200 and "unknown" in str(body.get("error")).lower(),
              "an object that does not exist is reported as unknown", (status, body))

    lab.post("/api/settings", poll_cov=True)
    ask = dict(address=DEVICE, instance=100201, points=[[1, 1]])
    lab.post("/api/cov", since=0, **ask)
    time.sleep(1.5)
    _status, first = lab.post("/api/cov", since=0, **ask)
    lab.check(first.get("state") == "on", "change-of-value subscription accepted", first)
    lab.post("/api/write", value=77.5, priority=8, **output)
    rows, deadline = [], time.monotonic() + 6
    while time.monotonic() < deadline and not any(
            _same(r.get("present_value"), 77.5) for r in rows):
        time.sleep(0.2)
        rows = lab.post("/api/cov", since=first.get("seq") or 0, **ask)[1].get("rows") or []
    lab.check(any(_same(r.get("present_value"), 77.5) for r in rows),
              "a change arrives as a COV report", rows)
    lab.post("/api/write", relinquish=True, priority=8, **output)


def scenario_router(lab: Lab):
    lab.trunk("rtr", "m2", "m3", baud=lab.args.baud)
    lab.controller(2, "dev")
    lab.controller(3, "dev")
    lab.router()
    lab.check(lab.wait_for_ring(("rtr", "m2", "m3")), "the router and controllers share a ring")
    lab.app()
    lab.capture("eth0")
    found = lab.scan()
    lab.check({100102, 100103} <= set(found), "both controllers behind the router are found",
              sorted(found))
    lab.check({100102, 100103} <= set(lab.scan("&global=0&networks=2")),
              "a scan of network 2 alone finds them")
    for mac, device in ((2, 100102), (3, 100103)):
        lab.load(ROUTER, device)
    for obj_type, value in ((1, 42.5), (4, 1), (14, 2)):
        lab.write_and_release(ROUTER, 100102, obj_type, value)

    # Two controllers share the router's address: a write must reach the one named.
    points = {d: dict(address=ROUTER, object_type=1, instance=1, device_instance=d)
              for d in (100102, 100103)}
    lab.post("/api/write", value=11.5, priority=8, **points[100102])
    lab.check(_same(lab.value(points[100102]), 11.5) and _same(lab.value(points[100103]), 0),
              "a write reaches only the controller it names")
    lab.post("/api/write", relinquish=True, priority=8, **points[100102])

    lab.stop("rtr")
    started = time.monotonic()
    status, body = lab.post("/api/read", **points[100102])
    lab.check(status != 200 and time.monotonic() - started < 15,
              "with the router gone a read is an error, not an old value", (status, body))
    lab.router()
    back, deadline = False, time.monotonic() + 40
    while time.monotonic() < deadline and not back:
        time.sleep(1)
        back = lab.post("/api/read", **points[100102])[0] == 200
    lab.check(back, "with the router back the point reads again on its own")


def scenario_bbmd(lab: Lab):
    lab.device("dev", 100201)
    lab.device("bbmd", 100204)
    lab.device("far", 100205)
    time.sleep(1.5)
    lab.app()
    lab.capture("eth0")
    status, body = lab.get(f"/api/bbmd/bdt?bbmd={BBMD}")
    lab.check([e.get("address") for e in body.get("entries") or []] == [BBMD],
              "the broadcast distribution table is read", (status, body))
    status, body = lab.post("/api/bbmd/register", bbmd=BBMD, ttl=30)
    lab.check(status == 200 and body.get("ok"), "registration is accepted", (status, body))

    def listed():
        entries = lab.get(f"/api/bbmd/fdt?bbmd={BBMD}")[1].get("entries") or []
        return [e for e in entries if e.get("address") == BACPRO]
    lab.check(len(listed()) == 1 and listed()[0]["ttl"] == 30,
              "the foreign device table lists bacpro and its time-to-live", listed())
    found = lab.scan()
    lab.check({100201, 100204, 100205} <= set(found),
              "registered, a scan finds the BBMD's subnet as well", sorted(found))
    lab.check(found.get(100205, {}).get("address") == FAR,
              "a device behind the BBMD is known at its own address", found.get(100205))
    lab.load(FAR, 100205)
    lab.write_and_release(FAR, 100205, 1, 42.5)
    status, body = lab.post("/api/bbmd/delete", bbmd=BBMD, address="10.77.0.99", port=47808)
    lab.check(body.get("ok") is False and "refused" in body.get("message", ""),
              "deleting an entry that is not there is reported as refused", (status, body))
    status, body = lab.get("/api/bbmd/bdt?bbmd=10.77.0.99")
    lab.check(status != 200, "no BBMD at an address is an error, not an empty table",
              (status, body))

    # A BBMD that restarts has forgotten everyone; the renewal puts bacpro back.
    lab.stop("bbmd")
    lab.device("bbmd", 100204)
    time.sleep(1)
    lab.check(not listed(), "a restarted BBMD has forgotten bacpro", listed())
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline and not listed():
        time.sleep(1)
    lab.check(listed(), "bacpro renews and is listed again within the time-to-live")
    lab.post("/api/bbmd/unregister")
    lab.check(not listed(), "unregister removes the entry", listed())

    # Two BBMDs that name each other, as a site has them: nothing to register.
    lab.check(100205 not in lab.scan(), "unregistered, the other subnet is out of reach")
    lab.stop("dev")
    lab.stop("bbmd")
    lab.device("dev", 100201, BACNET_BDT_ADDR_2=BBMD)
    lab.device("bbmd", 100204, BACNET_BDT_ADDR_2=DEVICE)
    time.sleep(1.5)
    found = lab.scan()
    lab.check({100201, 100204, 100205} <= set(found),
              "with a BBMD on each subnet a plain scan crosses between them", sorted(found))
    lab.check(found.get(100205, {}).get("address") == FAR,
              "and the far device is known at its own address", found.get(100205))


class Relay(threading.Thread):
    """UDP relay to a device that can lose a WriteProperty or its reply."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.front.bind(("127.0.0.1", port))
        self.back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.back.bind((BACPRO, 0))
        self.lose, self.writes, self.client = "", 0, None

    def run(self):
        import select
        while True:
            for sock in select.select([self.front, self.back], [], [])[0]:
                data, sender = sock.recvfrom(2048)
                # BVLC 4 octets, NPDU 2, then the APDU: a SimpleACK is 9 in all.
                kind = data[6] >> 4 if len(data) >= 9 else None
                if sock is self.front:
                    self.client = sender
                    if kind == 0 and data[9:10] == b"\x0f":
                        self.writes += 1
                        if self.lose == "request":
                            continue
                    self.back.sendto(data, (DEVICE, 47808))
                elif not (kind == 2 and data[8] == 15 and self.lose == "reply"):
                    self.front.sendto(data, self.client)


def scenario_lost(lab: Lab):
    lab.device("dev", 100201)
    time.sleep(1.5)
    lab.app()
    relay = Relay(47901)
    relay.start()
    address = "127.0.0.1:47901"
    lab.load(address, 100201)
    point = dict(address=address, object_type=1, instance=1, device_instance=100201)
    for lose, value, landed in (("reply", 33.0, True), ("request", 44.0, False)):
        relay.writes, relay.lose = 0, lose
        status, body = lab.post("/api/write", value=value, priority=8, **point)
        relay.lose = ""
        audit, error = body.get("audit") or {}, body.get("error") or ""
        lab.check(status == 502 and audit.get("outcome") == "unconfirmed",
                  f"{lose} lost: the write is unconfirmed", (status, body))
        lab.check(relay.writes == 1, f"{lose} lost: the write is sent once", relay.writes)
        lab.check(("priority 8 holds" in error) if landed else ("priority 8 is empty" in error),
                  f"{lose} lost: the read-back says what the priority holds", error)
        lab.check(((body.get("written") or {}).get("priorities") == [8]) is landed,
                  f"{lose} lost: bacpro holds the slot only if the write landed", body)
        lab.check(_same(lab.client_reads(100201, 1, 1), value) is landed,
                  f"{lose} lost: bacnet-stack's client agrees")
        if landed:
            status, body = lab.post("/api/write", relinquish=True, priority=8, **point)
            lab.check(status == 200 and lab.slots(point)[7] is None,
                      "the unconfirmed command can be released", (status, body))


def scenario_mstp(lab: Lab):
    lab.trunk("bacpro", "m2", "m3", "m7", baud=lab.args.baud)
    for mac in (2, 3, 7):
        lab.controller(mac)
    lab.check(lab.wait_for_ring(("m2", "m3", "m7")), "the controllers share a ring")
    lab.app()
    status, body = lab.post("/api/mstp/connect", port=lab.hub.path("bacpro"), baud="auto",
                            mac="auto", join_wait=30)
    lab.check(status == 200 and body.get("in_ring") and body.get("baud") == lab.args.baud,
              "bacpro finds the baud and joins the ring", (status, body))
    found = {d.get("mac") for d in lab.get("/api/discover?transport=mstp&timeout=2")[1]
             .get("devices") or []}
    lab.check(found == {2, 3, 7}, "every controller is found", found)
    lab.load("mstp:2", 100102)
    for obj_type, value in ((1, 42.5), (4, 1), (14, 2)):
        lab.write_and_release("mstp:2", 100102, obj_type, value)
    status, body = lab.post("/api/write", value=5.0, priority=8,
                            address="mstp:2", object_type=0, instance=1, device_instance=100102)
    lab.check(status == 502 and (body.get("audit") or {}).get("outcome") == "failed"
              and _denied(body),
              "a write the controller refuses is failed, not unconfirmed", (status, body))
    with open(os.path.join(lab.work, "calm"), "w") as fh:
        fh.write(str(len(lab.wire)))        # up to here no fault was injected
    ours = [c for c in lab.hub.collision_log if "bacpro" in (c[1], c[2])]
    lab.check(not ours, "no collision that involves bacpro", ours[:5])

    # A controller that hangs with a write in its buffer.
    point = dict(address="mstp:3", object_type=1, instance=1, device_instance=100103)
    lab.check(_same(lab.value(point), 0), "the controller about to hang answers")
    sent = lab.writes_on_the_trunk()
    lab.procs["m3"].send_signal(signal.SIGSTOP)
    status, body = lab.post("/api/write", value=55.0, priority=8, **point)
    lab.procs["m3"].send_signal(signal.SIGCONT)
    lab.check(status == 502 and (body.get("audit") or {}).get("outcome") == "unconfirmed"
              and "could not be read back" in body.get("error", ""),
              "a write to a controller that hangs is unconfirmed", (status, body))
    lab.check(lab.writes_on_the_trunk() == sent + 1, "and goes out once",
              (sent, lab.writes_on_the_trunk()))
    lab.check((body.get("written") or {}).get("priorities") == [8],
              "and bacpro treats the slot as held", body.get("written"))
    slots, deadline = None, time.monotonic() + 30
    while time.monotonic() < deadline and not slots:
        time.sleep(1)
        slots = lab.slots(point)
    lab.check(slots, "the controller answers again once it recovers")
    status, body = lab.post("/api/write", relinquish=True, priority=8, **point)
    lab.check(status == 200 and (lab.slots(point) or [0] * 16)[7] is None,
              "the slot can be released", (status, body))

    lab.hub.unplug("m7")
    status, body = lab.post("/api/read", address="mstp:7", object_type=1, instance=1,
                            device_instance=100107)
    lab.check(status != 200, "an unplugged controller is an error, not an old value",
              (status, body))
    lab.check(_same(lab.value(dict(point, address="mstp:2", device_instance=100102)), 0),
              "the rest of the trunk still answers")
    state = lab.get("/api/mstp/status")[1].get("status") or {}
    lab.check(not (state.get("stats") or {}).get("internal_errors"), "no internal errors", state)
    # The controller that hung may talk over anyone as it wakes, but bacpro
    # must not talk over a station even then.
    ours = [c for c in lab.hub.collision_log if c[1] == "bacpro"]
    lab.check(not ours, "bacpro never talked over another station", ours[:5])
    lab.post("/api/mstp/disconnect")


def inside(args) -> int:
    """Run one scenario; the caller has put this process in bacpro's namespace."""
    if args.scenario != "mstp":
        import psutil
        seen = {a.address for addrs in psutil.net_if_addrs().values() for a in addrs
                if a.family == socket.AF_INET}
        if seen != {"127.0.0.1", BACPRO, SECOND}:
            raise SystemExit(f"not in the lab's own network: {sorted(seen)}")
    os.environ["BACPRO_DATA_DIR"] = os.path.join(args.workdir, "data")
    os.makedirs(os.environ["BACPRO_DATA_DIR"], exist_ok=True)
    sys.path[:0] = [ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
    lab = Lab(args)
    try:
        globals()["scenario_" + args.scenario](lab)
    except Exception as exc:  # noqa: BLE001 - reported as a failed check
        import traceback
        lab.check(False, "the scenario ran to its end", traceback.format_exc() or exc)
    finally:
        lab.close()
        with open(os.path.join(args.workdir, "checks.json"), "w") as fh:
            json.dump(lab.checks, fh)
    failed = [c for c in lab.checks if not c["ok"]]
    print(f"{args.scenario}: {len(lab.checks) - len(failed)} ok, {len(failed)} failed", flush=True)
    return 1 if failed or not lab.checks else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--bip", default="", help="bacnet-stack bin folder, BACDL=bip build")
    parser.add_argument("--mstp", default="", help="bacserv, BACDL=mstp build")
    parser.add_argument("--baud", type=int, default=38400)
    parser.add_argument("--workdir", help="captures, logs and checks.json go here")
    parser.add_argument("--prefix", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.prefix:
        code = inside(args)
        sys.stdout.flush()
        os._exit(code)              # bacpro's worker threads do not end by themselves
    args.workdir = os.path.abspath(args.workdir or tempfile.mkdtemp(prefix="bacpro-interop-"))
    os.makedirs(args.workdir, exist_ok=True)
    prefix = f"bp{os.getpid()}"
    command = [sys.executable, os.path.abspath(__file__), args.scenario, "--prefix", prefix,
               "--bip", args.bip, "--mstp", args.mstp, "--baud", str(args.baud),
               "--workdir", args.workdir]
    if args.scenario == "mstp":
        return subprocess.run(command).returncode
    if os.geteuid() != 0:
        raise SystemExit("making network namespaces needs root")
    try:
        network_up(prefix)
        return subprocess.run(["ip", "netns", "exec", prefix + "bpro", *command]).returncode
    finally:
        network_down(prefix)
        if os.environ.get("SUDO_UID"):      # the caller must be able to clean up
            subprocess.run(["chown", "-R", os.environ["SUDO_UID"], args.workdir], check=False)


if __name__ == "__main__":
    sys.exit(main())
