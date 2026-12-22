"""BACnet audit tests (ANSI/ASHRAE 135-2020, Annex J).  Loopback only.

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import os
import re
import threading
import time

import pytest

from bacnet import encoding as enc
from bacnet.client import BacnetClient, BacnetError, confirmed_header
from bacnet.simulator import BacnetSimulator

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _addr(sim):
    return ("127.0.0.1", sim.port)


def _norm(text):
    return re.sub(r"[-_ ]+", " ", str(text).lower())


def _prio(server, sim, obj_type, inst):
    arr = server.link_read(_addr(sim), obj_type, inst, 87)
    return [i + 1 for i, v in enumerate(arr[:16]) if v is not None]


# --------------------------------------------------------------- discovery
def test_ranged_who_is_wire_and_filter(server, bsim):
    """BN-02 -- 135 16.10.1: range limits are context tags 0 and 1."""
    apdu = bytes([0x10, 0x08]) + enc.ctx_uint(0, 1000) + enc.ctx_uint(1, 2500)
    assert apdu.hex() == "1008" + "0a03e8" + "1a09c4"
    found = server.ip_client.who_is(targets=[_addr(bsim)], ranges=[(1000, 1500)],
                                    unicast_only=True, timeout=1.0)
    instances = sorted({d.get("device_instance", d.get("instance")) for d in found})
    assert instances == [1001], instances


def test_instance_range_limits(server):
    """BN-03 -- 135 12.11.1: valid instances 0..4194302; 4194303 is the wildcard."""
    assert server.parse_instance_ranges("0-4194303") == [(0, 4194302)]
    assert server.parse_instance_ranges("99999999") == [(4194302, 4194302)]
    assert server.parse_instance_ranges("-5") == [(0, 0)]
    assert server.parse_instance_ranges("abc, 5-") == []


def test_device_arg_bounds(server):
    """BN-04 -- the wildcard instance 4194303 must never name a write target."""
    assert server._device_arg("4194302") == 4194302
    assert server._device_arg("4194303") is None
    assert server._device_arg("4194304") is None
    assert server._device_arg("-1") is None


def test_demo_simulator_loopback_only():
    """BN-13 -- the demo network must not be reachable from the site LAN."""
    sim = BacnetSimulator(port=0)
    sim.start()
    try:
        assert sim.sock.getsockname()[0] == "127.0.0.1"
    finally:
        sim.stop()


def test_client_port_defaults_to_bac0(server):
    """BN-07 -- the client port is 0xBAC0 unless the "BACnet/IP UDP port"
    setting says otherwise (tests/test_bacnet_port.py covers the setting)."""
    assert server.ip_client.port == 47808


def test_bbmd_ttl_validation(api):
    """BN-09 -- J.5.2.1: Time-to-Live is Unsigned16; bad input is a 400, not a 500."""
    for ttl in ("abc", 0, -5, 70000):
        res = api.post("/api/bbmd/register", json={"bbmd": "127.0.0.1:1", "ttl": ttl})
        assert res.status_code == 400, (ttl, res.status_code, res.get_json())


def test_fd_reregisters_before_expiry(server, bsim, monkeypatch):
    """BN-08 -- J.5.2.3: re-register before TTL + 30 s grace expires."""
    calls = []
    real = server.ip_client.register_foreign_device

    def counting(bbmd, ttl=300, timeout=3.0):
        calls.append(time.time())
        return real(bbmd, ttl, timeout)

    monkeypatch.setattr(server.ip_client, "register_foreign_device", counting)
    result = server.ip_client.start_foreign_registration(_addr(bsim), ttl=20)
    try:
        assert result["ok"], result
        # Renewal is due at TTL/2 (10 s).  Wait for it up to 15 s: still well
        # inside the 20 s TTL, so a pass still proves it re-registers before
        # the entry expires, without failing on a few hundred ms of CPU load.
        deadline = calls[0] + 15.0
        while len(calls) < 2 and time.time() < deadline:
            time.sleep(0.1)
        assert len(calls) >= 2, "no re-registration inside the TTL"
        assert calls[1] - calls[0] >= 9.5, "renewed before TTL/2"
        assert any(e["port"] for e in bsim.fdt_entries())
    finally:
        server.ip_client.stop_foreign_registration()


# ---------------------------------------------------------------- services
def test_invoke_id_wraps_without_collision(server):
    """BS-11 -- 135 20.1.2.3: invoke IDs 0..255, never reuse an outstanding one."""
    client = server.ip_client
    held = {}
    with client._pending_lock:
        for inv in range(1, 256, 3):
            if inv not in client._pending:
                client._pending[inv] = {"event": threading.Event()}
                held[inv] = True
    try:
        # _next_invoke reserves the ID it returns (a transaction owns it until
        # it ends), so each one is released again, as _transact does.
        seen = []
        for _ in range(600):
            inv = client._next_invoke()
            seen.append(inv)
            with client._pending_lock:
                client._pending.pop(inv, None)
        assert all(1 <= s <= 255 for s in seen)
        assert not set(seen) & set(held)
        assert len(set(seen)) == 255 - len(held)      # it wrapped, every free ID
    finally:
        with client._pending_lock:
            for inv in held:
                client._pending.pop(inv, None)


def test_no_hidden_write_services():
    """BS-06/07/09/10 -- only RP (12), RPM (14), WP (15) and SubscribeCOV (5,
    approved by the owner on 22 Dec 2026) are ever requested, and Who-Is (8)
    is the only unconfirmed service.  No WPM, DCC, ReinitializeDevice or
    TimeSynchronization path exists to misfire."""
    confirmed, unconfirmed = set(), set()
    for rel in ("bacnet/client.py", "bacnet/mstp.py", "server.py"):
        src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        confirmed |= {int(m, 16) for m in re.findall(
            r"bytes\(\[0x0[02],\s*0x[0-9A-Fa-f]+,\s*invoke,\s*(0x[0-9A-Fa-f]+)\]\)", src)}
        # Every Confirmed-Request header now comes from confirmed_header();
        # each call names its service, so the guard reads those too.
        calls = re.findall(r"confirmed_header\(\s*\w+,\s*([A-Za-z_0-9]+)", src)
        assert calls or rel == "server.py", f"no confirmed_header calls found in {rel}"
        for service in calls:
            if service.startswith("0x"):
                confirmed.add(int(service, 16))
            elif service == "RPM_SERVICE":
                confirmed.add(0x0E)
            elif service == "SUBSCRIBE_COV":
                assert rel == "bacnet/client.py" and calls.count(service) == 1, \
                    "SubscribeCOV is sent from one place only"
                confirmed.add(0x05)
            elif service != "service":           # the helper's own parameter
                confirmed.add(-1)                # unknown: fail loudly
        unconfirmed |= {int(m, 16) for m in re.findall(
            r"bytes\(\[0x10,\s*(0x[0-9A-Fa-f]+)\]\)", src)}
    src = open(os.path.join(ROOT, "bacnet/client.py"), encoding="utf-8").read()
    if "def encode_rpm" in src:
        confirmed.add(0x0E)
    assert confirmed <= {0x05, 0x0C, 0x0E, 0x0F}, confirmed
    assert unconfirmed <= {0x08}, unconfirmed


class CountingSim(BacnetSimulator):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.wp_requests = 0

    def _handle_write_property(self, apdu, addr, route=None):
        self.wp_requests += 1
        return super()._handle_write_property(apdu, addr, route)


def test_write_error_not_resent(server, bsim_factory):
    """BS-15 -- an Error PDU is the device's answer; do not re-send the write."""
    sim = bsim_factory(CountingSim)
    server.load_device(_addr(sim), 1001, refresh=True)
    sim.wp_requests = 0
    with pytest.raises(BacnetError):
        server.link_write(_addr(sim), 0, 101, 85, 5.0, priority=8, device=1001)
    assert sim.wp_requests == 1, sim.wp_requests


