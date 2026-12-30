"""runshed's settings: the package's defaults/config.toml with the user's config.toml on top, and environment
variables (RUNSHED_<TABLE>_<KEY>) over both, typed and checked. Every problem is reported at once, as one
SettingsError."""

from __future__ import annotations

import ipaddress
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from . import _config
from ._config import Key

PREFIX = "RUNSHED"
CONFIG_ENV_VAR = "RUNSHED_CONFIG"     # the user's config.toml, when it isn't the home folder's
HOME_ENV_VAR = "RUNSHED_HOME"         # the home folder, when it isn't ~/.runshed
DEBUG_ENV_VAR = "RUNSHED_DEBUG"       # 1: --verbose, where no switch can be passed
# The defaults and pins, shipped in the package, so an installed tool finds them. pin writes them in a checkout.
DEFAULTS = Path(__file__).resolve().parent / "defaults" / _config.CONFIG_NAME
_REPO = r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+"
_VERSION = r"\d+(\.\d+)*[0-9A-Za-z.+-]*"
_SHA256 = r"[0-9a-f]{64}"
_IMAGE = r"docker\.io/[a-z0-9._-]+/[a-z0-9._-]+@sha256:[0-9a-f]{64}"
_OCI_IMAGE = r"[a-z0-9.-]+\.[a-z]{2,}(/[a-z0-9._-]+)+@sha256:[0-9a-f]{64}"
# The one pin a user's config.toml may set: the macOS image, for jobs that need one with Xcode. Still by digest
MACOS_IMAGE_KEY: Key = ("macos", "image")
_LANGUAGE = r"[a-z0-9][a-z0-9_-]*"
# A site a Linux job's sandbox may reach: a public host name with a dot, or *.<name> for its subdomains. No address,
# port or "**": the sandbox's deny rule keeps private addresses out anyway, and these keep a typo from opening more
_SITE = r"(\*\.)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]"
# Names that lead to the local network or the computer itself: never a site
_LOCAL = (".local", ".localhost", ".internal", ".lan", ".home", ".arpa", ".ts.net", ".test", ".invalid")
# The heartbeat: a machine writes it every heartbeat_seconds; the pick job counts one older than STALE_BEATS of them
# as off, and a job left that long and more (STRANDED_BEATS) on a quiet machine is moved by another machine's service
HEARTBEAT_DEFAULT = 60
STALE_BEATS = 3
STRANDED_BEATS = 5
STALE_DEFAULT = HEARTBEAT_DEFAULT * STALE_BEATS   # 180, what pick.yml assumes when a repo has no stale variable
MACOS_MAX = 2  # Apple's licence allows two macOS VMs at once on a Mac, and Virtualization.framework enforces it


_TEST_NAME = r"[a-z][a-z0-9]{0,11}"


class System(StrEnum):
    """The systems jobs can ask for. Each runner has the label runshed-<system> (Names.label)."""

    WINDOWS = "windows"
    LINUX = "linux"               # x64
    LINUX_ARM64 = "linux-arm64"   # on a Mac with Apple silicon: a system of its own, so no x64 job lands there
    MACOS = "macos"

    @property
    def table(self) -> str:
        """The table of config.toml with its settings: [linux] for both kinds, as a computer serves one of them."""
        return "linux" if self is System.LINUX_ARM64 else self.value


