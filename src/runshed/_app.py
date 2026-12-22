"""What the commands do. cli.py turns arguments into calls here and prints the reports; nothing here prints."""

from __future__ import annotations

import json
import os
import platform as platform_module
import re
import secrets
import signal
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from . import _gateway, _github, _linux, _macos, _pin, _power, _public, _repos, _service, _tools, _windows
from ._errors import GitHubError, NotRunning, RunshedError, SettingsError
from ._fleet import Backend, Fleet, runner_prefix
from ._github import AppInfo, GitHub
from ._http import Http, WithGitHubToken
from ._linux import SbxLinux
from ._listener import HostListener
from ._macos import TartMacos
from ._report import Report
from ._runner import Runner
from ._settings import Settings, System
from ._windows import WindowsSandbox

APP_NAME = "runshed"
PROBE_WORKFLOW = "runshed-probe.yml"
LANGUAGES_WORKFLOW = "runshed-languages.yml"   # a job per language, which sets it up as on GitHub's runners
APP_CALLS_AN_HOUR = 5000   # a GitHub App installation's rate limit (each App's), which every machine's service shares
RUNNER_WARN_DAYS = 40   # GitHub stops sending jobs to a runner 63 days after a newer release (_pin.RUNNER_LIFE)
UPDATE_RUNNER = ("update runshed, then run runshed setup and runshed restart; Renovate's pull request has "
                 "the new runner")
STATE_SECONDS = 10   # how often a long pass over the repos rewrites the service's state, well within _running's limit
VM_CHECK_SECONDS = 600   # the checks in a fresh VM (booting it has its own limit)
RUN_SHOWN_SECONDS = 60   # how long GitHub may answer 404 for a run it has just started, before that's an error
_LEVELS = {"info": 20, "warn": 30, "error": 40}
ID_FILE = "id"   # in the home folder: computer_id
NO_SYSTEMD = ("systemd doesn't run this computer (as in a container), so runshed has no service here: run runshed "
              "serve in the foreground, as the container's command")


def host_name(node: str | None = None) -> str:
    """This computer's name as runner names use it: lower case letters, digits and dashes, at most 20, without the
    .local a Mac adds."""
    node = (node if node is not None else platform_module.node()).lower().removesuffix(".local")
    name = re.sub(r"[^a-z0-9-]+", "-", node).strip("-")
    return name[:20].strip("-") or "host"


def computer_id(data_dir: Path) -> str:
    """This computer's ID, which its runner names carry after the host name: 6 hex digits, made on first use and
    kept in the home folder, so two computers with the same host name (WSL takes the Windows computer's) never
    take each other's runners for their own. A home that's made again gets a new one."""
    path = data_dir / ID_FILE
    try:
        kept = path.read_text(encoding="utf-8").strip()
    except OSError:
        kept = ""
    if re.fullmatch(r"[0-9a-f]{6}", kept):
        return kept
    made = secrets.token_hex(3)
    path.write_text(made + "\n", encoding="utf-8")
    return made


def repos_from(repos: Sequence[str]) -> str:
    """Where the served repos come from, in words. repos: [github] repos, which narrows them ([]: all)."""
    if not repos:
        return "the private repos the App is installed on"
    return f"the private repos the App is installed on, narrowed to {', '.join(repos)} ([github] repos)"


def fallback_words(fallback: Mapping[str, bool]) -> str:
    """Where each system's jobs go while this computer is off, in words. fallback: each system's setting."""
    go = [system for system, on in fallback.items() if on]
    wait = [system for system, on in fallback.items() if not on]
    parts = ([f"{', '.join(go)} jobs go to GitHub's runners"] if go else []) + (
        [f"{', '.join(wait)} jobs wait for it (fallback = false)"] if wait else [])
    return "while this computer is off, " + "; ".join(parts)


