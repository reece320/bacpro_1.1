"""A BBMD-relayed request leaves from the adapter that reaches the BBMD.

For a device relayed by a BBMD (Forwarded-NPDU, "via" route) the first rung
goes to the BBMD.  The send plan chose that rung's source socket for the
*device's* address instead, so on a multi-homed PC the request could leave
through the adapter that leads to the device's subnet rather than the one
that reaches the BBMD.  Windows makes it visible: a socket bound to a LAN
address cannot send to a loopback BBMD at all, and test_routing's
BBMD-relayed read timed out there (found by the Windows CI job; it passed on
main before the routed-socket port, 6677ec6).
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bacnet.client as bc  # noqa: E402
import test_routing  # noqa: E402  (its FakeBbmd: a BBMD relaying device 2002)


def test_bbmd_rung_uses_the_socket_for_the_bbmd():
    bbmd = test_routing.FakeBbmd()
    client = bc.BacnetClient(port=0, timeout=1.0, demo_target=False)
    try:
        client.who_is(targets=[("127.0.0.1", bbmd.port)], timeout=1.0)
        iam = next(i for i in client.iams() if i["device_instance"] == 2002)
        assert iam["address"] == "10.9.9.9" and iam["via"] == ("127.0.0.1", bbmd.port)
        plan, _ = client._send_plan((iam["address"], iam["port"]))
        sock, dest, kwargs = plan[0]
        assert dest == ("127.0.0.1", bbmd.port) and kwargs.get("dnet") == 88
        loop = next(e["sock"] for e in client.socks if e.get("loopback"))
        assert sock is loop, "the BBMD rung must leave from the socket that reaches the BBMD"
        # Every rung addressed to the BBMD uses that socket.
        for sock, dest, _ in plan:
            if dest == ("127.0.0.1", bbmd.port):
                assert sock is loop
    finally:
        client.close()
        bbmd.close()
