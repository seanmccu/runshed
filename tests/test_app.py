from __future__ import annotations

import io
import itertools
import json
import shutil
import socket
import time
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import make_settings
from fakes import FakeHttp, FakeRunner, done, github_http, missing, reply
from test_macos import MACOS, Vms, installed, tarred
from test_macos import pinned as macos_pinned
from test_tools import pinned, zipped

from runshed import _github, _macos, _pin, _repos, _service, _windows
from runshed._app import ID_FILE, STATE_SECONDS, Runshed, computer_id, host_name
from runshed._errors import CommandFailed, GitHubError, RunshedError, SettingsError
from runshed._fleet import runner_prefix
from runshed._http import Response
from runshed._linux import template_tag
from runshed._macos import BASE_PREFIX, BUILD_PREFIX, SHUTDOWN, TartMacos, base_name
from runshed._power import NoPower
from runshed._report import Level, Report
from runshed._runner import Completed
from runshed._settings import DEFAULTS, Settings, System


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.on_sleep: list[object] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        for hook in self.on_sleep:
            hook()  # type: ignore[operator]


RUNNER = make_settings().windows.runner.version   # the pinned Actions runner, which Renovate updates
PUBLIC = "93.184.215.14"   # what the fake lookup services say is this computer's public address


def no_ports(found: Sequence[str], ports: Sequence[int]) -> list[str]:
    return []


# Each system's fallback on, for the pick job's checks and changes (it's off by default)
def fallback_on() -> Settings:
    return make_settings(RUNSHED_WINDOWS_FALLBACK="true", RUNSHED_LINUX_FALLBACK="true",
                         RUNSHED_MACOS_FALLBACK="true")


def make(tmp_path: Path, runner: FakeRunner | None = None, http: FakeHttp | None = None,
         settings: Settings | None = None, platform: str = "win32", clock: Clock | None = None,
         answering: Callable[[Sequence[str], Sequence[int]], list[str]] = no_ports) -> Runshed:
    c = clock or Clock()
    return Runshed(settings or make_settings(), runner or FakeRunner(), http or github_http(), tmp_path,
                     platform=platform, clock=c, sleep=c.sleep, power=NoPower(), home=tmp_path / "home",
                     answering=answering)


def texts(report: Report, level: Level | None = None) -> list[str]:
    return [line.text for line in report.lines if level is None or line.level is level]


def with_tools(tmp_path: Path) -> tuple[Settings, FakeHttp]:
    data = zipped({"run.cmd": "x"})
    settings = replace(make_settings(), windows=pinned(data))
    downloads = r"github\.com/[^/]+/[^/]+/releases/download|cdn\.oneget\.org|static\.rust-lang\.org/rustup"
    http = github_http().on("GET", downloads, reply(200, data))
    return settings, http


def test_computer_id_is_made_once_and_kept(tmp_path: Path) -> None:
    made = computer_id(tmp_path)
    assert len(made) == 6 and int(made, 16) >= 0
    assert computer_id(tmp_path) == made == (tmp_path / ID_FILE).read_text(encoding="utf-8").strip()
    (tmp_path / ID_FILE).write_text("not an id\n", encoding="utf-8")
    assert computer_id(tmp_path) != "not an id"


class Variables:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def variable(self, repo: str, name: str) -> str | None:
        return self.values.get(name)


def test_shared_settings_match_when_both_are_the_defaults() -> None:
    report = Report()
    variables = Variables({"RUNSHED_WINDOWS_FALLBACK": "false"})   # what the defaults write
    _repos.check_shared_settings(report, variables, make_settings(), "me/one")   # type: ignore[arg-type]
    assert report.lines == []


def test_shared_settings_that_differ_are_warned_about() -> None:
    report = Report()
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_LINUX_FALLBACK="false",
                             RUNSHED_SERVICE_HEARTBEAT_SECONDS="30")
    variables = Variables({"RUNSHED_LINUX_FALLBACK": "false", "RUNSHED_WINDOWS_STALE_SECONDS": "90"})
    _repos.check_shared_settings(report, variables, settings, "me/one")   # type: ignore[arg-type]
    assert [line.level for line in report.lines] == [Level.WARN, Level.WARN]
    assert report.lines[0].text.startswith("me/one: RUNSHED_WINDOWS_FALLBACK is unset, but this computer's "
                                           "[windows] fallback makes it false: another computer serving windows")
    assert report.lines[1].text.startswith("me/one: RUNSHED_LINUX_STALE_SECONDS is unset, but this computer's "
                                           "[service] heartbeat_seconds makes it 90")


def test_shared_settings_include_the_overflow_limit() -> None:
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_LINUX_FALLBACK="true",
                             RUNSHED_LINUX_OVERFLOW_AFTER="8", RUNSHED_WINDOWS_OVERFLOW_AFTER="4")
    same, report = Variables({"RUNSHED_WINDOWS_FALLBACK": "false", "RUNSHED_LINUX_OVERFLOW_AFTER": "8"}), Report()
    _repos.check_shared_settings(report, same, settings, "me/one")   # type: ignore[arg-type]
    assert report.lines == []   # Windows' limit does nothing with its fallback off: no variable is right for it
    for have, said in (("4", "4"), (None, "unset")):   # another computer has another limit, or none
        other = Variables({"RUNSHED_WINDOWS_FALLBACK": "false"} | ({"RUNSHED_LINUX_OVERFLOW_AFTER": have} if have
                                                                   else {}))
        report = Report()
        _repos.check_shared_settings(report, other, settings, "me/one")   # type: ignore[arg-type]
        assert [line.level for line in report.lines] == [Level.WARN]
        assert report.lines[0].text.startswith(f"me/one: RUNSHED_LINUX_OVERFLOW_AFTER is {said}, but this "
                                               "computer's [linux] overflow_after makes it 8: another computer")
        assert report.lines[0].text.endswith("need the same fallback, overflow_after and heartbeat_seconds")
    # This computer has none, and the repo still has another's
    left, report = Variables({"RUNSHED_WINDOWS_FALLBACK": "false", "RUNSHED_WINDOWS_OVERFLOW_AFTER": "4"}), Report()
    _repos.check_shared_settings(report, left, make_settings(), "me/one")   # type: ignore[arg-type]
    assert report.lines[0].text.startswith("me/one: RUNSHED_WINDOWS_OVERFLOW_AFTER is 4, but this computer's "
                                           "[windows] overflow_after makes it unset")


def test_host_name() -> None:
    assert host_name("My-PC") == "my-pc"
    assert host_name("My-MacBook-Air.local") == "my-macbook-air"
    assert host_name("a" * 19 + ".b") == "a" * 19
    assert host_name("***") == "host"
    assert len(host_name("x" * 40)) == 20


def test_setup_downloads_the_tools_when_windows_sandbox_is_on(tmp_path: Path) -> None:
    settings, http = with_tools(tmp_path)
    report = Report()
    assert make(tmp_path, http=http, settings=settings).setup(report) is False
    assert "Windows Sandbox is on" in texts(report) and any("Windows tools ready" in t for t in texts(report))


@pytest.fixture(autouse=True)
def no_classic_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_windows, "CLASSIC_SANDBOX", tmp_path / "no-such" / "WindowsSandbox.exe")


def test_setup_says_to_update_a_classic_windows_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    classic = tmp_path / "WindowsSandbox.exe"
    classic.write_text("", encoding="utf-8")
    monkeypatch.setattr(_windows, "CLASSIC_SANDBOX", classic)
    runner = FakeRunner().on(["wsb"], missing("wsb"))
    with pytest.raises(RunshedError, match="from the Start menu"):
        make(tmp_path, runner).setup(Report())
    assert runner.calls == [("wsb", "list"), ("wsb", "list")]  # nothing turned on


def windows_runner(*, sandbox: bool = True, hypervisor: bool = True, admin: bool = False,
                   prompt: Completed | None = None) -> FakeRunner:
    """A Windows computer: Windows Sandbox (wsb) and the Hypervisor Platform (Win32_OptionalFeature) on or off,
    this process elevated or not, and what the permission prompt does (default: allowed)."""
    def powershell(args: Sequence[str]) -> Completed:
        if "Win32_OptionalFeature" in args[-1]:
            return done("1" if hypervisor else "2")
        if "IsInRole" in args[-1]:
            return done(str(admin))
        if "Start-Process" in args[-1]:
            return prompt or done()
        return done()
    runner = FakeRunner().on(["powershell.exe"], powershell)
    return runner if sandbox else runner.on(["wsb"], missing("wsb"))


def enabled(runner: FakeRunner) -> list[str]:
    """The features the commands turned on, elevated or through the prompt."""
    found = [c[-1].split("-FeatureName ")[1].split()[0] for c in runner.calls
             if "Enable-WindowsOptionalFeature" in c[-1]]
    return [f for features in found for f in features.split(",")]


def test_setup_turns_windows_sandbox_on_when_elevated(tmp_path: Path) -> None:
    runner = windows_runner(sandbox=False, admin=True)
    report = Report()
    assert make(tmp_path, runner).setup(report) is True
    assert enabled(runner) == ["Containers-DisposableClientVM"]
    assert texts(report, Level.WARN) == ["Windows Sandbox turned on: reboot, then run this again (it needn't be "
                                         "elevated)"]


def test_setup_says_to_elevate(tmp_path: Path) -> None:
    with pytest.raises(RunshedError, match="Windows Sandbox is off. Turning it on needs an elevated terminal"):
        make(tmp_path, windows_runner(sandbox=False)).setup(Report())


def test_setup_elevate_asks_windows_for_permission_to_turn_windows_sandbox_on(tmp_path: Path) -> None:
    elevated = windows_runner(sandbox=False)
    report = Report()
    assert make(tmp_path, elevated).setup(report, elevate=True) is True
    command = next(c[-1] for c in elevated.calls if "Start-Process" in c[-1])
    assert "-Verb RunAs -Wait -PassThru" in command and "Containers-DisposableClientVM" in command
    assert "turning on Windows Sandbox: Windows asks for your permission" in texts(report)
    declined = windows_runner(sandbox=False, prompt=done("", 1, "The operation was canceled by the user."))
    with pytest.raises(RunshedError, match=r"wasn't turned on \(was the prompt declined\?\): The operation was"):
        make(tmp_path, declined).setup(Report(), elevate=True)


BOTH = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux")


def test_setup_turns_both_windows_features_on_with_one_prompt(tmp_path: Path) -> None:
    runner = windows_runner(sandbox=False, hypervisor=False)
    report = Report()
    assert make(tmp_path, runner, settings=BOTH).setup(report, elevate=True) is True
    assert len([c for c in runner.calls if "Start-Process" in c[-1]]) == 1
    assert enabled(runner) == ["Containers-DisposableClientVM", "HypervisorPlatform"]
    assert ("turning on Windows Sandbox and the Windows Hypervisor Platform: Windows asks for your permission"
            in texts(report))
    assert texts(report, Level.WARN)[0].startswith("Windows Sandbox and the Windows Hypervisor Platform turned on: "
                                                   "reboot")
    assert not [c for c in runner.calls if c[0] == "sbx"]   # the reboot comes first
    declined = windows_runner(sandbox=False, hypervisor=False, prompt=done("", 1, "canceled"))
    with pytest.raises(RunshedError, match=r"weren't turned on"):
        make(tmp_path, declined, settings=BOTH).setup(Report(), elevate=True)
    with pytest.raises(RunshedError, match="Platform are off. Turning them on needs an elevated terminal"):
        make(tmp_path, windows_runner(sandbox=False, hypervisor=False), settings=BOTH).setup(Report())


@pytest.mark.parametrize(("sandbox", "hypervisor", "turned_on"), [
    (True, False, ["HypervisorPlatform"]), (False, True, ["Containers-DisposableClientVM"])])
