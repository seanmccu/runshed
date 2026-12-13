"""What the commands do. cli.py turns arguments into calls here and prints the reports; nothing here prints."""

from __future__ import annotations

import os
import platform as platform_module
import re
import secrets
import shutil
import signal
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import _config, _github, _macos, _pin, _power, _service, _tools, _workflows
from ._errors import GitHubError, NotRunning, RunshedError, SettingsError
from ._fleet import Backend, Fleet
from ._github import GitHub
from ._http import Http, WithGitHubToken
from ._linux import SbxLinux
from ._macos import TartMacos
from ._report import Report
from ._runner import Runner
from ._settings import Settings, System
from ._windows import WindowsSandbox

APP_NAME = "runshed"
# The Windows Sandbox that comes with Windows; the version with the wsb command replaces it from the Microsoft Store
CLASSIC_SANDBOX = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsSandbox.exe"
PROBE_WORKFLOW = "runshed-probe.yml"
PICK_REPO = "seanmccu/runshed"   # where the pick workflow is, which a served repo's workflows call
ACCESS_SETTING = ("Settings, Actions, General, Access: \"Accessible from repositories owned by the user\"")
APP_CALLS_AN_HOUR = 5000   # a GitHub App installation's rate limit, which every machine's service shares
RUNNER_WARN_DAYS = 40   # GitHub stops sending jobs to a runner 63 days after a newer release (_pin.RUNNER_LIFE)
UPDATE_RUNNER = ("update runshed, then run runshed setup and runshed restart; Renovate's pull request has "
                 "the new runner")
VM_CHECK_SECONDS = 600   # the checks in a fresh VM (booting it has its own limit)
MACOS_FREE_GB = 80     # the base image is about 27 GB to download and 50 GB on disk
_LEVELS = {"info": 20, "warn": 30, "error": 40}


