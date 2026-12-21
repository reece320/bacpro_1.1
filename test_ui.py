"""Console validator tests: the Device IP hint must agree with the server.

describeTargets() in static/app.js and the parser in server.py are two copies
of one rule.  When they drift, the operator reads "Asks only this address"
and then gets a 400 -- or, worse, a hint promising a directed scan that the
server turns into a broadcast of the whole site.  This runs the browser
function under Node and compares its verdict with the server's for the same
input.

Run:  PYTHONPATH=. python3 test_ui.py      (needs node; without it the run is a
      reported skip, or a failure under BACPRO_REQUIRE_ORACLES=1)
"""
import testenv  # first: a private data folder for this run
import json
import os
import shutil
import subprocess

import server as S

PASS = 0
FAIL = 0
HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL_BROADCASTS = ["192.168.1.127"]        # a local /25, for the non-.255 case

CASES = [
    "", "192.168.1.10", "192.168.1.10:47809", "192.168.1.10-20",
    "192.168.1.20-192.168.1.10", "192.168.1.0/24", "10.0.0.0/23",
    "10.0.0.250-10.0.1.5", "10.0.0.0/8", "0.0.0.0/0", "10.0.5.255",
    "255.255.255.255", "192.168.1.127", "192.168.1.100", "10.0.0.5, 10.0.5.255",
    "10.0.0.1\t10.0.0.2", "10.0.0.1 - 10.0.0.5", "10.0.0.1;10.0.0.2",
    # refused by both
    "10.0.0.300", "abc", "010.0.0.1", "10.0.0.1-10.0.0.5-10.0.0.9", "10.0.0.1:0",
    "10.0.0.1:65536", "10.0.0.0/24:47809", "10.0.0.0/33", "::1", "fe80::/64",
    "10.0.0.1:47809-10.0.0.5", "10.0.0.1-", "10.0.0.1, nope",
]


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


def console_verdicts(cases):
    """Run describeTargets() from static/app.js under Node for every case."""
    with open(os.path.join(HERE, "static", "app.js"), encoding="utf-8") as fh:
        source = fh.read()
    start = source.index("  const MAX_TARGET_HOSTS = 1024;")
    end = source.index("  /* The customiser can hide the Device IP field.")
    script = (f"const state = {{ broadcasts: {json.dumps(LOCAL_BROADCASTS)} }};\n"
              + source[start:end]
              + "\nconst cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              + "\nprocess.stdout.write(JSON.stringify(cases.map(describeTargets)));\n")
    done = subprocess.run(["node", "-e", script], input=json.dumps(cases),
                          capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise RuntimeError(done.stderr)
    return json.loads(done.stdout)


def test_parity():
    print("== Device IP: console hint vs. server ==")
    real_broadcasts = S.netinfo.directed_broadcasts
    S.netinfo.directed_broadcasts = lambda adapters=None: list(LOCAL_BROADCASTS)
    try:
        verdicts = console_verdicts(CASES)
        for raw, ui in zip(CASES, verdicts):
            label = repr(raw) if raw else "(blank)"
            refused = bool(S.bad_targets(raw))
            check(f"{label}: both {'refuse' if refused else 'accept'}",
                  ui["ok"] == (not refused), f"console ok={ui['ok']} ({ui['text']})")
            if refused or not raw.strip():
                continue
            targets = S.parse_targets(raw)
            directed = S.scan_by_ip(raw, targets)
            console_broadcast = "broadcast" in ui["text"].lower()
            check(f"{label}: both call it {'directed' if directed else 'a broadcast'}",
                  console_broadcast == (not directed), ui["text"])
            if directed:
                promised = (S.MAX_TARGET_HOSTS if "first" in ui["text"]
                            else 1 if "this address" in ui["text"]
                            else int(ui["text"].split("these ")[1].split()[0]))
                check(f"{label}: same address count ({len(targets)})",
                      promised == len(targets), ui["text"])
    finally:
        S.netinfo.directed_broadcasts = real_broadcasts


if __name__ == "__main__":
    if shutil.which("node") is None:
        testenv.skip("node is not installed; the console validator was not checked")
        raise SystemExit(0)
    test_parity()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
