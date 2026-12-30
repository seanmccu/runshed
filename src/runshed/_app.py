"""What the commands do. cli.py turns arguments into calls here and prints the reports; nothing here prints."""

from __future__ import annotations

import logging
import os
import platform as platform_module
import re
import secrets
import signal
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import _checks, _github, _linux, _log, _macos, _pin, _power, _public, _repos, _service, _tools, _windows
from ._errors import GitHubError, RunshedError, SettingsError
from ._fleet import Backend, Fleet, runner_prefix
from ._github import AppInfo, GitHub
from ._http import Http, WithGitHubToken
from ._linux import SbxLinux
from ._macos import TartMacos
from ._report import Report
from ._runner import Check, Runner
from ._settings import DEBUG_ENV_VAR, Settings, System
from ._windows import WindowsSandbox

APP_NAME = "runshed"
STATE_SECONDS = 10   # how often a long pass over the repos rewrites the service's state, well within _running's limit
ID_FILE = "id"   # in the home folder: computer_id
NO_SYSTEMD = ("systemd doesn't run this computer (as in a container), so runshed has no service here: run runshed "
              "serve in the foreground, as the container's command")

NO_LINUX_ARM64 = ("this version of runshed can't run arm64 Linux jobs yet: take linux-arm64 out of [service] systems "
                  "in your config.toml")

log = logging.getLogger(__name__)


