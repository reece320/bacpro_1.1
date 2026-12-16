"""A Device ID filter is refused, naming the part, when any part of it
cannot be used (friendly-bohr 6741c55 test_api.py
test_device_id_filter_is_validated).

parse_instance_ranges skips what it cannot read and clamps what is out of
range.  For a scan that was wrong: "1001,abc" scanned 1001 alone,
"99999999" scanned device 4194302 and "-5" scanned device 0, each without a
word.  4194303 is refused too: bacnet-stack src/bacnet/bacdef.h:153-156
defines it (0x3FFFFF) as the largest instance number and "also used as a
device instance number wildcard address", so it is not one device's ID
(clause not verified).

The accepted filters are scanned at a loopback address nothing listens on,
so no Who-Is is broadcast.
"""
from __future__ import annotations

import time
import urllib.parse

import pytest

from conftest import free_port

REFUSED = ("abc", "1001,abc", "99999999", "-5", "5-", "4194303")
ACCEPTED = ("1001", "1001-1050", "1001, 2000..2010", "0", "4194302", "1001-99999999")


@pytest.mark.parametrize("raw", REFUSED)
def test_scan_start_refuses_and_names_the_part(api, raw):
    res = api.post("/api/scan/start", json={"transport": "ip", "instances": raw,
                                            "targets": f"127.0.0.1:{free_port()}"})
    body = res.get_json() or {}
    assert res.status_code == 400, body
    assert raw.split(",")[-1] in body.get("error", ""), body


@pytest.mark.parametrize("raw", REFUSED)
def test_discover_refuses(api, raw):
    query = urllib.parse.urlencode({"transport": "ip", "instances": raw,
                                    "targets": f"127.0.0.1:{free_port()}", "timeout": 1})
    res = api.get(f"/api/discover?{query}")
    body = res.get_json() or {}
    assert res.status_code == 400, body
    assert raw.split(",")[-1] in body.get("error", ""), body


@pytest.mark.parametrize("raw", ACCEPTED)
def test_valid_filters_are_scanned(api, raw):
    res = api.post("/api/scan/start", json={"transport": "ip", "timeout": 1, "instances": raw,
                                            "targets": f"127.0.0.1:{free_port()}"})
    assert res.status_code == 200, res.get_json()
    job = res.get_json()["id"]
    deadline = time.time() + 15
    while time.time() < deadline:
        state = api.get(f"/api/scan/status?id={job}").get_json() or {}
        if state.get("done") or state.get("state") in ("done", "cancelled", "error"):
            break
        time.sleep(0.2)
    else:
        pytest.fail("scan did not finish")
