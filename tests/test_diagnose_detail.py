"""/api/diagnose describes a working controller as working (friendly-bohr
248c89b test_api.py "a healthy controller is not described as
unreachable").

The route set "detail" to the unreachable explanation on every reply, also
when a route answered.  The console shows it only when nothing answered,
but /api/diagnose is a documented API: a script or a saved report read
"answered Who-Is but not any read" for a controller that just answered.
"""
from __future__ import annotations


def test_a_healthy_controller_has_no_unreachable_detail(api, bsim):
    res = api.get(f"/api/diagnose?address=127.0.0.1:{bsim.port}&instance=1001")
    report = res.get_json()
    assert res.status_code == 200, report
    assert report.get("working"), report
    assert any(r.get("outcome") == "ok" for r in report.get("results", [])), report
    assert report.get("detail") is None, report.get("detail")


def test_a_silent_address_still_explains_itself(api):
    from conftest import free_port
    res = api.get(f"/api/diagnose?address=127.0.0.1:{free_port()}&instance=4242")
    report = res.get_json()
    assert res.status_code == 200, report
    assert report.get("working") is None, report
    assert report.get("detail"), report