class NoLinuxArm64:
    """linux-arm64 on a Mac that serves it, until runshed can start its sandboxes there: never ready, so it gets no
    heartbeat and no VM, and setup, start and test say why."""

    system = System.LINUX_ARM64

    def ready(self) -> str | None:
        return NO_LINUX_ARM64

    def boot(self, name: str) -> str:
        raise RunshedError(NO_LINUX_ARM64)

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        raise RunshedError(NO_LINUX_ARM64)

    def probe(self, handle: str, timeout: float, port: int, public: Sequence[str] = (),
              gateway: Sequence[str] = ()) -> list[Check]:
        raise RunshedError(NO_LINUX_ARM64)

    def destroy(self, handle: str) -> None:
        """Nothing to delete: boot never starts one."""

    def setup(self, report: Report, elevate: bool) -> bool:
        raise RunshedError(NO_LINUX_ARM64)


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
        if System.LINUX_ARM64 in self.settings.serve:
            found[System.LINUX_ARM64] = NoLinuxArm64()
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
                self._runner, self._http, self.data_dir, self.macos(), report, elevate=elevate)),
            (System.LINUX_ARM64, NoLinuxArm64().setup)]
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

    def remove_app(self, report: Report, app_id: int) -> None:
        """Deletes an App's key from this computer, and says what is left to do on GitHub. Refuses while serve runs:
        it needs the key of each App it started with, to sign in and to clear its heartbeat as it stops. Without the
        last App serve can't run, so the service goes too, instead of failing at every start. A service that is still
        there afterwards keeps the key here: the command can then be run again."""
        stored = _github.stored(self.data_dir)
        found = next((app for app in stored if app.app_id == app_id), None)
        if found is None:
            raise SettingsError([f"no App {app_id} on this computer" + (", which has:" if stored else " (it has none)"),
                                 *(self._describe(app)[0] for app in stored)])
        name, info = self._describe(found)   # while its key is still here to ask GitHub with
        try:
            key = _github.fingerprint(found.key_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SettingsError):
            key = "its fingerprint can't be read"
        try:
            lock = _service.SingleInstance(self.data_dir)   # no serve runs, and none starts until this is done
        except RunshedError:
            container = "" if self.has_service else " (in a container, docker compose stop)"
            raise RunshedError(f"runshed is running, and needs its Apps' keys until it stops, so App {app_id} was not "
                               f"removed. Run runshed stop{container}, which fails the jobs running here, then "
                               "this again") from None
        try:
            last = len(stored) == 1
            if last and self._task is not None:
                self._task.remove()
                if (state := self._task.state()) is not None:
                    where = ", in a terminal opened with Run as administrator" if self._platform == "win32" else ""
                    raise RunshedError(f"the {self._task.kind} {_service.TASK} couldn't be removed (it is still there: "
                                       f"{state}), so App {app_id} was not removed either. Run this again{where}")
            _github.remove(self.data_dir, app_id)
        finally:
            lock.release()
        report.good(f"removed {name if info is not None else f'App {app_id}'} and its key from this computer")
        report.say("Left to do on GitHub" + (":" if info is not None else ", unless the App is gone from there:"))
        page = _github.app_url(info) if info is not None else "the App's settings page"
        install = _github.install_url(info.slug) if info is not None else "the App's settings page, Install App"
        report.say(f"- if another computer uses the App, delete this computer's key ({key}): {page}")
        report.say(f"- if none does, uninstall the App: {install}")
        report.say("- in each repo no computer serves now, change runs-on back to GitHub's runners")
        start = "runshed start" if self.has_service else "runshed serve (the container's command)"
        if not last:
            report.say(f"Next: {start}, to serve the other Apps' repos")
        elif self._task is not None:
            report.say(f"No App is left, so the {self._task.kind} was removed too. To serve repos here again: runshed "
                       f"app, then {start}")
        else:
            report.say(f"No App is left. To serve repos here again: runshed app, then {start}")

    def _describe(self, app: _github.StoredApp) -> tuple[str, AppInfo | None]:
        """A stored App in words, with its name and account when GitHub gives them: not for one deleted there."""
        try:
            info = GitHub(self._http, [app], clock=self._clock).info(app)
        except (RunshedError, OSError, ValueError) as e:
            return f"App {app.app_id} (GitHub didn't say whose it is: {e})", None
        return f"App {info.slug} of {info.owner} (ID {app.app_id})", info

    # ---- the service ----

    def serve(self, *, ticks: int | None = None, on_start: Callable[[], None] = lambda: None) -> None:
        """The loop the service runs, or a container's command. on_start: called once no other serve runs here, and
        before the first line of the log: it moves the log to the service's file, which only one process may write.
        ticks: stop after that many (tests)."""
        lock = _service.SingleInstance(self.data_dir)
        on_start()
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
            """Writes the state file. One that can't be written is only logged, and the next write tries again:
            Windows refuses to replace it while another program reads it, which mustn't end the jobs running here."""
            nonlocal written
            try:
                self._write_state(fleet, running=running, phase=phase if running else "stopped")
            except OSError as e:
                log.warning(f"can't write the service's state, which runshed status reads: {e}")
            written = self._clock()

        fleet = Fleet(self.settings, self.github(), self.backends(), host_name(),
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

    def start(self, report: Report, *, debug: bool = False) -> None:
        """debug: the service's log is at debug level, until it's started without."""
        task = self._service()
        report.section("Service")
        for system, why in self._can_start().items():
            report.warn(f"not serving {system} jobs, which {self._meanwhile(system)}: {why}")
        if (Path(sys.prefix) / "pyvenv.cfg").is_file() and (Path(sys.prefix).parent / "pyproject.toml").is_file():
            report.warn("running from a checkout: the task runs this checkout's environment (uv tool install the "
                        "package for a service that doesn't change with the checkout)")
        if debug:
            report.say(f"its log is at debug level, as {DEBUG_ENV_VAR} is set: runshed restart without it ends that")
        task.install(_service.serve_command(self.settings.config, self.data_dir, debug=debug))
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
        report.bad("the service didn't start within 30 seconds: serve's newest log says why, in "
                   f"{_log.folder(self.data_dir)}")

    def restart(self, report: Report, *, debug: bool = False) -> None:
        """Stops the service and starts it again, but only once start's needs are met: a running service is left
        alone when it couldn't start again."""
        self._service()
        try:
            self._can_start()
        except SettingsError as e:
            raise SettingsError([*e.problems, "the service was left as it was"]) from None
        self.stop(report)
        self.start(report, debug=debug)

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
            "log": str(_log.service_file(folder)),
        }

    def test(self, report: Report, *, probe: bool = True, workflow: bool = False, probe_timeout: float = 900
             ) -> None:
        """Checks the settings, the App, the repos and this computer; then (probe) boots a fresh VM on each system
        served and runs the checks a job would in it; and (workflow) runs the probe workflow and the languages
        workflow in [github] probe_repo through GitHub, on the running service. The checks are in _checks."""
        _checks.served(report, self.settings, self.repos_from(), self.fallback_words())
        report.section("GitHub App")
        github = self.github()
        infos = _checks.apps(report, github, self.settings, _github.stored(self.data_dir))
        _checks.repos(report, github, self.settings, infos)
        _checks.runner_age(report, self._http, self.settings.runner_version, self._clock())
        backends = self.backends()
        _checks.systems(report, backends, self.linux().host if System.LINUX in self.settings.serve else None)
        _checks.service(report, self.status())
        machine = _checks.Machine(host_name(), self._platform, self._runner, self._clock, self._sleep, self._answering)
        if probe:
            _checks.fresh_vms(report, machine, backends, self.public)
        if workflow:
            _checks.probe(report, machine, github, self.settings, running=self.running(),
                          mine=runner_prefix(host_name(), computer_id(self.data_dir)), timeout=probe_timeout)

    # ---- one repo ----

    def repo_check(self, report: Report, repo: str, clone: Path) -> None:
        """repo check: whether repo is set up to run its jobs here (_repos.check)."""
        _repos.check(self.github(), self.settings, self._runner, report, repo, clone)

    def repo_add(self, report: Report, repo: str, clone: Path) -> str:
        """repo add: repo check, then what to change in clone's workflows (_repos.add); "" for nothing."""
        return _repos.add(self.github(), self.settings, self._runner, report, repo, clone)

    def runner_check(self) -> tuple[float, str] | None:
        """For the service: when it must stop taking jobs because GitHub won't send them to the pinned runner, and
        why; None while the pinned runner is the newest."""
        newer = _pin.newer_runner(self._http, self.settings.runner_version)
        if newer is None:
            return None
        return newer.stops.timestamp(), (
            f"Actions runner {newer.pinned} is too old: {newer.version} came out on {newer.published:%Y-%m-%d}, and "
            f"GitHub stops sending jobs to a runner {_pin.RUNNER_LIFE.days} days after a newer one "
            f"({_checks.UPDATE_RUNNER})")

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
