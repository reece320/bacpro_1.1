"""Modbus register data types: what a register block is shown as, and what
a write puts in the registers.

Independent evidence: pymodbus' own register conversion (16/32/64-bit
integers and IEEE-754 floats, both word orders) and byte vectors worked
out by hand for the byte-swapped orders, which pymodbus does not offer.
"""
from __future__ import annotations


def test_a_read_in_an_unknown_format_is_refused_before_anything_is_sent(api, mconnected):
    """A misspelt format ("f23", "U16") used to be decoded as a signed 32-bit
    word-swapped value: registers 1, 2 showed as 131073, a number the device
    never held.  The read is refused and nothing goes on the wire."""
    before = mconnected.requests
    for fmt in ("f23", "U16"):
        res = api.post("/api/modbus/read", json={
            "function": 3, "address": 0, "count": 2, "format": fmt})
        body = res.get_json()
        assert res.status_code == 400, (fmt, body)
        assert "format" in body["error"], body
    assert mconnected.requests == before, "nothing may be sent for a refused read"