@dataclass(frozen=True)
class Names:
    """What a service is known by outside its home folder: its runners' labels, the repo variables it writes and its
    Linux template (sbx keeps one set of templates, which every service run by the user sees). test is [test] name,
    which only the live test (tests/live) sets and the docs don't list: a service with one runs beside the installed
    one, on the same computer and in the same repos, and neither takes the other's jobs, overwrites its variables or
    deletes its template."""

    test: str = ""

    def label(self, system: System) -> str:
        """The label each of this service's runners for system has, and its jobs ask for: runshed-<system>."""
        return f"runshed-{self.test}-{system.value}" if self.test else f"runshed-{system.value}"

    def _variable(self, system: System, what: str) -> str:
        middle = f"{self.test.upper()}_" if self.test else ""
        # GitHub allows no dash in a variable's name: RUNSHED_LINUX_ARM64_SEEN
        return f"RUNSHED_{middle}{system.value.upper().replace('-', '_')}_{what}"

    def seen(self, system: System) -> str:
        """The repo variable the heartbeat writes: when this computer last ran jobs for this system."""
        return self._variable(system, "SEEN")

    def stale(self, system: System) -> str:
        """The repo variable with the age, in seconds, past which this system's heartbeat counts as off (when it
        isn't the default)."""
        return self._variable(system, "STALE_SECONDS")

    def fallback(self, system: System) -> str:
        """The repo variable that turns the fallback to GitHub's runners off for this system ("false")."""
        return self._variable(system, "FALLBACK")

    def overflow_after(self, system: System) -> str:
        """The repo variable with this system's overflow limit (overflow_after in its table), there only while it's
        set and the fallback is on."""
        return self._variable(system, "OVERFLOW_AFTER")

    def waiting(self, system: System) -> str:
        """The repo variable written beside the heartbeat, for a system with an overflow limit: how many of its
        jobs this computer has no free VM for. The pick job sends the system's jobs to GitHub's runners while it's
        over the limit."""
        return self._variable(system, "WAITING")

    @property
    def linux_template(self) -> str:
        """The repository the Linux template is saved under in sbx, tagged with its pins' hash."""
        return f"runshed-{self.test}-linux" if self.test else "runshed-linux"

    @property
    def linux_build(self) -> str:
        """The start of the throwaway sandbox's name that builds the Linux template."""
        return f"runshed-{self.test}-build-" if self.test else "runshed-build-"


def can_serve(platform: str = sys.platform) -> tuple[System, ...]:
    """The systems this computer can run jobs for: Windows and Linux (in sbx) on Windows, macOS (in Tart) and arm64
    Linux (in sbx) on a Mac, Linux (in sbx) on Linux."""
    if platform == "win32":
        return (System.WINDOWS, System.LINUX)
    if platform == "darwin":
        return (System.MACOS, System.LINUX_ARM64)
    if platform.startswith("linux"):
        return (System.LINUX,)
    return ()


def serves_by_default(platform: str = sys.platform) -> tuple[System, ...]:
    """What [service] systems = [] means: all this computer can run, but arm64 Linux, which a Mac serves only when the
    setting names it."""
    return tuple(system for system in can_serve(platform) if system is not System.LINUX_ARM64)


@dataclass(frozen=True)
class Tool:
    """A download, pinned by version and checked against its sha256."""

    name: str
    version: str
    sha256: str
    arm64_sha256: str = ""   # the arm64 build's, for a tool of the Linux template: sha256 is then the x64 build's


@dataclass(frozen=True)
class WindowsSettings:
    max: int
    warm: int
    fallback: bool      # a stale heartbeat sends jobs to GitHub's runners; false: they wait for this computer
    memory_mb: int
    dns: tuple[str, ...]
    runner: Tool
    git: Tool
    pwsh: Tool
    uv: Tool
    nuget: Tool
    node: Tool
    rustup: Tool        # rustup-init.exe, installed in each sandbox without a toolchain
    # With the fallback on, more jobs than this waiting for a free VM send new ones to GitHub's runners; None: never
    overflow_after: int | None = None

    @property
    def tools(self) -> tuple[Tool, ...]:
        return (self.runner, self.git, self.pwsh, self.uv, self.nuget, self.node, self.rustup)


