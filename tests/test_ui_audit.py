"""UI audit: static checks plus a Playwright e2e that tries to bypass the
write guards in the real console (loopback simulators only)."""
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = open(os.path.join(ROOT, "static/app.js"), encoding="utf-8").read()


def test_no_sync_xhr():
    """UI-08 -- protocol I/O is async (fetch); nothing can freeze the UI thread."""
    assert "XMLHttpRequest" not in JS
    assert "fetch(" in JS


def test_api_bad_input_never_500(api):
    """UI-07 -- malformed input is a 4xx with a message, never a 500."""
    cases = [
        ("post", "/api/write", {"object_type": "x", "instance": 1}),
        ("post", "/api/write", {"object_type": 2, "instance": 1, "value": 1, "priority": "high"}),
        ("post", "/api/read", {"object_type": 2}),
        ("post", "/api/bbmd/register", {"bbmd": "1.2.3.4", "ttl": "x"}),
        ("post", "/api/bbmd/delete", {"bbmd": "1.2.3.4", "address": "1.2.3.5", "port": "x"}),
        ("post", "/api/mstp/connect", {"port": "COM1", "baud": "fast"}),
        ("post", "/api/modbus/connect", {"mode": "tcp", "timeout": "slow"}),
        ("post", "/api/modbus/sim/start", {"units": "a,b"}),
        ("get", "/api/priority?object_type=x&instance=1", None),
        ("post", "/api/scan/start", {"timeout": "x"}),
        ("post", "/api/modbus/scan", {"timeout": "x"}),
        ("post", "/api/modbus/connect", {"mode": "tcp", "port": "x"}),
        ("post", "/api/mstp/connect", {"port": "COM1", "mac": "x"}),
    ]
    bad = []
    for method, path, body in cases:
        res = api.post(path, json=body) if method == "post" else api.get(path)
        if res.status_code >= 500 and res.status_code != 502:
            bad.append((path, body, res.status_code))
    assert not bad, bad


def test_scan_cancel(api):
    """UI-09 -- a running scan can be cancelled."""
    res = api.post("/api/scan/start", json={"transport": "ip", "timeout": 3,
                                            "targets": "127.0.0.1:1"})
    job = res.get_json()
    assert res.status_code == 200, job
    api.post("/api/scan/cancel", json={"id": job["id"]})
    deadline = time.time() + 6
    state = None
    while time.time() < deadline:
        state = api.get(f"/api/scan/status?id={job['id']}").get_json()
        if state.get("state") in ("cancelled", "done", "error") or state.get("done"):
            break
        time.sleep(0.2)
    assert state and (state.get("state") == "cancelled" or state.get("cancelled")), state


