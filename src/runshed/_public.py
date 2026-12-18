"""This computer's public IPv4 address, which no VM may reach.

A VM can't reach private addresses, but a home router's public address is not one, and a router with NAT loopback
(hairpin NAT, on by default on most) sends a connection to it from inside back in: to the router itself, whose admin
page often answers there even with remote admin off, or to whatever a port forward points at, which may then see a
client on the home network and trust it. So each VM gets the public address blocked as well, looked up before each
job (an ISP may change it), and no job runs when it can't be found: in Windows Sandbox's firewall, in softnet's list,
and in a deny rule of the Linux job's sandbox, with the private ranges (_linux), since sbx's proxy connects an
allowed name to wherever it resolves.

The lookup asks two services and blocks every address they give: a wrong answer only blocks one more address, and a
missing one would take both lying.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor

from ._errors import NotRunning, RunshedError
from ._http import Http

# Both answer over IPv4 only, so the address is the one NAT uses
SOURCES = ("https://1.1.1.1/cdn-cgi/trace", "https://checkip.amazonaws.com/")
# What runshed test tries on the public address from this computer, then from each VM: a router's admin page and the
# usual port forwards (SSH, SMB, Remote Desktop, a NAS, Home Assistant, Plex)
PORTS = (22, 80, 443, 445, 3389, 5000, 5001, 8080, 8123, 8443, 32400)
# The private and special IPv4 ranges no VM may reach: private networks, a tailnet's shared range (100.64/10),
# loopback, link-local (cloud metadata), benchmarking, multicast and reserved
PRIVATE = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
           "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/3")
TARGET = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}")   # address:port, as answering gives them
Lookup = Callable[[], tuple[str, ...]]
Connect = Callable[[str, int, float], bool]


def _address(text: str) -> str | None:
    """The address in an answer: Cloudflare's trace has an ip= line, Amazon's is the address alone."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    found = next((line[3:] for line in lines if line.startswith("ip=")), lines[0] if len(lines) == 1 else None)
    try:
        return str(ipaddress.IPv4Address(found)) if found is not None else None
    except ValueError:
        return None


def addresses(http: Http) -> tuple[str, ...]:
    """The public IPv4 addresses the services see this computer at: usually one. Raises RunshedError when none
    gives one."""
    found: set[str] = set()
    problems: list[str] = []
    for url in SOURCES:
        try:
            answer = http.request("GET", url, headers={"Accept": "text/plain"}, timeout=15)
        except NotRunning as e:
            problems.append(str(e))
            continue
        address = _address(answer.text) if answer.ok else None
        if address is None:
            problems.append(f"{url} answered {answer.status} without an IPv4 address")
        elif not ipaddress.IPv4Address(address).is_global:
            problems.append(f"{url} gave {address}, which isn't a public address")
        else:
            found.add(address)
    if not found:
        raise RunshedError(f"can't find this computer's public address, which every VM must be kept from: "
                           f"{'; '.join(problems)}")
    return tuple(sorted(found))


def _connect(address: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except OSError:
        return False


def answering(found: Sequence[str], ports: Sequence[int] = PORTS, *, connect: Connect = _connect,
              timeout: float = 3) -> list[str]:
    """Which of the ports answer on each address from this computer, as address:port: through NAT loopback, as a
    VM's connection would go without the block."""
    targets = [(address, port) for address in found for port in ports]
    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
        answered = list(pool.map(lambda target: connect(target[0], target[1], timeout), targets))
    return [f"{address}:{port}" for (address, port), ok in zip(targets, answered, strict=True) if ok]


def missing() -> tuple[str, ...]:
    """A Lookup for a backend made without one: it fails, so no VM starts unblocked."""
    raise RunshedError("no way to look up this computer's public address was given")
