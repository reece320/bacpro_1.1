"""Windows Firewall handling for BACnet/IP.

A BACnet/IP client has to receive UDP 47808.  On Windows, the first time any
executable binds that port the firewall either prompts or -- far more often for
a PyInstaller build launched from a network share or by an admin script --
silently drops the inbound datagrams.  The symptom is indistinguishable from
"there are no devices": the Who-Is leaves the machine, ping works, and nothing
comes back.  Every commercial BACnet tool ships an installer that adds the rule,
which is a large part of why they "just work" on a site laptop.

This module adds the rule when it can and reports honestly when it cannot.
"""
from __future__ import annotations

import os
import subprocess

RULE_IN = "bacpro BACnet/IP"
RULE_OUT = "bacpro BACnet/IP out"
PORT = 47808

_CACHE: dict = {}


def is_windows() -> bool:
    return os.name == "nt"


def _run(args):
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    output = (completed.stdout or "") + (completed.stderr or "")
    return completed.returncode == 0, output.strip()


def rule_present():
    """True/False on Windows, None elsewhere."""
    if not is_windows():
        return None
    netsh = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "netsh.exe")
    ok, output = _run([netsh, "advfirewall", "firewall", "show", "rule",
                       "name=" + RULE_IN])
    return ok and "47808" in output


def ensure_rule():
    """Add the inbound/outbound rules if they are missing.

    Returns ``{"platform", "present", "attempted", "ok", "detail"}``.  Failure is
    not an error: a per-user install without elevation simply cannot add a
    firewall rule, and the UI tells the operator to run as administrator.
    """
    if _CACHE:
        return dict(_CACHE)
    if not is_windows():
        _CACHE.update({"platform": os.name, "present": None, "attempted": False,
                       "ok": None, "detail": "not Windows"})
        return dict(_CACHE)

    present = rule_present()
    result = {"platform": "windows", "present": present, "attempted": False,
              "ok": None, "detail": ""}
    if present:
        result.update({"ok": True, "detail": "rule already present"})
        _CACHE.update(result)
        return dict(_CACHE)

    netsh = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "netsh.exe")
    result["attempted"] = True
    failures = []
    for name, direction in ((RULE_IN, "in"), (RULE_OUT, "out")):
        ok, output = _run([netsh, "advfirewall", "firewall", "add", "rule",
                           "name=" + name, "dir=" + direction, "action=allow",
                           "protocol=UDP", "localport=%d" % PORT, "profile=any"])
        if not ok:
            failures.append(output or ("netsh failed for " + name))
    result["present"] = rule_present()
    result["ok"] = bool(result["present"])
    result["detail"] = ("rule added" if result["ok"]
                        else "; ".join(failures)[:400] or "could not add rule")
    _CACHE.update(result)
    return dict(_CACHE)


def warning():
    """A sentence for the operator, or None when nothing is wrong."""
    info = ensure_rule()
    if info.get("platform") != "windows":
        return None
    if info.get("ok"):
        return None
    return (
        "Windows Firewall has no inbound rule for UDP 47808, so device replies "
        "may be dropped even though the Who-Is was sent. Right-click the "
        "installer (or bacpro.exe) and choose 'Run as administrator' once, or "
        "add an inbound UDP 47808 rule in Windows Defender Firewall."
    )
