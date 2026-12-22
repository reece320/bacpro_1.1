"""Phase 5 item 7: what the binary-text pass of the point walk costs.

The walk reads Active_Text and Inactive_Text for binary objects in a pass of
its own, so the table and the CSV can name a state in the controller's words.
The texts are a nicety, so the pass must never cost the walk anything it had:

* a controller without ReadPropertyMultiple is not sent it (that would be
  two ReadProperty requests per binary point on every walk);
* a pass that fails leaves names and values as they were;
* a walk with no binary objects sends no extra request;
* the texts never land in State_Text, which drives multi-state writes.
"""
import pytest


@pytest.fixture
def walk(server, monkeypatch):
    """read_metadata_batch with the network replaced by a recorder."""
    calls = []

    def fake_parallel(address, groups, key, device=None, probe=True):
        props = {p for g in groups for _, _, ps in g for p in ps}
        calls.append(props)
        if server.ACTIVE_TEXT in props:
            fake_parallel.groups.append(len(groups))
            if fake_parallel.fail:
                raise server.DeviceSilent(key)
            return {(t, i): {server.ACTIVE_TEXT: "Occupied", server.INACTIVE_TEXT: "Unoccupied"}
                    for g in groups for t, i, _ in g}
        return {(t, i): {server.PROPERTIES["object-name"]: f"P{t}-{i}",
                         server.PROPERTIES["present-value"]: 1}
                for g in groups for t, i, _ in g}
    fake_parallel.fail = False
    fake_parallel.groups = []

    monkeypatch.setattr(server, "_parallel_read_many", fake_parallel)
    monkeypatch.setattr(server, "read_many", lambda *a, **k: {})
    monkeypatch.setattr(server, "_apdu_batch_size", lambda *a, **k: 30)
    monkeypatch.setattr(server, "RPM_UNSUPPORTED", set())
    monkeypatch.setattr(server, "BINARY_TEXT", {})

    def run(ids, address="127.0.0.1:47999"):
        calls.clear()
        rows = server.read_metadata_batch(address, 7, ids, with_live=True)
        return {(r["type"], r["instance"]): r for r in rows}
    run.calls = calls
    run.fake = fake_parallel
    return run


def _text_requests(server, calls):
    return [c for c in calls if server.ACTIVE_TEXT in c]


def test_a_binary_point_carries_the_devices_texts(walk, server):
    rows = walk([(3, 1), (0, 1)])
    assert rows[(3, 1)]["binary_text"] == {"active": "Occupied", "inactive": "Unoccupied"}
    assert rows[(3, 1)]["present_value_display"] == "On (Occupied)"
    assert rows[(0, 1)]["binary_text"] is None
    assert not rows[(3, 1)]["state_text"]
    # The drawer's cache is filled, so opening the point asks nothing more.
    key = server._dev_key("127.0.0.1:47999", 7)
    assert server.BINARY_TEXT[(key, 3, 1)] == {"active_text": "Occupied",
                                              "inactive_text": "Unoccupied"}


def test_no_extra_request_without_binary_objects(walk, server):
    walk([(0, 1), (13, 1)])
    assert _text_requests(server, walk.calls) == []


def test_a_controller_without_rpm_is_not_sent_the_pass(walk, server):
    key = server._dev_key("127.0.0.1:47999", 7)
    server.RPM_UNSUPPORTED.add(key)
    rows = walk([(3, 1), (4, 2)])
    assert _text_requests(server, walk.calls) == []
    assert rows[(3, 1)]["present_value_display"] == "On"


def test_a_failed_pass_leaves_the_walk_as_it_was(walk, server):
    walk.fake.fail = True
    rows = walk([(3, 1), (0, 1)])
    assert rows[(3, 1)]["name"] == "P3-1"
    assert rows[(3, 1)]["present_value_display"] == "On"
    assert rows[(3, 1)]["binary_text"] is None


def test_one_request_per_batch_of_binary_points(walk, server):
    walk([(3, i) for i in range(1, 61)] + [(0, 1)])
    texts = _text_requests(server, walk.calls)
    assert len(texts) == 1
    # 60 binary points at 30 a request: two requests, asking only for the
    # two texts, nothing the walk already read.
    assert walk.fake.groups == [2]
    assert texts[0] == {server.ACTIVE_TEXT, server.INACTIVE_TEXT}


def test_a_text_that_only_repeats_the_word_is_not_doubled(server):
    assert server.format_value(1, 5, None, {"active": "ON"}) == "On"
    assert server.format_value(0, 5, None, {"inactive": "Inactive"}) == "Off"
    assert server.format_value(0, 5, None, {"active": "Open", "inactive": "Closed"}) == "Off (Closed)"
    assert server.format_value(1, 5, None, None) == "On"
    # Never applied to a multi-state value.
    assert server.format_value(1, 19, ["Auto"], {"active": "x"}) == "Auto"


def test_the_live_poll_keeps_the_devices_words(walk, server):
    """The poll rebuilds each row's display every few seconds: a binary
    point must not fall back to a bare On/Off after the first poll."""
    row = {"type": 5, "instance": 1, "name": "Occupancy", "state_text": None,
           "binary_text": {"active": "Occupied", "inactive": "Unoccupied"},
           "present_value": 1, "status_flags": [0, 0, 0, 0]}
    out = server.read_live_batch("127.0.0.1:47999", [row], device=7)
    assert out[0]["present_value"] == 1
    assert out[0]["present_value_display"] == "On (Occupied)"
