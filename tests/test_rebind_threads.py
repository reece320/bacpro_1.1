"""A re-bind does not leave its old reader threads behind.

Every socket has a reader thread.  An adapter switch closes the sockets and
opens new ones with new readers, but a reader whose socket had been closed
caught the OSError, slept 20 ms and tried the same closed socket again, for
the life of the process: each switch leaked one thread per socket, each one
waking 50 times a second, and the switch itself waited a full second for
every one of them to give up.
"""
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402,F401


def _readers():
    return [t for t in threading.enumerate() if "_recv_loop" in t.name and t.is_alive()]


def _adapter_ip(server):
    for adapter in server.netinfo.list_adapters():
        if adapter.get("ip") and not adapter.get("loopback"):
            return adapter["ip"]
    return None


def test_an_adapter_switch_does_not_leak_reader_threads(server):
    client = server.ip_client
    other = _adapter_ip(server)
    if other is None:
        testenv.pytest_skip("this machine has no non-loopback IPv4 adapter")
    client.set_local_ip("")
    started = time.time()
    for _ in range(3):
        client.set_local_ip(other)
        client.set_local_ip("")
    took = time.time() - started
    deadline = time.time() + 2.0
    while len(_readers()) > len(client.socks) and time.time() < deadline:
        time.sleep(0.05)
    readers = _readers()
    assert len(readers) == len(client.socks), (
        f"{len(readers)} reader threads for {len(client.socks)} sockets")
    # Six switches: each waits only for its own readers to leave recvfrom().
    assert took < 3.0, f"six adapter switches took {took:.1f} s"