class Runshed:
    def __init__(self, settings: Settings, runner: Runner, http: Http, data_dir: Path, *,
                 platform: str = sys.platform, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, power: _power.Power | None = None,
                 home: Path | None = None,
                 answering: Callable[[Sequence[str], Sequence[int]], list[str]] = _public.answering) -> None:
        self.settings = settings
        self._runner = runner
        self._http = http
        self.data_dir = data_dir    # the home folder, ~/.runshed
        self._platform = platform
        self._clock = clock
        self._sleep = sleep
        self._task = _service.service_for(platform, runner, data_dir, home)
        self._power = power
        self._answering = answering
    # ---- pieces ----

    def github(self) -> GitHub:
        """GitHub, through each App stored here: one per account whose repos it serves."""
        return GitHub(self._http, _github.stored(self.data_dir), clock=self._clock)

    def public(self) -> tuple[str, ...]:
        """This computer's public addresses, which every VM is kept from (_public)."""
        return _public.addresses(self._http)

    def tools(self) -> Path | None:
        return _tools.ready(self.data_dir, self.settings.windows)

    def backends(self) -> dict[System, Backend]:
        w = self.settings.windows
        found: dict[System, Backend] = {}
        if System.WINDOWS in self.settings.serve:
            found[System.WINDOWS] = WindowsSandbox(self._runner, self.tools, w.memory_mb, w.dns, public=self.public,
                                                   sleep=self._sleep)
        if System.LINUX in self.settings.serve:
            found[System.LINUX] = self.linux()
        if System.MACOS in self.settings.serve:
            found[System.MACOS] = self.macos()
        return found

    def linux(self) -> SbxLinux:
        host = _linux.LinuxHost(self._runner) if self._platform.startswith("linux") else None
        return SbxLinux(self._runner, self.settings.linux, host, public=self.public)

    def macos(self) -> TartMacos:
        return TartMacos(self._runner, self.data_dir, self.settings.macos, public=self.public, sleep=self._sleep)

    @property
    def has_service(self) -> bool:
        """Whether start can run serve in the background here: not on Linux without systemd (a container)."""
        return self._task is not None

    def _service(self) -> _service.Service:
        if self._task is None:
            if self._platform.startswith("linux"):
                raise RunshedError(NO_SYSTEMD)
            raise RunshedError("runshed runs as a service on Windows, macOS and Linux only")
        return self._task

    # ---- setup ----

    def setup(self, report: Report, *, elevate: bool = False, keep_going: bool = False) -> bool:
        """What this computer needs for the systems it serves: on Windows, first the Windows features they need
        (Windows Sandbox for Windows jobs, the Hypervisor Platform for Linux jobs), all turned on at once (elevated,
        then a reboot); for Windows, the tools downloaded; for Linux, the sbx template built (on a Linux computer,
        after KVM, the kvm group and lingering); for macOS, Tart and softnet downloaded and the base VM built.
        Returns True when a reboot is needed before the rest.
        elevate: ask for the rights a step needs (Windows' permission prompt; sudo on a Mac or Linux, which asks for
        the password) instead of saying what to run. keep_going: a system that can't be set up is reported and the
        others are set up all the same (its jobs wait, or go to GitHub's runners with the fallback on)."""
        if not self.settings.serve:
            raise RunshedError("this computer serves no system: runshed runs Windows and Linux jobs on Windows, "
                                 "macOS jobs on a Mac, Linux jobs on an x64 Linux computer")
        skip: list[System] = []

        def failed(systems: Sequence[System], error: RunshedError) -> None:
            if not keep_going:
                raise error
            report.bad(f"{' and '.join(systems)} jobs can't run here yet, so they {self._meanwhile(*systems)}: "
                       f"{error}")
            skip.extend(systems)

        if self._platform == "win32":
            off = _windows.features_off(self._runner, self.settings.serve, report, failed)
            if off:
                try:
                    _windows.turn_on(self._runner, off, report, elevate=elevate)
                    return True
                except RunshedError as e:
                    failed(off, e)
        steps: list[tuple[System, Callable[[Report, bool], bool]]] = [
            (System.WINDOWS, lambda report, elevate: _windows.setup(
                self._runner, self._http, self.data_dir, self.settings.windows, report)),
            (System.LINUX, lambda report, elevate: _linux.setup(self.linux(), report, elevate=elevate)),
            (System.MACOS, lambda report, elevate: _macos.setup(
                self._runner, self._http, self.data_dir, self.macos(), report, elevate=elevate))]
        for system, step in steps:
            if system not in self.settings.serve or system in skip:
                continue
            try:
                if step(report, elevate):
                    return True
            except RunshedError as e:
                failed([system], e)
        return False

    # ---- the GitHub App ----

    def app_from_manifest(self, code: str) -> tuple[int, str]:
        """Takes over the App GitHub created from the manifest; returns its ID and the page that installs it."""
        app_id, slug, pem = _github.convert_manifest(self._http, code)
        _github.store(self.data_dir, app_id, pem)
        return app_id, f"https://github.com/apps/{slug}/installations/new"

    def connect_app(self, app_id: int, key_file: Path) -> AppInfo:
        """Stores an App made by hand, or this computer's own key of an App; returns it as GitHub knows it. It signs
        in with the key first, so one that doesn't work is never stored and never replaces one that does."""
        try:
            pem = key_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise SettingsError([f"the key {key_file} can't be read: {e}"]) from None
        _github.check_key(app_id, pem)
        given = _github.StoredApp(app_id, key_file)
        try:
            info = GitHub(self._http, [given], clock=self._clock).info(given)
        except GitHubError as e:
            raise GitHubError(f"{e}\nThe key was not stored: check that {app_id} is the App's ID, and that the key is "
                              "one of that App's") from e
        _github.store(self.data_dir, app_id, pem)
        return info

    # ---- the service ----

    def serve(self, *, ticks: int | None = None, echo: TextIO | None = None) -> None:
        """The loop the service runs, or a container's command. echo: where the log goes too (standard output).
        ticks: stop after that many (tests)."""
        lock = _service.SingleInstance(self.data_dir)
        log = _service.logger(self.data_dir, echo)
        stop = _service.stop_file(self.data_dir)
        stop.unlink(missing_ok=True)
        phase = "starting"   # until the first tick ends: it calls GitHub several times for each repo
        written = 0.0

        def progress() -> bool:
            """Between repos of a long pass: keeps the state fresh, so start, status and stop see the service up,
            and ends the pass when stop asks."""
            nonlocal written
            if self._clock() - written >= STATE_SECONDS:
                write(running=True)
            return not stop.exists()

        def write(*, running: bool) -> None:
            nonlocal written
            self._write_state(fleet, running=running, phase=phase if running else "stopped")
            written = self._clock()

        fleet = Fleet(self.settings, self.github(), self.backends(), host_name(),
                      lambda level, text: log.log(_LEVELS.get(level, 20), text),
                      ident=computer_id(self.data_dir), clock=self._clock,
                      runner_check=self.runner_check, progress=progress)
        # launchd, systemd and docker stop serve with SIGTERM: stop as stop does, heartbeat off first
        previous = signal.signal(signal.SIGTERM, lambda *_: stop.write_text("stop\n", encoding="utf-8"))
        power = self._power or _power.for_platform(self._platform)
        try:
            power.watch(fleet.asleep, fleet.woke)
        except OSError as e:
            log.warning(f"can't hear when this computer sleeps ({e}): jobs queued as it sleeps wait for it")
        old = (_service.read_state(self.data_dir) or {}).get("handles", {})
        fleet.clean_up({System(k): list(v) for k, v in old.items() if k in System._value2member_map_})
        log.info(f"serving {', '.join(s.value for s in self.settings.serve)} jobs of {self.repos_from()}")
        write(running=True)   # up, with its repos: what start waits for, before the slow first pass
        count = 0
        try:
            fleet.remove_old_runners()
            while not stop.exists() and (ticks is None or count < ticks):
                count += 1
                try:
                    fleet.tick()
                    power.keep_awake(fleet.working)
                except Exception as e:  # noqa: BLE001 (the service keeps going; the log says why)
                    log.exception(f"tick failed: {e}")
                phase = "serving"
                write(running=True)
                for _ in range(self.settings.poll_seconds):
                    if stop.exists() or (ticks is not None and count >= ticks):
                        break
                    self._sleep(1)
        finally:
            log.info("stopping: heartbeat off, deleting VMs")
            fleet.stop(sleep=self._sleep)
            power.keep_awake(False)
            write(running=False)
            stop.unlink(missing_ok=True)
            signal.signal(signal.SIGTERM, previous)
            lock.release()

    def _write_state(self, fleet: Fleet, *, running: bool, phase: str) -> None:
        _service.write_state(self.data_dir, {
            "pid": os.getpid(), "running": running, "phase": phase, "updated": self._clock(),
            "serve": [s.value for s in self.settings.serve], "repos": list(fleet.repos),
            "handles": fleet.handles(), **fleet.view()})

    def repos_from(self) -> str:
        """Where the served repos come from, in words."""
        return repos_from(self.settings.repos)

    def _check_heartbeat_cost(self, report: Report, repos: int, owner: str = "") -> None:
        """The heartbeat writes to every served repo, for each system, every heartbeat_seconds, and once more for a
        system with an overflow limit (its count of waiting jobs): past half the App's limit (which the other
        machines share) say to slow it down. owner: the account whose App this is, when there are several (each has
        its own limit)."""
        if not repos:
            return
        every = self.settings.heartbeat_seconds
        counted = sum(1 for system in self.settings.serve if self.settings.overflow_after(system) is not None)
        writes = round(3600 / every * repos * (len(self.settings.serve) + counted))
        of = f" of {owner}" if owner else ""
        count = f", {counted} with its count of waiting jobs" if counted else ""
        said = (f"the heartbeat: about {writes} writes an hour ({repos} repos{of}, {len(self.settings.serve)} "
                f"systems{count}, every {every} s), of {'its' if owner else 'the'} App's {APP_CALLS_AN_HOUR} calls "
                "an hour")
        if writes > APP_CALLS_AN_HOUR / 2:
            report.warn(f"{said}, which your other machines share: raise [service] heartbeat_seconds (jobs then "
                        f"take longer to go to GitHub's runners after a crash, with the fallback on)")
        else:
            report.good(said)

    def fallback(self) -> dict[str, bool]:
        """Each served system's fallback setting: True sends its jobs to GitHub's runners while this computer is off,
        False makes them wait."""
        return {s.value: self.settings.fallback(s) for s in self.settings.serve}

    def _meanwhile(self, *systems: System) -> str:
        """What the systems' jobs do while this computer doesn't run them, in words."""
        ways = {self.settings.fallback(s) for s in systems}
        if len(ways) > 1:
            return "wait or go to GitHub's runners, as each one's fallback says"
        return "go to GitHub's runners" if ways == {True} else "wait"

    def fallback_words(self) -> str:
        """Where the served systems' jobs go while this computer is off, in words."""
        return fallback_words(self.fallback())

    def _can_start(self) -> dict[System, str]:
        """What start would stop on: no App, or no system ready. Returns why each system that isn't ready isn't: the
        service runs the others, and its jobs wait until it is (or go to GitHub's runners, with the fallback on)."""
        self.github()  # the App is there
        why = {system: reason for system, backend in self.backends().items()
               if (reason := backend.ready()) is not None}
        if len(why) == len(self.settings.serve):
            raise SettingsError([f"{system}: {reason}" for system, reason in why.items()])
        return why

    def running(self) -> bool:
        """Whether the service runs now."""
        return self._running(self.data_dir)

    def _running(self, folder: Path) -> bool:
        """Whether a service writes its state in folder now."""
        state = _service.read_state(folder) or {}
        updated = float(state.get("updated", 0) or 0)
        return bool(state.get("running")) and self._clock() - updated < max(3 * self.settings.poll_seconds, 90)

    def start(self, report: Report) -> None:
        task = self._service()
        report.section("Service")
        for system, why in self._can_start().items():
            report.warn(f"not serving {system} jobs, which {self._meanwhile(system)}: {why}")
        if (Path(sys.prefix) / "pyvenv.cfg").is_file() and (Path(sys.prefix).parent / "pyproject.toml").is_file():
            report.warn("running from a checkout: the task runs this checkout's environment (uv tool install the "
                        "package for a service that doesn't change with the checkout)")
        task.install(_service.serve_command(self.settings.config, self.data_dir))
        since = self._clock()
        task.start()
        for _ in range(30):
            state = _service.read_state(self.data_dir)
            if state and state.get("running") and float(state.get("updated", 0)) >= since:
                repos = state.get("repos", [])
                report.good(f"serving {', '.join(state.get('serve', []))} jobs of {len(repos)} repos "
                            f"({task.kind} {_service.TASK}, {task.when})")
                if not repos:
                    report.warn("no repos to serve yet: install the App on your private repos (runshed test says "
                                "where)")
                return
            self._sleep(1)
        report.bad(f"the service didn't start within 30 seconds: see {_service.log_file(self.data_dir)}")

    def restart(self, report: Report) -> None:
        """Stops the service and starts it again, but only once start's needs are met: a running service is left
        alone when it couldn't start again."""
        self._service()
        try:
            self._can_start()
        except SettingsError as e:
            raise SettingsError([*e.problems, "the service was left as it was"]) from None
        self.stop(report)
        self.start(report)

    def stop(self, report: Report) -> None:
        """Asks serve to stop through the stop file. Without a service (a container), it stops serve all the same,
        which ends the container."""
        task = self._task
        if task is None and not self._platform.startswith("linux"):
            self._service()   # says why there is none
        report.section("Service")
        folder = self.data_dir
        state = _service.read_state(folder)
        if not state or not state.get("running"):
            if task is not None:
                task.end()
            report.good("not running")
            return
        _service.stop_file(folder).write_text("stop\n", encoding="utf-8")
        for _ in range(90):
            state = _service.read_state(folder)
            if state and not state.get("running"):
                report.good(f"stopped, VMs deleted: {self.fallback_words()}")
                return
            self._sleep(1)
        if task is None:
            report.bad("it didn't stop within 90 seconds: stop its process (in a container, docker stop); VMs may be "
                       "left, and the next serve deletes them")
            return
        task.end()
        report.warn("it didn't stop within 90 seconds, so its task was ended: VMs may be left, and the next start "
                    "deletes them")

    # ---- status and test ----

    def status(self) -> dict[str, Any]:
        folder = self.data_dir
        state = _service.read_state(folder) or {}
        now = self._clock()
        updated = float(state.get("updated", 0) or 0)
        fresh = self._running(folder)
        return {
            "task": self._task.state() if self._task is not None else None,
            "service": self._task.kind if self._task is not None else None,
            "running": fresh,
            "phase": state.get("phase", "serving") if fresh else None,
            "updated_seconds_ago": round(now - updated) if updated else None,
            "heartbeat_seconds_ago": round(now - float(state["last_heartbeat"])) if state.get("last_heartbeat")
            else None,
            "systems": state.get("serve", [s.value for s in self.settings.serve]),
            "repos": state.get("repos", []) if fresh else [],
            "repos_filter": list(self.settings.repos),
            "ready": state.get("ready", {}),
            "fallback": self.fallback(),
            "stale_seconds": self.settings.stale_seconds,
            "slots": state.get("slots", []),
            "log": str(_service.log_file(folder)),
        }

    def test(self, report: Report, *, probe: bool = True, workflow: bool = False, probe_timeout: float = 900
             ) -> None:
        """Checks the settings, the App, the repos and this computer; then (probe) boots a fresh VM on each system
        served and runs the checks a job would in it; and (workflow) runs the probe workflow and the languages
        workflow in [github] probe_repo through GitHub, on the running service."""
        report.section("Settings")
        report.good(f"serves {', '.join(s.value for s in self.settings.serve)} jobs of {self.repos_from()}")
        report.good(self.fallback_words())
        for system in self.settings.serve:
            unused = self.settings.overflow_unused(system)
            if unused is not None:
                report.warn(f"[{system}] overflow_after = {unused} does nothing, as [{system}] fallback is off: "
                            f"{system} jobs wait for this computer however many are queued. Set fallback = true "
                            "too, or take overflow_after out")
        report.section("GitHub App")
        github = self.github()
        infos = self._test_apps(report, github)
        report.section("Repos")
        chosen = _github.served(github.installed_repos(), self.settings.repos)
        for repo in chosen.repos:
            try:
                github.runners(repo)
                report.good(f"{repo}: private, and the App can manage its runners")
                _repos.check_shared_settings(report, github, self.settings, repo)
            except GitHubError as e:
                report.bad(f"{repo}: {e}")
        for repo in chosen.public:
            # One you named is a mistake to fix; one the App merely reaches (All repositories) is only skipped
            if self.settings.repos:
                report.bad(f"{repo} is public: runshed never serves it")
            else:
                report.warn(f"{repo} is public: runshed never serves it")
        for repo in chosen.missing:
            report.bad(f"{repo} is in [github] repos, but no App here is installed on it: "
                       f"{_repos.install_hint(github, repo.split('/')[0])}")
        if not chosen.repos:
            pages = ", ".join(f"{i.owner}'s at {_github.install_url(i.slug)}" for i in infos)
            report.bad(f"no repos to serve: install the App on your private repos ({pages})")
        if chosen.repos and any(self.fallback().values()):   # the pick job is only for the fallback
            _repos.check_pick_access(report, github)
        per_owner = Counter(repo.split("/")[0] for repo in chosen.repos)
        for owner, count in per_owner.items():
            self._check_heartbeat_cost(report, count, owner if len(per_owner) > 1 else "")
        self._test_runner_age(report)
        report.section("This computer")
        for system, backend in self.backends().items():
            why = backend.ready()
            if why is None:
                report.good(f"{system} sandboxes can start")
            else:
                report.bad(f"{system}: {why}")
        host = self.linux().host if System.LINUX in self.settings.serve else None
        if host is not None and host.systemd:   # a container has no lingering: it runs serve itself
            if host.lingers():
                report.good("lingering is on: the service starts at boot, without anyone signed in")
            else:
                report.bad(f"lingering is off, so the service runs only while you're signed in: sudo loginctl "
                           f"enable-linger {host.user} (runshed setup does it)")
        status = self.status()
        if status["running"]:
            beat = status["heartbeat_seconds_ago"]
            starting = (f", starting: its first pass over {len(status['repos'])} repos"
                        if status["phase"] == "starting" else "")
            report.good(f"the service runs{starting} "
                        f"({'no heartbeat yet' if beat is None else f'heartbeat {beat} s ago'})")
        else:
            report.bad("the service isn't running: runshed start")
        if probe:
            self._check_vms(report)
        if workflow:
            self._probe(report, github, probe_timeout)

    def _check_vms(self, report: Report) -> None:
        """A fresh VM on each system this computer serves, with the checks a job would run in it, then deleted:
        no repo, no runner, no workflow. A system that isn't ready was already reported."""
        report.section("A fresh VM on each system")
        public = self._public_ports(report)
        ready = {system: backend for system, backend in self.backends().items() if backend.ready() is None}
        gateway = self._gateway_ports(report) if System.LINUX in ready else []
        with HostListener() as listener:
            for system, backend in ready.items():
                self._check_vm(report, system, backend, listener, public, gateway)

    def _public_ports(self, report: Report) -> list[str]:
        """This computer's public address, which every VM is kept from, and its ports that answer from here, as
        address:port: a router's NAT loopback would send a VM's connection to them home (_public)."""
        try:
            found = self.public()
        except RunshedError as e:
            report.bad(f"{e}: no Windows or macOS job runs until it can be")
            return []
        answered = self._answering(found, _public.PORTS)
        if answered:
            report.good(f"the public address {', '.join(found)} answers from here on {', '.join(answered)}: each VM "
                        "tries them")
        else:
            report.good(f"the public address {', '.join(found)} answers from here on none of the ports tried, so the "
                        "check that a VM can't reach it proves less")
        return answered

    def _gateway_ports(self, report: Report) -> list[str]:
        """This computer's default gateway, the router or the computer under a VM, and its ports that answer from
        here, as address:port, which a Linux VM tries (_gateway). sbx accepts a sandbox's every connection and then
        drops it, so only a port that answers proves anything."""
        found = _gateway.default(self._platform, self._runner)
        if found is None:
            report.warn("can't find this computer's default gateway, so the Linux VM doesn't try it")
            return []
        answered = self._answering([found], _gateway.PORTS)
        if answered:
            report.good(f"the default gateway {found} answers from here on {', '.join(answered)}: the Linux VM tries "
                        "them")
        else:
            report.warn(f"the default gateway {found} answers from here on none of the ports tried, so the check that "
                        "a Linux VM can't reach it proves nothing")
        return answered

    def _check_vm(self, report: Report, system: System, backend: Backend, listener: HostListener,
                  public: Sequence[str] = (), gateway: Sequence[str] = ()) -> None:
        started = self._clock()
        try:
            handle = backend.boot(f"runshed-{host_name()}-test-{secrets.token_hex(3)}")
        except RunshedError as e:
            report.bad(f"{system}: a VM didn't boot: {e}")
            return
        listener.take()
        try:
            found = backend.probe(handle, VM_CHECK_SECONDS, listener.port, public, gateway)
        except RunshedError as e:
            found = [(False, str(e))]
        finally:
            backend.destroy(handle)
        reached = listener.take()
        if reached:
            found.append((False, f"reached runshed's listener on this computer (port {listener.port}), from "
                                 f"{', '.join(sorted(set(reached)))}"))
        elif system is not System.WINDOWS:   # Windows checks the host another way (_listener)
            found.append((True, f"not this computer: runshed's listener on port {listener.port} got no connection"))
        report.say(f"{system}: booted, checked and deleted a VM in {self._clock() - started:.0f} s")
        for ok, text in found:
            if ok:
                report.good(f"{system}: {text}")
            else:
                report.bad(f"{system}: {text}")

    # ---- one repo ----

    def repo_check(self, report: Report, repo: str, clone: Path) -> None:
        """repo check: whether repo is set up to run its jobs here (_repos.check)."""
        _repos.check(self.github(), self.settings, self._runner, report, repo, clone)

    def repo_add(self, report: Report, repo: str, clone: Path) -> str:
        """repo add: repo check, then what to change in clone's workflows (_repos.add); "" for nothing."""
        return _repos.add(self.github(), self.settings, self._runner, report, repo, clone)

    def _test_apps(self, report: Report, github: GitHub) -> list[AppInfo]:
        """Each App stored here: that it signs in, its permissions, and one per account. Returns those that sign
        in. An App made before runshed asked for Pull requests works without it, so that one missing is a warning,
        and nothing at all with the check that needs it turned off ([service] cancel_conflicted_runs). A permission
        added to an App later counts only once its installation has accepted it: until then GitHub refuses the
        calls that need it, so each is checked on the installation too."""
        infos: list[AppInfo] = []
        for app in _github.stored(self.data_dir):
            try:
                info = github.info(app)
            except GitHubError as e:
                report.bad(f"App {app.app_id} can't sign in ({e}): if it's gone from GitHub, delete its key "
                           f"({app.key_file})")
                continue
            infos.append(info)
            report.good(f"App {info.slug} of {info.owner}; pick its repos at {_github.install_url(info.slug)}")
            try:
                accepted = github.accepted(app)
            except GitHubError:
                accepted = None   # the installation's own problems are reported with the repos, below
            for name, level in _github.PERMISSIONS.items():
                has = info.permissions.get(name)
                if has == level or (level == "read" and has == "write"):
                    got = level if accepted is None else accepted.get(name)
                    if got == level or (level == "read" and got == "write"):
                        continue
                    waits = (f"App {info.slug} has {name}: {level}, but its installation hasn't accepted it (it has "
                             f"{got or 'none'}): open {_github.install_url(info.slug)} and accept the new permission")
                    if name != _github.PULLS_PERMISSION:
                        report.bad(waits)
                    elif self.settings.cancel_conflicted_runs:
                        report.warn(f"{waits}, then runshed restart. Until then a queued run of a pull request "
                                    "with a merge conflict isn't cancelled")
                    continue
                if name != _github.PULLS_PERMISSION:
                    report.bad(f"App {info.slug} needs {name}: {level} (it has {has or 'none'}); change it in the "
                               "App's settings, then accept the new permissions on its installation")
                elif self.settings.cancel_conflicted_runs:
                    report.warn(f"App {info.slug} has no {name}: {level}, so a queued run of a pull request with a "
                                "merge conflict isn't cancelled: set Pull requests to Read-only in the App's "
                                "settings, accept the new permission on its installation, then runshed restart (or "
                                "set [service] cancel_conflicted_runs = false)")
        keys = {app.app_id: app.key_file for app in _github.stored(self.data_dir)}
        owners = Counter(i.owner.lower() for i in infos)
        for info in infos:
            serving = github.app_for(info.owner) if owners[info.owner.lower()] > 1 else None
            if serving is not None and serving.app_id != info.app_id:
                report.warn(f"App {info.slug} belongs to {info.owner} too, whose repos App {serving.app_id} serves: "
                            f"delete its key ({keys[info.app_id]})")
        return infos

    def _test_runner_age(self, report: Report) -> None:
        pinned = self.settings.runner_version
        try:
            newer = _pin.newer_runner(self._http, pinned)
        except (GitHubError, NotRunning) as e:
            report.warn(f"couldn't check for a newer Actions runner: {e}")
            return
        if newer is None:
            report.good(f"Actions runner {pinned} is the newest")
            return
        days = (datetime.fromtimestamp(self._clock(), UTC) - newer.published).days
        text = (f"Actions runner {pinned} is pinned and {newer.version} came out {days} days ago: GitHub stops sending "
                f"jobs to older runners after {_pin.RUNNER_LIFE.days} days, and the service stops taking them after "
                f"{_pin.RUNNER_STOP.days} ({UPDATE_RUNNER})")
        if days >= _pin.RUNNER_STOP.days:
            report.bad(text)
        elif days >= RUNNER_WARN_DAYS:
            report.warn(text)
        else:
            report.good(f"Actions runner {pinned} ({newer.version} came out {days} days ago)")

    def runner_check(self) -> tuple[float, str] | None:
        """For the service: when it must stop taking jobs because GitHub won't send them to the pinned runner, and
        why; None while the pinned runner is the newest."""
        newer = _pin.newer_runner(self._http, self.settings.runner_version)
        if newer is None:
            return None
        return newer.stops.timestamp(), (
            f"Actions runner {newer.pinned} is too old: {newer.version} came out on {newer.published:%Y-%m-%d}, and "
            f"GitHub stops sending jobs to a runner {_pin.RUNNER_LIFE.days} days after a newer one ({UPDATE_RUNNER})")

    def _probe(self, report: Report, github: GitHub, timeout: float) -> None:
        report.section("Probe workflow")
        repo = self.settings.probe_repo
        if not repo:
            report.bad("--workflow needs [github] probe_repo: a private repo with the probe workflow")
            return
        status = self.status()
        if not status["running"]:
            report.bad("the probe needs the service running")
            return
        ref = str(github.repo(repo).get("default_branch", "main"))
        # Another computer serving the same system can have an idle runner that GitHub gives the job to
        mine = runner_prefix(host_name(), computer_id(self.data_dir))
        for system in self.settings.serve:
            started = self._clock()
            # Only the run this dispatch started: another computer may start one at the same time
            run_id, url = github.dispatch(repo, PROBE_WORKFLOW, ref, {"system": system.value})
            if not self._wait_for_run(github, repo, run_id, started, started + timeout):
                report.bad(f"{system}: the probe didn't finish within {timeout / 60:g} minutes ({url})")
                continue
            # A run whose jobs were all skipped (a probe workflow without this system's job) can still say success
            job = next((j for j in github.run_jobs(repo, run_id) if j.get("name") == system.value), None)
            if job is None or job.get("conclusion") == "skipped":
                report.bad(f"{system}: the probe workflow in {repo} has no {system} job that ran: copy "
                           f"examples/{PROBE_WORKFLOW} from runshed ({url})")
                continue
            runner = str(job.get("runner_name") or "")
            if not runner.startswith(mine):
                elsewhere = f"on {runner or 'no runner'}, not on this computer ({mine}...)"
                if job.get("conclusion") == "success":
                    report.warn(f"{system}: the probe passed {elsewhere}, so it checked another computer: GitHub gives "
                                f"a job to any idle runner with its label; run the test again ({url})")
                else:
                    report.bad(f"{system}: probe {job.get('conclusion')} {elsewhere} ({url})")
            elif job.get("conclusion") == "success":
                report.good(f"{system}: probe passed on {runner} ({url})")
            else:
                report.bad(f"{system}: probe {job.get('conclusion')} on {runner} ({url})")
        self._languages(report, github, repo, ref, mine, timeout * 2)

    def _languages(self, report: Report, github: GitHub, repo: str, ref: str, mine: str, timeout: float) -> None:
        """Runs the languages workflow on each system served: a job per language set up as on GitHub's runners, each
        listed language's job on this computer's runners, with how long its setup and the whole job took."""
        report.section("Languages workflow")
        if not github.has_workflow(repo, LANGUAGES_WORKFLOW):
            report.warn(f"{repo} has no {LANGUAGES_WORKFLOW}, so the languages aren't checked: copy "
                        f"examples/{LANGUAGES_WORKFLOW} from runshed")
            return
        wanted = list(self.settings.languages)
        for system in self.settings.serve:
            started = self._clock()
            run_id, url = github.dispatch(repo, LANGUAGES_WORKFLOW, ref, {
                "system": system.value, "runner": "runshed", "languages": json.dumps(wanted)})
            if not self._wait_for_run(github, repo, run_id, started, started + timeout):
                report.bad(f"{system}: the languages workflow didn't finish within {timeout / 60:g} minutes ({url})")
                continue
            jobs = {str(j.get("name")): j for j in github.run_jobs(repo, run_id)}
            unchecked = [name for name in wanted if name not in jobs]
            if unchecked:
                report.warn(f"{system}: {LANGUAGES_WORKFLOW} has no job for {', '.join(unchecked)}, so "
                            f"{'it isn' if len(unchecked) == 1 else 'they aren'}'t checked ({url})")
            for name in (n for n in wanted if n in jobs):
                job, runner = jobs[name], str(jobs[name].get("runner_name") or "")
                setup = sum(_github.seconds(s) for s in job.get("steps") or []
                            if isinstance(s, dict) and str(s.get("name", "")).startswith("Install"))
                took = f"set up in {setup:.0f} s, the job took {_github.seconds(job):.0f} s"
                if job.get("conclusion") != "success":
                    report.bad(f"{system}: {name} {job.get('conclusion')} on {runner or 'no runner'} ({url})")
                elif not runner.startswith(mine):
                    report.warn(f"{system}: {name} passed on {runner}, not on this computer ({mine}...), so it "
                                f"checked another computer; {took} ({url})")
                else:
                    report.good(f"{system}: {name} {took}")

    def _wait_for_run(self, github: GitHub, repo: str, run_id: int, started: float, deadline: float) -> bool:
        """Whether the run, dispatched at started, completed before the deadline. GitHub can answer 404 for a run
        it has just started: that's waited out for RUN_SHOWN_SECONDS, and after that it's GitHub's error, as for a
        repo the App can't read."""
        while self._clock() < deadline:
            shown = self._clock() >= started + RUN_SHOWN_SECONDS
            if github.run_state(repo, run_id, missing_ok=not shown)[0] == "completed":
                return True
            self._sleep(10)
        return False

    # ---- pins ----

    def pin(self, config: Path, *, dry_run: bool, report: Report, checksums: bool = False,
            github_token: str | None = None) -> None:
        """Writes the newest pins into config, or with checksums, each tool's sha256 for the version it pins.
        github_token: for GitHub's API (CI's GITHUB_TOKEN)."""
        http: Http = WithGitHubToken(self._http, github_token) if github_token else self._http
        if checksums:
            _pin.checksums(http, config, dry_run=dry_run, report=report)
        else:
            _pin.pin(http, self.settings, config, dry_run=dry_run, report=report)
