"""Fixes from the end-to-end review of December 2026 (CHANGELOG, Unreleased).

Each test failed before its fix.  Nothing here reaches a device: what would
be sent is captured, or goes to a closed loopback port.
"""
from __future__ import annotations

import collections
import json
import os
import random
import socket
import time

import pytest

import inventory as inv
import settings
from bacnet import encoding as enc
from bacnet import mstp, netinfo
from bacnet.client import BacnetClient, BacnetError
from modbus import codec

ADDR = "127.0.0.1:47999"
KEY = "ip:('127.0.0.1', 47999)/3"


@pytest.fixture
def web(server, monkeypatch):
    """The API, with every write captured instead of sent."""
    sent = []
    monkeypatch.setattr(server, "link_write", lambda address, *a, **k: sent.append((a, k)) or True)
    monkeypatch.setattr(server, "read_props", lambda *a, **k: {})
    monkeypatch.setattr(server, "WRITTEN", {})
    client = server.app.test_client()
    client.sent = sent
    return client


def write(web, **body):
    return web.post("/api/write", json=dict(
        {"address": ADDR, "object_type": 1, "instance": 1, "value": 5, "priority": 8,
         "device_instance": 3}, **body))


# -- the object a request names ------------------------------------------------
@pytest.mark.parametrize("obj_type, instance", [(1, 4194305), (1, -1), (1025, 1), (1, 1.0),
                                                (True, 1)])
def test_an_object_that_does_not_fit_is_never_masked(obj_type, instance):
    """4194305 & 0x3FFFFF is instance 1: another point."""
    for encode in (enc.enc_objid, lambda t, i: enc.ctx_objid(0, t, i)):
        with pytest.raises(ValueError):
            encode(obj_type, instance)


@pytest.mark.parametrize("bad", [
    {"instance": 4194305}, {"instance": -1}, {"instance": 1.9}, {"instance": True},
    {"object_type": 1025}, {"object_type": 1.5}, {"priority": 8.7}, {"priority": True},
    {"priority": 17}, {"device_instance": 3.9}, {"device_instance": -3}, {"property": 85.5},
])
def test_a_write_to_a_number_that_is_not_one_is_refused(web, bad):
    reply = write(web, **bad)
    assert (reply.status_code, web.sent) == (400, []), reply.get_json()


def test_a_whole_number_sent_as_a_float_is_still_that_number(web):
    assert write(web, instance=1.0, priority=8.0).status_code == 200
    (args, kwargs), = web.sent
    assert args[:2] == (1, 1) and kwargs["priority"] == 8


def test_reads_refuse_an_object_that_does_not_exist(web):
    assert web.post("/api/read", json={"address": ADDR, "object_type": 1,
                                       "instance": 4194305}).status_code == 400
    assert web.get("/api/priority?address=" + ADDR
                   + "&object_type=1&instance=4194305").status_code == 400


# -- which priorities bacpro holds -----------------------------------------------
def test_only_a_present_value_write_holds_a_priority(web, server):
    """Out_Of_Service (81) has no priority array: noting slot 8 made a later
    "relinquish all" release a command another system had put there."""
    assert write(web, property=81).status_code == 200
    assert server.WRITTEN == {}
    assert write(web).status_code == 200
    assert [w["priorities"] for w in server.WRITTEN.values()] == [[8]]


# -- a reprogrammed controller ------------------------------------------------------
def test_clearing_the_cache_forgets_what_each_controller_can_do(web, server):
    tables = [server.PRIORITY_ARRAY_PRESENT, server.BINARY_TEXT, server.RPM_STRIKES,
              server.LEARNED_BATCH, server.LEARNED_AT, server.LEARNED_WIDTH,
              server._GOOD_BATCH, server.MAX_APDU]
    for table in tables:
        table[(KEY, 2, 1)] = 1
    server.RPM_WORKS.add(KEY)
    assert web.post("/api/cache/clear", json={"what": "all"}).status_code == 200
    assert [t for t in [*tables, server.RPM_WORKS] if t] == []