# ------------------------------------------------------ commandable / writes
def test_write_reaches_slot(server, api, bsim):
    """BS-04 / BC-13 -- WriteProperty lands in the chosen slot and is audited."""
    res = api.post("/api/write", json={
        "address": f"127.0.0.1:{bsim.port}", "object_type": 2, "instance": 101,
        "value": 1.25, "priority": 8, "device_instance": 1001,
        "point_name": "SP", "device_name": "AHU-1"})
    assert res.status_code == 200, res.get_json()
    assert _prio(server, bsim, 2, 101) == [8]
    entry = api.get("/api/audit").get_json()["entries"][0]
    for key in ("time", "device", "object", "value", "priority", "outcome"):
        assert key in entry
    assert entry["priority"] == 8 and entry["outcome"] == "ok"


def test_relinquish_all_spares_higher_priorities(server, api, bsim):
    """BC-04 -- 135 19.2.1 / Table 19-1: an operator relinquish at P8 must not
    release a life-safety command at P1 (or anything above the operator)."""
    addr = _addr(bsim)
    server.load_device(addr, 1001, refresh=True)
    server.link_write(addr, 1, 101, 85, 10.0, priority=1, device=1001)
    server.link_write(addr, 1, 101, 85, 55.0, priority=5, device=1001)
    server.link_write(addr, 1, 101, 85, 20.0, priority=8, device=1001)
    server.link_write(addr, 1, 101, 85, 30.0, priority=16, device=1001)
    res = api.post("/api/write", json={
        "address": f"127.0.0.1:{bsim.port}", "object_type": 1, "instance": 101,
        "priority": 8, "relinquish": True, "relinquish_all": True,
        "device_instance": 1001})
    assert res.status_code == 200, res.get_json()
    # P1 and P5 are above the operator and stay (D-01).  P16 stays too: it
    # was written by someone else (here link_write, standing in for the
    # controller's program), and bacpro releases only its own slots
    # (claude/safety-review-v1.9).  The selected P8 is released.
    assert _prio(server, bsim, 1, 101) == [1, 5, 16], "a slot bacpro did not own was released"
    assert res.get_json()["audit"]["priorities_cleared"] == [8]


