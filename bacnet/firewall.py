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
import sys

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


def _program() -> str:
    """The executable the rule is for: bacpro.exe when frozen (the one-file
    build's child process reports the same path), else the Python running
    bacpro from source."""
    return os.path.abspath(sys.executable)


def _netsh() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                        "System32", "netsh.exe")


def rule_present():
    """True/False on Windows, None elsewhere.

    Present means the rule exists, is for UDP 47808 *and* names this
    executable.  Rules added before 1.10 (and by the 1.9 installer) opened the
    port for every program on the PC; those count as absent, so ensure_rule
    replaces them.  Only the path is matched, not the "Program:" label, which
    Windows translates.
    """
    if not is_windows():
        return None
    ok, output = _run([_netsh(), "advfirewall", "firewall", "show", "rule",
                       "name=" + RULE_IN, "verbose"])
    return bool(ok and "47808" in output
                and _program().lower() in output.lower())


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

    netsh = _netsh()
    result["attempted"] = True
    failures = []
    for name, direction in ((RULE_IN, "in"), (RULE_OUT, "out")):
        # Remove any earlier rule of this name first: it may be the old
        # port-wide rule, or name an executable that has since moved.
        _run([netsh, "advfirewall", "firewall", "delete", "rule", "name=" + name])
        # Scoped to bacpro's own executable, so the rule does not open UDP
        # 47808 for every program on the PC (vigilant 1.8.8).  Every profile on
        # purpose: an isolated BMS LAN has no domain and Windows files it as
        # "Public", where a private- or domain-only rule silently drops replies.
        ok, output = _run([netsh, "advfirewall", "firewall", "add", "rule",
                           "name=" + name, "dir=" + direction, "action=allow",
                           "program=" + _program(), "protocol=UDP",
                           "localport=%d" % PORT, "profile=any"])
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