def test_a_new_program_means_the_priority_arrays_are_read_again(server, monkeypatch, tmp_path):
    """Same instance, another Database_Revision: AV 1 may have lost its array."""
    rows = [{"type": 2, "instance": 1, "name": "SP"}]
    path = tmp_path / "saved.json"
    monkeypatch.setattr(server, "_device_cache_path", lambda key: str(path))
    server._save_device_cache(KEY, {"objects": rows, "reported_count": 2,
                                    "database_revision": 7}, 3)
    other = KEY + "0"
    monkeypatch.setattr(server, "PRIORITY_ARRAY_PRESENT", {(KEY, 2, 1): True,
                                                           (other, 2, 1): True})
    monkeypatch.setattr(server, "_list_stamp", lambda *a: (2, 7))
    assert server._load_device_cache(KEY, ("127.0.0.1", 47999), 3)
    assert (KEY, 2, 1) in server.PRIORITY_ARRAY_PRESENT
    monkeypatch.setattr(server, "_list_stamp", lambda *a: (2, 8))
    assert server._load_device_cache(KEY, ("127.0.0.1", 47999), 3) is None
    assert list(server.PRIORITY_ARRAY_PRESENT) == [(other, 2, 1)]


@pytest.mark.parametrize("damaged", ["[]", "3", '{"instance": 3, "objects": [1]}',
                                     '{"instance": 3, "objects": [{"type": 2}]}'])
def test_a_damaged_saved_list_is_read_again(server, monkeypatch, tmp_path, damaged):
    path = tmp_path / "saved.json"
    path.write_text(damaged)
    monkeypatch.setattr(server, "_device_cache_path", lambda key: str(path))
    monkeypatch.setattr(server, "_list_stamp", lambda *a: (1, 1))
    assert server._load_device_cache(KEY, ("127.0.0.1", 47999), 3) is None


# -- values ----------------------------------------------------------------------------
def test_a_state_without_a_label_does_not_stop_the_others():
    """The console sends a multi-state output as "2"; state 1 had no label."""
    texts = [None, "On", "Off"]
    assert enc.write_value_problem(14, "2", texts) is None
    assert enc.encode_write_value(14, "off", texts) == enc.encode_write_value(14, 3)


def test_a_name_that_is_not_text_is_still_a_name(server, monkeypatch):
    monkeypatch.setattr(server, "_parallel_read_many", lambda address, groups, key, **k: {
        (t, i): {77: b"\x01\xff", 28: b"\x02", 85: 1.0, 111: [0, 0, 0, 0]}
        for group in groups for t, i, _p in group})
    row, = server.read_metadata_batch(("127.0.0.1", 47999), 3, [(2, 1)], with_live=True)
    assert (row["name"], row["description"]) == ("01ff", "02")
    json.dumps(row)


# -- request IDs ---------------------------------------------------------------------
def test_a_request_that_cannot_be_encoded_gives_its_id_back():
    client = BacnetClient(port=0, demo_target=False, timeout=0.2)
    try:
        for _ in range(3):
            with pytest.raises(ValueError):
                client.read_property(("127.0.0.1", 47999), 1, 4194305, 85, retries=0)
            with pytest.raises(ValueError):
                client.diagnose(("127.0.0.1", 47999), -1)
        assert client._pending == {}
    finally:
        client.close()


# -- settings ------------------------------------------------------------------------
def test_an_infinite_number_is_a_bad_number(web):
    before = {key: settings.get(key) for key in ("poll_ms", "enabled_types")}
    try:
        reply = web.post("/api/settings", data='{"poll_ms": 1e999, "enabled_types": [1e999, 2]}',
                         content_type="application/json")
        assert reply.status_code < 500
    finally:
        settings.update(**before)


def test_a_settings_file_with_infinity_does_not_stop_startup(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"version": 1e999, "poll_ms": Infinity, "disp_decimals": 3}')
    monkeypatch.setattr(settings, "_PATH", str(path))
    monkeypatch.setattr(settings, "_STATE", dict(settings._STATE))
    settings.load()
    assert settings.get("disp_decimals") == 3
    assert settings.get("poll_ms") == settings.DEFAULT_POLL_MS


def test_a_bad_router_network_is_refused(web):
    for bad in ("abc", 65535, -1):
        assert web.post("/api/simulator/start", json={"router_net": bad}).status_code == 400


