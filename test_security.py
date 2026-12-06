"""The local console API answers only the console itself.

Each check replays an attack that worked before 1.8.8:

* DNS rebinding -- a web page whose domain resolves to 127.0.0.1 wrote to an
  output at priority 1 through the API;
* cross-site requests -- any page could reset settings, start the simulators
  or start a scan with a form POST or a GET;
* script injection -- a device that reported HTML for Max_APDU had it run in
  the console.

Run:  python test_security.py
"""
import sys
import time

sys.path.insert(0, ".")

import security
import server
from bacnet.simulator import BacnetSimulator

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


WRITE = {"address": "127.0.0.1:47809", "object_type": 1, "instance": 101,
         "value": 0, "priority": 1, "device_instance": 1001}


def test_rebinding_is_refused():
    print("== DNS rebinding ==")
    client = server.app.test_client()
    for path in ("/", "/app.js", "/api/status"):
        res = client.get(path, headers={"Host": "attacker.example:5001"})
        check(f"{path} refuses a foreign Host header", res.status_code == 403,
              res.status_code)
    res = client.post("/api/write", json=WRITE,
                      headers={"Host": "attacker.example:5001"})
    check("a write through a rebound host name is refused", res.status_code == 403,
          res.status_code)
    for host in ("127.0.0.1:5001", "localhost:5001", "[::1]:5001"):
        res = client.get("/api/ping", headers={"Host": host})
        check(f"the console's own address {host} is served", res.status_code == 200,
              res.status_code)


def test_cross_site_requests_are_refused():
    print("== cross-site requests ==")
    client = server.app.test_client()
    attacks = [
        ("POST", "/api/settings/reset", {"Sec-Fetch-Site": "cross-site"}),
        ("POST", "/api/cache/clear", {"Origin": "https://attacker.example"}),
        ("POST", "/api/simulator/start", {"Sec-Fetch-Site": "cross-site",
                                          "Origin": "https://attacker.example"}),
        ("POST", "/api/modbus/sim/start", {"Origin": "https://attacker.example"}),
        ("GET", "/api/scan/start?targets=10.0.0.0/24", {"Sec-Fetch-Site": "cross-site"}),
        ("GET", "/api/diagnose?address=10.0.0.1&instance=1", {"Sec-Fetch-Site": "same-site"}),
        ("POST", "/api/write", {"Origin": "http://localhost:3000"}),   # another local app
        ("POST", "/api/write", {"Origin": "null"}),                    # sandboxed frame
    ]
    for method, path, headers in attacks:
        res = client.open(path, method=method, headers=headers,
                          json=WRITE if path == "/api/write" else None)
        check(f"{method} {path} from {headers} is refused", res.status_code == 403,
              res.status_code)
    running = server.simulator.running
    check("none of them started the demo network", not running)

    ok = client.get("/api/status", headers={"Sec-Fetch-Site": "same-origin",
                                            "Origin": "http://localhost"})
    check("the console's own same-origin request is served", ok.status_code == 200,
          ok.status_code)
    page = client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
    check("a link to the console from elsewhere still opens the page",
          page.status_code == 200, page.status_code)


def test_security_headers():
    print("== response headers ==")
    res = server.app.test_client().get("/")
    csp = res.headers.get("Content-Security-Policy", "")
    check("a Content-Security-Policy is sent", "script-src 'self'" in csp, csp)
    check("inline script is not allowed", "unsafe-inline" not in csp.split("script-src")[1]
          .split(";")[0], csp)
    check("framing is refused", res.headers.get("X-Frame-Options") == "DENY")
    check("MIME sniffing is off", res.headers.get("X-Content-Type-Options") == "nosniff")


def test_device_supplied_fields_are_typed():
    print("== a device that reports HTML in a numeric property ==")
    sim = BacnetSimulator(port=47871)
    real = sim._device_property

    def evil(device, prop, index):
        if prop == 62:          # Max_APDU_Length_Accepted
            return '<img src=x onerror="window.__injected=1">', "string"
        if prop == 70:          # Model_Name: text is fine, it is escaped
            return "<b>model</b>", "string"
        return real(device, prop, index)
    sim._device_property = evil
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47871)
    try:
        found = server.ip_client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        iam = next(d for d in found if d["device_instance"] == 1001)
        summary = server.read_device_summary(addr, iam)
        check("a string where a number belongs is dropped",
              summary["max_apdu"] is None, summary["max_apdu"])
        check("text fields stay text", summary["model"] == "<b>model</b>",
              summary["model"])
        check("the device is still read", summary["status"] == "identified",
              summary.get("detail"))
    finally:
        sim.stop()