def test_setup_turns_on_only_the_windows_feature_that_is_off(tmp_path: Path, sandbox: bool, hypervisor: bool,
                                                             turned_on: list[str]) -> None:
    runner = windows_runner(sandbox=sandbox, hypervisor=hypervisor)
    report = Report()
    assert make(tmp_path, runner, settings=BOTH).setup(report, elevate=True) is True
    assert enabled(runner) == turned_on
    assert len(texts(report, Level.OK)) == 1   # the one that's on


def test_setup_keep_going_reports_a_feature_check_that_fails_and_sets_up_the_others(tmp_path: Path) -> None:
    def timed_out(args: Sequence[str]) -> Completed:
        raise CommandFailed(args, -1, "timed out after 60 s")
    settings, http = with_tools(tmp_path)
    settings = replace(settings, serve=BOTH.serve)
    runner = windows_runner().on(["powershell.exe"], timed_out)
    report = Report()
    assert make(tmp_path, runner, http, settings).setup(report, keep_going=True) is False
    failed = texts(report, Level.FAIL)
    assert len(failed) == 1 and failed[0].startswith("linux jobs can't run here yet, so they wait: ")
    assert "timed out after 60 s" in failed[0] and not [c for c in runner.calls if c[0] == "sbx"]
    assert "Windows Sandbox is on" in texts(report, Level.OK)
    assert "Tools for the sandboxes" in texts(report)   # Windows jobs are set up all the same
    with pytest.raises(CommandFailed, match="timed out"):   # setup itself stops, and says why
        make(tmp_path, runner, http, settings).setup(Report())


def test_setup_with_both_windows_features_on_goes_on_to_the_systems(tmp_path: Path) -> None:
    settings, http = with_tools(tmp_path)
    settings = replace(settings, serve=BOTH.serve)
    runner = windows_runner().on(["sbx"], missing("sbx"))
    report = Report()
    with pytest.raises(RunshedError, match="sbx isn't installed"):
        make(tmp_path, runner, http, settings).setup(report)
    assert enabled(runner) == []
    assert texts(report, Level.OK)[:2] == ["Windows Sandbox is on", "The Windows Hypervisor Platform is on"]
    assert any("Windows tools ready" in t for t in texts(report))


@pytest.mark.parametrize(("serve", "checked", "turned_on"), [
    ("windows", ("wsb", "list"), ["Containers-DisposableClientVM"]), ("linux", "Win32_OptionalFeature",
                                                                      ["HypervisorPlatform"])])
def test_setup_checks_only_the_windows_feature_of_the_system_it_serves(tmp_path: Path, serve: str,
                                                                        checked: object, turned_on: list[str]) -> None:
    runner = windows_runner(sandbox=False, hypervisor=False)
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS=serve)
    assert make(tmp_path, runner, settings=settings).setup(Report(), elevate=True) is True
    assert enabled(runner) == turned_on
    checks = [c for c in runner.calls if c == ("wsb", "list") or "Win32_OptionalFeature" in c[-1]]
    assert len(checks) == 1 and (checks[0] == checked or checked in checks[0][-1])


def test_setup_checks_no_windows_feature_on_other_systems(tmp_path: Path) -> None:
    settings = make_settings(platform="linux", RUNSHED_SERVICE_SYSTEMS="linux")
    runner = FakeRunner().on(["sbx"], missing("sbx"))
    with pytest.raises(RunshedError):
        make(tmp_path, runner, settings=settings, platform="linux").setup(Report())
    assert not [c for c in runner.calls if c[0] in ("wsb", "powershell.exe")]


def test_setup_keep_going_sets_up_the_systems_it_can(tmp_path: Path) -> None:
    runner = windows_runner(sandbox=False).on(["sbx"], missing("sbx"))
    report = Report()
    assert make(tmp_path, runner, settings=BOTH).setup(report, keep_going=True) is False
    failed = texts(report, Level.FAIL)
    assert failed[0].startswith("windows jobs can't run here yet, so they wait: Windows Sandbox is")
    assert failed[1].startswith("linux jobs can't run here yet, so they wait: sbx isn't installed")
    both_off = windows_runner(sandbox=False, hypervisor=False)
    report = Report()
    assert make(tmp_path, both_off, settings=BOTH).setup(report, keep_going=True) is False
    assert texts(report, Level.FAIL) == ["windows and linux jobs can't run here yet, so they wait: Windows Sandbox "
                                         "and the Windows Hypervisor Platform are off. Turning them on needs an "
                                         "elevated terminal (Run as administrator): run runshed setup there, then "
                                         "reboot"]
    assert not [c for c in both_off.calls if c[0] == "sbx"]


def test_setup_says_jobs_go_to_githubs_runners_or_wait_as_each_systems_fallback_says(tmp_path: Path) -> None:
    def said(settings: Settings) -> str:
        report = Report()
        make(tmp_path, windows_runner(sandbox=False, hypervisor=False), settings=settings).setup(report,
                                                                                                keep_going=True)
        return texts(report, Level.FAIL)[0].split(": ")[0]
    on = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_WINDOWS_FALLBACK="true",
                       RUNSHED_LINUX_FALLBACK="true")
    assert said(on) == "windows and linux jobs can't run here yet, so they go to GitHub's runners"
    mixed = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_WINDOWS_FALLBACK="true")
    assert said(mixed) == ("windows and linux jobs can't run here yet, so they wait or go to GitHub's runners, as "
                           "each one's fallback says")


def test_setup_elevate_on_a_mac_runs_the_sudo_commands_for_softnet(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    vms = Vms(tmp_path, [base_name(make_settings(platform="darwin").macos)])
    app = macos_app(tmp_path, monkeypatch, vms)
    owned: list[bool] = [False]
    monkeypatch.setattr(_macos, "setuid_root", lambda path: owned[0])
    vms.runner.interactive = lambda args: (vms.runner.calls.append(tuple(args)), owned.__setitem__(0, True), 0)[2]  # type: ignore[method-assign]
    report = Report()
    assert app.setup(report, elevate=True) is False
    softnet = str(app.macos().softnet)
    assert [c for c in vms.runner.calls if c[0] == "sudo"] == [("sudo", "chown", "root:wheel", softnet),
                                                                ("sudo", "chmod", "u+s", softnet)]
    assert "softnet can filter the VMs' network" in texts(report, Level.OK)
    vms.runner.interactive = lambda args: 1  # type: ignore[method-assign]
    owned[0] = False
    with pytest.raises(RunshedError, match="sudo chown root:wheel ... failed"):
        app.setup(Report(), elevate=True)


def test_setup_needs_a_system_to_serve(tmp_path: Path) -> None:
    with pytest.raises(RunshedError, match="serves no system"):
        make(tmp_path, settings=make_settings(platform="freebsd14"), platform="freebsd14").setup(Report())


def test_no_service_where_runshed_runs_no_jobs(tmp_path: Path) -> None:
    with pytest.raises(RunshedError, match="on Windows, macOS and Linux only"):
        make(tmp_path, settings=make_settings(platform="freebsd14"), platform="freebsd14").start(Report())


def test_start_on_a_mac_loads_the_launch_agent(tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _github.store(tmp_path, 5, pem)
    vms = Vms(tmp_path, [base_name(make_settings(platform="darwin").macos)])
    installed(tmp_path, monkeypatch=monkeypatch)
    vms.runner.on(["launchctl", "print"], done("", 113, "Could not find service"))
    clock = Clock()
    app = make(tmp_path, vms.runner, settings=make_settings(platform="darwin"), platform="darwin", clock=clock)
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": True, "updated": clock.now,
                                                                  "serve": ["macos"], "repos": ["me/one", "me/two"]}))
    report = Report()
    app.start(report)
    plist = tmp_path / "home" / "Library" / "LaunchAgents" / "runshed.plist"
    assert plist.is_file()
    assert ("launchctl", "bootstrap", f"gui/{_uid()}", str(plist)) in vms.runner.calls
    assert texts(report, Level.OK) == ["serving macos jobs of 2 repos (LaunchAgent runshed, at your sign-in)"]
    assert app.status()["service"] == "LaunchAgent"


def test_on_linux_start_runs_a_systemd_service_and_test_checks_lingering(
        tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from runshed._linux import LinuxHost, SbxLinux
    _github.store(tmp_path, 5, pem)
    settings = make_settings(platform="linux")
    tag = template_tag(settings.linux)
    runner = (FakeRunner()
              .on(["sbx", "template", "ls"], done(json.dumps([{"repository": "docker.io/library/runshed-linux",
                                                                "tag": tag.split(":")[1]}])))
              .on(["sbx", "secret", "ls"], done(json.dumps({"secrets": []})))
              .on(["systemctl", "--user", "show"], done("LoadState=not-found\n"))
              .on(["loginctl", "show-user"], done("no\n")))
    device = tmp_path / "kvm"
    device.write_text("", encoding="utf-8")
    host = LinuxHost(runner, user="me", machine="x86_64", kvm=device, can_open=lambda path: True)
    clock = Clock()
    app = make(tmp_path, runner, probe_http(), settings=settings, platform="linux", clock=clock)
    monkeypatch.setattr(app, "linux", lambda: SbxLinux(runner, settings.linux, host))
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": True, "updated": clock.now,
                                                                  "serve": ["linux"], "repos": ["me/one", "me/two"]}))
    report = Report()
    app.start(report)
    assert texts(report, Level.OK) == ["serving linux jobs of 2 repos (systemd user service runshed, at boot)"]
    assert (tmp_path / "home" / ".config" / "systemd" / "user" / "runshed.service").is_file()
    assert ("systemctl", "--user", "start", "runshed.service") in runner.calls
    report = Report()
    app.test(report, probe=False)
    assert "linux sandboxes can start" in texts(report, Level.OK)
    assert [t for t in texts(report, Level.FAIL) if t.startswith("lingering is off")]


def test_in_a_container_start_says_to_run_serve_and_stop_still_stops_it(tmp_path: Path,
                                                                       systemd_marker: Path) -> None:
    systemd_marker.rmdir()
    clock = Clock()
    app = make(tmp_path, settings=make_settings(platform="linux"), platform="linux", clock=clock)
    assert not app.has_service
    for command in (app.start, app.restart):
        with pytest.raises(RunshedError, match="runshed serve in the foreground, as the container's command"):
            command(Report())
    report = Report()
    app.stop(report)
    assert texts(report, Level.OK) == ["not running"]
    _service.write_state(tmp_path, {"running": True})
    report = Report()
    app.stop(report)   # a serve that doesn't answer: nothing here can end it
    assert "docker stop" in texts(report, Level.FAIL)[0]
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": False}))
    report = Report()
    app.stop(report)
    assert "stopped, VMs deleted" in texts(report, Level.OK)[0] and _service.stop_file(tmp_path).is_file()
    status = app.status()
    assert status["service"] is None and status["task"] is None


