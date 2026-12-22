"""The BACnet/IP UDP port is a setting (Section 5 build).

A B/IP network is an IP subnet *and* a UDP port: a site that runs its BACnet
on 47809 broadcasts its I-Am to 47809 and listens there.  bacpro's receiver,
its Who-Is broadcasts and the port it assumes for an address typed without
one all follow the "BACnet/IP UDP port" setting; 47808 stays the default.

Safety: changing the setting never moves a device bacpro already knows.  A
device is always addressed at the IP and port it answered from, so a write
to it goes where it went before the change.

Independent evidence: a bacpypes3 device on a non-default port is found and
read from an address typed without a port.
"""
import importlib.util
import os
import socket
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402

from conftest import free_port  # noqa: E402


@pytest.fixture
def set_port(server, api):
    """POST a BACnet port; put 47808 back afterwards whatever happened."""
    used = []

    def apply(port):
        used.append(port)
        # A scan in this test broadcasts its Who-Is to the configured port;
        # the network guard drops that datagram like any 47808 broadcast.
        testenv.WHO_IS_PORTS.add(port)
        res = api.post("/api/settings", json={"bacnet_port": port})
        assert res.status_code == 200, res.get_json()
        return res.get_json()

    yield apply
    api.post("/api/settings", json={"bacnet_port": 47808})
    assert server.ip_client.port == 47808


