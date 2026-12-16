"""API routes the UI never calls still do what they say (vigilant
test_points.test_documented_endpoints, da67320).

GET /api/discover, POST /api/read, GET /api/mstp/status and the BBMD
foreign-device routes are for scripts and support work.  Nothing in the
browser exercises them, so a regression would go unseen.  Loopback only:
the targets are bacpro's simulator, unicast.
"""


def test_documented_endpoints(server, api, bsim):
    target = f"127.0.0.1:{bsim.port}"
    server.ip_client.demo_target = False

    res = api.get(f"/api/discover?targets={target}&timeout=1")
    devices = (res.get_json() or {}).get("devices", [])
    ids = sorted(d["instance"] for d in devices)
    assert res.status_code == 200 and {1001, 2002, 3003} <= set(ids), (res.status_code, ids)
    named = {d["instance"]: d["name"] for d in devices}
    assert named.get(1001) == "AHU-1", named

    res = api.post("/api/read", json={"address": target, "object_type": 8,
                                      "instance": 1001, "property": 77,
                                      "device_instance": 1001})
    assert res.status_code == 200 and res.get_json().get("value") == "AHU-1", res.get_json()
    bad = api.post("/api/read", json={"address": target})
    assert bad.status_code == 400, bad.status_code

    res = api.get("/api/mstp/status")
    assert res.status_code == 200 and res.get_json().get("connected") is False, res.get_json()

    reg = api.post("/api/bbmd/register", json={"bbmd": target, "ttl": 60})
    assert reg.status_code == 200, reg.get_json()
    try:
        fdt = api.get(f"/api/bbmd/fdt?bbmd={target}").get_json()
        entries = fdt.get("entries") or fdt.get("fdt") or []
        assert len(entries) >= 1, fdt
        entry = entries[0]
        res = api.post("/api/bbmd/delete", json={"bbmd": target, "address": entry["address"],
                                                 "port": entry["port"]})
        assert res.status_code == 200 and res.get_json().get("ok"), res.get_json()
        after = api.get(f"/api/bbmd/fdt?bbmd={target}").get_json()
        left = [e for e in (after.get("entries") or after.get("fdt") or [])
                if e["port"] == entry["port"] and e["address"] == entry["address"]]
        assert not left, after
    finally:
        api.post("/api/bbmd/unregister")