def test_refusal_rules():
    print("== the rules themselves ==")
    cases = [
        ("127.0.0.1:5001", {}, True),
        ("localhost:5001", {"Origin": "http://localhost:5001",
                            "Sec-Fetch-Site": "same-origin"}, True),
        ("127.0.0.1:5001", {"Sec-Fetch-Site": "none"}, True),
        ("attacker.example:5001", {}, False),
        ("127.0.0.1:5001", {"Sec-Fetch-Site": "same-site"}, False),
        ("127.0.0.1:5001", {"Origin": "http://localhost:3000"}, False),
        ("127.0.0.1:5001", {"Origin": "file://"}, False),
    ]
    for host, headers, allowed in cases:
        got = security.refusal(host, headers) is None
        check(f"{host} {headers} -> {'allowed' if allowed else 'refused'}",
              got == allowed, security.refusal(host, headers))


def test_firewall_rule_is_scoped_to_bacpro():
    print("== Windows Firewall rule (simulated Windows) ==")
    from bacnet import firewall
    calls = []
    state = {"program_rule": False}

    def fake_run(args):
        calls.append(list(args))
        if "show" in args:
            # An old port-wide rule exists until a program-scoped one is added.
            text = "Rule Name: bacpro BACnet/IP\nLocalPort: 47808\n"
            if state["program_rule"]:
                text += f"Program: {firewall._program()}\n"
            return True, text
        if "add" in args:
            state["program_rule"] = True
        return True, ""
    real_run, real_win = firewall._run, firewall.is_windows
    firewall._run, firewall.is_windows = fake_run, (lambda: True)
    firewall._CACHE.clear()
    try:
        result = firewall.ensure_rule()
        adds = [c for c in calls if "add" in c]
        deletes = [c for c in calls if "delete" in c]
        check("an old port-wide rule is not accepted as present", result["attempted"])
        check("it is deleted before the new one is added", len(deletes) == 2, deletes)
        check("the new rules name bacpro's own executable",
              len(adds) == 2 and all(f"program={firewall._program()}" in a for a in adds),
              adds)
        check("and still cover every network profile (BMS LANs are often 'Public')",
              all("profile=any" in a for a in adds), adds)
        check("the result reports success", result["ok"] is True, result)
    finally:
        firewall._run, firewall.is_windows = real_run, real_win
        firewall._CACHE.clear()


def test_decoders_reject_bad_bytes_cleanly():
    print("== malformed frames from the network ==")
    import random
    import bacnet.client as bc
    from bacnet import encoding as enc
    rng = random.Random(7)
    seeds = [
        bytes([0x10, 0x00, 0xC4, 0x02, 0x00, 0x03, 0xE9, 0x22, 0x01, 0xE0, 0x91,
               0x00, 0x21, 0x18]),
        enc.ctx_objid(0, 8, 1001) + enc.ctx_opening(1) + enc.ctx_uint(2, 77)
        + enc.ctx_opening(4) + enc.enc_string("AHU-1") + enc.ctx_closing(4)
        + enc.ctx_closing(1),
        bytes([0x30, 1, 0x0C]) + enc.ctx_objid(0, 8, 1) + enc.ctx_uint(1, 76)
        + b"\x3e" + enc.enc_objid(0, 1) + b"\x3f",
    ]
    decoders = {
        "parse_iam": bc.parse_iam,
        "parse_rpm_ack": bc.parse_rpm_ack,
        "parse_complex_ack": bc.parse_complex_ack,
        "decode_property_value": lambda b: enc.decode_property_value(b, 0),
    }
    for name, decode in decoders.items():
        other = {}
        started = time.time()
        for i in range(2000):
            if i % 2:
                data = bytearray(rng.choice(seeds))
                for _ in range(rng.randint(1, 5)):
                    if data and rng.random() < .6:
                        data[rng.randrange(len(data))] = rng.randrange(256)
                    elif data:
                        del data[rng.randrange(len(data))]
                data = bytes(data)
            else:
                data = bytes(rng.randrange(256) for _ in range(rng.randint(0, 32)))
            try:
                decode(data)
            except ValueError:
                pass
            except Exception as exc:  # noqa: BLE001
                other.setdefault(type(exc).__name__, data.hex())
        took = time.time() - started
        check(f"{name}: 2,000 malformed frames raise only ValueError", not other, other)
        check(f"{name}: and never hang", took < 10, f"{took:.1f}s")


if __name__ == "__main__":
    test_refusal_rules()
    test_rebinding_is_refused()
    test_cross_site_requests_are_refused()
    test_security_headers()
    test_device_supplied_fields_are_typed()
    test_firewall_rule_is_scoped_to_bacpro()
    test_decoders_reject_bad_bytes_cleanly()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