def test_a_change_of_value_poll_survives_a_cleared_cache(web, server, monkeypatch):
    """CACHE was looked up twice, and "Clear device cache" fits in between."""
    class Vanishing(dict):
        def __contains__(self, key):
            found = super().__contains__(key)
            self.clear()
            return found
    monkeypatch.setattr(server, "CACHE", Vanishing({KEY: {"objects": []}}))
    monkeypatch.setattr(server.settings, "get", lambda *a: True)
    reply = web.post("/api/cov", json={"address": ADDR, "instance": 3, "points": []})
    assert reply.status_code == 200


def test_the_inventory_is_complete_after_exit(monkeypatch, tmp_path):
    """Saves are at most one per few seconds: the last change was lost."""
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(inv, "_STORE_PATH", str(path))
    monkeypatch.setattr(inv, "IDENTITY", {})
    monkeypatch.setattr(inv, "_DIRTY", False)
    monkeypatch.setattr(inv, "_LAST_SAVE", 0.0)
    inv.observe(11, "10.0.0.1", 47808, "ip", {"device_instance": 11})
    inv.save(force=True)
    inv.observe(12, "10.0.0.2", 47808, "ip", {"device_instance": 12})
    inv.save()
    inv.flush()
    assert {d["instance"] for d in json.loads(path.read_text())["devices"]} == {11, 12}


# -- network adapters -----------------------------------------------------------------
Address = collections.namedtuple("Address", "family address netmask broadcast ptp")


def test_every_address_of_an_adapter_is_a_subnet_to_scan(monkeypatch):
    if netinfo.psutil is None:
        pytest.fail("psutil is a requirement")
    monkeypatch.setattr(netinfo.psutil, "net_if_stats", lambda: {})
    monkeypatch.setattr(netinfo.psutil, "net_if_addrs", lambda: {"eth0": [
        Address(socket.AF_INET, "192.168.1.50", "255.255.255.0", None, None),
        Address(socket.AF_INET, "10.20.30.5", "255.255.254.0", None, None)]})
    assert netinfo.directed_broadcasts() == ["10.20.31.255", "192.168.1.255"]


def adapter(ip, mask="255.0.0.0"):
    return {"name": "lo" + ip, "ip": ip, "netmask": mask, "broadcast": "127.255.255.255",
            "loopback": False, "up": True}


def senders(client):
    return {e["ip"]: e for e in client.socks if e["role"] == "send" and not e.get("loopback")}


@pytest.mark.skipif(os.name == "nt" or os.uname().sysname != "Linux",
                    reason="only Linux gives a PC all of 127.0.0.0/8 to stand for adapters")
def test_a_scan_uses_the_adapters_the_pc_has_now(monkeypatch):
    here = [adapter("127.0.0.2")]
    monkeypatch.setattr(netinfo, "list_adapters", lambda: [dict(a) for a in here])
    client = BacnetClient(port=0, demo_target=False, timeout=0.2)
    try:
        receiver, first = client.sock, senders(client)["127.0.0.2"]["sock"]
        here.append(adapter("127.0.0.3"))               # plugged in
        client.use_adapter("")
        assert set(senders(client)) == {"127.0.0.2", "127.0.0.3"}
        assert senders(client)["127.0.0.2"]["sock"] is first and client.sock is receiver
        del here[0]                                     # and the first one out
        client.use_adapter("")
        assert set(senders(client)) == {"127.0.0.3"} and first.fileno() == -1
        client.use_adapter("127.0.0.3")                 # pinned, then "All adapters"
        here.append(adapter("127.0.0.4"))
        assert client.local_ip == "127.0.0.3"
        client.use_adapter("")
        assert set(senders(client)) == {"127.0.0.3", "127.0.0.4"}
        client.use_adapter("10.99.99.99")               # saved at another site
        assert set(senders(client)) == {"127.0.0.3", "127.0.0.4"}
        deadline = time.monotonic() + 3
        while sum(t.is_alive() for t in client._threads) != len(client.socks):
            assert time.monotonic() < deadline, "a reader thread was left over"
            time.sleep(0.02)
    finally:
        client.close()


