"""A saved point list is checked against the controller before it is trusted.

bacpro keeps each controller's point list on disk for a week and reused it
whenever the controller still had the same *number* of objects.  A controller
that had been reprogrammed with the same count kept its old names,
descriptions and state labels, and the write confirmation names the point
from that list: "Write 21 to Supply temperature" for a point that is now
something else.

Now a saved list is used only when the count and the Database_Revision both
match, is reported as "unchecked" until every name has been read again in
the background, and is corrected if anything differs.  A point can be checked
by itself before a write.
"""
import json
import os
import shutil
import time

import pytest


@pytest.fixture
def saved(server, bsim_factory):
    """A controller whose list was saved by an earlier session of bacpro."""
    shutil.rmtree(os.path.join(server._data_dir(), "devices"), ignore_errors=True)
    sim = bsim_factory()
    address = ("127.0.0.1", sim.port)
    server.load_device(address, 1001)
    server.CACHE.clear()                    # bacpro restarts
    yield sim, address
    shutil.rmtree(os.path.join(server._data_dir(), "devices"), ignore_errors=True)


def _point(sim, obj_type):
    return next(p for p in sim.devices[1001]["points"] if p["type"] == obj_type)


def _row(data, point):
    return next(o for o in data["objects"]
                if (o["type"], o["instance"]) == (point["type"], point["instance"]))


