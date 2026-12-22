"""/api/modbus/detect refuses bad input before any port is opened.

The line finder transmits on an idle RS-485 line, so what it is told to
look for is checked first and never silently trimmed: a unit the operator
typed and bacpro quietly dropped would come back as "no answer".
"""
from __future__ import annotations

import pytest

from modbus import linefind


@pytest.fixture
def no_port(monkeypatch):
    calls = []

    def refuse(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("the line finder ran on bad input")

    monkeypatch.setattr(linefind, "find_line_settings", refuse)
    return calls


@pytest.mark.parametrize("units,needle", [
    ("0", "broadcast"),
    ("248", "1-247"),
    ("300", "1-247"),
    ("abc", "whole number"),
    ("1-20", "at most 10"),
    ("9-3", "backwards"),
    ("1,2,3,4,5,6,7,8,9,10,11", "at most 10"),
    ("", "unit id"),
])
def test_bad_unit_lists_are_refused(api, no_port, units, needle):
    res = api.post("/api/modbus/detect", json={"serial_port": "/dev/ttyX", "units": units})
    assert res.status_code == 400, res.get_json()
    assert needle in res.get_json()["error"]
    assert no_port == []


@pytest.mark.parametrize("body,needle", [
    ({"timeout": "soon"}, "seconds"),
    ({"timeout": 9}, "0.05-2"),
    ({"direction": "sideways"}, "direction"),
])
def test_bad_settings_are_refused(api, no_port, body, needle):
    res = api.post("/api/modbus/detect", json={"serial_port": "/dev/ttyX", "units": "1", **body})
    assert res.status_code == 400 and needle in res.get_json()["error"], res.get_json()
    assert no_port == []


def test_good_input_reaches_the_line_finder(api, monkeypatch):
    seen = {}

    def fake(port, **kwargs):
        seen.update(port=port, **kwargs)
        return {"found": False, "message": "The line is silent."}

    monkeypatch.setattr(linefind, "find_line_settings", fake)
    res = api.post("/api/modbus/detect", json={"serial_port": "/dev/ttyX",
                                               "units": "1, 5-7", "timeout": 0.3,
                                               "direction": "rts"})
    assert res.status_code == 200, res.get_json()
    assert seen["port"] == "/dev/ttyX" and seen["units"] == [1, 5, 6, 7]
    assert seen["timeout"] == 0.3 and seen["direction"] == "rts"


def test_port_is_required(api, no_port):
    res = api.post("/api/modbus/detect", json={"units": "1"})
    assert res.status_code == 400