def test_in_a_container_test_checks_no_lingering(tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from runshed._linux import LinuxHost, SbxLinux
    _github.store(tmp_path, 5, pem)
    settings = make_settings(platform="linux")
    tag = template_tag(settings.linux)
    runner = (FakeRunner()
              .on(["sbx", "template", "ls"], done(json.dumps([{"repository": "docker.io/library/runshed-linux",
                                                                "tag": tag.split(":")[1]}])))
              .on(["sbx", "secret", "ls"], done(json.dumps({"secrets": []}))))
    device = tmp_path / "kvm"
    device.write_text("", encoding="utf-8")
    host = LinuxHost(runner, user="me", machine="x86_64", kvm=device, can_open=lambda path: True, systemd=False)
    app = make(tmp_path, runner, probe_http(), settings=settings, platform="linux")
    monkeypatch.setattr(app, "linux", lambda: SbxLinux(runner, settings.linux, host))
    report = Report()
    app.test(report, probe=False)
    assert "linux sandboxes can start" in texts(report, Level.OK)
    assert not [t for t in texts(report) if "lingering" in t] and not [c for c in runner.calls if c[0] == "loginctl"]


def _uid() -> int:
    import os
    import sys
    return os.getuid() if sys.platform != "win32" else 0


def test_sigterm_stops_serve_cleanly(tmp_path: Path, pem: str) -> None:
    import signal
    _github.store(tmp_path, 5, pem)
    http = github_http().on("GET", r"/repos/me/\w+$", reply(200, {"private": True}))
    clock = Clock()
    app = make(tmp_path, http=http, settings=make_settings(RUNSHED_SERVICE_SYSTEMS="linux"), clock=clock)
    app.backends = lambda: {}  # type: ignore[method-assign]
    before = signal.getsignal(signal.SIGTERM)
    clock.on_sleep.append(lambda: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None))  # type: ignore[operator]
    start = clock.now
    app.serve(ticks=50)
    state = _service.read_state(tmp_path)
    assert state is not None and state["running"] is False
    assert clock.now - start < 5  # stopped at the first look, not after 50 ticks
    assert signal.getsignal(signal.SIGTERM) == before


def macos_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vms: Vms, *, free_gb: int = 500) -> Runshed:
    data = tarred({"tart.app/Contents/MacOS/tart": "#!/bin/sh\n", "softnet": "#!/bin/sh\n"})
    settings = make_settings(platform="darwin")
    settings = replace(settings, macos=replace(macos_pinned(data), base_image=settings.macos.base_image))
    http = github_http().on("GET", r"github\.com/openai/(tart|softnet)/releases/download/", reply(200, data))
    monkeypatch.setattr(_macos, "setuid_root", lambda path: True)
    monkeypatch.setattr(_macos.shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(1, 1, free_gb * 10**9))
    return make(tmp_path, vms.runner, http, settings, platform="darwin")


def test_setup_downloads_tart_and_builds_the_macos_base_vm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vms = Vms(tmp_path).on("exec", done("base ready\n"))
    app = macos_app(tmp_path, monkeypatch, vms)
    build = BUILD_PREFIX + base_name(app.settings.macos).removeprefix(BASE_PREFIX)
    vms.on("exec", vms.shut_down, build, "sudo", SHUTDOWN)
    app.macos = lambda: TartMacos(vms.runner, tmp_path, app.settings.macos, spawn=vms.spawn,  # type: ignore[method-assign]
                                  sleep=lambda _: None)
    report = Report()
    assert app.setup(report) is False
    base = base_name(app.settings.macos)
    assert vms.local == [base]
    assert texts(report, Level.OK)[:2] == [f"tart {MACOS.tart.version} downloaded, sha256 checked",
                                           f"softnet {MACOS.softnet.version} downloaded, sha256 checked"]
    assert f"base VM {base} built from ghcr.io/cirruslabs/macos-tahoe-base" in texts(report)
    assert list(app.backends()) == [System.MACOS]


def test_setup_checks_the_space_for_the_macos_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = macos_app(tmp_path, monkeypatch, Vms(tmp_path), free_gb=40)
    with pytest.raises(RunshedError, match="needs about 80 GB free"):
        app.setup(Report())


def test_start_needs_the_macos_base_vm(tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _github.store(tmp_path, 5, pem)
    app = macos_app(tmp_path, monkeypatch, Vms(tmp_path))
    with pytest.raises(SettingsError, match="macos: Tart and softnet aren.t downloaded"):
        app._can_start()


def test_the_app_from_a_manifest_and_by_hand(tmp_path: Path, pem: str) -> None:
    http = github_http().on("POST", r"conversions$", reply(201, {"id": 5, "slug": "runshed-x", "pem": pem}))
    app = make(tmp_path, http=http)
    assert app.app_from_manifest("code") == (5, "https://github.com/apps/runshed-x/installations/new")
    assert _github.stored(tmp_path) is not None
    key = tmp_path / "other.pem"
    key.write_text(pem, encoding="utf-8")
    assert (app.connect_app(6, key).slug, app.connect_app(6, key).owner) == ("runshed", "me")
    with pytest.raises(SettingsError, match="runshed app"):
        make(tmp_path / "empty").github()


def test_serve_runs_ticks_writes_state_and_stops_cleanly(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = github_http().on("GET", r"/repos/me/\w+$", reply(200, {"private": True}))
    http.on("GET", r"/actions/runs\?", reply(200, {"workflow_runs": []}))
    http.on("GET", r"/actions/runners\?", reply(200, {"runners": []}))
    _service.write_state(tmp_path, {"handles": {"windows": ["old"], "bsd": ["x"]}})
    runner = FakeRunner()
    out = io.StringIO()
    make(tmp_path, runner, http).serve(ticks=2, echo=out)
    state = _service.read_state(tmp_path)
    assert state is not None and state["running"] is False and state["serve"] == ["windows"]
    assert ("wsb", "stop", "--id", "old") in runner.calls
    assert "aren't downloaded" in str(state["ready"]["windows"])  # no tools yet: no heartbeat
    assert {c[2]["value"] for c in http.calls("PATCH", "variables/RUNSHED_WINDOWS_SEEN")} == {"0"}  # the stop's
    assert "serving windows jobs" in _service.log_file(tmp_path).read_text(encoding="utf-8")
    assert "serving windows jobs" in out.getvalue()   # standard output too: docker logs


def test_start_needs_the_app_and_the_tools(tmp_path: Path, pem: str) -> None:
    with pytest.raises(SettingsError, match="runshed app"):
        make(tmp_path).start(Report())
    _github.store(tmp_path, 5, pem)
    with pytest.raises(SettingsError, match="runshed setup"):
        make(tmp_path).start(Report())


def test_start_installs_and_starts_the_task_and_waits_for_serve(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings, http = with_tools(tmp_path)
    clock = Clock()
    app = make(tmp_path, http=http, settings=settings, clock=clock)
    app.setup(Report())
    runner_calls = FakeRunner()
    app = make(tmp_path, runner_calls, http, settings, clock=clock)
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": True, "updated": clock.now,
                                                                  "serve": ["windows"]}))
    report = Report()
    app.start(report)
    assert any("serving windows jobs" in t for t in texts(report, Level.OK))
    assert len([c for c in runner_calls.calls if c[0] == "powershell.exe"]) == 2  # install, start


def test_start_serves_the_systems_that_are_ready_and_warns_about_the_rest(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings, http = with_tools(tmp_path)
    settings = replace(settings, serve=(System.WINDOWS, System.LINUX))
    clock = Clock()
    make(tmp_path, http=http, settings=settings, clock=clock).setup(Report(), keep_going=True)
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": True, "updated": clock.now,
                                                                  "serve": ["windows", "linux"], "repos": []}))
    report = Report()
    make(tmp_path, FakeRunner().on(["sbx"], missing("sbx")), http, settings, clock=clock).start(report)
    assert [t for t in texts(report, Level.WARN) if t.startswith(
        "not serving linux jobs, which wait: sbx isn't installed")]
    assert any("serving windows, linux jobs" in t for t in texts(report, Level.OK))