@dataclass(frozen=True)
class LinuxSettings:
    max: int
    warm: int
    fallback: bool
    memory_mb: int
    cpus: int
    base_image: str     # repo@sha256:..., what each job's sandbox is built from
    sbx: Tool           # the sbx it's tested with (setup warns when another one is installed); its Ubuntu
                        # 24.04 package's sha256, which the example container checks
    runner: Tool
    shellcheck: Tool
    rustup: Tool        # rustup-init, built into the template without a toolchain
    sites: tuple[str, ...] = ()   # what each job's sandbox is allowed besides sbx's policy: its languages' sites
    names: Names = Names()        # the template's name
    overflow_after: int | None = None
    arm64: bool = False           # the sandboxes are arm64: this computer serves linux-arm64

    @property
    def template_pins(self) -> tuple[str, ...]:
        """The version and sha256 of each tool in the template, for the sandboxes' CPU: build.sh's arguments."""
        return tuple(text for tool in (self.runner, self.shellcheck, self.rustup)
                     for text in (tool.version, tool.arm64_sha256 if self.arm64 else tool.sha256))


@dataclass(frozen=True)
class MacosSettings:
    max: int
    warm: int
    fallback: bool
    memory_mb: int
    cpus: int
    dns: tuple[str, ...]
    base_image: str     # registry/name@sha256:..., the Tart image the base VM is cloned from
    tart: Tool
    softnet: Tool
    runner: Tool
    overflow_after: int | None = None
    own_image: bool = False   # base_image is the user's config.toml's, not the default


@dataclass(frozen=True)
class Settings:
    defaults: Path                # the package's defaults/config.toml
    config: Path | None           # the user's config.toml read on top, if any
    repos: tuple[str, ...]
    serve: tuple[System, ...]
    probe_repo: str
    app_name: str
    poll_seconds: int
    heartbeat_seconds: int
    job_timeout_minutes: int
    queue_timeout_minutes: int
    idle_minutes: int
    windows: WindowsSettings
    linux: LinuxSettings
    macos: MacosSettings
    languages: tuple[str, ...] = ()                       # [service] languages
    known: Mapping[str, tuple[str, ...]] = field(default_factory=dict)   # each [languages.<name>] table's sites
    names: Names = Names()                                # labels, repo variables and template: [test] name
    cancel_obsolete_runs: bool = True     # a queued run a newer run of its workflow and branch replaced is cancelled
    cancel_conflicted_runs: bool = True   # a queued run of a pull request with a merge conflict is cancelled

    def _of(self, system: System) -> WindowsSettings | LinuxSettings | MacosSettings:
        """The settings of the system's table (System.table)."""
        tables: dict[str, WindowsSettings | LinuxSettings | MacosSettings] = {
            "windows": self.windows, "linux": self.linux, "macos": self.macos}
        return tables[system.table]

    def max(self, system: System) -> int:
        return self._of(system).max

    @property
    def runner_version(self) -> str:
        """[runner] version: one for every system (each system's settings carry its own build's sha256)."""
        return self.windows.runner.version

    @property
    def stale_seconds(self) -> int:
        """How old this computer's heartbeat may get before the pick job counts it as off."""
        return self.heartbeat_seconds * STALE_BEATS

    def fallback(self, system: System) -> bool:
        """Whether this system's jobs go to GitHub's runners while this computer is off, or wait (the default)."""
        return self._of(system).fallback

    def overflow_after(self, system: System) -> int | None:
        """How many of this system's jobs may wait for a free VM before the pick job sends new ones to GitHub's
        runners, or None for no such limit: when the setting is left out (the default), and when the system's
        fallback is off, since its jobs then never go to GitHub's runners."""
        return self._overflow_set(system) if self.fallback(system) else None

    def overflow_unused(self, system: System) -> int | None:
        """This system's overflow_after when it does nothing, as its fallback is off; else None."""
        return None if self.fallback(system) else self._overflow_set(system)

    def _overflow_set(self, system: System) -> int | None:
        return self._of(system).overflow_after

    def warm(self, system: System) -> int:
        return self._of(system).warm