def _wait_checked(server, address, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        data = server.load_device(address, 1001)
        if data["stats"]["list_state"] == "checked":
            return data
        time.sleep(0.05)
    raise AssertionError(data["stats"])


def test_a_point_renamed_since_is_corrected(server, saved):
    sim, address = saved
    point = _point(sim, 2)
    point["name"] = "RENAMED-ON-SITE"
    first = server.load_device(address, 1001)
    assert first["stats"]["list_state"] == "unchecked", first["stats"]
    data = _wait_checked(server, address)
    assert _row(data, point)["name"] == "RENAMED-ON-SITE"
    assert _row(data, point)["present_value"] is not None, "its value was lost"
    assert data["stats"]["list_changes"] == 1, data["stats"]
    # ...and the next session starts from the corrected list.
    server.CACHE.clear()
    assert _row(server.load_device(address, 1001), point)["name"] == "RENAMED-ON-SITE"


def test_an_unchanged_list_becomes_checked_with_no_changes(server, saved):
    _sim, address = saved
    data = _wait_checked(server, address)
    assert data["stats"]["list_changes"] == 0


def test_a_new_database_revision_means_the_saved_list_is_not_used(server, saved):
    sim, address = saved
    point = _point(sim, 2)
    point["name"] = "RENAMED-ON-SITE"
    sim.devices[1001]["database_revision"] = 2
    data = server.load_device(address, 1001)
    assert _row(data, point)["name"] == "RENAMED-ON-SITE", "the old list was shown"
    assert data["stats"]["list_state"] == "checked"


def test_a_list_read_this_session_is_already_checked(server, bsim_factory):
    sim = bsim_factory()
    shutil.rmtree(os.path.join(server._data_dir(), "devices"), ignore_errors=True)
    data = server.load_device(("127.0.0.1", sim.port), 1001)
    assert data["stats"]["list_state"] == "checked"


def test_refresh_notices_that_the_controller_was_reprogrammed(server, saved):
    """Within one session the list was never read again, Refresh included."""
    sim, address = saved
    _wait_checked(server, address)
    point = _point(sim, 2)
    point["name"] = "RENAMED-WHILE-OPEN"
    sim.devices[1001]["database_revision"] = 7
    data = server.load_device(address, 1001, refresh=True)
    assert data["stats"]["list_state"] == "unchecked", data["stats"]
    data = _wait_checked(server, address)
    assert _row(data, point)["name"] == "RENAMED-WHILE-OPEN"


def test_a_list_saved_by_an_older_version_is_used_and_checked(server, saved):
    sim, address = saved
    path = server._device_cache_path(f"ip:{address}/1001")
    with open(path, encoding="utf-8") as fh:
        blob = json.load(fh)
    assert blob.pop("database_revision") == 1
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(blob, fh)
    assert server.load_device(address, 1001)["stats"]["list_state"] == "unchecked"
    _wait_checked(server, address)


def test_a_check_that_fails_leaves_the_list_unchecked(server, saved, monkeypatch):
    _sim, address = saved

    def silent(*_args, **_kwargs):
        raise server.DeviceSilent("x")
    monkeypatch.setattr(server, "_walk_device", silent)
    server.load_device(address, 1001)
    time.sleep(0.4)
    assert server.load_device(address, 1001)["stats"]["list_state"] == "unchecked"


def test_the_console_can_have_the_saved_list_before_the_values(server, saved, api):
    sim, address = saved
    before = sim.requests
    res = api.get(f"/api/device?address=127.0.0.1:{sim.port}&instance=1001&live=1&quick=1")
    data = res.get_json()
    assert res.status_code == 200, data
    assert sim.requests - before <= 1, "it waited for the values"
    assert data["stats"]["values_pending"] is True
    assert data["stats"]["alarms"] is None, "0 alarms would be a claim nobody has checked"
    assert len(data["objects"]) > 20
    data = api.get(f"/api/device?address=127.0.0.1:{sim.port}&instance=1001&live=1").get_json()
    assert data["stats"]["values_pending"] is False
    assert any(o["present_value"] is not None for o in data["objects"])


def test_quick_waits_for_the_values_when_nothing_is_saved(server, bsim_factory, api):
    shutil.rmtree(os.path.join(server._data_dir(), "devices"), ignore_errors=True)
    sim = bsim_factory()
    data = api.get(f"/api/device?address=127.0.0.1:{sim.port}&instance=1001"
                   "&live=1&quick=1").get_json()
    assert data["stats"]["values_pending"] is False
    assert any(o["present_value"] is not None for o in data["objects"])


def _check(api, sim, point):
    return api.post("/api/point/check", json={
        "address": f"127.0.0.1:{sim.port}", "device_instance": 1001,
        "object_type": point["type"], "instance": point["instance"]})


def test_one_point_can_be_checked_before_a_write(server, saved, api, monkeypatch):
    sim, address = saved
    monkeypatch.setattr(server, "_start_list_check", lambda *a, **k: None)
    point = _point(sim, 2)
    old = point["name"]
    server.load_device(address, 1001)
    body = _check(api, sim, point).get_json()
    assert body["changed"] is False and body["point"]["name"] == old, body
    point["name"] = "RENAMED-ON-SITE"
    body = _check(api, sim, point).get_json()
    assert body["changed"] is True, body
    assert body["point"]["name"] == "RENAMED-ON-SITE" and body["was"]["name"] == old
    assert _row(server.load_device(address, 1001), point)["name"] == "RENAMED-ON-SITE"


def test_changed_state_labels_count_as_a_change(server, saved, api, monkeypatch):
    sim, address = saved
    monkeypatch.setattr(server, "_start_list_check", lambda *a, **k: None)
    point = next(p for p in sim.devices[1001]["points"] if p.get("states"))
    server.load_device(address, 1001)
    point["states"] = list(reversed(point["states"]))
    body = _check(api, sim, point).get_json()
    assert body["changed"] is True, body
    assert body["point"]["state_text"] == point["states"]


def test_a_point_that_cannot_be_read_is_not_reported_as_checked(server, saved, api,
                                                                monkeypatch):
    sim, address = saved
    monkeypatch.setattr(server, "_start_list_check", lambda *a, **k: None)
    server.load_device(address, 1001)
    point = _point(sim, 2)
    sim.stop()
    res = _check(api, sim, point)
    assert res.status_code == 502, res.get_json()


def test_labels_the_controller_no_longer_has_are_a_change_not_an_error(server, saved, api,
                                                                       monkeypatch):
    sim, address = saved
    monkeypatch.setattr(server, "_start_list_check", lambda *a, **k: None)
    point = next(p for p in sim.devices[1001]["points"] if p.get("texts"))
    server.load_device(address, 1001)
    point["texts"] = None
    body = _check(api, sim, point).get_json()
    assert body.get("changed") is True, body
    assert not body["point"]["binary_text"]


def test_names_lost_on_the_way_do_not_replace_the_saved_ones(server, saved, monkeypatch):
    """A lost reply leaves bacpro's placeholder ("AV-101") as the name."""
    _sim, address = saved
    real = server.read_metadata_batch

    def lossy(*args, **kwargs):
        rows = real(*args, **kwargs)
        rows[3]["name"] = f"{rows[3]['short']}-{rows[3]['instance']}"
        return rows
    monkeypatch.setattr(server, "read_metadata_batch", lossy)
    names = sorted(o["name"] for o in server.load_device(address, 1001)["objects"])
    time.sleep(0.5)
    data = server.load_device(address, 1001)
    assert sorted(o["name"] for o in data["objects"]) == names
    assert data["stats"]["list_state"] == "unchecked"


def test_a_list_cleared_during_the_check_stays_cleared(server, saved, monkeypatch):
    """Clear cache, or a new object-type filter, while the check runs: its
    result was read under the old rules and must not come back."""
    import threading
    _sim, address = saved
    real, walking, go_on, done = server._walk_device, *(threading.Event() for _ in range(3))

    def slow(*args, **kwargs):
        walking.set()
        go_on.wait(5)
        try:
            return real(*args, **kwargs)
        finally:
            done.set()
    monkeypatch.setattr(server, "_walk_device", slow)
    server.load_device(address, 1001)
    assert walking.wait(5)
    server.CACHE.clear()
    go_on.set()
    assert done.wait(5)
    time.sleep(0.3)
    assert server.CACHE == {}
