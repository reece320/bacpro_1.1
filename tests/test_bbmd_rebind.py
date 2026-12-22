"""A socket change while registered with a BBMD moves the registration too.

BVLC requests leave from a per-adapter sender on an ephemeral port, and that
port is the address the BBMD writes into its Foreign Device Table and sends
forwarded broadcasts to.  Switching adapters closes every socket and opens new
ones, so the entry pointed at a closed port until the next renewal, half a
TTL later: broadcasts from the BBMD's subnet were lost for up to two and a half
minutes at the default TTL.  Now the old entry is deleted and bacpro
registers again from the new socket at once.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402,F401


def _adapter_ip(server):
    for adapter in server.netinfo.list_adapters():
        if adapter.get("ip") and not adapter.get("loopback"):
            return adapter["ip"]
    return None


def test_an_adapter_switch_moves_the_foreign_device_entry(server, bsim):
    client = server.ip_client
    bbmd = ("127.0.0.1", bsim.port)
    other = _adapter_ip(server)
    if other is None:
        testenv.pytest_skip("this machine has no non-loopback IPv4 adapter")
    result = client.start_foreign_registration(bbmd, ttl=300)
    try:
        assert result["ok"], result
        before = client._own_address_towards(bbmd)
        assert [(e["address"], e["port"]) for e in bsim.fdt_entries()] == [before]
        client.set_local_ip(other)
        after = client._own_address_towards(bbmd)
        assert after != before, "the sender kept its port; the test proves nothing"
        assert [(e["address"], e["port"]) for e in bsim.fdt_entries()] == [after]
        assert client.foreign_status()["bbmd"] == f"127.0.0.1:{bsim.port}"
        client.set_local_ip("")
        back = client._own_address_towards(bbmd)
        assert [(e["address"], e["port"]) for e in bsim.fdt_entries()] == [back]
    finally:
        client.stop_foreign_registration()
        client.set_local_ip("")
    assert bsim.fdt_entries() == []