def test_cross_site_write_refused(api):
    """RS-09 -- another web page cannot drive a write."""
    body = {"address": "127.0.0.1:47809", "object_type": 2, "instance": 101,
            "value": 1, "priority": 8}
    assert api.post("/api/write", json=body,
                    headers={"Origin": "http://evil.example"}).status_code == 403
    assert api.post("/api/write", json=body,
                    headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert api.post("/api/write", json=body,
                    headers={"Host": "evil.example:5001"}).status_code == 403
    assert api.post("/api/modbus/write", json={"kind": "register", "address": 0, "value": 1},
                    headers={"Origin": "null"}).status_code == 403


def test_other_local_port_cannot_start_a_scan(api):
    """A page on another localhost port is same-site (ports do not count) and
    an <img> GET from it sends no Origin.  It could start /api/discover."""
    res = api.get("/api/discover?transport=ip&timeout=1",
                  headers={"Sec-Fetch-Site": "same-site"})
    assert res.status_code == 403
    assert api.get("/api/status", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert api.get("/api/status", headers={"Sec-Fetch-Site": "none"}).status_code == 200


# ------------------------------------------------------------------ e2e
def _free_tcp():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _no_browser(reason):
    """Skip locally, but fail in CI (BACPRO_REQUIRE_E2E=1) so the UI safety
    checks can never be silently skipped there."""
    if os.environ.get("BACPRO_REQUIRE_E2E") == "1":
        pytest.fail(reason + " (required: BACPRO_REQUIRE_E2E=1)")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def live_app():
    if not shutil.which("node"):
        _no_browser("node not installed")
    try:
        subprocess.run(["node", "-e", "require('playwright')"], check=True,
                       capture_output=True, timeout=20, cwd=ROOT)
    except Exception:
        _no_browser("playwright (node) not available")
    from conftest import start_guarded_app, stop_guarded_app
    data = tempfile.mkdtemp(prefix="bacpro-e2e-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    # The browser presses Scan: the app broadcasts on every adapter, so it
    # runs with the network guard inside it (tests/guarded_run.py).
    proc, base = start_guarded_app(data, log)
    yield base, data
    try:
        stop_guarded_app(proc, log)
    finally:
        shutil.rmtree(data, ignore_errors=True)
        shutil.rmtree(os.path.dirname(log), ignore_errors=True)


@pytest.fixture(scope="module")
def e2e_results(live_app):
    base, _ = live_app
    mb_port = _free_tcp()
    req = urllib.request.Request(base + "/api/modbus/sim/start", method="POST",
                                 data=json.dumps({"port": mb_port, "units": [1]}).encode(),
                                 headers={"content-type": "application/json"})
    urllib.request.urlopen(req, timeout=5)
    out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/ui_guards.js"), base,
                          str(mb_port)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                         cwd=ROOT)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, out.stderr[-2000:]
    return rows


E2E_IDS = [
    "UI-01 confirm shown with write_confirm=false",
    "UI-02 confirm names device name", "UI-02 confirm names device instance",
    "UI-02 confirm names address", "UI-02 confirm names object",
    "UI-02 confirm names point", "UI-02 confirm names value",
    "UI-02 confirm names priority", "UI-01 cancel sends nothing",
    "UI-05 BACnet double click = one write", "UI-03 relinquish confirm names slot",
    "UI-04 Modbus confirm shown", "UI-04 Modbus confirm names target/unit/address/value",
    "UI-04 Modbus cancel sends nothing", "UI-05 Modbus double click = one write",
    "UI-11 header", "UI-11 row has units", "UI no page errors",
    "UI-01 Esc cancels", "UI-01 nothing sent before confirm",
    "UI-02 form locked while confirming", "UI-05 double click opens one confirm",
    "UI-06 life-safety second step needs tick", "UI-06 life-safety cancel sends nothing",
    "UI no native dialogs",
    "LOG export starts with a byte-order mark", "LOG export lists the BACnet write",
    "LOG export lists the Modbus write with its unit",
    "MB-SCALE confirm shows the register to be sent",
    "MB-SCALE scaled write puts the raw register",
    "MB-SCALE inexact value refused before any card",
    "MB-SCALE read shows raw and scaled",
    "MB-NAN float register holding NaN shows NaN",
]


@pytest.mark.parametrize("check_id", E2E_IDS)
def test_ui_e2e(e2e_results, check_id):
    harness = [r for r in e2e_results if r["id"] == "e2e harness"]
    assert not harness, harness[0]["detail"]
    found = [r for r in e2e_results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]


@pytest.fixture(scope="module")
def polish_results(live_app):
    base, _ = live_app
    out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/ui_polish.js"), base],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, cwd=ROOT)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, out.stderr[-2000:]
    return rows


POLISH_IDS = [
    "UI-P1 binary command options use device texts",
    "UI-P1 drawer value uses device text",
    "UI-P2 Status column visible with drawer open",
    "UI-P3 Escape closes the drawer only",
    "UI-P3 Escape in a field stays in the device",
    "UI-P4 Max APDU matches the I-Am (1476)",
    "UI-P5 alarm badge equals alarms view",
    "UI-P5 alarm row opens its point",
    "UI-P6 alarm badge clears when leaving the device",
    "UI-P7 singular count label",
    "UI-P no page errors",
]


@pytest.mark.parametrize("check_id", POLISH_IDS)
def test_ui_polish(polish_results, check_id):
    """D-40/D-42 and walkthrough polish: device state texts, Status column,
    one Escape = one step, Max APDU agreement, alarm badge and rows."""
    harness = [r for r in polish_results if r["id"] == "e2e harness"]
    assert not harness, harness[0]["detail"]
    found = [r for r in polish_results if r["id"] == check_id]
    assert found, f"{check_id} not reached"
    assert found[0]["ok"], found[0]["detail"]


def test_one_escape_handler():
    """D-42 -- exactly one document-level Escape handler, so one key press
    cannot both close the drawer and leave the controller."""
    assert JS.count("function onEscape(") == 1
    handlers = re.findall(r'document\.addEventListener\("keydown"[^\n]*\n(.{0,160})', JS)
    escapes = [h for h in handlers if "Escape" in h]
    assert len(escapes) == 1, escapes


def test_writes_use_inline_confirm_not_native_dialog():
    """UI-01 -- write / relinquish / Modbus write are confirmed in the inline
    card (askConfirm), never a browser confirm() that can be suppressed."""
    for fn in ("submitWriteOnce", "modWriteOnce"):
        start = JS.index(f"async function {fn}(")
        body = JS[start:JS.index("\n  }\n", start)]
        assert "askConfirm(" in body, fn
        assert "window.confirm" not in body, fn


def test_display_scale_setting_is_validated():
    """UI -- disp_scale accepts auto or a listed percentage, anything else
    falls back to auto."""
    import settings
    clean = settings.SPEC["disp_scale"][0]
    assert settings.DEFAULTS["disp_scale"] == "auto"
    assert clean("125") == "125" and clean(150) == "150"
    assert clean("999") == "auto" and clean("x; drop") == "auto"