def _bind_fails(port, host="0.0.0.0"):
    """Whether *port* is held, probed on the address the receiver binds.

    The receiver binds the wildcard.  Linux refuses a bind to 127.0.0.1 on a
    port the wildcard holds, but Windows allows the more specific bind
    unless the holder set SO_EXCLUSIVEADDRUSE, so a 127.0.0.1 probe said
    "free" there for a port that was in use."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.bind((host, port))
    except OSError:
        return True
    finally:
        probe.close()
    return False


# ------------------------------------------------------------- the setting
def test_the_default_port_is_47808(server, api):
    body = api.get("/api/settings").get_json()
    assert body["bacnet_port"] == 47808
    assert body["defaults"]["bacnet_port"] == 47808
    assert server.ip_client.port == server.ip_client.bacnet_port == 47808
    assert api.get("/api/status").get_json()["bacnet_port"] == 47808


def test_a_client_on_a_private_receiver_port_still_broadcasts_to_47808():
    """Tests (and a fallback receiver) bind somewhere else; the network's
    port is a separate thing and stays 47808 unless set."""
    from bacnet.client import BacnetClient
    client = BacnetClient(port=0, demo_target=False, timeout=0.5)
    try:
        assert client.bacnet_port == 47808
        seen = len(testenv.BLOCKED)
        client.who_is(timeout=0.2)
        ports = {p for kind, host, p in testenv.BLOCKED[seen:]
                 if kind == "udp" and (host == "255.255.255.255" or str(host).endswith(".255"))}
        assert ports == {47808}, ports
    finally:
        client.close()


@pytest.mark.parametrize("bad", [0, 80, 1023, 65536, -1, "abc", "", 47808.5, True, None,
                                 [47809], "47809x"])
def test_a_port_outside_1024_to_65535_is_refused_and_nothing_is_saved(server, api, bad):
    before = api.get("/api/settings").get_json()
    res = api.post("/api/settings", json={"bacnet_port": bad,
                                          "poll_ms": before["poll_ms"] + 1000})
    assert res.status_code == 400, (bad, res.status_code, res.get_json())
    assert "port" in res.get_json()["error"].lower()
    after = api.get("/api/settings").get_json()
    # Refused as a whole: the other field in the same form is not saved either.
    assert after["poll_ms"] == before["poll_ms"]
    assert after["bacnet_port"] == 47808
    assert server.ip_client.port == 47808


def test_a_settings_file_with_a_bad_port_loads_47808(server):
    clean = server.settings.SPEC["bacnet_port"][0]
    assert clean(47809) == 47809
    assert clean("47823") == 47823
    # Out of range falls back to the default; it is never clamped to some
    # other port that a site may really be using.
    for bad in (80, 70000, "x", None, 47808.5, True):
        assert clean(bad) == 47808, bad


def test_a_form_without_the_port_leaves_it_alone(server, api, set_port):
    port = free_port()
    set_port(port)
    res = api.post("/api/settings", json={"poll_ms": 4000})
    assert res.status_code == 200
    assert res.get_json()["bacnet_port"] == port
    assert server.ip_client.port == port


# ---------------------------------------------------------- the receiver
def test_the_receiver_moves_to_the_new_port_and_lets_47808_go(server, api, set_port):
    port = free_port()
    set_port(port)
    client = server.ip_client
    assert client.port == port and client.bacnet_port == port
    assert client.local_port == port
    assert not client.bind_fallback
    assert _bind_fails(port), "nothing holds the configured port"
    assert not _bind_fails(47808), "47808 is still held after the change"
    status = api.get("/api/status").get_json()
    assert status["client_port"] == port
    assert status["client_port_wanted"] == port
    assert status["bacnet_port"] == port
    assert status["client_port_ok"] is True


def test_reset_puts_the_receiver_back_on_47808(server, api, set_port):
    port = free_port()
    set_port(port)
    res = api.post("/api/settings/reset", json={})
    assert res.status_code == 200
    assert res.get_json()["bacnet_port"] == 47808
    assert server.ip_client.port == server.ip_client.bacnet_port == 47808
    assert server.ip_client.local_port == 47808
    assert not _bind_fails(port)


def test_a_port_change_is_in_the_audit_log(server, api, set_port):
    port = free_port()
    set_port(port)
    entry = api.get("/api/audit").get_json()["entries"][0]
    assert entry["action"] == "settings"
    assert "bacnet_port" in entry["changed"]


# ------------------------------------------------------ addresses and scans
def test_an_address_typed_without_a_port_uses_the_configured_port(server, set_port):
    port = free_port()
    set_port(port)
    assert server.parse_address("10.0.0.5") == ("10.0.0.5", port)
    assert server.parse_targets("10.0.0.5") == [("10.0.0.5", port)]
    assert server.parse_targets("10.0.0.5-6") == [("10.0.0.5", port), ("10.0.0.6", port)]
    # A port the operator typed is kept.
    assert server.parse_address("10.0.0.5:47808") == ("10.0.0.5", 47808)
    assert server.parse_targets("10.0.0.5:47808") == [("10.0.0.5", 47808)]


def test_the_bbmd_defaults_to_the_configured_port(server, set_port):
    port = free_port()
    set_port(port)
    assert server._bbmd_target("10.0.0.1") == ("10.0.0.1", port)
    assert server._bbmd_target("10.0.0.1:47808") == ("10.0.0.1", 47808)


def test_the_who_is_broadcast_goes_to_the_configured_port(server, set_port):
    port = free_port()
    set_port(port)
    seen = len(testenv.BLOCKED)
    server.ip_client.who_is(timeout=0.3)
    sent = [entry for entry in testenv.BLOCKED[seen:] if entry[0] == "udp"]
    broadcasts = [(host, p) for _kind, host, p in sent
                  if host == "255.255.255.255" or str(host).endswith(".255")]
    assert broadcasts, f"no broadcast left: {sent}"
    assert all(p == port for _host, p in broadcasts), broadcasts


def test_a_known_device_keeps_its_own_port_after_the_change(server, api, bsim, set_port):
    """Safety: the setting changes defaults only.  A device found at
    127.0.0.1:<sim port> is written there after the setting moves."""
    addr = f"127.0.0.1:{bsim.port}"
    set_port(free_port())
    res = api.post("/api/write", json={
        "address": addr, "object_type": 2, "instance": 101, "value": 3.5,
        "priority": 8, "device_instance": 1001, "point_name": "SP",
        "device_name": "AHU-1"})
    assert res.status_code == 200, res.get_json()
    pa = api.get(f"/api/priority?address={addr}&object_type=2&instance=101"
                 f"&device=1001").get_json()["priority_array"]
    assert pa[7] == pytest.approx(3.5)
    api.post("/api/write", json={
        "address": addr, "object_type": 2, "instance": 101, "relinquish": True,
        "priority": 8, "device_instance": 1001, "point_name": "SP",
        "device_name": "AHU-1"})


# ------------------------------------------------------------ demo network
def test_the_demo_network_port_cannot_be_taken_while_it_runs(server, api):
    sim_port = server.simulator.port
    assert api.post("/api/simulator/start", json={}).status_code == 200
    try:
        res = api.post("/api/settings", json={"bacnet_port": sim_port})
        assert res.status_code == 409, res.get_json()
        assert "demo" in res.get_json()["error"].lower()
        assert server.ip_client.port == 47808
    finally:
        api.post("/api/simulator/stop", json={})


def test_the_demo_network_says_why_it_cannot_start_on_the_bacnet_port(server, api,
                                                                      set_port):
    set_port(server.simulator.port)
    res = api.post("/api/simulator/start", json={})
    assert res.status_code == 409, res.get_json()
    assert "bacnet/ip udp port" in res.get_json()["error"].lower()
    assert not server.simulator.running


# -------------------------------------------------------- Windows Firewall
def test_the_firewall_rule_is_for_the_configured_port(monkeypatch):
    from bacnet import firewall
    calls = []

    def fake_run(args):
        calls.append(args)
        if "show" in args:
            return True, ""            # no rule yet
        return False, "The requested operation requires elevation."

    monkeypatch.setattr(firewall, "is_windows", lambda: True)
    monkeypatch.setattr(firewall, "_run", fake_run)
    monkeypatch.setattr(firewall, "_CACHE", {})
    result = firewall.ensure_rule(47809)
    assert result["ok"] is False
    adds = [a for a in calls if "add" in a]
    # The configured port beside 47808, under the installer's rule names.
    assert adds and all("localport=47808,47809" in a for a in adds), adds
    assert all(any(x.startswith("name=bacpro BACnet/IP") for x in a) for a in adds), adds
    text = firewall.warning(47809)
    assert "UDP 47809" in text and "47808" not in text
    # A rule for another port is not this port's rule.
    monkeypatch.setattr(firewall, "_run", lambda args: (True, "LocalPort: 47808\n"
                                                        + firewall._program()))
    assert firewall.rule_present(47809) is False
    assert firewall.rule_present(47808) is True


# -------------------------------------------- independent: bacpypes3 device
def _b3_objects(instance):
    def build():
        from bacpypes3.local.analog import AnalogValueObject
        from bacpypes3.local.device import DeviceObject
        return [
            DeviceObject(objectIdentifier=("device", instance), objectName="B3-Port",
                         vendorIdentifier=260, maxApduLengthAccepted=1476,
                         segmentationSupported="segmentedBoth"),
            AnalogValueObject(objectIdentifier=("analog-value", 7),
                              objectName="Port Check", presentValue=12.5,
                              statusFlags=[0, 0, 0, 0], units="percent",
                              outOfService=False),
        ]
    return build


def test_a_bacpypes3_device_on_another_port_is_found_and_read_without_typing_it(
        server, api, set_port):
    """bacpypes3 holds 127.0.0.1:<port>, as a BMS server on the same PC
    would; bacpro's receiver falls back to an ephemeral port, and the unicast
    Who-Is and the reads still reach the device at the configured port."""
    if importlib.util.find_spec("bacpypes3") is None:
        testenv.pytest_skip("bacpypes3 is not installed")
    from b3stack import B3Stack
    instance = 432177
    dev = B3Stack(_b3_objects(instance), instance).start()
    try:
        server.ip_client.demo_target = False
        server.CACHE.clear()
        set_port(dev.port)
        job = api.post("/api/scan/start", json={"transport": "ip",
                                                "targets": "127.0.0.1",
                                                "timeout": 2}).get_json()
        assert "id" in job, job
        deadline = time.time() + 20
        status = {}
        while time.time() < deadline:
            status = api.get(f"/api/scan/status?id={job['id']}").get_json()
            if status["phase"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.1)
        rows = [d for d in status.get("devices", []) if d["instance"] == instance]
        assert len(rows) == 1, status
        assert rows[0]["port"] == dev.port
        assert rows[0]["name"] == "B3-Port"
        data = api.get(f"/api/device?address=127.0.0.1&instance={instance}").get_json()
        points = {(o["type"], o["instance"]): o for o in data["objects"]}
        assert points[(2, 7)]["name"] == str(dev.attr("analog-value,7", "objectName"))
        assert points[(2, 7)]["present_value"] == pytest.approx(
            float(dev.attr("analog-value,7", "presentValue")))
    finally:
        dev.stop()
        server.CACHE.clear()
