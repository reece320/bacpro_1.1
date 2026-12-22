"""A BVLC reply only answers the request it belongs to.

Any queued frame of the right kind was taken, whoever sent it: a late OK from
one BBMD could report a registration with another, dead one as successful.
"""
import socket
import threading

import pytest

from bacnet.client import BacnetClient, BacnetTimeout

RESULT = 0x00


class Bbmd:
    """Answers each BVLC request with the frames it is given."""

    def __init__(self, *codes):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.address = self.sock.getsockname()
        self.codes, self.peer, self.seen = codes, None, 0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                _data, self.peer = self.sock.recvfrom(2048)
            except OSError:
                return
            self.seen += 1
            for code in self.codes:
                self.result(code)

    def result(self, code):
        self.sock.sendto(bytes([0x81, RESULT, 0, 6]) + code.to_bytes(2, "big"), self.peer)

    def close(self):
        self.sock.close()


@pytest.fixture
def client():
    client = BacnetClient(port=0, demo_target=False)
    yield client
    client.close()


def test_a_reply_from_another_bbmd_is_not_an_answer(client):
    live, dead = Bbmd(0), Bbmd()
    assert client.register_foreign_device(live.address)["ok"]
    timer = threading.Timer(0.2, live.result, (0,))     # live's late second answer
    timer.start()
    with pytest.raises(BacnetTimeout):
        client.register_foreign_device(dead.address, timeout=0.7)
    timer.join()
    live.close(), dead.close()


def test_a_leftover_reply_does_not_answer_the_next_request(client):
    bbmd = Bbmd(0, 0)                                   # answers twice
    assert client.register_foreign_device(bbmd.address)["ok"]
    for _ in range(50):
        if not client._bvlc_inbox.empty():
            break
        threading.Event().wait(0.02)
    assert not client._bvlc_inbox.empty()
    bbmd.codes = (0x0030,)                              # now it refuses
    assert not client.register_foreign_device(bbmd.address)["ok"]
    bbmd.close()


def test_a_refused_broadcast_does_not_fail_a_registration(client):
    bbmd = Bbmd(0x0060, 0)     # Distribute-Broadcast NAK, then the registration's OK
    assert client.register_foreign_device(bbmd.address)["ok"]
    bbmd.close()


def test_a_refusal_is_not_called_a_length_error():
    """bacpro said "incorrect length" for every BVLC NAK, for example when the
    foreign device entry to delete was not in the table."""
    from bacnet.client import BVLC_RESULT_CODES

    refusals = {code: text for code, text in BVLC_RESULT_CODES.items() if code}
    assert set(refusals) == {0x10, 0x20, 0x30, 0x40, 0x50, 0x60}
    assert all("refused" in text and "length" not in text for text in refusals.values())