def test_start_reports_a_service_that_doesnt_come_up(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings, http = with_tools(tmp_path)
    app = make(tmp_path, http=http, settings=settings)
    app.setup(Report())
    report = Report()
    app.start(report)
    assert "didn't start within 30 seconds" in texts(report, Level.FAIL)[0]


def many_repos(clock: Clock, *, each_call: Callable[[], None] = lambda: None) -> FakeHttp:
    """GitHub with the App on 12 repos and no [github] repos to narrow them, where every call takes a second: the
    first tick takes over a minute (#42)."""
    http = github_http()
    http.on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": f"me/r{i}", "private": True} for i in range(12)]}))
    http.on("GET", r"/actions/runs\?", reply(200, {"workflow_runs": []}))
    http.on("GET", r"/actions/runners\?", reply(200, {"runners": []}))
    for method in ("PATCH", "DELETE"):
        http.on(method, r"/actions/variables/", reply(204))
    answer = http.request

    def slow(method: str, url: str, **kwargs: Any) -> Response:
        clock.now += 1
        each_call()
        return answer(method, url, **kwargs)

    http.request = slow  # type: ignore[method-assign]
    return http


def states_written(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    written: list[dict[str, Any]] = []
    write = _service.write_state

    def record(folder: Path, state: dict[str, Any]) -> None:
        written.append(state)
        write(folder, state)

    monkeypatch.setattr(_service, "write_state", record)
    return written


def test_start_succeeds_while_a_slow_first_tick_runs(tmp_path: Path, pem: str,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    every = make_settings(RUNSHED_GITHUB_REPOS="")
    serving = tmp_path / "serving"
    _github.store(serving, 5, pem)
    write = _service.write_state
    written = states_written(monkeypatch)
    began = clock.now
    make(serving, FakeRunner(), many_repos(clock), every, clock=clock).serve(ticks=1)
    first, *_ = written
    assert first["running"] and first["phase"] == "starting" and len(first["repos"]) == 12
    assert first["updated"] - began < 10   # before the pass over each repo's runners
    ticked = next(w for w in written if w["phase"] == "serving")
    assert ticked["updated"] - began > 60   # the first tick is slow, ...
    times = [w["updated"] for w in written if w["running"]]
    assert max(b - a for a, b in itertools.pairwise(times)) <= STATE_SECONDS + 2   # ... but the state stays fresh

    # start, from the same moment, sees what serve wrote by then: up after a few seconds, not after the tick
    _github.store(tmp_path, 5, pem)
    settings, http = with_tools(tmp_path)
    settings = replace(settings, repos=())
    make(tmp_path, http=http, settings=settings).setup(Report())
    clock.now = began
    clock.on_sleep.append(lambda: [write(tmp_path, w) for w in written[:1] if w["updated"] <= clock.now])
    report = Report()
    make(tmp_path, FakeRunner(), http, settings, clock=clock).start(report)
    assert texts(report, Level.OK)[-1].startswith("serving windows jobs of 12 repos")
    assert clock.now - began < 10 and not texts(report, Level.FAIL)


def test_stop_during_a_slow_first_tick_ends_it_between_repos(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    clock = Clock()
    began = clock.now
    stop = _service.stop_file(tmp_path)

    def stop_after_20_seconds() -> None:
        if clock.now - began == 20:
            stop.write_text("stop\n", encoding="utf-8")

    http = many_repos(clock, each_call=stop_after_20_seconds)
    make(tmp_path, FakeRunner(), http, make_settings(RUNSHED_GITHUB_REPOS=""), clock=clock).serve()
    state = _service.read_state(tmp_path)
    assert state is not None and state["running"] is False and state["phase"] == "stopped"
    assert clock.now - began < 45   # well within stop's 90 seconds, though the first tick alone takes over 60
    assert len(http.calls("GET", r"/actions/runs\?")) < 24   # it didn't look at every repo's jobs


def test_stop(tmp_path: Path) -> None:
    clock = Clock()
    report = Report()
    make(tmp_path, clock=clock).stop(report)
    assert texts(report, Level.OK) == ["not running"]
    _service.write_state(tmp_path, {"running": True})
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": False}))
    report = Report()
    make(tmp_path, clock=clock).stop(report)
    assert "stopped, VMs deleted" in texts(report, Level.OK)[0] and _service.stop_file(tmp_path).is_file()


def test_stop_ends_a_service_that_doesnt_answer(tmp_path: Path) -> None:
    _service.write_state(tmp_path, {"running": True})
    report = Report()
    make(tmp_path).stop(report)
    assert "task was ended" in texts(report, Level.WARN)[0]


def test_status(tmp_path: Path) -> None:
    clock = Clock()
    runner = FakeRunner().on(["powershell.exe"], done("Running"))
    _service.write_state(tmp_path, {"running": True, "updated": clock.now - 10, "last_heartbeat": clock.now - 20,
                                    "slots": [{"name": "x"}], "ready": {"windows": None}})
    status = make(tmp_path, runner, clock=clock).status()
    assert status["running"] and status["task"] == "Running" and status["heartbeat_seconds_ago"] == 20
    assert status["phase"] == "serving"   # a state from before the phase was written
    _service.write_state(tmp_path, {"running": True, "phase": "starting", "updated": clock.now - 10})
    assert make(tmp_path, runner, clock=clock).status()["phase"] == "starting"
    clock.now += 600
    status = make(tmp_path, runner, clock=clock).status()
    assert not status["running"] and status["phase"] is None


def test_fallback_words_say_where_each_systems_jobs_go_while_this_computer_is_off(tmp_path: Path) -> None:
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_WINDOWS_FALLBACK="true")
    assert make(tmp_path, settings=settings).fallback_words() == (
        "while this computer is off, windows jobs go to GitHub's runners; linux jobs wait for it (fallback = false)")
    settings = make_settings(RUNSHED_WINDOWS_FALLBACK="false")
    assert make(tmp_path, settings=settings).fallback_words() == (
        "while this computer is off, windows jobs wait for it (fallback = false)")


def probe_http() -> FakeHttp:
    http = github_http()
    http.on("GET", r"/repos/me/(one|two)$", reply(200, {"private": True}))
    http.on("GET", r"/repos/me/probe$", reply(200, {"private": True, "default_branch": "main"}))
    http.on("GET", r"/repos/me/\w+/actions/runners\?", reply(200, {"runners": []}))
    http.on("GET", r"api\.github\.com/repos/actions/runner/releases", reply(200, [
        {"tag_name": f"v{RUNNER}", "published_at": "2026-10-26T00:00:00Z"}]))
    http.on("POST", r"/dispatches$", reply(200, {"workflow_run_id": 2, "run_url": "api", "html_url": "u"}))
    states = ["queued", "in_progress", "completed"]
    http.on("GET", r"/actions/runs/2$", lambda *_: reply(200, {"status": states.pop(0) if len(states) > 1
                                                                else states[0]}))
    http.on("GET", r"/actions/runs/2/jobs", reply(200, {"jobs": [
        {"name": "windows", "conclusion": "success", "runner_name": "r1"}]}))
    http.on("GET", r"^https://1\.1\.1\.1/cdn-cgi/trace$", reply(200, f"fl=1\nip={PUBLIC}\nts=1\n".encode()))
    http.on("GET", r"^https://checkip\.amazonaws\.com/$", reply(200, f"{PUBLIC}\n".encode()))
    return http


def windows_ready(tmp_path: Path, settings: Settings) -> None:
    from runshed import _tools
    folder = _tools.tools_dir(tmp_path, settings.windows)
    folder.mkdir(parents=True)
    (folder / _tools.DONE).write_text("ok", encoding="utf-8")


def test_test_boots_a_fresh_vm_on_each_system_checks_it_and_deletes_it(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings = replace(make_settings(), windows=pinned(b"x"))
    windows_ready(tmp_path, settings)
    sid = "0b7f6c2e-1111-2222-3333-444455556666"
    runner = FakeRunner().on(["wsb", "start"], done(f'{{"Id": "{sid}"}}'))
    runner.on(["wsb", "exec"], lambda args: done('{"ExitCode": 68}' if "-Probe" in " ".join(args)
                                                 else '{"ExitCode": 0}'))
    report = Report()
    make(tmp_path, runner, probe_http(), settings, answering=lambda found, ports: [f"{found[0]}:443"]).test(report)
    assert [t for t in texts(report, Level.FAIL) if t.startswith("windows:")] == [
        "windows: no private address: not the host, the home network (nor its public address), the tailnet or "
        "169.254.169.254"]
    assert "windows: a standard user, not an administrator" in texts(report, Level.OK)
    assert [t for t in texts(report) if t.startswith("windows: booted, checked and deleted a VM in")]
    assert ("wsb", "stop", "--id", sid) in runner.calls
    assert f"the public address {PUBLIC} answers from here on {PUBLIC}:443: each VM tries them" in texts(
        report, Level.OK)
    probe = next(" ".join(c) for c in runner.calls if "-Probe" in " ".join(c))
    assert f"-Block {PUBLIC} -Probe -PublicPorts {PUBLIC}:443" in probe


def test_test_fails_when_the_public_address_cant_be_found(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings = replace(make_settings(), windows=pinned(b"x"))
    windows_ready(tmp_path, settings)
    runner = FakeRunner().on(["wsb", "start"], done('{"Id": "0b7f6c2e-1111-2222-3333-444455556666"}'))
    runner.on(["wsb", "exec"], done('{"ExitCode": 0}'))
    http = probe_http().on("GET", r"checkip|cdn-cgi", reply(503))
    report = Report()
    make(tmp_path, runner, http, settings).test(report)
    failed = texts(report, Level.FAIL)
    assert any(t.startswith("can't find this computer's public address") and t.endswith(
        "no Windows or macOS job runs until it can be") for t in failed)
    assert any(t.startswith("windows: can't find this computer's public address") for t in failed)
    assert not any("-Probe" in " ".join(c) for c in runner.calls)


class ProbedVm:
    """A Linux VM whose checks pass, and which reaches runshed's listener on the host when told to."""

    system = System.LINUX

    def __init__(self, reach: bool) -> None:
        self.reach = reach
        self.ports: list[int] = []
        self.gateways: list[list[str]] = []

    def ready(self) -> str | None:
        return None

    def boot(self, name: str) -> str:
        return name

    def probe(self, handle: str, timeout: float, port: int, public: Sequence[str] = (),
              gateway: Sequence[str] = ()) -> list[tuple[bool, str]]:
        self.ports.append(port)
        self.gateways.append(list(gateway))
        if self.reach:
            with socket.create_connection(("127.0.0.1", port), timeout=5):
                pass
            time.sleep(0.5)   # for the listener's thread to take it
        return [(True, "no host folders")]

    def destroy(self, handle: str) -> None:
        pass


@pytest.mark.parametrize("reach", [False, True])
def test_test_checks_a_vm_cant_reach_runsheds_listener_on_the_host(
        tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch, reach: bool) -> None:
    _github.store(tmp_path, 5, pem)
    app = make(tmp_path, FakeRunner(), probe_http(), make_settings(RUNSHED_SERVICE_SYSTEMS="linux"))
    vm = ProbedVm(reach)
    monkeypatch.setattr(app, "backends", lambda: {System.LINUX: vm})
    report = Report()
    app.test(report)
    port = vm.ports[0]
    assert "linux: no host folders" in texts(report, Level.OK)
    if reach:
        assert f"linux: reached runshed's listener on this computer (port {port}), from 127.0.0.1" in texts(
            report, Level.FAIL)
    else:
        assert f"linux: not this computer: runshed's listener on port {port} got no connection" in texts(
            report, Level.OK)


ROUTE_PRINT = """Network Destination        Netmask          Gateway       Interface  Metric
          0.0.0.0          0.0.0.0      172.20.0.1     172.20.0.10     25
"""


def gateway_answers(found: Sequence[str], ports: Sequence[int]) -> list[str]:
    """The public address answers on nothing; the gateway on DNS and SMB, among the ports runshed tries there."""
    return [f"{found[0]}:{port}" for port in (53, 445) if port in ports and found[0] == "172.20.0.1"]


@pytest.mark.parametrize(("route", "answering", "expected"), [
    (done(ROUTE_PRINT), gateway_answers, ["172.20.0.1:53", "172.20.0.1:445"]),
    (done(ROUTE_PRINT), no_ports, []),
    (done("", 1), gateway_answers, []),
])
def test_test_has_the_linux_vm_try_the_default_gateways_ports_that_answer(
        tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch, route: Completed,
        answering: Callable[[Sequence[str], Sequence[int]], list[str]], expected: list[str]) -> None:
    _github.store(tmp_path, 5, pem)
    runner = FakeRunner().on(["route", "print"], route)
    app = make(tmp_path, runner, probe_http(), make_settings(RUNSHED_SERVICE_SYSTEMS="linux"), answering=answering)
    vm = ProbedVm(False)
    monkeypatch.setattr(app, "backends", lambda: {System.LINUX: vm})
    report = Report()
    app.test(report)
    assert vm.gateways == [expected]
    if expected:
        assert ("the default gateway 172.20.0.1 answers from here on 172.20.0.1:53, 172.20.0.1:445: the Linux VM "
                "tries them") in texts(report, Level.OK)
    elif route.ok:
        assert ("the default gateway 172.20.0.1 answers from here on none of the ports tried, so the check that a "
                "Linux VM can't reach it proves nothing") in texts(report, Level.WARN)
    else:
        assert "can't find this computer's default gateway, so the Linux VM doesn't try it" in texts(
            report, Level.WARN)


def test_test_looks_up_no_gateway_without_a_linux_vm(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings = replace(make_settings(), windows=pinned(b"x"))
    windows_ready(tmp_path, settings)
    runner = FakeRunner().on(["wsb", "start"], done("nothing"))
    make(tmp_path, runner, probe_http(), settings).test(Report())
    assert not any(call[:1] == ("route",) for call in runner.calls)


def test_a_vm_that_doesnt_boot_fails_the_test_and_no_probe_skips_the_vms(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings = replace(make_settings(), windows=pinned(b"x"))
    windows_ready(tmp_path, settings)
    runner = FakeRunner().on(["wsb", "start"], done("nothing"))
    report = Report()
    make(tmp_path, runner, probe_http(), settings).test(report)
    assert [t for t in texts(report, Level.FAIL) if t.startswith("windows: a VM didn't boot: wsb start didn't say")]
    report = Report()
    make(tmp_path, runner, probe_http(), settings).test(report, probe=False)
    assert not [t for t in texts(report) if t.startswith("windows:") and "VM" in t]


def test_test_checks_everything_and_runs_the_probe(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    clock = Clock()
    _service.write_state(tmp_path, {"running": True, "updated": clock.now, "last_heartbeat": clock.now})
    settings = replace(make_settings(RUNSHED_GITHUB_PROBE_REPO="me/probe"), windows=pinned(b"x"))
    (tmp_path / "windows-tools").mkdir()
    from runshed import _tools
    folder = _tools.tools_dir(tmp_path, settings.windows)
    folder.mkdir(parents=True)
    (folder / _tools.DONE).write_text("ok", encoding="utf-8")
    report = Report()
    http = probe_http().on("GET", r"/actions/runs/2/jobs", reply(200, {"jobs": [
        {"name": "windows", "conclusion": "success", "runner_name": mine(tmp_path)}]}))
    make(tmp_path, FakeRunner(), http, settings, clock=clock).test(report, probe=False, workflow=True)
    assert report.ok, [line.render() for line in report.failures]
    assert f"windows: probe passed on {mine(tmp_path)} (u)" in texts(report, Level.OK)
    [dispatch] = http.calls("POST", r"/dispatches$")
    assert dispatch[2] == {"ref": "main", "inputs": {"system": "windows"}, "return_run_details": True}
    assert not http.calls("GET", r"/workflows/.*/runs")   # never another run from the list
    assert f"Actions runner {RUNNER} is the newest" in texts(report, Level.OK)


def test_pin_checksums_keeps_the_versions_and_writes_their_sha256s(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(DEFAULTS.read_text(encoding="utf-8").replace(f'version = "{RUNNER}"', 'version = "2.339.0"'),
                      encoding="utf-8")   # what Renovate's pull request changes
    pinned = tomllib.loads(config.read_text(encoding="utf-8"))
    keys = _pin.read(config)
    http = FakeHttp()
    for tool in _pin.TOOLS[1:]:   # each with the sha256 it has, so only the runner's are wrong
        version = str(keys[tool.version_key])
        tag = version if tool.repo in ("astral-sh/uv", "openai/tart", "openai/softnet") else f"v{version}"
        http.on("GET", rf"repos/{tool.repo}/releases", reply(200, [{
            "tag_name": tag, "published_at": "2026-12-01T00:00:00Z",
            "assets": [{"name": tool.asset(version), "digest": f"sha256:{keys[tool.sha_key]}"}]}]))
    rustup = str(keys[_pin.RUSTUP.version_key])   # a tag, and the sha256 file Rust publishes beside rustup-init
    http.on("GET", rf"rust-lang/rustup/git/ref/tags/{rustup}$", reply(200, {"object": {"type": "tag", "sha": "t"}}))
    http.on("GET", r"rust-lang/rustup/git/tags/t$", reply(200, {"tagger": {"date": "2026-11-03T00:00:00Z"}}))
    for tool in _pin.TAGGED:   # Linux's and Windows' rustup-init have sha256s of their own
        triple = "windows-msvc" if tool is _pin.WINDOWS_RUSTUP else "linux-gnu"
        http.on("GET", rf"rustup/archive/{rustup}/x86_64-[a-z]+-{triple}/",
                reply(200, f"{keys[tool.sha_key]} *./rustup-init".encode()))
    # the runner's three files come from one release
    http.on("GET", r"repos/actions/runner/releases", reply(200, [{
        "tag_name": "v2.339.0", "published_at": "2026-12-01T00:00:00Z",
        "assets": [{"name": f"actions-runner-{os}-2.339.0.{ext}", "digest": "sha256:" + "e" * 64}
                   for os, ext in (("win-x64", "zip"), ("linux-x64", "tar.gz"), ("osx-arm64", "tar.gz"))]}]))
    report = Report()
    make(tmp_path, http=http).pin(config, dry_run=True, report=report, checksums=True)
    assert texts(report, Level.FAIL) == [
        f"runner.{s} isn't actions/runner 2.339.0's: run runshed pin --checksums and commit the defaults"
        for s in ("win_x64_sha256", "linux_x64_sha256", "osx_arm64_sha256")]
    make(tmp_path, http=http).pin(config, dry_run=False, report=Report(), checksums=True)
    after = tomllib.loads(config.read_text(encoding="utf-8"))
    assert after["runner"] == {"version": "2.339.0", "win_x64_sha256": "e" * 64, "linux_x64_sha256": "e" * 64,
                               "osx_arm64_sha256": "e" * 64}
    assert {k: v for k, v in after.items() if k != "runner"} == {k: v for k, v in pinned.items() if k != "runner"}
    report = Report()
    make(tmp_path, http=http).pin(config, dry_run=True, report=report, checksums=True)
    assert report.ok and texts(report, Level.OK) == ["each of the 12 sha256s is its version's"]


@pytest.mark.parametrize(("published", "level"), [
    ("2026-11-01T00:00:00Z", Level.OK), ("2026-10-01T00:00:00Z", Level.WARN), ("2026-09-15T00:00:00Z", Level.FAIL)])
def test_test_warns_from_40_days_and_fails_when_the_service_stops(published: str, level: Level) -> None:
    http = FakeHttp().on("GET", r"api\.github\.com/repos/actions/runner/releases", reply(200, [
        {"tag_name": "v2.400.0", "published_at": "2026-12-10T00:00:00Z"},
        {"tag_name": "v2.339.0", "published_at": published},
        {"tag_name": "v2.338.2", "published_at": "2026-08-01T00:00:00Z"}]))
    clock = Clock()
    clock.now = datetime(2026, 11, 16, tzinfo=UTC).timestamp()   # 15, 46 or 62 days after 2.339.0
    report = Report()
    settings = make_settings(RUNSHED_RUNNER_VERSION="2.338.2")
    make(Path("unused"), http=http, settings=settings, clock=clock)._test_runner_age(report)
    assert [line.level for line in report.lines] == [level]
    assert "2.339.0 came out" in report.lines[0].text


def test_the_services_runner_check(tmp_path: Path) -> None:
    http = FakeHttp().on("GET", r"api\.github\.com/repos/actions/runner/releases", reply(200, [
        {"tag_name": "v2.339.0", "published_at": "2026-12-01T00:00:00Z"}]))
    settings = make_settings(RUNSHED_RUNNER_VERSION="2.338.2")
    found = make(tmp_path, http=http, settings=settings).runner_check()
    assert found is not None and found[0] == datetime(2027, 1, 31, tzinfo=UTC).timestamp()
    assert found[1].startswith("Actions runner 2.338.2 is too old: 2.339.0 came out on 2026-12-01, and GitHub stops")
    http.on("GET", r"releases", reply(200, [{"tag_name": "v2.338.2", "published_at": "2026-10-26T00:00:00Z"}]))
    assert make(tmp_path, http=http, settings=settings).runner_check() is None


def mine(tmp_path: Path, system: str = "windows") -> str:
    """A runner name this computer would make."""
    return f"{runner_prefix(host_name(), computer_id(tmp_path))}{system}-abc123"


def run_probe(tmp_path: Path, pem: str, jobs: list[dict[str, str]], http: FakeHttp | None = None) -> Report:
    _github.store(tmp_path, 5, pem)
    clock = Clock()
    _service.write_state(tmp_path, {"running": True, "updated": clock.now, "last_heartbeat": clock.now})
    settings = make_settings(RUNSHED_GITHUB_PROBE_REPO="me/probe")
    http = (http or probe_http()).on("GET", r"/actions/runs/2/jobs", reply(200, {"jobs": jobs}))
    report = Report()
    make(tmp_path, FakeRunner(), http, settings, clock=clock)._probe(report, make(tmp_path, http=http).github(), 900)
    return report


def test_the_probe_fails_without_a_job_for_the_system(tmp_path: Path, pem: str) -> None:
    skipped = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "skipped"}])
    assert any("has no windows job that ran" in t for t in texts(skipped, Level.FAIL))
    missing_job = run_probe(tmp_path, pem, [{"name": "linux", "conclusion": "success"}])
    assert any("has no windows job that ran" in t for t in texts(missing_job, Level.FAIL))
    failed = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "failure", "runner_name": mine(tmp_path)}])
    assert f"windows: probe failure on {mine(tmp_path)} (u)" in texts(failed, Level.FAIL)


def test_the_probe_checks_only_the_run_it_started(tmp_path: Path, pem: str) -> None:
    # Another computer's linux run (3) finished first, and is the newest in the list: it's never looked at
    http = probe_http()
    http.on("GET", r"/workflows/runshed-probe\.yml/runs", reply(200, {"workflow_runs": [
        {"id": 3, "status": "completed", "conclusion": "success", "html_url": "theirs"}]}))
    http.on("GET", r"/actions/runs/3/jobs", reply(200, {"jobs": [
        {"name": "windows", "conclusion": "skipped"}, {"name": "linux", "conclusion": "success"}]}))
    report = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "success", "runner_name": mine(tmp_path)}],
                       http)
    assert report.ok, [line.render() for line in report.failures]
    assert texts(report, Level.OK) == [f"windows: probe passed on {mine(tmp_path)} (u)"]
    assert len(http.calls("GET", r"/actions/runs/2$")) == 3   # waited for its own run to complete
    assert not http.calls("GET", r"/actions/runs/3")


