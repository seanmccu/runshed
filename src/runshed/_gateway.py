"""This computer's default gateway, which no Linux job may reach.

The gateway is the next computer out: the home router, or, when runshed runs in a VM, often the computer under it.
sbx's policy keeps a job from both, as from every private address, and runshed test checks that it does. Its fixed
addresses (192.168.1.1, 10.0.0.1) miss most gateways, so it also looks this one up, finds which of its usual ports
answer from here (_public.answering), and has a fresh sandbox try them.

On Linux the route table is /proc/net/route; on Windows, where sbx runs Linux jobs too, route print.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import struct
from pathlib import Path

from . import _public
from ._errors import RunshedError
from ._runner import Runner

ROUTES = Path("/proc/net/route")
# A router's admin page and DNS, the usual port forwards (_public.PORTS), and what a Windows computer under a VM may
# answer on (RPC, NetBIOS, WinRM)
PORTS = tuple(sorted({53, 135, 139, 5985, *_public.PORTS}))
_UP_GATEWAY = 0x3   # RTF_UP | RTF_GATEWAY
# A route print row for the default route: destination, netmask, gateway, interface, metric. A gateway of On-link
# isn't an address, so it doesn't match
_WINDOWS_ROW = re.compile(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d{1,3}(?:\.\d{1,3}){3})\s+\S+\s+(\d+)\s*$", re.MULTILINE)


def _usable(address: str) -> str | None:
    try:
        found = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    return None if found.is_unspecified or found.is_loopback else str(found)


def from_proc(text: str) -> str | None:
    """The default route's gateway in /proc/net/route, the one with the lowest metric: None when there is none.
    Addresses there are hex, in the kernel's byte order."""
    found: list[tuple[int, str]] = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 7:
            continue
        try:
            destination, gateway, flags, metric = (int(fields[1], 16), int(fields[2], 16), int(fields[3], 16),
                                                   int(fields[6]))
        except ValueError:
            continue
        if destination == 0 and flags & _UP_GATEWAY == _UP_GATEWAY:
            address = _usable(socket.inet_ntoa(struct.pack("<I", gateway)))
            if address is not None:
                found.append((metric, address))
    return min(found)[1] if found else None


def from_route_print(text: str) -> str | None:
    """The default route's gateway in Windows' route print, the one with the lowest metric: None when there is none.
    The rows are numbers in any language."""
    found = [(int(metric), address) for gateway, metric in _WINDOWS_ROW.findall(text)
             if (address := _usable(gateway)) is not None]
    return min(found)[1] if found else None


def default(platform: str, runner: Runner, routes: Path = ROUTES) -> str | None:
    """This computer's default IPv4 gateway: None when it has none, or on a system that serves no Linux jobs."""
    if platform.startswith("linux"):
        try:
            return from_proc(routes.read_text(encoding="ascii"))
        except OSError:
            return None
    if platform == "win32":
        try:
            done = runner.run(["route", "print", "-4", "0.0.0.0"], check=False, timeout=30)
        except RunshedError:   # route isn't there, or timed out
            return None
        return from_route_print(done.stdout) if done.ok else None
    return None
