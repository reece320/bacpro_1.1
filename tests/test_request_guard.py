"""The request guard: only the local console may drive bacpro.

Ported from claude/safety-review-v1.9 (b9fd19a) and
claude/vigilant-pasteur-20dy6u (da67320, test_security.py).
"""
import pytest


LAN = {"REMOTE_ADDR": "10.20.30.40"}


@pytest.mark.parametrize("method, path", [
    ("post", "/api/write"), ("get", "/api/status"), ("get", "/"),
    ("post", "/api/scan/start")])
def test_site_lan_peer_spoofing_host_localhost_is_refused(api, method, path):
    """The Host header is the client's choice; the peer address is not."""
    res = getattr(api, method)(path, headers={"Host": "localhost:5001"},
                               environ_base=LAN, json={} if method == "post" else None)
    assert res.status_code == 403, (path, res.status_code)


@pytest.mark.parametrize("peer", ["127.0.0.1", "127.5.6.7", "::1", "::ffff:127.0.0.1"])
def test_loopback_peers_pass(api, peer):
    res = api.get("/api/status", headers={"Host": "127.0.0.1:5001"},
                  environ_base={"REMOTE_ADDR": peer})
    assert res.status_code == 200, (peer, res.status_code)
