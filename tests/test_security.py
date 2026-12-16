"""The console answers only itself, sends defensive headers, types what devices
report, and opens the firewall only for bacpro.

Ported from claude/vigilant-pasteur-20dy6u test_security.py (da67320, 1.8.8),
adapted to main: main's request guard lives in server.refuse_forged_requests
(there is no security module), so the refusal rules are checked through the
Flask test client.  Each check replays an attack or fault vigilant found:

* DNS rebinding and cross-site requests (main already refused these);
* no Content-Security-Policy: markup that slipped into the page could run
  script (N4 fixed the sinks; the policy is the second line);
* a numeric Device property answered with a string was passed on as is;
* the Windows Firewall rule opened UDP 47808 for every program on the PC;
* decoders fed malformed frames from the network.
"""
import os
import random
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WRITE = {"address": "127.0.0.1:47809", "object_type": 1, "instance": 101,
         "value": 0, "priority": 8, "device_instance": 1001}


@pytest.fixture
def client(server):
    return server.app.test_client()


# ---------------------------------------------------------------- refusals
@pytest.mark.parametrize("host, headers, allowed", [
    ("127.0.0.1:5001", {}, True),
    ("localhost:5001", {"Origin": "http://localhost:5001",
                        "Sec-Fetch-Site": "same-origin"}, True),
    ("127.0.0.1:5001", {"Sec-Fetch-Site": "none"}, True),
    ("[::1]:5001", {}, True),
    ("attacker.example:5001", {}, False),
    ("127.0.0.1:5001", {"Sec-Fetch-Site": "same-site"}, False),
    ("127.0.0.1:5001", {"Sec-Fetch-Site": "cross-site"}, False),
    ("127.0.0.1:5001", {"Origin": "http://localhost:3000"}, False),
    ("127.0.0.1:5001", {"Origin": "file://"}, False),
    ("127.0.0.1:5001", {"Origin": "null"}, False),
])
def test_refusal_rules(client, host, headers, allowed):
    res = client.get("/api/ping", headers=dict(headers, Host=host))
    assert (res.status_code != 403) == allowed, (res.status_code, res.get_json())


@pytest.mark.parametrize("path", ["/", "/app.js", "/api/status"])
def test_rebinding_is_refused(client, path):
    res = client.get(path, headers={"Host": "attacker.example:5001"})
    assert res.status_code == 403


def test_a_write_through_a_rebound_host_name_is_refused(client, server):
    before = len(server.AUDIT) if hasattr(server, "AUDIT") else None
    res = client.post("/api/write", json=WRITE, headers={"Host": "attacker.example:5001"})
    assert res.status_code == 403
    if before is not None:
        assert len(server.AUDIT) == before


@pytest.mark.parametrize("method, path, headers", [
    ("POST", "/api/settings/reset", {"Sec-Fetch-Site": "cross-site"}),
    ("POST", "/api/cache/clear", {"Origin": "https://attacker.example"}),
    ("POST", "/api/simulator/start", {"Sec-Fetch-Site": "cross-site",
                                      "Origin": "https://attacker.example"}),
    ("POST", "/api/modbus/sim/start", {"Origin": "https://attacker.example"}),
    ("GET", "/api/scan/start?targets=10.0.0.0/24", {"Sec-Fetch-Site": "cross-site"}),
    ("GET", "/api/diagnose?address=10.0.0.1&instance=1", {"Sec-Fetch-Site": "same-site"}),
    ("POST", "/api/write", {"Origin": "http://localhost:3000"}),   # another local app
    ("POST", "/api/write", {"Origin": "null"}),                    # sandboxed frame
    ("POST", "/api/devices/recheck", {"Sec-Fetch-Site": "cross-site"}),
])
def test_cross_site_requests_are_refused(client, server, method, path, headers):
    res = client.open(path, method=method, headers=headers,
                      json=WRITE if path == "/api/write" else {})
    assert res.status_code == 403, res.status_code
    assert not server.simulator.running


def test_the_console_itself_is_served(client):
    ok = client.get("/api/status", headers={"Sec-Fetch-Site": "same-origin",
                                            "Origin": "http://localhost"})
    assert ok.status_code == 200
    # A link to the console from elsewhere still opens the page itself.
    page = client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
    assert page.status_code == 200


# ---------------------------------------------------------------- headers
@pytest.mark.parametrize("path", ["/", "/app.js", "/api/status"])
def test_security_headers(client, path):
    res = client.get(path)
    csp = res.headers.get("Content-Security-Policy", "")
    assert "script-src 'self'" in csp, csp
    script = csp.split("script-src")[1].split(";")[0]
    assert "unsafe-inline" not in script and "unsafe-eval" not in script, csp
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp, csp
    assert res.headers.get("X-Frame-Options") == "DENY"
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert res.headers.get("Referrer-Policy") == "no-referrer"