class NoPriorityArraySim(BacnetSimulator):
    def _lookup(self, obj_type, obj_instance, prop_id, index, owner=None):
        if prop_id == 87:
            return None, None
        return super()._lookup(obj_type, obj_instance, prop_id, index, owner)


def test_relinquish_all_without_array_is_single_slot(server, api, bsim_factory):
    """BC-05 -- never blind-write NULL into all 16 slots."""
    sim = bsim_factory(NoPriorityArraySim)
    addr = _addr(sim)
    server.load_device(addr, 1001, refresh=True)
    server.link_write(addr, 1, 101, 85, 10.0, priority=1, device=1001)
    server.link_write(addr, 1, 101, 85, 20.0, priority=8, device=1001)
    sim.write_log.clear()
    res = api.post("/api/write", json={
        "address": f"127.0.0.1:{sim.port}", "object_type": 1, "instance": 101,
        "priority": 8, "relinquish": True, "relinquish_all": True,
        "device_instance": 1001})
    assert res.status_code == 200, res.get_json()
    released = sorted(e["priority"] for e in sim.write_log if e["outcome"] == "relinquished")
    assert released == [8], released


def test_relinquish_all_default_off():
    """BC-06 -- the safe default releases only the operator's own slot."""
    import settings
    assert settings.DEFAULTS["write_relinquish_all"] is False


def test_default_priority_never_life_safety():
    """BC-07 -- default priority 8; the default can never be set to 1 or 2."""
    import settings
    assert settings.DEFAULTS["write_priority"] == 8
    try:
        for bad in (1, 2, 0):
            assert settings.update(write_priority=bad)["write_priority"] >= 3
    finally:
        settings.reset()


def test_life_safety_priority_needs_ack(server, api, bsim):
    """BC-08 -- priorities 1 and 2 need an explicit acknowledgement."""
    body = {"address": f"127.0.0.1:{bsim.port}", "object_type": 1,
            "instance": 102, "value": 3.0, "device_instance": 1001}
    for p in (1, 2):
        res = api.post("/api/write", json=dict(body, priority=p))
        assert res.status_code == 400, (p, res.get_json())
        assert "life" in res.get_json()["error"].lower()
    assert _prio(server, bsim, 1, 102) == []
    res = api.post("/api/write", json=dict(body, priority=1, confirm_life_safety=True))
    assert res.status_code == 200, res.get_json()
    assert _prio(server, bsim, 1, 102) == [1]
    server.link_write(_addr(bsim), 1, 102, 85, None, priority=1, device=1001)


def test_priority_out_of_range(api, bsim):
    """BC-09 -- 135 15.9.1.1.5: priority is 1..16."""
    for p in (0, 17, -1):
        res = api.post("/api/write", json={
            "address": f"127.0.0.1:{bsim.port}", "object_type": 2, "instance": 101,
            "value": 1.0, "priority": p, "device_instance": 1001})
        assert res.status_code == 400, p


