"""The live test's own parts that need no VM, GitHub or installed service (tests/live runs the rest)."""

from __future__ import annotations

import argparse
import base64
import importlib.util
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "live"))

import github  # noqa: E402 (tests/live's modules import each other by name)
import install  # noqa: E402
import machines  # noqa: E402
from scenarios import Found, Scenario, conflicted_run, every, sleep  # noqa: E402

from runshed import _cancel, _macos, _service  # noqa: E402
from runshed._settings import Names, System, load_settings  # noqa: E402


def live_main() -> ModuleType:
    """tests/live's command line, which can't be imported by name: it's a __main__."""
    spec = importlib.util.spec_from_file_location("live_main", machines.ROOT / "tests" / "live" / "__main__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_machines_config_is_valid_and_gives_it_the_tests_names(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(machines.config_toml(["me/runshed-live-test-1"], ["windows", "linux"]), encoding="utf-8")
    settings = load_settings(config, tmp_path, platform="win32", environ={})
    assert settings.names == Names(machines.NAME)
    assert settings.repos == ("me/runshed-live-test-1",)
    assert settings.serve == (System.WINDOWS, System.LINUX)
    assert not settings.fallback(System.WINDOWS) and not settings.fallback(System.LINUX)
    assert settings.poll_seconds == 5
    config.write_text(machines.config_toml(["me/x"], ["macos"], fallback=True), encoding="utf-8")
    assert load_settings(config, tmp_path, platform="darwin", environ={}).fallback(System.MACOS)
    config.write_text(machines.config_toml(["me/x"], ["windows", "linux"], most=1), encoding="utf-8")
    one = load_settings(config, tmp_path, platform="win32", environ={})   # Windows has no max to set: it's always 1
    assert one.max(System.LINUX) == 1 and one.max(System.WINDOWS) == 1


def test_a_machine_can_be_given_more_settings(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(machines.config_toml(["me/x"], ["windows", "linux"], service={"job_timeout_minutes": 7},
                                           each={"warm": 1}), encoding="utf-8")
    settings = load_settings(config, tmp_path, platform="win32", environ={})
    assert settings.job_timeout_minutes == 7 and settings.poll_seconds == 5
    assert settings.warm(System.WINDOWS) == 1 and settings.warm(System.LINUX) == 1


def test_a_scenarios_own_service_settings_replace_the_tests(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(machines.config_toml(["me/x"], ["macos"], service=sleep.service(["macos"])), encoding="utf-8")
    settings = load_settings(config, tmp_path, platform="darwin", environ={})
    assert (settings.poll_seconds, settings.queue_timeout_minutes) == (sleep.POLL, sleep.LIMIT)
    assert settings.heartbeat_seconds == 30   # the test's, which the scenario leaves


def test_a_machine_can_be_given_an_overflow_limit(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(machines.config_toml(["me/x"], ["linux"], fallback=True, most=1, each={"overflow_after": 1}),
                      encoding="utf-8")
    settings = load_settings(config, tmp_path, platform="linux", environ={})
    assert settings.overflow_after(System.LINUX) == 1 and settings.max(System.LINUX) == 1


def test_a_macs_machines_get_the_vm_size_the_installed_service_has(tmp_path: Path) -> None:
    assert machines.installed_vm_size(tmp_path) == {}   # no config.toml: the defaults
    (tmp_path / "config.toml").write_text("[macos]\nmax = 2\nmemory_mb = 4096\n", encoding="utf-8")
    size = machines.installed_vm_size(tmp_path)
    assert size == {"memory_mb": 4096}   # not max, which each scenario chooses
    config = tmp_path / "machine.toml"
    config.write_text(machines.config_toml(["me/x"], ["macos"], macos=size), encoding="utf-8")
    settings = load_settings(config, tmp_path, platform="darwin", environ={})
    assert settings.macos.memory_mb == 4096 and settings.max(System.MACOS) == 1
    config.write_text(machines.config_toml(["me/x"], ["macos"], macos=size, each={"memory_mb": 5120}),
                      encoding="utf-8")   # a scenario's own setting wins
    assert load_settings(config, tmp_path, platform="darwin", environ={}).macos.memory_mb == 5120
    config.write_text(machines.config_toml(["me/x"], ["linux"], macos=size), encoding="utf-8")
    assert "memory_mb" not in config.read_text(encoding="utf-8")


def test_a_macs_arm64_linux_jobs_get_the_linux_table_and_a_small_sandbox(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(machines.config_toml(["me/x"], ["macos", machines.ARM64_LINUX], fallback=True, most=1,
                                           macos={"memory_mb": 4096}, each={"overflow_after": 1}), encoding="utf-8")
    settings = load_settings(config, tmp_path, platform="darwin", environ={})
    assert settings.serve == (System.MACOS, System.LINUX_ARM64)
    arm64 = System.LINUX_ARM64
    assert settings.fallback(arm64) and settings.max(arm64) == 1 and settings.overflow_after(arm64) == 1
    assert settings.macos.memory_mb == 4096
    assert settings.linux.memory_mb == machines.ARM64_LINUX_SIZE["memory_mb"]
    config.write_text(machines.config_toml(["me/x"], ["windows", "linux"]), encoding="utf-8")
    assert "memory_mb" not in config.read_text(encoding="utf-8")   # x64 Linux keeps the defaults


def test_a_mac_tests_arm64_linux_only_when_its_named() -> None:
    assert machines.can_serve("darwin") == ("macos",)
    assert machines.can_test("darwin") == ("macos", System.LINUX_ARM64.value)
    for platform in ("win32", "linux"):
        assert machines.can_test(platform) == machines.can_serve(platform)
    old = machines.Runshed("python", "0.6.0", (0, 6, 0))
    assert "needs runshed after 0.6.0" in (old.lacks(machines.ARM64_LINUX_NEEDS) or "")


def test_a_run_needs_sbx_only_for_linux_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    main = live_main()
    (tmp_path / machines.APP_FOLDER).mkdir()
    (tmp_path / machines.APP_FOLDER / "1.pem").write_text("", encoding="utf-8")
    monkeypatch.setattr(main, "INSTALLED", tmp_path)
    monkeypatch.setattr(main.shutil, "which", lambda program: None)
    monkeypatch.setattr(main.subprocess, "run", lambda *args, **more: argparse.Namespace(returncode=0))
    main.preflight(["macos"])
    for system in ("linux", machines.ARM64_LINUX):
        with pytest.raises(SystemExit, match="sbx isn't there"):
            main.preflight(["macos", system])


def test_a_run_waits_for_the_macos_vms_that_run() -> None:
    listed = '[{"Name": "base", "Running": false}, {"Name": "job", "Running": true, "State": "running"}]'
    assert machines.running_in(listed) == ["job"]
    assert machines.running_in("") == [] and machines.running_in("tart: failed") == []


def test_the_sudo_commands_name_the_shared_softnet_not_a_machines_link(tmp_path: Path) -> None:
    home, shared = tmp_path / "prepare-1" / "mac", tmp_path / "shared"
    softnet = home / "macos" / "softnet-1.0" / "softnet"
    said = "FAIL softnet must be owned by root. Run these:\nFAIL   " + "\nFAIL   ".join(
        _macos.setuid_commands(softnet))
    commands = machines.sudo_commands(said, home, shared)
    assert [command.split()[1] for command in commands] == ["chown", "chmod"]
    assert all(str(shared / "macos" / "softnet-1.0" / "softnet") in command for command in commands)
    assert machines.sudo_commands("FAIL no space left", home, shared) == []


def test_the_pins_the_machines_share_are_read_from_a_runsheds_own_defaults() -> None:
    pins = machines.macos_pins(machines.THIS_CHECKOUT)
    assert set(pins) == {"image", "tart", "softnet"} and "@sha256:" in str(pins["image"])


def test_the_variables_the_test_reads_are_the_ones_its_machines_write() -> None:
    live = Names(machines.NAME)
    for system in System:
        assert github.variable(system.value, "SEEN") == live.seen(system)
        assert github.variable(system.value, "WAITING") == live.waiting(system)
        assert github.variable(system.value, "OVERFLOW_AFTER") == live.overflow_after(system)


def test_the_workflows_label_and_the_templates_name_are_the_services() -> None:
    for system in System:
        assert github.label(system.value) == Names(machines.NAME).label(system)
    assert machines.TEMPLATE == Names(machines.NAME).linux_template
    assert "inputs.label" in github.WORKFLOW_TEXT and "\t" not in github.WORKFLOW_TEXT
    assert "inputs.seconds" in github.WORKFLOW_TEXT   # what dispatch's seconds sets


def test_the_pushed_workflow_runs_for_the_tests_branches_only_on_the_tests_runners() -> None:
    text = github.pushed_text("linux", 120)
    assert '    branches: ["live-push/**"]\n  pull_request:\n' in text   # never a push to the default branch
    assert f'runs-on: [self-hosted, "{Names(machines.NAME).label(System.LINUX)}"]' in text
    # A pull request that isn't the test's, such as one Renovate opens in the run's repo, gets no runner
    assert "    if: github.event_name == 'push' || startsWith(github.head_ref, 'live-pr/')\n" in text
    # Only a new pull request's run waits: the runs of later pushes end at once
    assert "run: sleep ${{ github.event.action == 'opened' && 120 || 0 }}\n" in text and "\t" not in text
    assert github.pushed_workflow("linux") == "pushed-linux.yml"
    assert len({github.PUSH_BRANCHES, github.PULL_BRANCHES, github.BASE_BRANCHES}) == 3
    assert re.fullmatch(r"[a-z0-9]{8}", github.tag()) and github.tag() != github.tag()


class FakeApi:
    """GitHub as the harness reaches it through gh: a repo's branches and files, and the runs listed for a branch."""

    def __init__(self) -> None:
        self.heads = {"main": "c0"}
        self.files: dict[tuple[str, str], str] = {}
        self.listed: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, str]] = []
        self.pulls: list[dict[str, Any]] = []

    def __call__(self, path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, path))
        what = path.removeprefix("/repos/me/x")
        if what.startswith("/git/ref/heads/"):
            return {"object": {"sha": self.heads[what.removeprefix("/git/ref/heads/")]}}
        if what == "/git/refs" and body:
            self.heads[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return {}
        if what.startswith("/contents/") and method == "GET":
            name, branch = what.removeprefix("/contents/").split("?ref=")
            if (branch, name) not in self.files:
                raise machines.Stop("gh api failed: HTTP 404")
            return {"sha": "blob", "content": base64.encodebytes(self.files[branch, name].encode()).decode()}
        if what.startswith("/contents/") and body:
            self.files[body["branch"], what.removeprefix("/contents/")] = base64.b64decode(body["content"]).decode()
            self.heads[body["branch"]] = f"c{len(self.calls)}"
            return {"commit": {"sha": self.heads[body["branch"]]}}
        if what == "/pulls" and body:
            self.pulls.append(body)
            return {"number": 40 + len(self.pulls)}
        if what.startswith("/actions/runs?branch="):
            return {"workflow_runs": self.listed.get(what.split("branch=")[1].split("&")[0], [])}
        if what.startswith("/actions/runs/") and method == "GET":
            return {"status": "queued"}
        return None


def test_a_push_is_a_commit_on_a_branch_and_an_unchanged_file_makes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    monkeypatch.setattr(github, "api", api)
    repo = github.Repo("me/x")
    assert repo.branch_from("live-pr/a") == "c0" and repo.branch_from("live-pr/b", "live-pr/a") == "c0"
    first = repo.commit("live-pr/a", "pushed.txt", "1\n")
    assert first != "c0" and api.heads == {"main": "c0", "live-pr/a": first, "live-pr/b": "c0"}
    assert repo.commit("live-pr/a", "pushed.txt", "1\n") == first   # the same text: no commit, so no push
    assert repo.commit("live-pr/a", "pushed.txt", "2\n") not in (first, "c0")
    repo.put(".github/workflows/pushed-linux.yml", "name: pushed\n")
    repo.put(".github/workflows/pushed-linux.yml", "name: pushed\n")   # a second scenario adds the same workflow
    assert len([c for c in api.calls if c[0] == "PUT" and "pushed-linux.yml" in c[1]]) == 1
    assert repo.pull_request("live-pr/a") == 41 and repo.pull_request("live-pr/b", "live-pr/a") == 42
    assert [(p["head"], p["base"]) for p in api.pulls] == [("live-pr/a", "main"), ("live-pr/b", "live-pr/a")]


def test_a_commit_github_refuses_for_a_stale_answer_is_made_again(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stale(FakeApi):
        behind = 2   # the reads that still show the branch from before its last commit

        def __call__(self, path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
            if "/contents/" in path and method == "GET" and self.behind and ("live-push/a", "pushed.txt") in self.files:
                self.behind -= 1
                raise machines.Stop("gh api failed: HTTP 404")
            if "/contents/" in path and body and (body["branch"], "pushed.txt") in self.files and "sha" not in body:
                raise machines.Stop('gh api -X PUT failed: gh: Invalid request.\n\n"sha" wasn\'t supplied. (HTTP 422)')
            return super().__call__(path, method, body)

    api = Stale()
    monkeypatch.setattr(github, "api", api)
    monkeypatch.setattr(github.time, "sleep", lambda _: None)
    repo = github.Repo("me/x")
    repo.branch_from("live-push/a")
    first = repo.commit("live-push/a", "pushed.txt", "1\n")
    assert repo.commit("live-push/a", "pushed.txt", "2\n") != first
    assert api.files["live-push/a", "pushed.txt"] == "2\n" and api.behind == 0
    api.behind = 1
    with pytest.raises(machines.Stop, match="wasn't supplied"):   # not for ever
        repo.commit("live-push/a", "pushed.txt", "3\n", patience=-1)


def test_every_run_a_push_started_is_cancelled_with_the_runs_the_test_started(
        monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    monkeypatch.setattr(github, "api", api)
    monkeypatch.setattr(github.time, "sleep", lambda _: None)
    repo = github.Repo("me/x")
    repo.started.append(1)   # one the test started itself
    repo.branch_from("live-push/a")
    api.listed["live-push/a"] = [{"id": 5, "head_sha": "c9", "event": "push"},
                                 {"id": 4, "head_sha": "c9", "event": "pull_request"},
                                 {"id": 3, "head_sha": "c0", "event": "push"}]
    assert repo.pushed("live-push/a", "c9", "pull_request") == 4
    assert repo.started == [1, 5, 4, 3]   # the run asked for, and the branch's others
    with pytest.raises(machines.Stop, match="GitHub started no push run for c7 on live-push/a within 0 s"):
        repo.pushed("live-push/a", "c7", "push", timeout=0)
    api.listed["live-push/a"].insert(0, {"id": 6, "head_sha": "c10", "event": "push"})   # one nobody looked for
    repo.cancel_started()
    assert [path.split("/runs/")[1] for method, path in api.calls if method == "POST" and "/cancel" in path] == [
        "1/cancel", "5/cancel", "4/cancel", "3/cancel", "6/cancel"]
    assert repo.started == [] and repo.branches == []


def test_a_run_that_finishes_before_its_cancel_is_fine_and_a_failed_cancel_stops_no_other(
        monkeypatch: pytest.MonkeyPatch) -> None:
    refused = {1: "Cannot cancel a workflow run that is completed. (HTTP 409)", 2: "Server Error (HTTP 500)"}
    cancelled: list[int] = []

    def api(path: str, method: str = "GET", body: object = None) -> object:
        if method == "GET":
            return {"status": "in_progress"}
        run_id = int(path.split("/")[-2])
        if run_id in refused:
            raise machines.Stop(f"gh api -X POST failed: gh: {refused[run_id]}")
        cancelled.append(run_id)
        return None

    monkeypatch.setattr(github, "api", api)
    repo = github.Repo("me/x")
    repo.started = [1, 3]
    repo.cancel_started()
    assert cancelled == [3] and repo.started == []
    repo.started = [2, 4]
    with pytest.raises(machines.Stop, match="couldn't cancel run 2: .*HTTP 500"):
        repo.cancel_started()
    assert cancelled == [3, 4] and repo.started == []   # the next scenario doesn't try run 2 again


def test_a_run_that_is_run_again_is_waited_for_until_github_shows_its_new_attempt(
        monkeypatch: pytest.MonkeyPatch) -> None:
    shown = [1, 1, 1, 2]   # before the re-run, then twice the old attempt still, then the new one
    calls: list[str] = []

    def api(path: str, method: str = "GET", body: object = None) -> object:
        if method == "POST":
            calls.append(path)
            return None
        return {"status": "completed", "run_attempt": shown.pop(0) if len(shown) > 1 else shown[0]}

    monkeypatch.setattr(github, "api", api)
    monkeypatch.setattr(github.time, "sleep", lambda _: None)
    repo = github.Repo("me/x")
    repo.rerun(7)
    assert calls == ["/repos/me/x/actions/runs/7/rerun"] and repo.started == [7] and shown == [2]
    with pytest.raises(machines.Stop, match="didn't start run 7 again within 0 s"):   # still attempt 2
        repo.rerun(7, timeout=0)


def test_a_scenario_that_stops_in_its_last_checks_fails_and_the_next_one_runs(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    live = live_main()

    class FakeRepo:
        full_name = "me/x"
        broken = True

        @classmethod
        def make(cls) -> FakeRepo:
            return cls()

        def cancel_started(self) -> None:
            if self.broken:
                self.broken = False
                raise machines.Stop("couldn't cancel run 2: HTTP 500")

        def runners(self) -> list[str]:
            return []

    ran: list[str] = []
    found = [Found(name, "", Scenario(lambda world, systems, results, name=name: ran.append(name)))
             for name in ("first", "second")]
    host = machines.Host({}, "", frozenset())
    monkeypatch.setattr(live, "Repo", FakeRepo)
    monkeypatch.setattr(live, "TEST_HOME", tmp_path)
    monkeypatch.setattr(live, "installed_running", lambda: False)
    monkeypatch.setattr(live, "leftovers", lambda world, runners: [])
    monkeypatch.setattr(live.time, "sleep", lambda _: None)
    monkeypatch.setattr(machines.Host, "now", staticmethod(lambda: host))
    args = argparse.Namespace(paid=False, sleep=False, keep=False)
    assert live.test(args, found, ["linux"], machines.THIS_CHECKOUT) == 1
    said = capsys.readouterr().out
    assert ran == ["first", "second"] and "FAIL first stopped after its scenario: couldn't cancel run 2" in said
    assert "| first | FAIL (it stopped in the checks after it) |" in said and "| second | PASS (0 checks) |" in said


def test_the_conflict_scenario_knows_the_services_line_for_a_missing_permission() -> None:
    # What the scenario skips on, and the lines both scenarios look for in a machine's log
    assert conflicted_run.NO_PULLS == _cancel.NO_PULLS
    source = (machines.ROOT / "src" / "runshed" / "_cancel.py").read_text(encoding="utf-8")
    assert 'f"{repo}: its App {NO_PULLS}, so' in source
    assert "cancelled before it started: {why}" in source and '"the PR has a merge conflict"' in source
    assert 'f"run {max(newer, key=lambda r: r.run_number).run_id} is newer"' in source


def test_a_run_github_has_only_just_started_is_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[object] = [machines.Stop("gh api -X GET failed: gh: Not Found (HTTP 404)"), {"status": "queued"},
                             machines.Stop("gh api -X GET failed: gh: Not Found (HTTP 404)"), {"jobs": [{"id": 1}]}]

    def api(path: str) -> object:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(github, "api", api)
    monkeypatch.setattr(github.time, "sleep", lambda seconds: None)
    repo = github.Repo("me/runshed-live-test-1")
    assert repo.run(5) == {"status": "queued"} and repo.jobs(5) == [{"id": 1}]
    monkeypatch.setattr(github.time, "monotonic", iter([0.0, 100.0]).__next__)   # still not there after a minute
    answers.append(machines.Stop("gh api -X GET failed: gh: Not Found (HTTP 404)"))
    with pytest.raises(machines.Stop, match="Not Found"):
        repo.run(5)


def test_each_run_gets_a_repo_name_of_its_own() -> None:
    name = github.repo_name(datetime(2026, 12, 21, 9, 5), "abcd")
    assert name == "runshed-live-test-20261221-0905-abcd"
    assert re.fullmatch(r"runshed-live-test-\d{8}-\d{4}-[a-z]{4}", github.repo_name())


def test_a_release_lacks_what_needs_a_later_one() -> None:
    assert machines.THIS_CHECKOUT.lacks("after 0.4.0") is None
    old = machines.Runshed("python", "0.4.0 from PyPI", (0, 4, 0))
    assert old.lacks("0.4.0") is None
    assert old.lacks("after 0.4.0") == "needs runshed after 0.4.0, and this is 0.4.0"
    assert machines.Runshed("python", "0.5.0", (0, 5, 0)).lacks("after 0.4.0") is None
    with pytest.raises(ValueError, match="isn't a release"):
        machines.needed("main")


def test_every_scenario_says_what_it_checks_and_what_it_needs() -> None:
    found = every()
    assert "fresh-vm" in {each.name for each in found}
    for each in found:
        assert each.about, each.name
        machines.needed(each.scenario.needs)


def test_a_folder_is_deleted_without_what_its_links_lead_to(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "key.pem").write_text("secret", encoding="utf-8")
    world = tmp_path / "world"
    (world / "pc1").mkdir(parents=True)
    machines.link(kept, world / "pc1" / "github-app")
    assert machines.is_link(world / "pc1" / "github-app")
    assert (world / "pc1" / "github-app" / "key.pem").read_text(encoding="utf-8") == "secret"
    machines.delete_folder(world)
    assert not world.exists()
    assert (kept / "key.pem").read_text(encoding="utf-8") == "secret"


def test_a_machine_never_runs_the_commands_that_act_on_the_installed_service(tmp_path: Path) -> None:
    world = machines.World(tmp_path, github.Repo("me/runshed-live-test-1"), machines.THIS_CHECKOUT, tmp_path)
    machine = machines.Machine.__new__(machines.Machine)
    machine.world, machine.home = world, tmp_path / "pc1"
    for command in ("start", "stop", "restart", "init", "app"):
        with pytest.raises(ValueError, match="never a test machine's"):
            machine.runshed(command)


def test_a_machine_has_only_its_own_variables_and_debug_when_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                                    ) -> None:
    monkeypatch.setenv("RUNSHED_DEBUG", "1")
    monkeypatch.setenv("RUNSHED_LINUX_MAX", "9")
    machine = machines.Machine.__new__(machines.Machine)
    machine.home, machine.debug = tmp_path, False
    assert {k: v for k, v in machine.env.items() if k.startswith("RUNSHED_")} == {"RUNSHED_HOME": str(tmp_path)}
    machine.debug = True
    assert machine.env["RUNSHED_DEBUG"] == "1" and machine.logs() == ""
    (tmp_path / "logs").mkdir()
    for name in ("serve.log", "serve.log.1"):
        (tmp_path / "logs" / name).write_text(name, encoding="utf-8")
    assert machine.logs() == "serve.log\nserve.log.1"


def test_a_machine_owns_only_runners_with_its_id(tmp_path: Path) -> None:
    machine = machines.Machine.__new__(machines.Machine)
    machine.home = tmp_path
    assert not machine.owns("runshed-pc-a1b2c3-linux-1")   # no ID yet: it owns nothing
    (tmp_path / "id").write_text("a1b2c3\n", encoding="utf-8")
    assert machine.owns("runshed-pc-a1b2c3-linux-1")
    assert not machine.owns("runshed-pc-d4e5f6-linux-1") and not machine.owns("other-a1b2c3-1")


def test_a_machine_is_stopped_through_the_file_runshed_stop_writes() -> None:
    assert machines.STOP_FILE == _service.STOP


def test_a_machine_counts_the_vms_it_started_from_its_log(tmp_path: Path) -> None:
    # The line the service writes for each VM it starts: a change to it has to change runners_started too
    assert 'f"{repo}: {system} runner {slot.name} for a queued job"' in (
        machines.ROOT / "src" / "runshed" / "_fleet.py").read_text(encoding="utf-8")
    machine = machines.Machine.__new__(machines.Machine)
    machine.output = tmp_path / "pc1-serve.log"
    assert machine.runners_started("linux") == []
    machine.output.write_text(
        "2026-12-21 20:46:10,523 INFO me/x: linux runner runshed-pc-a1b2c3-linux-1 for a queued job\n"
        "2026-12-21 20:46:24,637 INFO runshed-pc-a1b2c3-linux-1: done after 18 s; VM and runner deleted\n"
        "2026-12-21 20:47:10,523 INFO me/x: windows runner runshed-pc-a1b2c3-windows-2 for a queued job\n"
        "2026-12-21 20:48:10,523 INFO me/x: linux runner runshed-pc-a1b2c3-linux-3 for a queued job\n",
        encoding="utf-8")
    assert machine.runners_started("linux") == ["runshed-pc-a1b2c3-linux-1", "runshed-pc-a1b2c3-linux-3"]


def test_the_host_check_names_what_changed() -> None:
    before = machines.Host({"config.toml": "1", "github-app/1/key.pem": "2"}, "task", frozenset({"a:1"}))
    assert before.changes(before) == []
    after = machines.Host({"config.toml": "1"}, "other task", frozenset({"a:1", "b:2"}))
    changed = before.changes(after)
    assert str(machines.INSTALLED / "github-app/1/key.pem") in changed
    assert "the installed service's definition" in changed and "sbx template b:2" in changed


def commits(**known: str) -> install.Resolve:
    return lambda name: known.get(name)


def test_runshed_picks_a_release_a_wheel_or_a_git_ref(tmp_path: Path) -> None:
    release = install.source("0.4.0", commits())
    assert (release.kind, release.spec, release.release) == ("release", "runshed==0.4.0", (0, 4, 0))
    assert release.about == "0.4.0 from PyPI"
    wheel = tmp_path / "runshed-0.5.0-py3-none-any.whl"
    wheel.write_bytes(b"")
    found = install.source(str(wheel), commits())
    assert (found.kind, found.spec, found.release) == ("wheel", str(wheel.resolve()), None)
    branch = install.source("feature/live-test", commits(**{"feature/live-test": "a" * 40}))
    assert (branch.kind, branch.spec, branch.release, branch.about) == (
        "git", "a" * 40, None, "feature/live-test at aaaaaaaaaaaa")
    tag = install.source("v0.4.0", commits(**{"v0.4.0": "b" * 40}))
    assert (tag.kind, tag.release) == ("git", (0, 4, 0))   # a release's tag is that release: needs compare it


def test_an_installed_runshed_gets_no_dependency_younger_than_this_checkout_would() -> None:
    project = tomllib.loads((machines.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert install.OLD_ENOUGH == project["tool"]["uv"]["exclude-newer"]
    command = install.pip_install("uv", Path("python"), "runshed==0.4.0")
    assert command[command.index("--exclude-newer") + 1] == install.OLD_ENOUGH
    assert command[command.index("--exclude-newer-package") + 1] == "runshed=0 days"   # but any runshed
    assert command[-1] == "runshed==0.4.0"


def test_runshed_refuses_what_it_cant_find(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no such wheel"):
        install.source(str(tmp_path / "gone.whl"), commits())
    with pytest.raises(SystemExit, match="is no release, wheel, branch, tag or commit"):
        install.source("no-such-branch", commits())