def test_the_page_needs_nothing_the_policy_forbids():
    """No inline <script>, no inline event handler, nothing from another
    origin: otherwise the policy would break the console."""
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    import re
    assert not re.search(r"<script(?![^>]*\ssrc=)[^>]*>", html), "inline <script>"
    assert not re.search(r"\son[a-z]+\s*=", html), "inline event handler"
    assert not re.search(r"(src|href)\s*=\s*[\"']https?://", html), "external resource"


# ---------------------------------------------------------- typed fields
NUMERIC = {62: "max_apdu", 98: "protocol_version", 139: "protocol_revision",
           155: "database_revision", 120: "vendor_id"}


def test_device_supplied_numbers_are_typed(server):
    """A device that answers an Unsigned Device property with a string (or
    HTML) is not passed on as if it were the number: the field is unknown.
    A CharacterString property answered with a number is unknown too.  Text
    properties stay text, escaped by the page (N4)."""
    from bacnet.simulator import BacnetSimulator
    from conftest import free_port
    sim = BacnetSimulator(port=free_port())
    real = sim._device_property

    def evil(device, prop, index):
        if prop in NUMERIC:
            return f'<img src=x onerror="window.__injected=1">{NUMERIC[prop]}', "string"
        if prop == 70:          # Model_Name: text is fine
            return "<b>model</b>", "string"
        if prop == 44:          # Firmware_Revision as a REAL: not text
            return 1.5, "real"
        if prop == 58:          # Location as an Unsigned: not text
            return 7, "unsigned"
        return real(device, prop, index)
    sim._device_property = evil
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", sim.port)
    try:
        found = server.ip_client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        iam = next(d for d in found if d["device_instance"] == 1001)
        summary = server.read_device_summary(addr, iam)
        assert summary["status"] == "identified", summary.get("detail")
        for field in ("max_apdu", "protocol_version", "protocol_revision",
                      "database_revision"):
            assert summary[field] is None, (field, summary[field])
        assert summary["vendor_id"] == iam.get("vendor_id"), summary["vendor_id"]
        assert summary["model"] == "<b>model</b>"
        assert summary["firmware"] == "\u2014", summary["firmware"]
        assert summary["location"] == "\u2014", summary["location"]
        assert summary["name"] == sim.devices[1001]["name"], summary["name"]
    finally:
        sim.stop()


# ---------------------------------------------------------------- firewall
def test_firewall_rule_is_scoped_to_bacpro():
    """Simulated Windows.  An old port-wide rule is replaced by rules that name
    bacpro's own executable, still on every profile (an isolated BMS LAN is
    'Public' to Windows)."""
    from bacnet import firewall
    calls = []
    state = {"program_rule": False}

    def fake_run(args):
        calls.append(list(args))
        if "show" in args:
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
        assert result["attempted"], "an old port-wide rule was accepted as present"
        assert len(deletes) == 2, deletes
        assert len(adds) == 2 and all(f"program={firewall._program()}" in a
                                      for a in adds), adds
        assert all("profile=any" in a for a in adds), adds
        assert result["ok"] is True, result
    finally:
        firewall._run, firewall.is_windows = real_run, real_win
        firewall._CACHE.clear()


def test_installer_rules_name_the_executable():
    """The installer runs elevated, so its rules are the ones that usually
    exist: they must be scoped to bacpro.exe too."""
    text = open(os.path.join(ROOT, "installer", "bacpro.iss"), encoding="utf-8").read()
    adds = [line for line in text.splitlines()
            if "netsh.exe" in line and "firewall add rule" in line]
    assert len(adds) == 2, adds
    for line in adds:
        assert 'program=""{app}\\{#AppExe}""' in line, line
        assert "profile=any" in line, line


# ---------------------------------------------------------------- decoders
def _seeds():
    from bacnet import encoding as enc
    return [
        bytes([0x10, 0x00, 0xC4, 0x02, 0x00, 0x03, 0xE9, 0x22, 0x01, 0xE0, 0x91,
               0x00, 0x21, 0x18]),
        enc.ctx_objid(0, 8, 1001) + enc.ctx_opening(1) + enc.ctx_uint(2, 77)
        + enc.ctx_opening(4) + enc.enc_string("AHU-1") + enc.ctx_closing(4)
        + enc.ctx_closing(1),
        bytes([0x30, 1, 0x0C]) + enc.ctx_objid(0, 8, 1) + enc.ctx_uint(1, 76)
        + b"\x3e" + enc.enc_objid(0, 1) + b"\x3f",
    ]


@pytest.mark.parametrize("name", ["parse_iam", "parse_rpm_ack", "parse_complex_ack",
                                  "decode_property_value"])
def test_decoders_reject_bad_bytes_cleanly(name):
    """2,000 mutated and random frames each: a decoder raises ValueError (or
    returns), never another exception, and never hangs."""
    import bacnet.client as bc
    from bacnet import encoding as enc
    decode = {"parse_iam": bc.parse_iam, "parse_rpm_ack": bc.parse_rpm_ack,
              "parse_complex_ack": bc.parse_complex_ack,
              "decode_property_value": lambda b: enc.decode_property_value(b, 0)}[name]
    rng = random.Random(7)
    seeds = _seeds()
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
    assert not other, other
    assert time.time() - started < 10
