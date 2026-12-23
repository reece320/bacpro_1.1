"""Local network adapter enumeration for BACnet/IP.

A BACnet/IP Who-Is is a *broadcast*.  The limited broadcast address
(255.255.255.255) is only delivered to the subnet of whichever adapter the
operating system picks as the default route -- on a laptop with Wi-Fi, a wired
NIC and a VPN that is very often the wrong one.  Managed switches also commonly
drop limited broadcasts while still forwarding the *directed* (subnet) broadcast
for the BACnet VLAN.

So we enumerate every adapter, work out its directed broadcast address from the
IP and netmask, and send to each of them.  That is what a commissioning tool has
to do to find devices on a site network that is not the default route.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from typing import Optional

try:  # psutil gives us names, netmasks and per-adapter addresses in one call
    import psutil  # type: ignore
except Exception:  # pragma: no cover - psutil is a hard requirement, but degrade
    psutil = None


def _prefix_from_mask(mask: str) -> Optional[int]:
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
    except Exception:
        return None


def _from_psutil() -> list[dict]:
    adapters: list[dict] = []
    stats = psutil.net_if_stats() if psutil else {}
    # One entry per IPv4 address, not per adapter: a second address on the same
    # NIC (the usual way to reach a controller's factory subnet from a laptop)
    # is a second subnet, with its own directed broadcast.  Only the first used
    # to be listed, so a scan never went to the other.
    pairs = [(name, addr.address, addr.netmask)
             for name, addrs in (psutil.net_if_addrs() if psutil else {}).items()
             for addr in addrs if addr.family == socket.AF_INET]
    for name, ip, mask in pairs:
        if not ip or not mask:
            continue
        prefix = _prefix_from_mask(mask)
        if prefix is None:
            continue
        try:
            iface = ipaddress.IPv4Interface(f"{ip}/{prefix}")
        except Exception:
            continue
        net = iface.network
        # psutil's isup is unreliable on Windows Server: it reports False for
        # adapters that are carrying traffic.  It is used only to order the
        # list (real adapters first), never to exclude one.
        up = bool(stats.get(name).isup) if name in stats else True
        adapters.append({
            "name": name,
            "ip": ip,
            "netmask": mask,
            "prefix": prefix,
            "network": str(net.network_address),
            "broadcast": str(net.broadcast_address),
            "loopback": ip.startswith("127."),
            "up": up,
        })
    return adapters


def _from_ipconfig() -> list[dict]:
    """Windows fallback: read real addresses and masks from ipconfig.

    The stdlib-only path below has to assume a /24, which is wrong on the /22
    and /16 subnets that building networks commonly use.  A wrong mask means a
    wrong directed broadcast, so the Who-Is goes to an address no device is
    listening on.  ipconfig is present on every Windows install and reports the
    true mask.

    The parse is deliberately *language independent*.  Windows localises the
    labels ("Subnet Mask", "Subnetzmaske", "Masque de sous-reseau", ...), so
    matching on English words silently yields nothing on a non-English build.
    Instead we rely on the fixed order ipconfig prints per adapter: address,
    then mask, then gateway.  Every one of those values is a dotted quad, so we
    take the first quad as the address and the first subsequent quad that is a
    *valid contiguous netmask* as the mask.  A gateway such as 10.0.0.1 is not
    a valid mask, so it cannot be mistaken for one.
    """
    import re
    import subprocess

    try:
        completed = subprocess.run(
            ["ipconfig"], capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []

    quad = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
    adapters: list[dict] = []
    block: list[str] = []
    name = "adapter"

    def flush():
        if not block:
            return
        quads: list[str] = []
        for line in block:
            quads.extend(quad.findall(line))
        if not quads:
            return                      # "Media disconnected" and friends
        ip = quads[0]
        mask = None
        for candidate in quads[1:]:
            if _prefix_from_mask(candidate) is not None:
                mask = candidate
                break
        if mask is None:
            return
        prefix = _prefix_from_mask(mask)
        try:
            iface = ipaddress.IPv4Interface(f"{ip}/{prefix}")
        except Exception:
            return
        net = iface.network
        adapters.append({
            "name": name, "ip": ip, "netmask": mask, "prefix": prefix,
            "network": str(net.network_address),
            "broadcast": str(net.broadcast_address),
            "loopback": ip.startswith("127."), "up": True,
        })

    for raw in (completed.stdout or "").splitlines():
        line = raw.strip()
        # An adapter header is a label line ending in a colon, with no address
        # and no dot leaders, e.g. "Ethernet adapter Ethernet:" or
        # "Drahtlos-LAN-Adapter Drahtlosnetzwerkverbindung:".  A field whose
        # value happens to be empty ("... DNS-Suffix . . . :") also ends in a
        # colon, so the dot leaders are what tell the two apart.
        if (line.endswith(":") and not quad.search(line)
                and " . " not in line and "..." not in line):
            flush()
            block = []
            name = line.rstrip(":") or "adapter"
            continue
        block.append(line)
    flush()
    return adapters


def _primary_ip() -> Optional[str]:
    """Best-effort primary IPv4 without sending a packet."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def _from_stdlib() -> list[dict]:
    """Fallback: we can only see the primary address, assume a /24."""
    ip = _primary_ip()
    if not ip or ip.startswith("127."):
        return []
    try:
        iface = ipaddress.IPv4Interface(f"{ip}/24")
    except Exception:
        return []
    return [{
        "name": "primary",
        "ip": ip,
        "netmask": "255.255.255.0",
        "prefix": 24,
        "network": str(iface.network.network_address),
        "broadcast": str(iface.network.broadcast_address),
        "loopback": False,
        "up": True,
    }]