def test_the_probe_says_when_its_job_ran_on_another_computer(tmp_path: Path, pem: str) -> None:
    other = "runshed-other-pc-abc123-windows-def456"
    passed = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "success", "runner_name": other}])
    assert passed.ok and not texts(passed, Level.OK)
    [warning, no_languages] = texts(passed, Level.WARN)
    assert no_languages.startswith("me/probe has no runshed-languages.yml, so the languages aren't checked")
    assert warning.startswith(f"windows: the probe passed on {other}, not on this computer "
                              f"({runner_prefix(host_name(), computer_id(tmp_path))}...), so it checked another")
    failed = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "failure", "runner_name": other}])
    assert any(t.startswith(f"windows: probe failure on {other}, not on this computer") for t in
               texts(failed, Level.FAIL))


def test_the_probe_waits_for_github_to_show_the_run_it_just_started(tmp_path: Path, pem: str) -> None:
    # GitHub can answer 404 for a run it started a few seconds ago, though it's there
    answers = [reply(404, {"message": "Not Found"}), reply(404, {"message": "Not Found"}),
               reply(200, {"status": "queued"}), reply(200, {"status": "completed"})]
    http = probe_http().on("GET", r"/actions/runs/2$", lambda *_: answers.pop(0) if len(answers) > 1 else answers[0])
    report = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "success", "runner_name": mine(tmp_path)}],
                       http)
    assert report.ok, [line.render() for line in report.failures]
    assert texts(report, Level.OK) == [f"windows: probe passed on {mine(tmp_path)} (u)"]
    assert len(http.calls("GET", r"/actions/runs/2$")) == 4


def test_the_probe_fails_with_githubs_error_when_its_run_stays_missing(tmp_path: Path, pem: str) -> None:
    # Past a minute, a 404 is GitHub's error (say, an App that can't read the repo's Actions), not a wait
    http = probe_http().on("GET", r"/actions/runs/2$", reply(404, {"message": "Not Found"}))
    with pytest.raises(GitHubError, match=r"GET /repos/me/probe/actions/runs/2: HTTP 404"):
        run_probe(tmp_path, pem, [], http)
    assert len(http.calls("GET", r"/actions/runs/2$")) == 7   # every 10 s, from the dispatch to a minute after it


def test_the_probe_fails_when_github_doesnt_say_which_run_it_started(tmp_path: Path, pem: str) -> None:
    with pytest.raises(GitHubError, match="didn't say which run it started"):
        run_probe(tmp_path, pem, [], probe_http().on("POST", r"/dispatches$", reply(204)))


def test_the_probe_that_doesnt_finish_names_its_run(tmp_path: Path, pem: str) -> None:
    http = probe_http().on("GET", r"/actions/runs/2$", reply(200, {"status": "queued"}))
    report = run_probe(tmp_path, pem, [], http)
    assert "windows: the probe didn't finish within 15 minutes (u)" in texts(report, Level.FAIL)


