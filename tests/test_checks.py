"""runshed test: each check behind it, through Runshed.test or on its own."""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import make_settings
from fakes import FakeHttp, FakeRunner, done, github_http, missing, reply
from test_app import PUBLIC, RUNNER, Clock, fallback_on, make, no_ports, probe_http, texts
from test_tools import pinned

from runshed import _checks, _github, _service
from runshed._app import computer_id, host_name
from runshed._errors import GitHubError
from runshed._fleet import runner_prefix
from runshed._linux import template_tag
from runshed._report import Level, Report
from runshed._runner import Completed
from runshed._settings import Settings, System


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


def test_test_has_an_arm64_linux_vm_on_a_mac_try_the_gateway_too(tmp_path: Path, pem: str,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    _github.store(tmp_path, 5, pem)
    runner = FakeRunner().on(["route", "-n", "get"], done("   route to: default\n    gateway: 172.20.0.1\n"))
    settings = make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="linux-arm64")
    app = make(tmp_path, runner, probe_http(), settings, platform="darwin", answering=gateway_answers)
    vm = ProbedVm(False)
    monkeypatch.setattr(app, "backends", lambda: {System.LINUX_ARM64: vm})
    report = Report()
    app.test(report)
    assert vm.gateways == [["172.20.0.1:53", "172.20.0.1:445"]]
    assert not [t for t in texts(report) if "lingering" in t]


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
    _checks.runner_age(report, http, "2.338.2", clock())
    assert [line.level for line in report.lines] == [level]
    assert "2.339.0 came out" in report.lines[0].text


def mine(tmp_path: Path, system: str = "windows") -> str:
    """A runner name this computer would make."""
    return f"{runner_prefix(host_name(), computer_id(tmp_path))}{system}-abc123"


def machine(clock: Clock) -> _checks.Machine:
    return _checks.Machine("pc", "win32", FakeRunner(), clock, clock.sleep, no_ports)


def run_probe(tmp_path: Path, pem: str, jobs: list[dict[str, str]], http: FakeHttp | None = None) -> Report:
    _github.store(tmp_path, 5, pem)
    clock = Clock()
    _service.write_state(tmp_path, {"running": True, "updated": clock.now, "last_heartbeat": clock.now})
    settings = make_settings(RUNSHED_GITHUB_PROBE_REPO="me/probe")
    http = (http or probe_http()).on("GET", r"/actions/runs/2/jobs", reply(200, {"jobs": jobs}))
    report = Report()
    app = make(tmp_path, FakeRunner(), http, settings, clock=clock)
    _checks.probe(report, machine(clock), app.github(), settings, running=app.running(),
                  mine=runner_prefix(host_name(), computer_id(tmp_path)), timeout=900)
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


def test_test_warns_of_two_apps_for_one_account(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    _github.store(tmp_path, 6, pem)
    report = Report()
    make(tmp_path, FakeRunner(), probe_http()).test(report, probe=False)
    assert texts(report, Level.WARN)[0] == ("App runshed belongs to me too, whose repos App 5 serves: run runshed app "
                                            "--remove 6")


def test_test_says_how_to_remove_an_app_that_cant_sign_in(app: _github.StoredApp) -> None:
    report = Report()
    http = github_http().on("GET", r"/app$", reply(404))
    assert _checks.apps(report, _github.GitHub(http, [app]), make_settings(), [app]) == []
    [problem] = texts(report, Level.FAIL)
    assert problem.endswith("if it's gone from GitHub, run runshed app --remove 42")


def test_test_counts_the_heartbeat_against_each_apps_own_limit(tmp_path: Path, pem: str) -> None:
    _github.store(tmp_path, 5, pem)
    http = probe_http().on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": True}, {"full_name": "me/two", "private": True}]}))
    report = Report()
    make(tmp_path, FakeRunner(), http).test(report, probe=False)
    assert [t for t in texts(report, Level.OK) if t.startswith("the heartbeat: about 120 writes an hour (2 repos, ")]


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


@pytest.mark.parametrize(("repos", "every", "level"), [(4, "60", Level.OK), (25, "60", Level.WARN),
                                                       (25, "120", Level.OK)])
def test_test_says_what_the_heartbeat_costs(repos: int, every: str, level: Level) -> None:
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_SERVICE_HEARTBEAT_SECONDS=every)
    report = Report()
    _checks.heartbeat_cost(report, settings, repos)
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


def test_the_heartbeats_cost_includes_the_count_of_waiting_jobs() -> None:
    # One more write per repo each heartbeat for a system with an overflow limit: Linux here. Windows' limit does
    # nothing, with its fallback off
    settings = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_LINUX_FALLBACK="true",
                             RUNSHED_LINUX_OVERFLOW_AFTER="8", RUNSHED_WINDOWS_OVERFLOW_AFTER="4")
    report = Report()
    _checks.heartbeat_cost(report, settings, 4)
    assert texts(report, Level.OK) == ["the heartbeat: about 720 writes an hour (4 repos, 2 systems, 1 with its "
                                       "count of waiting jobs, every 60 s), of the App's 5000 calls an hour"]
    report = Report()
    _checks.heartbeat_cost(report, settings, 15)   # 1,800 without the count: under half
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
    _checks.languages(report, machine(clock), app.github(), settings, "me/probe", "main", mine(tmp_path), 1800)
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
