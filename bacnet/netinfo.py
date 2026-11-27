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
    for name, addrs in (psutil.net_if_addrs() if psutil else {}).items():
        ip = mask = None
        for addr in addrs:
            if addr.family == socket.AF_INET:
                ip, mask = addr.address, addr.netmask
                break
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
    if not adapters:
        adapters = _from_stdlib()
    adapters = [a for a in adapters if not a["loopback"]]
    adapters.sort(key=lambda a: (not a["up"], a["ip"]))
    return adapters


def directed_broadcasts(adapters: Optional[list[dict]] = None) -> list[str]:
    """Unique directed broadcast addresses, e.g. ['10.20.31.255', '192.168.1.255']."""
    seen: list[str] = []
    for adapter in adapters if adapters is not None else list_adapters():
        if not adapter.get("up"):
            continue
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