def tables(s: Settings) -> dict[str, Any]:
    """The settings as config.toml lays them out (what config --json prints), with the files they came from: a key
    has the same name here as in the TOML. A setting with no default (overflow_after) is there only when it's set."""
    def tool(t: Tool) -> dict[str, str]:
        return {"version": t.version, "sha256": t.sha256} | (
            {"arm64_sha256": t.arm64_sha256} if t.arm64_sha256 else {})

    def overflow(limit: int | None) -> dict[str, int]:
        return {} if limit is None else {"overflow_after": limit}

    w, lx, m = s.windows, s.linux, s.macos
    return {
        "files": {"defaults": str(s.defaults), "config": str(s.config) if s.config else None},
        "github": {"repos": list(s.repos), "probe_repo": s.probe_repo, "app_name": s.app_name},
        "service": {"systems": [x.value for x in s.serve], "languages": list(s.languages),
                    "poll_seconds": s.poll_seconds,
                    "heartbeat_seconds": s.heartbeat_seconds, "job_timeout_minutes": s.job_timeout_minutes,
                    "queue_timeout_minutes": s.queue_timeout_minutes, "idle_minutes": s.idle_minutes,
                    "cancel_obsolete_runs": s.cancel_obsolete_runs,
                    "cancel_conflicted_runs": s.cancel_conflicted_runs},
        "runner": {"version": w.runner.version, "win_x64_sha256": w.runner.sha256,
                   "linux_x64_sha256": lx.runner.sha256, "linux_arm64_sha256": lx.runner.arm64_sha256,
                   "osx_arm64_sha256": m.runner.sha256},
        "linux": {"max": lx.max, "fallback": lx.fallback, **overflow(lx.overflow_after), "warm": lx.warm,
                  "memory_mb": lx.memory_mb, "cpus": lx.cpus,
                  "image": lx.base_image, "sbx": {"version": lx.sbx.version, "deb_sha256": lx.sbx.sha256},
                  "shellcheck": tool(lx.shellcheck), "rustup": tool(lx.rustup)},
        "macos": {"max": m.max, "fallback": m.fallback, **overflow(m.overflow_after), "warm": m.warm,
                  "memory_mb": m.memory_mb, "cpus": m.cpus,
                  "dns": list(m.dns), "image": m.base_image, "tart": tool(m.tart), "softnet": tool(m.softnet)},
        "windows": {"fallback": w.fallback, **overflow(w.overflow_after), "warm": w.warm, "memory_mb": w.memory_mb,
                    "dns": list(w.dns),
                    "git": tool(w.git), "pwsh": tool(w.pwsh), "uv": tool(w.uv), "node": tool(w.node),
                    "nuget_provider": tool(w.nuget), "rustup": tool(w.rustup)},
        "languages": {name: {"sites": list(sites)} for name, sites in s.known.items()},
    }


def _tool(v: _config.Values, name: str, table: str, sha: str = "sha256", arm64_sha: str = "") -> Tool:
    """A pinned download: [table] version, and its sha256 (sha: the key, for the runner's per-system builds).
    arm64_sha: the key of its arm64 build's, for a tool of the Linux template."""
    def sha256(key: str) -> str:
        return v.match((*table.split("."), key), _SHA256, "a sha256 (64 hex digits)")
    return Tool(name, v.match((*table.split("."), "version"), _VERSION, "a version"), sha256(sha),
                sha256(arm64_sha) if arm64_sha else "")


def _dns(v: _config.Values, key: Key) -> tuple[str, ...]:
    """Public DNS servers: a VM's private addresses are blocked, its own gateway's too."""
    servers = v.words(key, required=True)
    for server in servers:
        try:
            address = ipaddress.ip_address(server)
        except ValueError:
            v.problem(f"{v.name(key)}: '{server}' is not an IP address")
            continue
        if not address.is_global:
            v.problem(f"{v.name(key)}: {server} is a private address, which the VM can't reach")
    return servers


def _site_problem(site: str) -> str | None:
    """Why site can't be allowed in a Linux job's sandbox, or None."""
    if not re.fullmatch(_SITE, site):
        return "is not a host name (like example.com, or *.example.com for its subdomains)"
    name = site.removeprefix("*.")
    if f".{name}".endswith(_LOCAL) or "." not in name:   # the dot in front: ts.net itself too, not only names below it
        return "leads to a local network, not the internet"
    return None


