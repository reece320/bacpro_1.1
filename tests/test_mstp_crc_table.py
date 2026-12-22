"""The MS/TP header CRC table is the step function, not a second opinion.

bacnet/mstp.py computes the 8-bit header CRC through a lookup table built
from _crc_header_step (Annex G.1 as the code states it; clause not
verified).  The standard vectors in tests/test_mstp_conformance.py and the
bacnet-stack interop tests check the step function itself.  This test
checks the table against every (CRC, octet) pair, so a smaller table
cannot give a different answer anywhere, and that the table stays small:
building a 256 x 256 table took about 30 ms of every start.
"""
from __future__ import annotations

from bacnet import mstp


def _lookup(table, crc, octet):
    # A 256 x 256 table is indexed [crc][octet]; a flat one by crc ^ octet.
    row = table[crc]
    return row[octet] if isinstance(row, list) else table[crc ^ octet]


def test_the_table_gives_the_step_for_every_crc_and_octet():
    table = mstp._HEADER_TABLE
    for crc in range(256):
        for octet in range(256):
            expect = mstp._crc_header_step(octet, crc)
            got = _lookup(table, crc, octet)
            assert got == expect, (crc, octet, got, expect)


def test_crc_header_walks_the_steps():
    for header in (bytes([0x00, 0x10, 0x05, 0x00, 0x00]), bytes(range(5)),
                   bytes([0xFF] * 5), bytes([0x06, 0x7F, 0x00, 0x01, 0xF5])):
        crc = 0xFF
        for octet in header:
            crc = mstp._crc_header_step(octet, crc)
        assert mstp.crc_header(header) == crc ^ 0xFF, header.hex()


def test_the_table_has_one_entry_per_octet():
    assert len(mstp._HEADER_TABLE) == 256
    assert all(isinstance(v, int) for v in mstp._HEADER_TABLE)