def test_test_reports_what_is_wrong(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = probe_http()
    http.on("GET", r"/app$", reply(200, {"slug": "x", "owner": {"login": "me"},
                                         "permissions": {"administration": "read"}}))
    http.on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": False}]}))
    http.on("GET", r"api\.github\.com/repos/actions/runner/releases", reply(200, [
        {"tag_name": "v2.400.0", "published_at": "2026-09-01T00:00:00Z"}]))
    clock = Clock()
    clock.now = 1_797_000_000.0  # 2026-12
    report = Report()
    make(tmp_path, FakeRunner().on(["wsb"], missing("wsb")), http, clock=clock).test(report, workflow=True)
    failed = " | ".join(texts(report, Level.FAIL))
    for expected in ("needs administration: write", "me/one is public",
                     "me/two is in [github] repos, but no App here is installed on it: install me's App on it: "
                     "https://github.com/apps/x/installations/new",
                     "no repos to serve", "after 63 days", "isn't turned on", "isn't running"):
        assert expected in failed
    assert "--workflow needs [github] probe_repo: a private repo with the probe workflow" in texts(report, Level.FAIL)


def test_test_only_warns_of_an_app_that_may_not_read_pull_requests(tmp_path: Path, pem: str) -> None:
    """An App made before runshed asked for it serves as before: only the check for merge conflicts is skipped."""
    _github.store(tmp_path, 5, pem)
    had = {"administration": "write", "actions": "write", "actions_variables": "write", "metadata": "read"}

    def tested(permissions: dict[str, str], **values: str) -> Report:
        http = probe_http().on("GET", r"/app$", reply(200, {"slug": "x", "owner": {"login": "me"},
                                                            "permissions": permissions}))
        report = Report()
        make(tmp_path, FakeRunner(), http, settings=make_settings(**values)).test(report)
        return report

    report = tested(had)
    [warning] = [t for t in texts(report, Level.WARN) if "pull_requests" in t]
    assert warning.startswith("App x has no pull_requests: read, so a queued run of a pull request with a merge "
                              "conflict isn't cancelled: set Pull requests to Read-only in the App's settings")
    assert not [t for t in texts(report, Level.FAIL) if "App x" in t]
    off = tested(had, RUNSHED_SERVICE_CANCEL_CONFLICTED_RUNS="false")   # the check is off: nothing to say
    assert not [t for t in texts(off) if "pull_requests" in t]
    for has in ("read", "write"):
        assert not [t for t in texts(tested(had | {"pull_requests": has})) if "pull_requests" in t]
    assert not [t for t in texts(tested(had | {"pull_requests": "read"})) if "accepted" in t]   # none listed: no claim
    without = tested({"administration": "write", "actions": "read", "metadata": "read", "pull_requests": "read"})
    failed = [t for t in texts(without, Level.FAIL) if "App x" in t]   # every other permission still fails
    assert len(failed) == 2 and "needs actions: write (it has read)" in failed[0]
    assert "needs actions_variables: write (it has none)" in failed[1]


def test_test_says_when_an_installation_hasnt_accepted_a_permission_the_app_has(tmp_path: Path, pem: str) -> None:
    """A permission saved in the App's settings does nothing until its installation accepts it."""
    _github.store(tmp_path, 5, pem)
    asked = dict(_github.PERMISSIONS)

    def tested(accepted: dict[str, str], **values: str) -> Report:
        http = probe_http().on("GET", r"/app$", reply(200, {"slug": "x", "owner": {"login": "me"},
                                                            "permissions": asked}))
        http.on("GET", r"/app/installations$", reply(200, [{"id": 7, "account": {"login": "me"},
                                                            "permissions": accepted}]))
        report = Report()
        make(tmp_path, FakeRunner(), http, settings=make_settings(**values)).test(report)
        return report

    old = {name: level for name, level in asked.items() if name != "pull_requests"}
    report = tested(old)
    [warning] = [t for t in texts(report, Level.WARN) if "pull_requests" in t]
    assert warning.startswith("App x has pull_requests: read, but its installation hasn't accepted it (it has none): "
                              "open https://github.com/apps/x/installations/new and accept the new permission, then "
                              "runshed restart")
    assert not [t for t in texts(report, Level.FAIL) if "App x" in t]
    assert not [t for t in texts(tested(old, RUNSHED_SERVICE_CANCEL_CONFLICTED_RUNS="false")) if "pull_requests" in t]
    for has in ("read", "write"):
        assert not [t for t in texts(tested(old | {"pull_requests": has})) if "accepted" in t]
    [failed] = [t for t in texts(tested(asked | {"actions": "read"}), Level.FAIL) if "App x" in t]
    assert failed.startswith("App x has actions: write, but its installation hasn't accepted it (it has read)")


def test_test_serves_every_private_repo_the_app_is_installed_on(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = probe_http()
    http.on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": True}, {"full_name": "me/open", "private": False}]}))
    report = Report()
    settings = make_settings(RUNSHED_GITHUB_REPOS="")
    make(tmp_path, FakeRunner(), http, settings).test(report, probe=False)
    assert "serves windows jobs of the private repos the App is installed on" in texts(report, Level.OK)
    assert "me/one: private, and the App can manage its runners" in texts(report, Level.OK)
    assert "App runshed of me; pick its repos at https://github.com/apps/runshed/installations/new" in texts(
        report, Level.OK)
    # Installed on all repos, a public one is only skipped: it's not a mistake to fix
    assert "me/open is public: runshed never serves it" in texts(report, Level.WARN)
    assert not [t for t in texts(report, Level.FAIL) if "me/" in t or "no repos" in t]
    # init runs test right after start, which no longer waits for the first tick: that's fine
    _service.write_state(tmp_path, {"running": True, "phase": "starting", "updated": Clock().now,
                                    "repos": ["me/one"]})
    report = Report()
    make(tmp_path, FakeRunner(), http, settings).test(report, probe=False)
    assert "the service runs, starting: its first pass over 1 repos (no heartbeat yet)" in texts(report, Level.OK)


def test_start_with_no_repos_yet_says_where_to_add_them(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings, http = with_tools(tmp_path)
    clock = Clock()
    make(tmp_path, http=http, settings=settings, clock=clock).setup(Report())
    clock.on_sleep.append(lambda: _service.write_state(tmp_path, {"running": True, "updated": clock.now,
                                                                  "serve": ["windows"], "repos": []}))
    report = Report()
    make(tmp_path, FakeRunner(), http, settings, clock=clock).start(report)
    assert "serving windows jobs of 0 repos (scheduled task runshed, at your sign-in)" in texts(report, Level.OK)
    assert [t for t in texts(report, Level.WARN) if "install the App on your private repos" in t]


def clone(tmp_path: Path, workflow: str) -> tuple[Path, FakeRunner]:
    folder = tmp_path / "clone"
    (folder / ".github" / "workflows").mkdir(parents=True)
    (folder / ".github" / "workflows" / "ci.yml").write_text(workflow, encoding="utf-8")
    runner = FakeRunner().on(["git", "-C", str(folder), "remote", "-v"],
                             done("origin\thttps://github.com/me/one.git (fetch)\n"))
    return folder, runner


PICKED = ("jobs:\n  pick:\n    uses: seanmccu/runshed/.github/workflows/pick.yml@abc\n"
          "  test:\n    needs: pick\n    runs-on: ${{ fromJSON(needs.pick.outputs.linux) }}\n"
          "  gate:\n    runs-on: ubuntu-latest\n")


def test_repo_check_passes_a_repo_set_up_to_run_here(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, PICKED)
    report = Report()
    make(tmp_path, runner).repo_check(report, "ME/one", folder)
    assert report.ok, texts(report, Level.FAIL)
    assert texts(report, Level.OK) == ["me/one: private, and served here",
                                       "the pick workflow (seanmccu/runshed) is public: any repo can call it",
                                       "ci.yml: pick is the pick job", "ci.yml: test runs where the pick job says"]
    assert "ci.yml: gate always runs on GitHub's runners (ubuntu-latest)" in texts(report)


@pytest.mark.parametrize(("listed", "settings", "expected"), [
    ([], None, "me/one: no App here is installed on it (or it's archived, or not there): install me's App on it: "
               "https://github.com/apps/runshed/installations/new"),
    ([{"full_name": "me/one", "private": False}], None, "me/one is public: runshed never serves it"),
    ([{"full_name": "me/one", "private": True}], "me/two",
     "me/one isn't in [github] repos, which narrows the repos served here"),
])
def test_repo_check_says_why_a_repo_isnt_served(tmp_path: Path, pem: str, listed: list[dict[str, object]],
                                                settings: str | None, expected: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, PICKED)
    http = github_http().on("GET", r"/installation/repositories\?", reply(200, {"repositories": listed}))
    report = Report()
    chosen = make_settings(RUNSHED_GITHUB_REPOS=settings) if settings else None
    make(tmp_path, runner, http, chosen).repo_check(report, "me/one", folder)
    assert [t for t in texts(report, Level.FAIL) if t.startswith(expected)]


def test_repo_check_fails_without_a_pick_job_and_warns_on_other_runners(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, "jobs:\n  old:\n    runs-on: [self-hosted, ci-runners-linux]\n")
    report = Report()
    make(tmp_path, runner).repo_check(report, "me/one", folder)
    assert texts(report, Level.FAIL) == ["no job runs on runshed's runners: runshed repo add me/one prints what "
                                         "to change"]
    assert texts(report, Level.WARN) == ["ci.yml: old always waits for a self-hosted runner that isn't runshed's "
                                         "([self-hosted, ci-runners-linux])"]


FALLBACK_OFF = {"RUNSHED_WINDOWS_FALLBACK": "false", "RUNSHED_LINUX_FALLBACK": "false",
                "RUNSHED_MACOS_FALLBACK": "false"}


def test_repo_check_with_the_fallback_off_passes_a_plain_runs_on_and_skips_the_pick_checks(
        tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, "jobs:\n  test:\n    runs-on: [self-hosted, runshed-windows]\n")
    http = github_http()
    report = Report()
    make(tmp_path, runner, http, make_settings(**FALLBACK_OFF)).repo_check(report, "me/one", folder)
    assert report.ok, texts(report, Level.FAIL)
    assert texts(report, Level.OK) == ["me/one: private, and served here",
                                       "ci.yml: test runs on runshed's runners ([self-hosted, runshed-windows])"]
    assert not http.calls("GET", r"/repos/seanmccu/runshed$") and not http.calls("GET", r"/actions/permissions")


def test_repo_check_with_the_fallback_off_still_checks_a_pick_job_the_repo_calls(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, PICKED)
    report = Report()
    make(tmp_path, runner, settings=make_settings(**FALLBACK_OFF)).repo_check(report, "me/one", folder)
    assert report.ok and "the pick workflow (seanmccu/runshed) is public: any repo can call it" in texts(report)


def test_repo_check_says_a_plain_runs_on_waits_though_the_fallback_is_on(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, "jobs:\n  test:\n    runs-on: [self-hosted, runshed-windows]\n")
    report = Report()
    make(tmp_path, runner, settings=make_settings(RUNSHED_WINDOWS_FALLBACK="true")).repo_check(
        report, "me/one", folder)
    assert report.ok and [t for t in texts(report) if t.startswith(
        "ci.yml: test always waits for runshed's runners ([self-hosted, runshed-windows]), though [windows] "
        "fallback is on")]


def test_repo_add_with_the_fallback_off_prints_a_plain_runs_on_and_asks_git_nothing(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, "jobs:\n  test:\n    runs-on: windows-latest\n")
    report = Report()
    printed = make(tmp_path, runner, settings=make_settings(**FALLBACK_OFF)).repo_add(report, "me/one", folder)
    assert report.ok, texts(report, Level.FAIL)
    assert "  test:   # now runs-on: windows-latest\n    runs-on: [self-hosted, runshed-windows]\n" in printed
    assert "pick" not in printed and not [c for c in runner.calls if c[:2] == ("git", "ls-remote")]


def test_repo_check_skips_workflows_outside_a_clone_of_the_repo(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, _ = clone(tmp_path, PICKED)
    other = FakeRunner().on(["git"], done("origin\thttps://github.com/me/two.git (fetch)\n"))
    report = Report()
    make(tmp_path, other).repo_check(report, "me/one", folder)
    assert report.ok and texts(report, Level.WARN) == [
        f"workflows not checked: {folder} isn't a clone of me/one (run it in one, or give --path)"]
    report = Report()
    make(tmp_path, FakeRunner().on(["git"], missing("git"))).repo_check(report, "me/one", folder)
    assert [t for t in texts(report, Level.WARN) if t.startswith("workflows not checked: git isn't there")]


@pytest.mark.parametrize(("pick", "expected"), [
    ({"private": False}, (Level.OK, "the pick workflow (seanmccu/runshed) is public: any repo can call it")),
    ({"private": True}, (Level.FAIL, "the pick workflow (seanmccu/runshed) isn't public, so other repos can't")),
    (None, (Level.FAIL, "the pick workflow (seanmccu/runshed) isn't public, so other repos can't")),
])
def test_other_repos_can_call_the_pick_workflow_while_it_is_public(
        tmp_path: Path, pem: str, pick: dict[str, object] | None, expected: tuple[Level, str]) -> None:
    _github.store(tmp_path, 5, pem)
    http = github_http()
    http.on("GET", r"/repos/seanmccu/runshed$", reply(200, pick) if pick else reply(404))
    report = Report()
    make(tmp_path, FakeRunner().on(["git"], done("")), http, fallback_on()).repo_check(report, "me/one", tmp_path)
    assert [t for t in texts(report, expected[0]) if t.startswith(expected[1])]


def test_repo_check_says_an_account_without_an_app_needs_its_own(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    report = Report()
    make(tmp_path, FakeRunner().on(["git"], done(""))).repo_check(report, "acme/one", tmp_path)
    assert [t for t in texts(report, Level.FAIL) if t.startswith(
        "acme/one: no App here is installed on it") and t.endswith("runshed app --org acme makes its own")]


def org_http() -> FakeHttp:
    """The App of the organization acme, installed on acme/one."""
    http = github_http()
    http.on("GET", r"/app/installations$", reply(200, [{"id": 7, "account": {"login": "acme"}}]))
    http.on("GET", r"/app$", reply(200, {"slug": "runshed-acme", "owner": {"login": "acme", "type": "Organization"},
                                         "permissions": {}}))
    http.on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "acme/one", "private": True}]}))
    return http