def _languages(v: _config.Values, values: Mapping[Key, object]) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]]]:
    """[service] languages, and the sites of every language a [languages.<name>] table names, checked."""
    known: dict[str, tuple[str, ...]] = {}
    for key in sorted(k for k in values if len(k) == 3 and k[0] == "languages" and k[2] == "sites"):
        name = key[1]
        if not re.fullmatch(_LANGUAGE, name):
            v.problem(f"{v.name(key)}: '{name}' is not a language's name (small letters, digits, - and _)")
            continue
        sites = tuple(site.lower() for site in v.words(key))
        for site in sites:
            if (why := _site_problem(site)) is not None:
                v.problem(f"{v.name(key)}: '{site}' {why}")
        known[name] = tuple(dict.fromkeys(sites))
    chosen = v.words("service.languages")
    for name in chosen:
        if name not in known:
            v.problem(f"{v.name('service.languages')}: runshed doesn't know which sites '{name}' downloads from: add "
                      f"[languages.{name}] sites = [...] to your config.toml (it knows {', '.join(known) or 'none'})")
    if len(set(chosen)) != len(chosen):
        v.problem(f"{v.name('service.languages')} names a language twice")
    return chosen, known


def settings_from_values(values: Mapping[Key, object], defaults: Path = DEFAULTS, config: Path | None = None,
                         personal: frozenset[Key] = frozenset(), platform: str = sys.platform,
                         environ: Mapping[str, str] | None = None) -> Settings:
    v = _config.Values(values, defaults, PREFIX, environ if environ is not None else {})
    repos = v.words("github.repos")
    for repo in repos:
        if not re.fullmatch(_REPO, repo):
            v.problem(f"{v.name('github.repos')}: '{repo}' is not owner/name")
    if len(set(r.lower() for r in repos)) != len(repos):
        v.problem(f"{v.name('github.repos')} names a repo twice")
    possible = can_serve(platform)
    serve: list[System] = []
    for word in v.words("service.systems"):
        try:
            system = System(word)
        except ValueError:
            v.problem(f"{v.name('service.systems')}: '{word}' is not one of {', '.join(s.value for s in System)}")
            continue
        if system not in possible:
            v.problem(f"{v.name('service.systems')}: this computer can't run {word} jobs (it can: "
                      f"{', '.join(s.value for s in possible) or 'none yet'})")
        serve.append(system)
    languages, known = _languages(v, values)
    sites = tuple(sorted({site for name in languages for site in known.get(name, ())}))
    # [test] name: only the live test sets it, in its own config.toml, never from the environment (Names)
    names = Names(v.match("test.name", _TEST_NAME, "a test's name (a small letter, then up to 11 small letters and "
                          "digits)", required=False, env=False))
    probe = v.text("github.probe_repo", required=False)
    if probe and not re.fullmatch(_REPO, probe):
        v.problem(f"{v.name('github.probe_repo')}: '{probe}' is not owner/name")
    windows = WindowsSettings(
        max=1,  # Windows Sandbox runs one sandbox at a time (CO_E_APPSINGLEUSE)
        fallback=v.boolean("windows.fallback"),
        overflow_after=v.optional_integer("windows.overflow_after"),
        warm=v.optional_integer("windows.warm", minimum=0, maximum=1) or 0,
        memory_mb=v.integer("windows.memory_mb", minimum=2048),
        dns=_dns(v, ("windows", "dns")),
        runner=_tool(v, "runner", "runner", "win_x64_sha256"),
        git=_tool(v, "git", "windows.git"),
        pwsh=_tool(v, "pwsh", "windows.pwsh"),
        uv=_tool(v, "uv", "windows.uv"),
        nuget=_tool(v, "nuget", "windows.nuget_provider"),
        node=_tool(v, "node", "windows.node"),
        rustup=_tool(v, "rustup", "windows.rustup"),
    )
    linux = LinuxSettings(
        max=v.integer("linux.max", minimum=1, maximum=16),
        warm=v.optional_integer("linux.warm", minimum=0, maximum=16) or 0,
        fallback=v.boolean("linux.fallback"),
        overflow_after=v.optional_integer("linux.overflow_after"),
        memory_mb=v.integer("linux.memory_mb", minimum=1024),
        cpus=v.integer("linux.cpus", minimum=1, maximum=64),
        base_image=v.match("linux.image", _IMAGE,
                           "a Docker Hub image pinned by digest (docker.io/<namespace>/<name>@sha256:...)"),
        sbx=_tool(v, "sbx", "linux.sbx", "deb_sha256"),
        runner=_tool(v, "runner", "runner", "linux_x64_sha256", "linux_arm64_sha256"),
        shellcheck=_tool(v, "shellcheck", "linux.shellcheck", arm64_sha="arm64_sha256"),
        rustup=_tool(v, "rustup", "linux.rustup", arm64_sha="arm64_sha256"),
        sites=sites,
        names=names,
        arm64=System.LINUX_ARM64 in serve,
    )
    macos = MacosSettings(
        max=v.integer("macos.max", minimum=1, maximum=MACOS_MAX),
        warm=v.optional_integer("macos.warm", minimum=0, maximum=MACOS_MAX) or 0,
        fallback=v.boolean("macos.fallback"),
        overflow_after=v.optional_integer("macos.overflow_after"),
        memory_mb=v.integer("macos.memory_mb", minimum=4096),
        cpus=v.integer("macos.cpus", minimum=2, maximum=64),
        dns=_dns(v, ("macos", "dns")),
        base_image=v.match("macos.image", _OCI_IMAGE, "a Tart image pinned by digest (<registry>/<name>@sha256:...)"),
        tart=_tool(v, "tart", "macos.tart"),
        softnet=_tool(v, "softnet", "macos.softnet"),
        runner=_tool(v, "runner", "runner", "osx_arm64_sha256"),
        own_image=MACOS_IMAGE_KEY in personal,
    )
    for name, sizes in (("linux", linux), ("macos", macos)):
        if sizes.warm > sizes.max:
            v.problem(f"{v.name(f'{name}.warm')} ({sizes.warm}) is more than {v.name(f'{name}.max')} ({sizes.max})")
    result = Settings(
        defaults=defaults, config=config, repos=repos, serve=tuple(serve) or serves_by_default(platform),
        probe_repo=probe,
        app_name=v.text("github.app_name"),
        poll_seconds=v.integer("service.poll_seconds", minimum=5, maximum=300),
        heartbeat_seconds=v.integer("service.heartbeat_seconds", minimum=30, maximum=600),
        job_timeout_minutes=v.integer("service.job_timeout_minutes", minimum=5, maximum=6 * 60),
        # GitHub cancels a queued job after 24 hours: a longer limit would mean nothing
        queue_timeout_minutes=v.integer("service.queue_timeout_minutes", minimum=1, maximum=24 * 60),
        idle_minutes=v.integer("service.idle_minutes", minimum=2, maximum=120),
        windows=windows,
        linux=linux,
        macos=macos,
        languages=languages,
        known=known,
        names=names,
        cancel_obsolete_runs=v.boolean("service.cancel_obsolete_runs"),
        cancel_conflicted_runs=v.boolean("service.cancel_conflicted_runs"),
    )
    v.unused(personal, config or _config.CONFIG_NAME)
    v.unused(frozenset(values) - personal, defaults)
    v.unused_env(frozenset({CONFIG_ENV_VAR, HOME_ENV_VAR, DEBUG_ENV_VAR}))
    v.check()
    return result


def load_settings(config: Path | None, home: Path, platform: str = sys.platform,
                  environ: Mapping[str, str] = os.environ) -> Settings:
    """Reads and checks the settings. config: the user's config.toml (default: the file RUNSHED_CONFIG names,
    else home's config.toml, else none). Raises SettingsError."""
    found = _config.find_config(config, CONFIG_ENV_VAR, home, environ)
    loaded = _config.load(DEFAULTS, found, frozenset({MACOS_IMAGE_KEY}))
    return settings_from_values(loaded.values, loaded.defaults, loaded.config, loaded.personal, platform, environ)