def test_multistate_one_based(server, bsim):
    """BC-12 -- 135 12.18-12.20: states are 1..Number_Of_States."""
    addr = _addr(bsim)
    n = server.link_read(addr, 14, 101, 74)
    text = server.link_read(addr, 14, 101, 110)
    assert isinstance(n, int) and n >= 2
    assert server.link_read(addr, 14, 101, 110, index=1) == text[0]
    # State 0 never leaves bacpro: the encoder refuses it before sending.
    before = len(bsim.write_log)
    with pytest.raises(ValueError):
        server.link_write(addr, 14, 101, 85, 0, priority=8, device=1001)
    assert len(bsim.write_log) == before
    # The oracle must still refuse it (D-11): send the request by hand.
    raw = (enc.ctx_objid(0, 14, 101) + enc.ctx_uint(1, 85) + enc.ctx_opening(3)
           + enc.enc_unsigned(0) + enc.ctx_closing(3) + enc.ctx_uint(4, 8))
    with pytest.raises(BacnetError) as err:
        server.ip_client._transact(
            lambda invoke: confirmed_header(invoke, 0x0F) + raw, addr, 2.0, 0,
            "raw WriteProperty state 0", device=1001, write=True)
    assert "value out of range" in _norm(err.value)
    # Beyond Number_Of_States the device is the one that knows: it refuses.
    with pytest.raises(BacnetError) as err:
        server.link_write(addr, 14, 101, 85, n + 1, priority=8, device=1001)
    assert "value out of range" in _norm(err.value)
    server.link_write(addr, 14, 101, 85, n, priority=8, device=1001)
    assert server.link_read(addr, 14, 101, 85) == n
    server.link_write(addr, 14, 101, 85, None, priority=8, device=1001)


# ------------------------------------------------------------ error decoding
STANDARD_ERROR_CODES = {
    # 135-2020 Clause 21, BACnetErrorCode (cross-checked with bacpypes3)
    9: "invalid data type", 31: "unknown object", 32: "unknown property",
    37: "value out of range", 40: "write access denied",
    42: "invalid array index", 45: "optional functionality not supported",
    46: "invalid configuration data", 50: "property is not an array",
    27: "read access denied", 3: "device busy", 83: "communication disabled",
}


@pytest.mark.parametrize("code,label", sorted(STANDARD_ERROR_CODES.items()))
def test_error_code_table_matches_standard(code, label):
    """BD-04/BD-05 -- error codes and classes decode to the standard names."""
    apdu = bytes([0x50, 0x01, 0x0F]) + enc.enc_enum(2) + enc.enc_enum(code)
    err = BacnetClient._parse_error(apdu)
    assert err.error_code == code
    assert label in _norm(err), str(err)
    assert "property" in _norm(err)   # error class 2 is named


def test_error_codes_against_bacpypes3():
    """BD-04 -- every label bacpro prints equals the bacpypes3 enumeration."""
    from bacpypes3.apdu import ErrorCode
    from bacnet import client as bc
    ref = {v: k for k, v in vars(ErrorCode).items()
           if isinstance(v, int) and not k.startswith("_")}
    for code, label in bc.ERROR_CODES.items():
        expected = re.sub(r"(?<!^)(?=[A-Z])", " ", ref[code]).lower()
        assert _norm(label) == expected, (code, label, expected)


def test_reject_and_abort_reasons(server):
    """BD-06/BD-07 -- 135 18.8 / 18.9."""
    from bacpypes3.apdu import AbortReason, RejectReason
    from bacnet import client as bc

    def table(enum):
        return {v: re.sub(r"(?<!^)(?=[A-Z])", " ", k).lower()
                for k, v in vars(enum).items()
                if isinstance(v, int) and not k.startswith("_")}

    for code, label in table(RejectReason).items():
        assert _norm(bc.REJECT_REASONS.get(code, "")) == label, code
    for code, label in table(AbortReason).items():
        if code >= 64:      # vendor range (bacpypes3-local), not ASHRAE
            continue
        assert _norm(bc.ABORT_REASONS.get(code, "")) == label, code

    client = server.ip_client
    inv = 254
    slot = {"event": threading.Event(), "value": None, "error": None}
    with client._pending_lock:
        client._pending[inv] = slot
    try:
        client._process_npdu(bytes([0x01, 0x00, 0x71, inv, 0x04]), ("127.0.0.1", 1))
        assert "segmentation not supported" in _norm(slot["error"])
    finally:
        with client._pending_lock:
            client._pending.pop(inv, None)


def test_error_codes_plain_language(api, bsim):
    """BC-10 -- a write to an input shows write-access-denied (code 40)."""
    res = api.post("/api/write", json={
        "address": f"127.0.0.1:{bsim.port}", "object_type": 0, "instance": 101,
        "value": 1, "priority": 8, "device_instance": 1001})
    assert res.status_code == 502
    msg = res.get_json()["error"]
    assert "write access denied" in _norm(msg) and "40" in msg, msg