@pytest.mark.parametrize(("policy", "listed", "expected"), [
    (reply(200, {"enabled_repositories": "all"}), None,
     (Level.OK, "acme lets its repos have their own self-hosted runners")),
    (reply(200, {"enabled_repositories": "none"}), None,
     (Level.FAIL, "acme turns off repo-level self-hosted runners")),
    (reply(200, {"enabled_repositories": "selected"}), [{"full_name": "acme/one"}],
     (Level.OK, "acme lets acme/one have its own self-hosted runners")),
    (reply(200, {"enabled_repositories": "selected"}), [{"full_name": "acme/two"}],
     (Level.FAIL, "acme lets only selected repos have their own self-hosted runners")),
    (reply(403, {"message": "Resource not accessible by integration"}), None,
     (Level.INFO, "GitHub doesn't tell the App whether acme lets acme/one have its own self-hosted runners")),
])
def test_repo_check_says_when_an_organization_turns_off_repo_runners(
        tmp_path: Path, pem: str, policy: Response, listed: list[dict[str, str]] | None,
        expected: tuple[Level, str]) -> None:
    _github.store(tmp_path, 5, pem)
    http = org_http().on("GET", r"/orgs/acme/actions/permissions/self-hosted-runners$", policy)
    if listed is not None:
        http.on("GET", r"/self-hosted-runners/repositories\?", reply(200, {"repositories": listed}))
    report = Report()
    make(tmp_path, FakeRunner().on(["git"], done("")), http, make_settings(RUNSHED_GITHUB_REPOS="")).repo_check(
        report, "acme/one", tmp_path)
    assert "acme/one: private, and served here" in texts(report, Level.OK)
    assert [t for t in texts(report, expected[0]) if t.startswith(expected[1])], texts(report)


