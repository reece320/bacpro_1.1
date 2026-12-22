"""A JSON body that is not an object is refused with 400, never a 500.

Most handlers read ``request.get_json(silent=True) or {}`` and then call
``body.get(...)``: a list, string or number crashed them with a 500 and a
traceback in the log (POST /api/settings with ``[1, 2]``, for one), and a
handler that never reads its body went ahead and acted on the request.
One check in front of every /api/ route now refuses such a body, and does
nothing else.  The check parses without caching, so it does not change
which content types a handler accepts.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _post_routes(server):
    rules = []
    for rule in server.app.url_map.iter_rules():
        if (rule.rule.startswith("/api/") and "POST" in (rule.methods or ())
                and not rule.arguments):
            rules.append(rule.rule)
    return sorted(set(rules))


@pytest.mark.parametrize("body", [[1, 2], "text", 5, True])
def test_every_post_route_refuses_a_body_that_is_not_an_object(server, api, body):
    before = dict(server.settings.snapshot())
    crashed, accepted, other = [], [], []
    for route in _post_routes(server):
        res = api.post(route, json=body)
        if res.status_code >= 500:
            crashed.append((route, res.status_code))
        elif res.status_code != 400:
            accepted.append((route, res.status_code))
        elif "json object" not in (res.get_json() or {}).get("error", "").lower():
            other.append(route)
    assert not crashed and not accepted, {"crashed": crashed, "accepted": accepted}
    assert not other, other
    assert dict(server.settings.snapshot()) == before


def test_a_text_body_holding_a_list_is_refused_too(server, api):
    res = api.post("/api/bbmd/register", data="[1, 2]", content_type="text/plain")
    assert res.status_code == 400, res.get_json()


def test_an_object_body_still_reaches_the_handler(server, api):
    """The check must leave the body readable: a field sent is a field saved."""
    keep = server.settings.snapshot()["poll_ms"]
    changed = 5000 if keep != 5000 else 6000
    try:
        res = api.post("/api/settings", json={"poll_ms": changed})
        assert res.status_code == 200, res.get_json()
        assert server.settings.snapshot()["poll_ms"] == changed
        res = api.post("/api/modbus/write", json={"kind": "register", "address": 70000,
                                                  "value": 1})
        assert res.status_code in (400, 409), res.get_json()   # read and refused
        res = api.post("/api/bbmd/register", data='{"bbmd": ""}', content_type="text/plain")
        assert res.status_code == 400 and "required" in res.get_json()["error"], res.get_json()
    finally:
        api.post("/api/settings", json={"poll_ms": keep})
