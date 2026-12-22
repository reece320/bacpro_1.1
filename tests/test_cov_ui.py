"""Change-of-value updates in the console, from a bacpypes3 controller.

The refresh interval is set to 60 s, so what the screen shows within seconds
came from the controller's own report (test_cov.py has the rules).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import testenv  # noqa: E402

testenv.pytest_importorskip("bacpypes3")

from b3stack import B3Stack  # noqa: E402
from test_cov import INST, _objects, _subscriptions, _until  # noqa: E402

CHECKS = [
    "off by default: the controller is not asked",
    "the open controller is still open after saving settings",
    "the status bar says changes are reported",
    "a change shows without waiting for a poll",
    "the open point follows too",
    "the points on screen are subscribed",
    "switched off, the console stops asking",
    "switched off, no subscription is left",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import start_guarded_app, stop_guarded_app
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    stack = B3Stack(_objects, INST).start()
    data = tempfile.mkdtemp(prefix="bacpro-cov-ui-")
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        req = urllib.request.Request(base + "/api/settings", method="POST",
                                     data=json.dumps({"poll_ms": 60000}).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
        node = subprocess.Popen(["node", os.path.join(ROOT, "tests/e2e/cov.js"), base,
                                 f"127.0.0.1:{stack.port}", str(INST)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", cwd=ROOT)
        rows, rest = {}, []
        for line in node.stdout:
            word = line.strip()
            if word == "READY":
                stack.set_attr("analog-value,1", "presentValue", 88.0)
            elif word == "AGAIN":
                stack.set_attr("analog-value,1", "presentValue", 99.0)
            elif word == "COUNT":
                subs = _until(lambda: len(_subscriptions(stack)) == 5 and _subscriptions(stack))
                rows["the points on screen are subscribed"] = {
                    "ok": bool(subs), "detail": str(_subscriptions(stack))}
                node.stdin.write("COUNTED\n")
                node.stdin.flush()
            elif word.startswith("{"):
                row = json.loads(word)
                rows[row["id"]] = row
            else:
                rest.append(line)
        node.wait(timeout=30)
        end = time.time() + 20
        while _subscriptions(stack) and time.time() < end:
            time.sleep(0.2)
        left = _subscriptions(stack)
        rows["switched off, no subscription is left"] = {"ok": not left, "detail": str(left)}
        if len(rows) < 3:
            pytest.fail("cov.js produced no results:\n" + "".join(rest)[-3000:])
        yield rows
    finally:
        stop_guarded_app(proc, log)
        stack.stop()


@pytest.mark.parametrize("name", CHECKS)
def test_cov_ui(results, name):
    assert name in results, results.get("script completed", list(results))
    assert results[name]["ok"], results[name]["detail"]