def host_name(node: str | None = None) -> str:
    """This computer's name as runner names use it: lower case letters, digits and dashes, at most 20, without the
    .local a Mac adds."""
    node = (node if node is not None else platform_module.node()).lower().removesuffix(".local")
    name = re.sub(r"[^a-z0-9-]+", "-", node).strip("-")
    return name[:20].strip("-") or "host"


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
                 home: Path | None = None) -> None:
        self.settings = settings
        self._runner = runner
        self._http = http
        self.data_dir = data_dir    # the home folder, ~/.runshed
        self._platform = platform
        self._clock = clock
        self._sleep = sleep
        self._task = _service.service_for(platform, runner, data_dir, home)
        self._power = power
    # ---- pieces ----

    def github(self) -> GitHub:
        app = _github.stored(self.data_dir)
        if app is None:
            raise SettingsError(["no GitHub App on this computer yet: run runshed app"])
        return GitHub(self._http, app, clock=self._clock)

    def tools(self) -> Path | None:
        return _tools.ready(self.data_dir, self.settings.windows)

    def backends(self) -> dict[System, Backend]:
        w = self.settings.windows
        found: dict[System, Backend] = {}
        if System.WINDOWS in self.settings.serve:
            found[System.WINDOWS] = WindowsSandbox(self._runner, self.tools, w.memory_mb, w.dns, sleep=self._sleep)
        if System.LINUX in self.settings.serve:
            found[System.LINUX] = self.linux()
        if System.MACOS in self.settings.serve:
            found[System.MACOS] = self.macos()
        return found

    def linux(self) -> SbxLinux:
        return SbxLinux(self._runner, self.settings.linux)

    def macos(self) -> TartMacos:
        return TartMacos(self._runner, self.data_dir, self.settings.macos, sleep=self._sleep)

    def _service(self) -> _service.Service:
        if self._task is None:
            raise RunshedError("runshed runs as a service on Windows and macOS only")
        return self._task

    # ---- setup ----

    def _is_admin(self) -> bool:
        out = self._runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                "([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::"
                                "GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"],
                               check=False, timeout=60).stdout.strip()
        return out == "True"

    def setup(self, report: Report, *, elevate: bool = False, keep_going: bool = False) -> bool:
        """What this computer needs for the systems it serves: for Windows, Windows Sandbox turned on (elevated, then
        a reboot) and the tools downloaded; for Linux, the sbx template built; for macOS, Tart and softnet downloaded
        and the base VM built. Returns True when a reboot is needed before the rest.
        elevate: ask for the rights a step needs (Windows' permission prompt; sudo on a Mac, which asks for the
        password) instead of saying what to run. keep_going: a system that can't be set up is reported and the
        others are set up all the same (its jobs go to GitHub's runners)."""
        if not self.settings.serve:
            raise RunshedError("this computer serves no system: runshed runs Windows and Linux jobs on Windows, "
                                 "macOS jobs on a Mac")
        steps: list[tuple[System, Callable[[Report, bool], bool]]] = [
            (System.WINDOWS, self._setup_windows), (System.LINUX, self._setup_linux),
            (System.MACOS, self._setup_macos)]
        for system, step in steps:
            if system not in self.settings.serve:
                continue
            try:
                if step(report, elevate):
                    return True
            except RunshedError as e:
                if not keep_going:
                    raise
                report.bad(f"{system} jobs can't run here yet, so they go to GitHub's runners: {e}")
        return False

    def _setup_macos(self, report: Report, elevate: bool) -> bool:
        report.section("Tart and softnet")
        _macos.prepare(self._http, self.data_dir, self.settings.macos, report)
        report.section("macOS base VM (Tart)")
        macos = self.macos()
        if elevate and not _macos.setuid_root(macos.softnet):
            report.say("softnet must be owned by root with the setuid bit to filter the VMs' network: sudo asks for "
                       "your password")
            for command in (["sudo", "chown", "root:wheel", str(macos.softnet)],
                            ["sudo", "chmod", "u+s", str(macos.softnet)]):
                if self._runner.interactive(command) != 0:
                    raise RunshedError(f"{' '.join(command[:3])} ... failed")
            report.good("softnet can filter the VMs' network")
        if macos.base not in macos.vms():
            home = _macos.tart_home(self.data_dir)
            home.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(home).free // 10**9
            if free < MACOS_FREE_GB and self.settings.macos.base_image not in macos.vms("oci"):
                raise RunshedError(f"building the macOS base VM needs about {MACOS_FREE_GB} GB free; "
                                     f"{home} has {free} GB")
            if self.settings.macos.base_image not in macos.vms("oci"):
                report.say("downloading the macOS image (about 27 GB) for the base VM")
        macos.build(report)
        return False

    def _setup_linux(self, report: Report, elevate: bool) -> bool:
        report.section("Linux template (sbx)")
        try:
            self.linux().build(report)
        except NotRunning:
            raise RunshedError("sbx isn't installed: install Docker Sandboxes and run sbx login, or serve Windows "
                                 "only ([service] systems = [\"windows\"] in your config.toml)") from None
        return False

    def _setup_windows(self, report: Report, elevate: bool) -> bool:
        report.section("Windows Sandbox")
        try:
            self._runner.run(["wsb", "list"], timeout=60)
            report.good("Windows Sandbox is on")
        except (NotRunning, RunshedError):
            if CLASSIC_SANDBOX.is_file():
                raise RunshedError("Windows Sandbox is on, but not the version with the wsb command. Open Windows "
                                     "Sandbox once from the Start menu: it updates itself from the Microsoft Store "
                                     "(a minute or two). Close it, then run runshed setup again") from None
            enable = ("Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All "
                      "-NoRestart | Out-Null")
            if self._is_admin():
                self._runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", enable],
                                 timeout=900)
            elif elevate:
                report.say("turning on Windows Sandbox: Windows asks for your permission")
                done = self._runner.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "$p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
                     f"-ArgumentList '-NoProfile','-NonInteractive','-Command','{enable}'; exit $p.ExitCode"],
                    check=False, timeout=900)
                if not done.ok:
                    raise RunshedError(f"Windows Sandbox wasn't turned on (was the prompt declined?): "
                                         f"{(done.stderr or done.stdout).strip()[:300]}") from None
            else:
                raise RunshedError("Windows Sandbox is off. Turning it on needs an elevated terminal (Run as "
                                     "administrator): run runshed setup there, then reboot") from None
            report.warn("Windows Sandbox turned on: reboot, then run this again (it needn't be elevated)")
            return True
        report.section("Tools for the sandboxes")
        _tools.prepare(self._http, self.data_dir, self.settings.windows, report)
        return False

    # ---- the GitHub App ----

    def app_from_manifest(self, code: str) -> tuple[int, str]:
        """Takes over the App GitHub created from the manifest; returns its ID and the page that installs it."""
        app_id, slug, pem = _github.convert_manifest(self._http, code)
        _github.store(self.data_dir, app_id, pem)
        return app_id, f"https://github.com/apps/{slug}/installations/new"

    def connect_app(self, app_id: int, key_file: Path) -> str:
        """Stores an App made by hand, or this computer's own key of the App; returns its name."""
        _github.store(self.data_dir, app_id, key_file.read_text(encoding="utf-8"))
        return self.github().slug()

    # ---- the service ----

    def serve(self, *, ticks: int | None = None) -> None:
        """The loop the service runs. ticks: stop after that many (tests)."""
        lock = _service.SingleInstance(self.data_dir)
        log = _service.logger(self.data_dir)
        stop = _service.stop_file(self.data_dir)
        stop.unlink(missing_ok=True)
        fleet = Fleet(self.settings, self.github(), self.backends(), host_name(),
                      lambda level, text: log.log(_LEVELS.get(level, 20), text), clock=self._clock,
                      runner_check=self.runner_check)
        # launchd stops a LaunchAgent with SIGTERM (bootout, signing out): stop as stop does, heartbeat off first
        previous = signal.signal(signal.SIGTERM, lambda *_: stop.write_text("stop\n", encoding="utf-8"))
        power = self._power or _power.for_platform(self._platform)
        try:
            power.watch(fleet.asleep, fleet.woke)
        except OSError as e:
            log.warning(f"can't hear when this computer sleeps ({e}): jobs queued as it sleeps wait for it")
        old = (_service.read_state(self.data_dir) or {}).get("handles", {})
        fleet.clean_up({System(k): list(v) for k, v in old.items() if k in System._value2member_map_})
        log.info(f"serving {', '.join(s.value for s in self.settings.serve)} jobs of {self.repos_from()}")
        count = 0
        try:
            while not stop.exists() and (ticks is None or count < ticks):
                count += 1
                try:
                    fleet.tick()
                    power.keep_awake(fleet.working)
                except Exception as e:  # noqa: BLE001 (the service keeps going; the log says why)
                    log.exception(f"tick failed: {e}")
                self._write_state(fleet, running=True)
                for _ in range(self.settings.poll_seconds):
                    if stop.exists() or (ticks is not None and count >= ticks):
                        break
                    self._sleep(1)
        finally:
            log.info("stopping: heartbeat off, deleting VMs")
            fleet.stop(sleep=self._sleep)
            power.keep_awake(False)
            self._write_state(fleet, running=False)
            stop.unlink(missing_ok=True)
            signal.signal(signal.SIGTERM, previous)
            lock.release()

    def _write_state(self, fleet: Fleet, *, running: bool) -> None:
        _service.write_state(self.data_dir, {
            "pid": os.getpid(), "running": running, "updated": self._clock(),
            "serve": [s.value for s in self.settings.serve], "repos": list(fleet.repos),
            "handles": fleet.handles(), **fleet.view()})

    def repos_from(self) -> str:
        """Where the served repos come from, in words."""
        return repos_from(self.settings.repos)

    def _check_heartbeat_cost(self, report: Report, repos: int) -> None:
        """The heartbeat writes to every served repo, for each system, every heartbeat_seconds: past half the App's
        limit (which the other machines share) say to slow it down."""
        if not repos:
            return
        every = self.settings.heartbeat_seconds
        writes = round(3600 / every * repos * len(self.settings.serve))
        said = (f"the heartbeat: about {writes} writes an hour ({repos} repos, {len(self.settings.serve)} systems, "
                f"every {every} s), of the App's {APP_CALLS_AN_HOUR} calls an hour")
        if writes > APP_CALLS_AN_HOUR / 2:
            report.warn(f"{said}, which your other machines share: raise [service] heartbeat_seconds (jobs then "
                        f"take longer to go to GitHub's runners after a crash)")
        else:
            report.good(said)

    def fallback(self) -> dict[str, bool]:
        """Each served system's fallback setting: True sends its jobs to GitHub's runners while this computer is off,
        False makes them wait."""
        return {s.value: self.settings.fallback(s) for s in self.settings.serve}

    def fallback_words(self) -> str:
        """Where the served systems' jobs go while this computer is off, in words."""
        return fallback_words(self.fallback())

    def _can_start(self) -> dict[System, str]:
        """What start would stop on: no App, or no system ready. Returns why each system that isn't ready isn't: the
        service runs the others, and the pick job sends its jobs to GitHub's runners until it is."""
        self.github()  # the App is there
        why: dict[System, str] = {}
        if System.WINDOWS in self.settings.serve and self.tools() is None:
            why[System.WINDOWS] = "the Windows tools aren't downloaded for the current pins: run runshed setup"
        if System.LINUX in self.settings.serve:
            try:
                built = self.linux().template in self.linux().templates()
            except NotRunning:
                why[System.LINUX] = ("sbx isn't installed: install it (then runshed setup), or serve Windows only "
                                     "([service] systems = [\"windows\"])")
            else:
                if not built:
                    why[System.LINUX] = "the Linux template isn't built for the current pins: run runshed setup"
        if System.MACOS in self.settings.serve:
            reason = self.macos().ready()
            if reason is not None:
                why[System.MACOS] = f"macOS: {reason}"
        if len(why) == len(self.settings.serve):
            raise SettingsError(list(why.values()))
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
            report.warn(f"not serving {system} jobs, which go to GitHub's runners: {why}")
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
                            f"({task.kind} {_service.TASK}, at your sign-in)")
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
        task = self._service()
        report.section("Service")
        folder = self.data_dir
        state = _service.read_state(folder)
        if not state or not state.get("running"):
            task.end()
            report.good("not running")
            return
        _service.stop_file(folder).write_text("stop\n", encoding="utf-8")
        for _ in range(90):
            state = _service.read_state(folder)
            if state and not state.get("running"):
                report.good("stopped: heartbeat off (jobs go to GitHub's runners), VMs deleted")
                return
            self._sleep(1)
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
        served and runs the checks a job would in it; and (workflow) runs the probe workflow in [github]
        probe_repo through GitHub, on the running service."""
        report.section("Settings")
        report.good(f"serves {', '.join(s.value for s in self.settings.serve)} jobs of {self.repos_from()}")
        report.good(self.fallback_words())
        report.section("GitHub App")
        github = self.github()
        slug = github.slug()
        report.good(f"App {slug}; pick its repos at {_github.install_url(slug)}")
        granted = github.granted()
        for name, level in _github.PERMISSIONS.items():
            if granted.get(name) != level and not (level == "read" and granted.get(name) == "write"):
                report.bad(f"the App needs {name}: {level} (it has {granted.get(name, 'none')}); change it in the "
                           "App's settings, then accept the new permissions on its installation")
        report.section("Repos")
        chosen = _github.served(github.installed_repos(), self.settings.repos)
        for repo in chosen.repos:
            try:
                github.runners(repo)
                report.good(f"{repo}: private, and the App can manage its runners")
            except GitHubError as e:
                report.bad(f"{repo}: {e}")
        for repo in chosen.public:
            # One you named is a mistake to fix; one the App merely reaches (All repositories) is only skipped
            if self.settings.repos:
                report.bad(f"{repo} is public: runshed never serves it")
            else:
                report.warn(f"{repo} is public: runshed never serves it")
        for repo in chosen.missing:
            report.bad(f"{repo} is in [github] repos, but the App isn't installed on it: {_github.install_url(slug)}")
        if not chosen.repos:
            report.bad(f"no repos to serve: install the App on your private repos: {_github.install_url(slug)}")
        for owner in sorted({r.split("/")[0].lower() for r in chosen.repos}):
            self._check_pick_access(report, github, owner)
        self._check_heartbeat_cost(report, len(chosen.repos))
        self._test_runner_age(report)
        report.section("This computer")
        for system, backend in self.backends().items():
            why = backend.ready()
            if why is None:
                report.good(f"{system} sandboxes can start")
            else:
                report.bad(f"{system}: {why}")
        status = self.status()
        if status["running"]:
            report.good(f"the service runs (heartbeat {status['heartbeat_seconds_ago']} s ago)")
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
        for system, backend in self.backends().items():
            if backend.ready() is not None:
                continue
            started = self._clock()
            try:
                handle = backend.boot(f"runshed-{host_name()}-test-{secrets.token_hex(3)}")
            except RunshedError as e:
                report.bad(f"{system}: a VM didn't boot: {e}")
                continue
            try:
                found = backend.probe(handle, VM_CHECK_SECONDS)
            except RunshedError as e:
                found = [(False, str(e))]
            finally:
                backend.destroy(handle)
            report.say(f"{system}: booted, checked and deleted a VM in {self._clock() - started:.0f} s")
            for ok, text in found:
                if ok:
                    report.good(f"{system}: {text}")
                else:
                    report.bad(f"{system}: {text}")

    # ---- one repo ----

    def repo_check(self, report: Report, repo: str, clone: Path, *, adding: bool = False
                   ) -> list[_workflows.Job] | None:
        """Whether repo is set up to run its jobs here: private, served, able to call the pick workflow, and (read
        in clone, a local clone of it) each job's runs-on taken from the pick job. It only reports. Returns the
        workflows' jobs, or None when clone isn't a clone of repo. adding: for repo add, where no pick job yet is
        what it's there to fix, not a failure."""
        report.section(f"Repo {repo}")
        github = self.github()
        installed = github.installed_repos()
        name = next((n for n in installed if n.lower() == repo.lower()), None)
        if name is None:
            report.bad(f"{repo}: the App isn't installed on it (or it's archived, or not there): install it from "
                       f"{_github.install_url(github.slug())}")
        elif not installed[name]:
            report.bad(f"{name} is public: runshed never serves it (anyone can open a pull request there)")
        elif name not in _github.served(installed, self.settings.repos).repos:
            report.bad(f"{name} isn't in [github] repos, which narrows the repos served here: add it there, or "
                       "empty the list")
        else:
            report.good(f"{name}: private, and served here")
        self._check_pick_access(report, github, repo.split("/")[0].lower())
        report.section("Workflows")
        return self._check_workflows(report, repo, clone, adding=adding)

    def repo_add(self, report: Report, repo: str, clone: Path) -> str:
        """repo check, then what to change in clone's workflows for their jobs to run here: the pick job, pinned
        to the commit its other workflows use (else runshed's main now, from git: the App can't read commits), and
        each job's needs and runs-on. It edits nothing; "" when there's nothing to change."""
        jobs = self.repo_check(report, repo, clone, adding=True)
        if not jobs:
            return ""
        uses = next((j.uses for j in jobs if j.runs is _workflows.Runs.PICK), None)
        if uses is None:
            try:
                heads = self._runner.run(["git", "ls-remote", f"https://github.com/{PICK_REPO}.git",
                                          "refs/heads/main"], check=False, timeout=60,
                                         env={"GIT_TERMINAL_PROMPT": "0"}).stdout
            except RunshedError:
                heads = ""
            sha = next((line.split()[0] for line in heads.splitlines() if line.endswith("refs/heads/main")), None)
            ref = f"{sha} # main" if sha else "<commit>  # a commit of its main"
            uses = f"{PICK_REPO}/.github/workflows/pick.yml@{ref}"
        return _workflows.changes(jobs, uses)

    def _check_pick_access(self, report: Report, github: GitHub, owner: str) -> None:
        """Whether owner's repos can call the pick workflow: any can while it's public; while it's private, only
        its owner's, with the access setting on."""
        pick = github.call("GET", f"/repos/{PICK_REPO}", ok_statuses=(403, 404))
        if isinstance(pick, dict) and not pick.get("private"):
            report.good(f"the pick workflow ({PICK_REPO}) is public: any repo can call it")
            return
        if owner != PICK_REPO.split("/")[0].lower() or not isinstance(pick, dict):
            report.bad(f"the pick workflow ({PICK_REPO}) is private: {owner}'s repos can't call it")
            return
        access = github.call("GET", f"/repos/{PICK_REPO}/actions/permissions/access", ok_statuses=(403, 404))
        level = access.get("access_level") if isinstance(access, dict) else None
        if level in ("user", "organization", "enterprise"):
            report.good(f"{owner}'s private repos can call the pick workflow ({PICK_REPO})")
        else:
            report.bad(f"{owner}'s other private repos can't call the pick workflow: on {PICK_REPO}, turn on "
                       f"{ACCESS_SETTING}")

    def _check_workflows(self, report: Report, repo: str, clone: Path, *, adding: bool
                         ) -> list[_workflows.Job] | None:
        try:
            remotes = self._runner.run(["git", "-C", str(clone), "remote", "-v"], check=False).stdout
        except RunshedError as e:
            report.warn(f"workflows not checked: git isn't there ({e})")
            return None
        if not _workflows.clone_of(remotes, repo):
            report.warn(f"workflows not checked: {clone} isn't a clone of {repo} (run it in one, or give --path)")
            return None
        jobs = _workflows.read(clone)
        if not jobs:
            report.bad(f"no workflow jobs in {clone / '.github' / 'workflows'}")
            return jobs
        if not any(j.runs is _workflows.Runs.PICK for j in jobs):
            if adding:
                report.say("no workflow calls the pick job yet, so every job runs on GitHub's runners")
            else:
                report.bad("no workflow calls the pick job, so every job runs on GitHub's runners: runshed repo "
                           f"add {repo} prints what to add")
        for job in jobs:
            where = f"{job.workflow}: {job.name}"
            match job.runs:
                case _workflows.Runs.PICK:
                    report.good(f"{where} is the pick job")
                case _workflows.Runs.PICKED:
                    report.good(f"{where} runs where the pick job says")
                case _workflows.Runs.RUNSHED:
                    report.say(f"{where} always waits for runshed's runners ({job.runs_on})")
                case _workflows.Runs.OTHER:
                    report.warn(f"{where} always waits for a self-hosted runner that isn't runshed's ({job.runs_on})")
                case _workflows.Runs.CALLS:
                    report.say(f"{where} calls another workflow, whose jobs pick their own runners")
                case _workflows.Runs.GITHUB:
                    report.say(f"{where} always runs on GitHub's runners ({job.runs_on or 'no runs-on'})")
        return jobs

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
        for system in self.settings.serve:
            started = self._clock()
            known = {int(r["id"]) for r in github.workflow_runs(repo, PROBE_WORKFLOW)}
            github.dispatch(repo, PROBE_WORKFLOW, ref, {"system": system.value})
            run = self._wait_for_probe(github, repo, known, started + timeout)
            if run is None:
                report.bad(f"{system}: the probe didn't finish within {timeout / 60:g} minutes")
                continue
            # A run whose jobs were all skipped (a probe workflow without this system's job) can still say success
            job = next((j for j in github.run_jobs(repo, int(run["id"])) if j.get("name") == system.value), None)
            if job is None or job.get("conclusion") == "skipped":
                report.bad(f"{system}: the probe workflow in {repo} has no {system} job that ran: copy "
                           f"examples/{PROBE_WORKFLOW} from runshed ({run.get('html_url')})")
            elif job.get("conclusion") == "success":
                report.good(f"{system}: probe passed on {job.get('runner_name')} ({run.get('html_url')})")
            else:
                report.bad(f"{system}: probe {job.get('conclusion')} ({run.get('html_url')})")

    def _wait_for_probe(self, github: GitHub, repo: str, known: set[int], deadline: float) -> dict[str, Any] | None:
        while self._clock() < deadline:
            for run in github.workflow_runs(repo, PROBE_WORKFLOW):
                if int(run["id"]) not in known and run.get("status") == "completed":
                    return run
            self._sleep(10)
        return None

    # ---- pins ----

    def pin(self, config: Path, *, dry_run: bool, report: Report, checksums: bool = False,
            github_token: str | None = None) -> None:
        """Writes the newest pins into config, or with checksums, each tool's sha256 for the version it pins.
        github_token: for GitHub's API (CI's GITHUB_TOKEN)."""
        http: Http = WithGitHubToken(self._http, github_token) if github_token else self._http
        if checksums:
            self._pin_checksums(http, config, dry_run=dry_run, report=report)
            return
        report.section("Pins")
        pins = [_pin.newest(http, tool, _pin.now()) for tool in _pin.TOOLS]
        for p in pins:
            report.say(f"{_config.dotted(p.tool.version_key)} = {p.version} ({p.published:%Y-%m-%d})")
        image = _pin.newest_image(http, self.settings.linux.base_image, _pin.now())
        report.say(f"{_config.dotted(_pin.BASE_IMAGE_KEY)} = {image.image} ({image.tag}, {image.published:%Y-%m-%d})")
        macos = _pin.newest_tart_image(http, self.settings.macos.base_image, _pin.now())
        if macos is None:
            report.say(f"{_config.dotted(_pin.MACOS_IMAGE_KEY)}: kept; its latest build is under {_pin.MIN_AGE.days} "
                       "days old")
        else:
            report.say(f"{_config.dotted(_pin.MACOS_IMAGE_KEY)} = {macos.image} ({macos.published:%Y-%m-%d})")
        if dry_run:
            return
        changed = _pin.write(config, pins) + _pin.write_image(config, image)
        if macos is not None:
            changed += _pin.write_image(config, macos, _pin.MACOS_IMAGE_KEY)
        report.good(f"wrote {len(changed)} changes to {config}" if changed else "already current")
        for change in changed:
            report.say(f"changed {change}")

    def _pin_checksums(self, http: Http, config: Path, *, dry_run: bool, report: Report) -> None:
        """Renovate changes a tool's version and not its sha256: this writes the sha256 GitHub publishes for the
        version pinned. A dry run fails on each one that isn't its version's (CI's check)."""
        report.section("Checksums")
        pinned = _pin.read(config)
        pins = [_pin.release_of(http, tool, str(pinned.get(tool.version_key, ""))) for tool in _pin.TOOLS]
        wrong = [p for p in pins if pinned.get(p.tool.sha_key) != p.sha256]
        if dry_run:
            for p in wrong:
                report.bad(f"{_config.dotted(p.tool.sha_key)} isn't {p.tool.repo} {p.version}'s: run runshed pin "
                           "--checksums and commit the defaults")
            if not wrong:
                report.good(f"each of the {len(pins)} sha256s is its version's")
            return
        changed = _pin.write(config, pins)
        report.good(f"wrote {len(changed)} sha256s to {config}" if changed else "each sha256 is its version's")
        for change in changed:
            report.say(f"changed {change}")