def test_all_adapters_is_a_choice(server):
    saved = {"adapt_iface": "10.0.0.5"}
    assert server._iface_param("all", saved) == ""
    assert server._iface_param("", saved) == "10.0.0.5"
    assert server._iface_param("10.0.0.6", saved) == "10.0.0.6"


def test_choosing_all_adapters_releases_the_last_one(server, monkeypatch):
    used = []
    monkeypatch.setattr(server.ip_client, "use_adapter", used.append)
    monkeypatch.setattr(server.ip_client, "who_is", lambda **k: [])
    monkeypatch.setattr(server.ip_client, "set_local_ip", lambda ip: 0)
    client = server.app.test_client()
    for iface in ("127.0.0.9", "all"):
        client.get("/api/discover?timeout=1&transport=ip&iface=" + iface)
    assert used == ["127.0.0.9", ""]


# -- state labels in requests that fit -------------------------------------------------
class SmallController:
    """Aborts a ReadPropertyMultiple whose reply would not fit its APDU."""

    def __init__(self, max_apdu, states):
        self.max_apdu, self.states = max_apdu, states
        self.requests = self.refused = 0

    def rpm(self, address, specs, timeout=4.0, device=None):
        self.requests += 1
        size, reply = 3, {}
        for obj_type, instance, props in specs:
            assert (obj_type, instance) not in reply, "one object twice in a request"
            size += 5 + 2
            values = {}
            for prop in props:
                pid, index = prop if isinstance(prop, tuple) else (prop, None)
                value = {77: f"Fan {instance} mode", 28: "Air handling unit", 85: 1,
                         111: [False] * 4, 74: self.states, 117: 95}.get(pid)
                if pid == 110:
                    value = f"State {instance}-{index}"
                size += 4 + (2 if index else 0) + (4 + len(value) if isinstance(value, str) else 3)
                values[pid if index is None else (pid, index)] = value
            reply[(obj_type, instance)] = {"properties": values}
        if size > self.max_apdu:
            self.refused += 1
            raise BacnetError("Request aborted by device (reason 4: "
                              "segmentation-not-supported)")
        return reply


@pytest.mark.parametrize("max_apdu, states, most", [(1476, 8, 28), (480, 8, 84), (480, 40, 324)])
def test_state_labels_are_asked_for_in_replies_that_fit(server, monkeypatch, max_apdu, states,
                                                        most):
    device = SmallController(max_apdu, states)
    monkeypatch.setattr(server, "link_rpm", device.rpm)
    monkeypatch.setattr(server, "link_read", None)
    for table in ("LEARNED_BATCH", "LEARNED_AT", "LEARNED_WIDTH", "RPM_STRIKES", "_GOOD_BATCH"):
        monkeypatch.setattr(server, table, {})
    for table in ("RPM_WORKS", "RPM_UNSUPPORTED", "MERGED_UNSUPPORTED"):
        monkeypatch.setattr(server, table, set())
    monkeypatch.setattr(server, "MAX_APDU", {KEY: max_apdu})
    points = [(19, i) for i in range(1, 121)]
    rows = server.read_metadata_batch(("127.0.0.1", 47999), 3, points, with_live=True)
    assert [r["state_text"] for r in rows] == [
        [f"State {i}-{n}" for n in range(1, states + 1)] for _t, i in points]
    print(f"\n{max_apdu}/{states}: {device.requests} requests, {device.refused} refused, "
          f"width {server.LEARNED_WIDTH}, sizes {server.LEARNED_BATCH}")
    assert device.refused == 0 and server.LEARNED_WIDTH == {}
    assert device.requests <= most


# -- CRCs by table -------------------------------------------------------------------------
def test_the_table_crcs_match_the_bitwise_ones():
    def modbus(data):
        crc = 0xFFFF
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
        return crc

    def data_link(data):
        crc = 0xFFFF
        for byte in data:
            crc = mstp._crc_data_step(byte, crc)
        return crc ^ 0xFFFF
    rng = random.Random(1)
    assert codec.crc16(b"123456789") == 0x4B37          # CRC-16/MODBUS check value
    for length in (0, 1, 2, 8, 255, 501):
        for _ in range(20):
            data = rng.randbytes(length)
            assert codec.crc16(data) == modbus(data)
            assert mstp.crc_data(data) == data_link(data)