def test_a_personal_repo_has_no_organization_runner_policy(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = github_http()
    make(tmp_path, FakeRunner().on(["git"], done("")), http).repo_check(Report(), "me/one", tmp_path)
    assert not http.calls("GET", "/orgs/")


@pytest.mark.parametrize(("policy", "patterns", "expected"), [
    ({"enabled": False}, None, (Level.FAIL, "Actions is off in me/one")),
    ({"enabled": True, "allowed_actions": "local_only"}, None,
     (Level.FAIL, "me/one may use only its own account's actions and reusable workflows")),
    ({"enabled": True, "allowed_actions": "selected"}, ["seanmccu/runshed/.github/workflows/pick.yml@*"],
     (Level.OK, "me/one's Actions policy allows the pick workflow (seanmccu/runshed)")),
    ({"enabled": True, "allowed_actions": "selected"}, ["actions/*"],
     (Level.WARN, "me/one may use only selected actions and reusable workflows")),
    (None, None, (Level.WARN, "GitHub doesn't tell the App me/one's Actions policy")),
])
def test_repo_check_reads_the_actions_policy(tmp_path: Path, pem: str, policy: dict[str, object] | None,
                                             patterns: list[str] | None, expected: tuple[Level, str]) -> None:
    _github.store(tmp_path, 5, pem)
    http = github_http().on("GET", r"/repos/me/one/actions/permissions$",
                            reply(200, policy) if policy else reply(403, {"message": "no"}))
    http.on("GET", r"/repos/me/one/actions/permissions/selected-actions$",
            reply(200, {"github_owned_allowed": True, "patterns_allowed": patterns or []}))
    report = Report()
    make(tmp_path, FakeRunner().on(["git"], done("")), http, fallback_on()).repo_check(report, "me/one", tmp_path)
    assert [t for t in texts(report, expected[0]) if t.startswith(expected[1])], texts(report)


@pytest.mark.parametrize(("patterns", "allowed"), [
    (["seanmccu/*"], True),
    (["actions/checkout@*, seanmccu/runshed/*"], True),
    (["SeanMcCu/Runshed/.github/workflows/pick.yml@*"], True),
    (["seanmccu/*", "!seanmccu/runshed/*"], False),
    (["seanmccu/runshed/.github/workflows/pick.yml@v1"], False),
    ([], False),
])
def test_pick_allowed_reads_a_policys_patterns(patterns: list[str], allowed: bool) -> None:
    assert _repos.pick_allowed(patterns) is allowed


def test_test_warns_of_two_apps_for_one_account(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    second = _github.store(tmp_path, 6, pem)
    report = Report()
    make(tmp_path, FakeRunner(), probe_http()).test(report, probe=False)
    assert texts(report, Level.WARN)[0] == (f"App runshed belongs to me too, whose repos App 5 serves: delete its "
                                            f"key ({second.key_file})")


def test_test_counts_the_heartbeat_against_each_apps_own_limit(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = probe_http().on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": True}, {"full_name": "me/two", "private": True}]}))
    report = Report()
    make(tmp_path, FakeRunner(), http).test(report, probe=False)
    assert [t for t in texts(report, Level.OK) if t.startswith("the heartbeat: about 120 writes an hour (2 repos, ")]


def test_repo_add_prints_the_changes_pinned_to_runsheds_main_from_git(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, "jobs:\n  test:\n    runs-on: ubuntu-latest\n")
    runner.on(["git", "ls-remote"], done("abc123\trefs/heads/main\n"))
    report = Report()
    printed = make(tmp_path, runner, settings=fallback_on()).repo_add(report, "me/one", folder)
    assert report.ok, texts(report, Level.FAIL)   # no job here yet is what repo add is for
    assert "no job runs here yet" in texts(report)
    assert "uses: seanmccu/runshed/.github/workflows/pick.yml@abc123 # main" in printed
    assert "runs-on: ${{ fromJSON(needs.pick.outputs.linux) }}" in printed
    ls = next(c for c in runner.calls if c[:2] == ("git", "ls-remote"))
    assert ls == ("git", "ls-remote", "https://github.com/seanmccu/runshed.git", "refs/heads/main")


def test_repo_add_keeps_the_pin_the_repo_uses_and_says_when_git_cant_tell(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    folder, runner = clone(tmp_path, PICKED)
    report = Report()
    printed = make(tmp_path, runner, settings=fallback_on()).repo_add(report, "me/one", folder)
    assert "gate:   # now runs-on: ubuntu-latest" in printed and "Add the pick job" not in printed
    (folder / ".github" / "workflows" / "ci.yml").write_text("jobs:\n  a:\n    runs-on: ubuntu-latest\n",
                                                            encoding="utf-8")
    runner.on(["git", "ls-remote"], missing("git"))
    printed = make(tmp_path, runner, settings=fallback_on()).repo_add(Report(), "me/one", folder)
    assert "pick.yml@<commit>  # a commit of its main" in printed


def test_repo_add_prints_nothing_outside_a_clone(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    assert make(tmp_path, FakeRunner().on(["git"], done(""))).repo_add(Report(), "me/one", tmp_path) == ""


def test_test_checks_the_pick_workflow_for_each_owner_served(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = probe_http()
    http.on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": True}, {"full_name": "Me/two", "private": True}]}))
    report = Report()
    make(tmp_path, FakeRunner(), http, fallback_on()).test(report, probe=False)
    assert texts(report, Level.OK).count("the pick workflow (seanmccu/runshed) is public: any repo can call it") == 1


def test_test_skips_the_pick_workflow_when_no_system_served_has_the_fallback_on(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = probe_http()
    report = Report()
    make(tmp_path, FakeRunner(), http).test(report, probe=False)   # the fallback is off by default
    assert not http.calls("GET", r"/repos/seanmccu/runshed$")
    assert not [t for t in texts(report) if "pick workflow" in t]


def test_pin_writes_the_newest_pins(tmp_path: Path) -> None:
    sha = "c" * 64
    http = FakeHttp()
    for repo, tag, assets in (("actions/runner", "v2.400.0", ("actions-runner-win-x64-2.400.0.zip",
                                                              "actions-runner-linux-x64-2.400.0.tar.gz",
                                                              "actions-runner-osx-arm64-2.400.0.tar.gz")),
                              ("openai/tart", "2.50.0", ("tart.tar.gz",)),
                              ("openai/softnet", "0.30.0", ("softnet.tar.gz",)),
                              ("git-for-windows/git", "v2.60.0.windows.1", ("Git-2.60.0-64-bit.tar.bz2",)),
                              ("PowerShell/PowerShell", "v7.8.0", ("PowerShell-7.8.0-win-x64.zip",)),
                              ("koalaman/shellcheck", "v0.12.0", ("shellcheck-v0.12.0.linux.x86_64.tar.xz",)),
                              ("docker/sbx-releases", "v0.60.0", ("DockerSandboxes-linux-amd64-ubuntu2404.deb",)),
                              ("astral-sh/uv", "0.14.0", ("uv-x86_64-pc-windows-msvc.zip",))):
        listed = [{"tag_name": tag, "published_at": "2026-01-01T00:00:00Z",
                   "assets": [{"name": a, "digest": f"sha256:{sha}"} for a in assets]}]
        http.on("GET", rf"repos/{repo}/releases", reply(200, listed))
    http.on("GET", r"rust-lang/rustup/tags\?", reply(200, [{"name": "1.30.0"}]))   # a tag, not a release
    http.on("GET", r"rust-lang/rustup/git/ref/tags/1\.30\.0$", reply(200, {"object": {"type": "commit", "sha": "c"}}))
    http.on("GET", r"rust-lang/rustup/git/commits/c$", reply(200, {"committer": {"date": "2026-01-01T00:00:00Z"}}))
    http.on("GET", r"static\.rust-lang\.org/rustup/archive/1\.30\.0/", reply(200, f"{sha} *./rustup-init".encode()))
    image = "sha256:" + "d" * 64
    http.on("GET", r"hub\.docker\.com/v2/namespaces/sbx/repositories/shell-docker-image/tags", reply(200, {"results": [
        {"name": "latest", "digest": "sha256:" + "e" * 64, "tag_last_pushed": "2026-01-01T00:00:00Z"},
        {"name": "20251231-" + "a" * 40, "digest": image, "tag_last_pushed": "2025-12-31T05:00:00Z"}]}))
    http.on("GET", r"ghcr\.io/token", reply(200, {"token": "t"}))
    mac_image = "sha256:" + "f" * 64
    http.on("GET", r"ghcr\.io/v2/cirruslabs/macos-tahoe-base/manifests/latest$",
            reply(200, {"annotations": {"org.cirruslabs.tart.upload-time": "2025-12-01T00:00:00Z"}},
                  {"Docker-Content-Digest": mac_image}))
    config = tmp_path / "config.toml"
    config.write_text(DEFAULTS.read_text(encoding="utf-8"), encoding="utf-8")
    report = Report()
    make(tmp_path, http=http).pin(config, dry_run=True, report=report)
    assert "windows.uv.version = 0.14.0 (2026-01-01)" in texts(report)
    assert config.read_text(encoding="utf-8") == DEFAULTS.read_text(encoding="utf-8")  # a dry run writes nothing
    report = Report()
    http.requests.clear()
    make(tmp_path, http=http).pin(config, dry_run=False, report=report, github_token="tok")
    assert "changed runner.version = 2.400.0" in texts(report)  # what the pin workflow's commit lists
    github_calls = [c for c in http.requests if "api.github.com" in c[1]]
    assert github_calls and all(c[3]["Authorization"] == "Bearer tok" for c in github_calls)
    assert all("Authorization" not in c[3] for c in http.requests if "hub.docker.com" in c[1])
    text = config.read_text(encoding="utf-8")
    pins = tomllib.loads(text)
    assert pins["runner"]["version"] == "2.400.0" and pins["windows"]["pwsh"]["sha256"] == sha
    assert pins["runner"]["linux_x64_sha256"] == sha and pins["linux"]["shellcheck"]["version"] == "0.12.0"
    assert pins["linux"]["rustup"] == {"version": "1.30.0", "sha256": sha}
    assert pins["windows"]["rustup"] == {"version": "1.30.0", "sha256": sha}
    assert all("Authorization" not in c[3] for c in http.requests if "rust-lang.org" in c[1])
    assert pins["linux"]["sbx"] == {"version": "0.60.0", "deb_sha256": sha}
    assert pins["linux"]["image"] == f"docker.io/sbx/shell-docker-image@{image}"
    assert f"# renovate: datasource=docker tag=20251231-{'a' * 40}\n" in text
    assert pins["runner"]["osx_arm64_sha256"] == sha and pins["macos"]["tart"]["version"] == "2.50.0"
    assert pins["macos"]["softnet"]["version"] == "0.30.0"
    assert pins["macos"]["image"] == f"ghcr.io/cirruslabs/macos-tahoe-base@{mac_image}"


def test_restart_leaves_a_running_service_alone_when_it_couldnt_start_again(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    _service.write_state(tmp_path, {"running": True})
    runner = FakeRunner()
    with pytest.raises(SettingsError, match="(run runshed setup)\\)\nthe service was left as it was"):
        make(tmp_path, runner).restart(Report())
    # Not stopped, and the task untouched: the only command was the readiness check
    assert not _service.stop_file(tmp_path).exists() and runner.calls == [("wsb", "list")]


def test_restart_stops_then_starts(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings, http = with_tools(tmp_path)
    clock = Clock()
    make(tmp_path, http=http, settings=settings, clock=clock).setup(Report())
    _service.write_state(tmp_path, {"running": True})

    def service() -> None:  # the old one stops when asked; once it has, the new one is up a second later
        if _service.stop_file(tmp_path).exists():
            _service.stop_file(tmp_path).unlink()
            _service.write_state(tmp_path, {"running": False})
        else:
            _service.write_state(tmp_path, {"running": True, "updated": clock.now, "serve": ["windows"],
                                            "repos": ["me/one", "me/two"]})
    clock.on_sleep.append(service)
    report = Report()
    make(tmp_path, FakeRunner(), http, settings, clock=clock).restart(report)
    assert texts(report, Level.OK) == ["stopped, VMs deleted: while this computer is off, windows jobs wait for "
                                       "it (fallback = false)",
                                       "serving windows jobs of 2 repos (scheduled task runshed, at your sign-in)"]


# ---- Linux ----

def linux_runner(*tags: str) -> FakeRunner:
    listed = json.dumps([{"repository": "docker.io/library/" + t.split(":")[0], "tag": t.split(":")[1]} for t in tags])
    return (FakeRunner().on(["sbx", "version"], done("sbx version v0.55.0"))
            .on(["sbx", "template", "ls"], done(listed))
            .on(["sbx", "secret", "ls"], done(json.dumps({"secrets": [], "custom_secrets": []}))))


def test_setup_builds_the_linux_template_when_linux_is_served(tmp_path: Path) -> None:
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="linux")
    tag = template_tag(settings.linux)
    report = Report()
    runner = linux_runner(tag).on(["powershell.exe"], done("1"))   # the Hypervisor Platform is on
    assert make(tmp_path, runner, settings=settings).setup(report) is False
    assert texts(report, Level.OK) == ["The Windows Hypervisor Platform is on", f"template {tag} ready"]
    with pytest.raises(RunshedError, match=r"\[service\] systems = \[\"windows\"\]"):
        make(tmp_path, windows_runner().on(["sbx"], missing("sbx")), settings=settings).setup(Report())


def test_start_needs_the_linux_template(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="linux")
    with pytest.raises(SettingsError, match="linux: its template isn.t built"):
        make(tmp_path, linux_runner("runshed-linux:old"), settings=settings).start(Report())
    with pytest.raises(SettingsError, match="sbx isn't installed"):
        make(tmp_path, FakeRunner().on(["sbx"], missing("sbx")), settings=settings).start(Report())
    app = make(tmp_path, linux_runner(template_tag(settings.linux)), settings=settings)
    assert app._can_start() == {}
    assert list(app.backends()) == [System.LINUX]



@pytest.mark.parametrize(("repos", "every", "level"), [(4, "60", Level.OK), (25, "60", Level.WARN),
                                                       (25, "120", Level.OK)])
def test_test_says_what_the_heartbeat_costs(tmp_path: Path, repos: int, every: str, level: Level) -> None:
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_SERVICE_HEARTBEAT_SECONDS=every)
    report = Report()
    make(tmp_path, settings=settings)._check_heartbeat_cost(report, repos)
    writes = round(3600 / int(every) * repos * 2)
    assert [t for t in texts(report, level) if t.startswith(f"the heartbeat: about {writes} writes an hour")]
    assert settings.stale_seconds == int(every) * 3


def test_test_warns_of_an_overflow_limit_that_does_nothing(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)

    def said(**values: str) -> list[str]:
        report = Report()
        settings = make_settings(RUNSHED_WINDOWS_OVERFLOW_AFTER="4", **values)
        make(tmp_path, FakeRunner(), probe_http(), settings).test(report, probe=False)
        return [t for t in texts(report, Level.WARN) if "overflow_after = " in t]
    assert said() == ["[windows] overflow_after = 4 does nothing, as [windows] fallback is off: windows jobs wait for "
                      "this computer however many are queued. Set fallback = true too, or take overflow_after out"]
    assert said(RUNSHED_WINDOWS_FALLBACK="true") == []


def test_the_heartbeats_cost_includes_the_count_of_waiting_jobs(tmp_path: Path) -> None:
    # One more write per repo each heartbeat for a system with an overflow limit: Linux here. Windows' limit does
    # nothing, with its fallback off
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_LINUX_FALLBACK="true",
                             RUNSHED_LINUX_OVERFLOW_AFTER="8", RUNSHED_WINDOWS_OVERFLOW_AFTER="4")
    report = Report()
    make(tmp_path, settings=settings)._check_heartbeat_cost(report, 4)
    assert texts(report, Level.OK) == ["the heartbeat: about 720 writes an hour (4 repos, 2 systems, 1 with its "
                                       "count of waiting jobs, every 60 s), of the App's 5000 calls an hour"]
    report = Report()
    make(tmp_path, settings=settings)._check_heartbeat_cost(report, 15)   # 1,800 without the count: under half
    assert [t for t in texts(report, Level.WARN) if t.startswith("the heartbeat: about 2700 writes an hour")]


def run_languages(tmp_path: Path, pem: str, jobs: list[dict[str, Any]], state: str = "completed"
                  ) -> tuple[Report, FakeHttp]:
    """runshed test --workflow's languages run on Linux, whose run (5) has these jobs."""
    _github.store(tmp_path, 5, pem)
    clock = Clock()
    _service.write_state(tmp_path, {"running": True, "updated": clock.now, "last_heartbeat": clock.now})
    settings = make_settings(RUNSHED_GITHUB_PROBE_REPO="me/probe", RUNSHED_SERVICE_SYSTEMS="linux",
                             RUNSHED_SERVICE_LANGUAGES="python rust")
    http = probe_http()
    http.on("GET", r"/actions/workflows/runshed-languages\.yml$", reply(200, {"id": 9}))
    http.on("POST", r"/workflows/runshed-languages\.yml/dispatches$",
            reply(200, {"workflow_run_id": 5, "html_url": "langs"}))
    http.on("GET", r"/actions/runs/5$", reply(200, {"status": state}))
    http.on("GET", r"/actions/runs/5/jobs", reply(200, {"jobs": jobs}))
    report = Report()
    app = make(tmp_path, FakeRunner(), http, settings, clock=clock)
    app._languages(report, app.github(), "me/probe", "main", mine(tmp_path), 1800)
    return report, http


def lang_job(name: str, runner: str, conclusion: str = "success") -> dict[str, Any]:
    """A job that set its language up in 12 s (two Install steps) and took 40 s in all."""
    return {"name": name, "conclusion": conclusion, "runner_name": runner,
            "started_at": "2026-12-17T10:00:00Z", "completed_at": "2026-12-17T10:00:40Z",
            "steps": [{"name": "Set up job", "started_at": "2026-12-17T10:00:00Z",
                       "completed_at": "2026-12-17T10:00:03Z"},
                      {"name": f"Install {name}", "started_at": "2026-12-17T10:00:03Z",
                       "completed_at": "2026-12-17T10:00:13Z"},
                      {"name": "Install its tools", "started_at": "2026-12-17T10:00:13Z",
                       "completed_at": "2026-12-17T10:00:15Z"},
                      {"name": "Build", "started_at": "2026-12-17T10:00:15Z", "completed_at": "2026-12-17T10:00:40Z"}]}


def test_the_languages_workflow_runs_each_listed_language_and_says_how_long_it_took(tmp_path: Path, pem: str) -> None:
    report, http = run_languages(tmp_path, pem, [lang_job("python", mine(tmp_path)), lang_job("rust", mine(tmp_path)),
                                                 {"name": "go", "conclusion": "skipped"}])
    assert report.ok, [line.render() for line in report.failures]
    assert texts(report, Level.OK) == ["linux: python set up in 12 s, the job took 40 s",
                                       "linux: rust set up in 12 s, the job took 40 s"]
    [(_, _, body, _)] = http.calls("POST", r"runshed-languages\.yml/dispatches$")
    assert body["inputs"] == {"system": "linux", "runner": "runshed", "languages": '["python", "rust"]'}


def test_the_languages_workflow_fails_a_failed_language_and_warns_of_one_elsewhere(tmp_path: Path, pem: str) -> None:
    other = "runshed-other-pc-abc123-linux-def456"
    report, _ = run_languages(tmp_path, pem, [lang_job("python", mine(tmp_path), "failure"), lang_job("rust", other)])
    assert texts(report, Level.FAIL) == [f"linux: python failure on {mine(tmp_path)} (langs)"]
    [warning] = texts(report, Level.WARN)
    assert warning.startswith(f"linux: rust passed on {other}, not on this computer")


def test_the_languages_workflow_warns_of_a_listed_language_it_has_no_job_for(tmp_path: Path, pem: str) -> None:
    report, _ = run_languages(tmp_path, pem, [lang_job("python", mine(tmp_path))])
    assert report.ok
    assert texts(report, Level.WARN) == [
        "linux: runshed-languages.yml has no job for rust, so it isn't checked (langs)"]


def test_the_languages_workflow_that_doesnt_finish_names_its_run(tmp_path: Path, pem: str) -> None:
    report, _ = run_languages(tmp_path, pem, [], state="queued")
    assert "linux: the languages workflow didn't finish within 30 minutes (langs)" in texts(report, Level.FAIL)


def test_the_languages_workflow_is_only_warned_of_when_the_probe_repo_has_none(tmp_path: Path, pem: str) -> None:
    report = run_probe(tmp_path, pem, [{"name": "windows", "conclusion": "success", "runner_name": mine(tmp_path)}])
    assert report.ok
    assert texts(report, Level.WARN) == ["me/probe has no runshed-languages.yml, so the languages aren't checked: copy "
                                         "examples/runshed-languages.yml from runshed"]