def list_adapters() -> list[dict]:
    """Every IPv4 adapter, loopback excluded, up first, then by address."""
    adapters = _from_psutil() if psutil else []
    if not adapters and os.name == "nt":
        adapters = _from_ipconfig()
    if not adapters:
        adapters = _from_stdlib()
    adapters = [a for a in adapters if not a["loopback"]]
    adapters.sort(key=lambda a: (not a["up"], a["ip"]))
    return adapters


def directed_broadcasts(adapters: Optional[list[dict]] = None) -> list[str]:
    """Unique directed broadcast addresses, e.g. ['10.20.31.255', '192.168.1.255']."""
    seen: list[str] = []
    for adapter in adapters if adapters is not None else list_adapters():
        # Deliberately NOT filtered on "up": a wrongly-down adapter is a real
        # adapter, and skipping it is how a scan loses its directed broadcast.
        addr = adapter.get("broadcast")
        if addr and addr not in seen and addr != "255.255.255.255":
            seen.append(addr)
    return seen


def find_adapter(ip: Optional[str]) -> Optional[dict]:
    if not ip:
        return None
    for adapter in list_adapters():
        if adapter["ip"] == ip:
            return adapter
    return None


def udp_port_owners(port: int) -> list[dict]:
    """Other processes on this machine bound to UDP *port*.

    Returns ``[{"pid", "name", "address"}]``, excluding this process.  Used to
    tell the operator *which* program holds 47808 instead of "another BACnet
    application".  Best effort: an empty list means "could not tell", not
    "free".  (Ported from claude/vigilant-pasteur-20dy6u, 041569a.)
    """
    if psutil is None:
        return []
    owners: list[dict] = []
    seen: set = set()
    me = os.getpid()
    try:
        connections = psutil.net_connections(kind="udp")
    except Exception:  # noqa: BLE001 - access denied, unsupported platform
        return []
    for conn in connections:
        try:
            if not conn.laddr or int(conn.laddr.port) != int(port):
                continue
            pid = conn.pid
        except Exception:  # noqa: BLE001
            continue
        if not pid or pid == me or pid in seen:
            continue
        seen.add(pid)
        name = ""
        try:
            name = psutil.Process(pid).name()
        except Exception:  # noqa: BLE001 - process exited or access denied
            pass
        owners.append({"pid": pid, "name": name or f"process {pid}",
                       "address": f"{conn.laddr.ip}:{conn.laddr.port}"})
    return owners
