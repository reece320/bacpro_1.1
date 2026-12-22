"""The API takes the same shortest BBMD registration time as Settings.

POST /api/bbmd/register accepted a Time-to-Live from 1 s.  Renewals are at
least 10 s apart, so a registration that short lapses between them and the
BBMD stops forwarding broadcasts: controllers vanish from a scan.
"""
import pytest

import settings


@pytest.fixture
def registered(server, monkeypatch):
    calls = []

    def start(target, ttl):
        calls.append(ttl)
        return {"ok": True}
    monkeypatch.setattr(server.ip_client, "start_foreign_registration", start)
    return calls


@pytest.mark.parametrize("ttl", [1, 9, settings.MIN_TTL - 1])
def test_a_ttl_that_would_lapse_is_refused_and_nothing_is_sent(api, registered, ttl):
    res = api.post("/api/bbmd/register", json={"bbmd": "127.0.0.1:47809", "ttl": ttl})
    assert res.status_code == 400, res.get_json()
    assert str(settings.MIN_TTL) in res.get_json()["error"]
    assert registered == []


def test_the_shortest_allowed_ttl_registers(api, registered):
    res = api.post("/api/bbmd/register",
                   json={"bbmd": "127.0.0.1:47809", "ttl": settings.MIN_TTL})
    assert res.status_code == 200, res.get_json()
    assert registered == [settings.MIN_TTL]