def test_unknown_object_vs_property(server, bsim):
    """BD-09 -- 135 15.5.1.3.1."""
    addr = _addr(bsim)
    with pytest.raises(BacnetError) as err:
        server.link_read(addr, 2, 9999, 85, device=1001)
    assert "unknown object" in _norm(err.value), err.value
    with pytest.raises(BacnetError) as err:
        server.link_read(addr, 2, 101, 9999, device=1001)
    assert "unknown property" in _norm(err.value), err.value


def test_mstp_error_plain_language():
    """BD-08 -- the MS/TP path decodes errors the same way as BACnet/IP."""
    from bacnet.mstp import MstpClient
    from bacnet.mstp_sim import build_loopback
    transport, slave = build_loopback(mac=1, slave_mac=2)
    time.sleep(0.3)
    try:
        client = MstpClient(transport)
        with pytest.raises(BacnetError) as err:
            client.write_property(2, 0, 101, 85, 1.0, priority=8)
        assert "write access denied" in _norm(err.value), err.value
        with pytest.raises(BacnetError) as err:
            client.read_property(2, 2, 9999, 85)
        assert "unknown object" in _norm(err.value), err.value
    finally:
        slave.stop()
        transport.stop()


def test_units_match_bacpypes3():
    """BD-02 -- 135 Clause 21 BACnetEngineeringUnits."""
    from bacpypes3.basetypes import EngineeringUnits
    from bacnet.units import UNITS
    ref = {v: k for k, v in vars(EngineeringUnits).items()
           if isinstance(v, int) and not k.startswith("_")}
    missing = [c for c in ref if c not in UNITS]
    assert len(missing) < 5, missing[:10]


class SlowDownstreamRouter(BacnetSimulator):
    """A router whose downstream segment stops answering, while the router
    itself is also a controller that happens to own an AO 1 -- the common
    supervisory-controller-with-a-field-bus layout."""

    def __init__(self, *a, **kw):
        super().__init__(*a, router_net=100, **kw)
        local = self.devices[1001]
        clone = dict(next(p for p in local["points"] if p["type"] == 1))
        clone.update(instance=1, name="ROUTER LOCAL AO 1", prio=[None] * 16)
        local["points"].append(clone)
        self.drop_routed = False

    def _handle_write_property(self, apdu, addr, route=None):
        if self.drop_routed and self._routed(route):
            return                                  # downstream silent
        return super()._handle_write_property(apdu, addr, route)

    def _handle_read_property(self, apdu, addr, route=None):
        if self.drop_routed and self._routed(route):
            return
        return super()._handle_read_property(apdu, addr, route)


def test_routed_write_never_falls_back_to_router(server, bsim_factory):
    """BN-11b -- 135 6.2.2: a request for a device behind a router must carry
    DNET/DADR.  If the routed rung times out, bacpro must not re-send the
    same WriteProperty as a plain unicast to the router's IP, which the
    router answers *as itself* -- writing its own AO 1."""
    sim = bsim_factory(SlowDownstreamRouter)
    client = server.ip_client
    found = client.who_is(targets=[_addr(sim)], timeout=1.2, global_broadcast=True)
    assert 7002 in {d["device_instance"] for d in found}
    addr = _addr(sim)
    server.link_write(addr, 1, 1, 85, 40.0, priority=8, device=7002)   # routed: works
    server.link_write(addr, 1, 1, 85, None, priority=8, device=7002)
    sim.drop_routed = True
    sim.write_log.clear()
    with pytest.raises(BacnetError):
        server.link_write(addr, 1, 1, 85, 77.0, priority=8, device=7002)
    wrong = [e for e in sim.write_log if e["device"] != 7002]
    assert not wrong, f"write landed on the router's own object: {wrong}"
    with pytest.raises(BacnetError):
        server.link_read(addr, 1, 1, 77, device=7002)  # must not read the router's name


def test_write_to_shared_router_address_needs_device(server, api, bsim_factory):
    """BN-11c -- several controllers share a router's address: a write that
    does not name its device instance must be refused, not guessed."""
    sim = bsim_factory(SlowDownstreamRouter)
    server.ip_client.who_is(targets=[_addr(sim)], timeout=1.2, global_broadcast=True)
    body = {"address": f"127.0.0.1:{sim.port}", "object_type": 1, "instance": 1,
            "value": 12.0, "priority": 8}
    sim.write_log.clear()
    res = api.post("/api/write", json=body)
    assert res.status_code == 400, res.get_json()
    assert "device" in res.get_json()["error"].lower()
    assert sim.write_log == []
    res = api.post("/api/write", json=dict(body, device_instance=7002))
    assert res.status_code == 200, res.get_json()
    api.post("/api/write", json=dict(body, device_instance=7002, relinquish=True))
