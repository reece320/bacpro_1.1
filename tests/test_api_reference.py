"""README's API reference lists every route the server answers, with its method.

Brief, Phase 7: "document every API route".  A row may name sibling routes
with the shorthand used in the table: `/api/simulator/start` \\| `/stop`
means /api/simulator/stop too.  HEAD and OPTIONS are Flask's own.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _documented():
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        text = fh.read()
    section = text.split("### API reference", 1)[1].split("\n## ", 1)[0]
    found = set()
    for line in section.splitlines():
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line)]
        if len(cells) < 4 or not cells[2].startswith("`"):
            continue
        methods = re.findall(r"GET|POST|PUT|PATCH|DELETE", cells[1])
        parts = re.findall(r"`([^`]+)`", cells[2])
        paths = [parts[0]] + [parts[0].rsplit("/", 1)[0] + p for p in parts[1:]]
        for method in methods:
            for path in paths:
                found.add((method, path.split("?")[0]))
    return found


def _served(server):
    found = set()
    for rule in server.app.url_map.iter_rules():
        if rule.rule.startswith("/api/"):
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                found.add((method, rule.rule))
    return found


def test_every_route_is_documented(server):
    missing = sorted(_served(server) - _documented())
    assert not missing, missing


def test_every_documented_route_is_served_with_that_method(server):
    wrong = sorted(_documented() - _served(server))
    assert not wrong, wrong


def test_the_shorthand_is_read():
    assert ("POST", "/api/simulator/stop") in _documented()
