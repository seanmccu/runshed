from __future__ import annotations

from pathlib import Path

from fakes import FakeRunner, done, missing

from runshed import _public
from runshed._gateway import PORTS, default, from_proc, from_route_print

# /proc/net/route: two default routes (the lower metric wins) and a local one. Addresses are hex in the kernel's
# byte order: 0100A8C0 is 192.168.0.1
PROC = """Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT
wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0
eth0\t00000000\t0100A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0
eth0\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0
"""

ROUTE_PRINT = """===========================================================================
Interface List
  5...00 11 22 33 44 55 ......Ethernet
===========================================================================

IPv4 Route Table
===========================================================================
Active Routes:
Network Destination        Netmask          Gateway       Interface  Metric
          0.0.0.0          0.0.0.0         On-link      172.20.0.10    271
          0.0.0.0          0.0.0.0      192.168.7.1     192.168.7.20     35
          0.0.0.0          0.0.0.0      192.168.7.254   192.168.7.20     25
===========================================================================
Persistent Routes:
  Network Address          Netmask  Gateway Address  Metric
          0.0.0.0          0.0.0.0      10.9.9.9  Default
===========================================================================
"""


def test_from_proc_takes_the_default_route_with_the_lowest_metric() -> None:
    assert from_proc(PROC) == "192.168.0.1"


def test_from_proc_without_a_default_route() -> None:
    header = PROC.splitlines()[0]
    assert from_proc(header + "\neth0\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n") is None
    assert from_proc(header + "\neth0\t00000000\t0100A8C0\t0001\t0\t0\t100\t00000000\t0\t0\t0\n") is None   # no G
    assert from_proc(header + "\neth0\t00000000\t00000000\t0003\t0\t0\t100\t00000000\t0\t0\t0\n") is None
    assert from_proc(header + "\nbroken line\n") is None
    assert from_proc("") is None


def test_from_route_print_takes_an_address_with_the_lowest_metric() -> None:
    assert from_route_print(ROUTE_PRINT) == "192.168.7.254"


def test_from_route_print_skips_on_link_and_persistent_routes() -> None:
    lines = [line for line in ROUTE_PRINT.splitlines() if "192.168.7." not in line]
    assert from_route_print("\n".join(lines)) is None


def test_default_reads_the_route_table_on_linux(tmp_path: Path) -> None:
    routes = tmp_path / "route"
    routes.write_text(PROC, encoding="ascii")
    runner = FakeRunner()
    assert default("linux", runner, routes) == "192.168.0.1"
    assert default("linux", runner, tmp_path / "none") is None
    assert runner.calls == []


def test_default_runs_route_print_on_windows(tmp_path: Path) -> None:
    runner = FakeRunner().on(["route", "print"], done(ROUTE_PRINT))
    assert default("win32", runner, tmp_path / "none") == "192.168.7.254"
    assert runner.calls == [("route", "print", "-4", "0.0.0.0")]
    assert default("win32", FakeRunner().on(["route"], done("", 1))) is None
    assert default("win32", FakeRunner().on(["route"], missing("route"))) is None


def test_default_is_none_where_no_linux_jobs_run() -> None:
    runner = FakeRunner()
    assert default("darwin", runner) is None
    assert runner.calls == []


def test_ports_cover_the_public_addresses_and_a_windows_host() -> None:
    assert set(_public.PORTS) < set(PORTS)
    assert {53, 135, 139, 445, 3389, 5985} <= set(PORTS)
    assert list(PORTS) == sorted(set(PORTS))
