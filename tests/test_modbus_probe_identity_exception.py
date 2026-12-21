"""A Modbus TCP sweep does not take an exception reply to Read Device
Identification (FC 43) as a unit being there.

Many gateways answer FC 43 themselves, for every unit id, with exception 01
(illegal function) instead of forwarding it; taking that as presence would
list all 247 unit ids.  A data probe answered with data or an exception does
count.  The branch in probe_unit that looked like it handled an FC 43
exception never ran (the parser refuses an exception PDU before it), so it
was removed; this test pins the behaviour it did not change.

The slave here is a few lines of socket code answering frames written out
byte by byte, not bacpro's slave.
"""
import socket
import struct
import threading

import pytest

from modbus.master import ModbusMaster, TcpTransport


class StubSlave:
    """Unit 5 answers FC 43 with exception 01 and nothing else.  Unit 7
    answers FC 3 with one register and FC 43 with exception 01."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.stopping = False
        self.threads = []
        self.accepter = threading.Thread(target=self._accept, daemon=True)
        self.accepter.start()

    def _accept(self):
        while not self.stopping:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            t = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            t.start()
            self.threads.append(t)

    @staticmethod
    def _reply(unit, pdu):
        function = pdu[0]
        if function == 0x2B:
            return bytes([0xAB, 0x01])
        if function == 0x03 and unit == 7:
            return bytes([0x03, 0x02, 0x00, 0x2A])
        return None

    def _serve(self, conn):
        conn.settimeout(5)
        buf = b""
        try:
            while not self.stopping:
                chunk = conn.recv(1024)
                if not chunk:
                    return
                buf += chunk
                while len(buf) >= 7:
                    txn, proto, length, unit = struct.unpack(">HHHB", buf[:7])
                    if len(buf) < 6 + length:
                        break
                    pdu, buf = buf[7:6 + length], buf[6 + length:]
                    reply = self._reply(unit, pdu)
                    if reply is not None:
                        conn.sendall(struct.pack(">HHHB", txn, 0, len(reply) + 1, unit) + reply)
        except OSError:
            return
        finally:
            conn.close()

    def stop(self):
        self.stopping = True
        self.sock.close()
        self.accepter.join(2)
        for t in self.threads:
            t.join(2)


@pytest.fixture
def master():
    slave = StubSlave()
    m = ModbusMaster(TcpTransport("127.0.0.1", slave.port, timeout=0.5), unit=1)
    yield m
    m.close()
    slave.stop()


def test_an_fc43_exception_alone_is_not_presence(master):
    result = master.probe_unit(5, timeout=0.3)
    assert result["online"] is False, result
    assert result["status"] == "absent", result


def test_a_unit_that_answers_data_is_present_without_a_name(master):
    result = master.probe_unit(7, timeout=0.3)
    assert result["online"] is True, result
    assert result["status"] == "online" and result["response"] == "data", result
    assert result["identification"] is None, result
