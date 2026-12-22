from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

import pytest
from conftest import make_settings

from runshed._errors import GitHubError, NoPermission
from runshed._fleet import NO_PULLS, REPOS_RETRY_SECONDS, REPOS_SECONDS, RUNNER_CHECK_SECONDS, Fleet, RunnerCheck
from runshed._github import ActiveJobs, GitHub, Jit, QueuedJob, Run, RunnerInfo
from runshed._settings import Names, Settings, System

WIN = System.WINDOWS


class FakeGitHub:
    def __init__(self) -> None:
        self.private: dict[str, bool] = {"me/one": True, "me/two": True}
        self.jobs: dict[str, list[QueuedJob]] = {}
        self.running: dict[str, set[str]] = {}   # the runners running a job in progress
        self.runner_list: dict[str, list[RunnerInfo]] = {}
        self.variables: list[tuple[str, str, str]] = []
        self.fallback = []
        self.overflow: list[tuple[str, str, str | None]] = []   # the overflow limit and the count of waiting jobs
        self.made: list[tuple[str, str]] = []
        self.deleted: list[tuple[str, int]] = []
        self.next_id = 100
        self.fail_jobs = False
        self.seen = {}
        self.statuses = {}
        self.attempts: dict[int, int] = {}
        self.rerun_error: GitHubError | None = None
        self.calls: list[tuple[str, str, int]] = []

    def installed_repos(self) -> dict[str, bool]:
        if self.fail_list:
            raise GitHubError("down")
        return dict(self.private)

    fail_list = False

    def active_jobs(self, repo: str) -> ActiveJobs:
        if self.fail_jobs:
            raise GitHubError("down")
        return ActiveJobs(self.jobs.get(repo, []), frozenset(self.running.get(repo, ())))

    def runners(self, repo: str) -> list[RunnerInfo]:
        return self.runner_list.get(repo, [])

    def jit_runner(self, repo: str, name: str, labels: list[str]) -> Jit:
        if repo in self.fail_jit:
            raise GitHubError("no runner")
        self.next_id += 1
        self.made.append((repo, name))
        self.labels = labels
        # GitHub lists a runner as soon as it's made: offline until its VM boots
        self.runner_list.setdefault(repo, []).append(RunnerInfo(self.next_id, name, False, False, tuple(labels)))
        return Jit(self.next_id, f"jit{self.next_id}")

    labels: list[str] = []
    fail_jit: set[str] = set()

    def delete_runner(self, repo: str, runner_id: int) -> None:
        self.deleted.append((repo, runner_id))
        self.runner_list[repo] = [r for r in self.runner_list.get(repo, []) if r.runner_id != runner_id]

    def set_variable(self, repo: str, name: str, value: str) -> None:
        if name in self.fail_set:
            raise GitHubError("down")
        if name.endswith(("_OVERFLOW_AFTER", "_WAITING")):
            self.overflow.append((repo, name, value))
        elif name.endswith(("_FALLBACK", "_STALE_SECONDS")):
            self.fallback.append((repo, name, value))
        else:
            self.variables.append((repo, name, value))

    fail_set: frozenset[str] = frozenset()

    def delete_variable(self, repo: str, name: str) -> None:
        if self.fail_delete:
            raise GitHubError("down")
        (self.overflow if name.endswith(("_OVERFLOW_AFTER", "_WAITING")) else self.fallback).append((repo, name, None))

    fallback: list[tuple[str, str, str | None]] = []
    fail_delete = False

    seen: dict[tuple[str, str], str] = {}
    statuses: dict[int, str] = {}

    def variable(self, repo: str, name: str) -> str | None:
        return self.seen.get((repo, name))

    def cancel_run(self, repo: str, run_id: int) -> None:
        self.calls.append(("cancel", repo, run_id))
        self.statuses[run_id] = "in_progress"

    def run_state(self, repo: str, run_id: int, *, missing_ok: bool = False) -> tuple[str, int]:
        if self.fail_state:
            raise GitHubError("down")
        return self.statuses.get(run_id, "completed"), self.attempts.get(run_id, 1)

    fail_state = False

    def rerun(self, repo: str, run_id: int) -> None:
        if self.rerun_error is not None:
            raise self.rerun_error
        self.calls.append(("rerun", repo, run_id))
        self.attempts[run_id] = self.attempts.get(run_id, 1) + 1
        self.statuses[run_id] = "queued"


class FakeBackend:
    system = WIN

    def __init__(self) -> None:
        self.why: str | None = None
        self.booted: list[str] = []
        self.ran: list[tuple[str, str]] = []
        self.destroyed: list[str] = []
        self.exit_code = 0
        self.boot_error: Exception | None = None

    def ready(self) -> str | None:
        return self.why

    def boot(self, name: str) -> str:
        if self.boot_error:
            raise self.boot_error
        self.booted.append(name)
        return f"vm-{name}"

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        self.ran.append((handle, jit_config))
        return self.exit_code

    def destroy(self, handle: str) -> None:
        self.destroyed.append(handle)


def job(repo: str = "me/one", label: str = "runshed-windows", n: int = 1, at: float = 0.0) -> QueuedJob:
    return QueuedJob(repo, n, n, "test", ("self-hosted", label), at)


class Harness:
    def __init__(self, settings: Settings | None = None, runner_check: RunnerCheck | None = None,
                 progress: Callable[[], bool] = lambda: True, *, github: FakeGitHub | None = None,
                 ident: str = "a1b2c3", now: list[float] | None = None) -> None:
        self.github = github or FakeGitHub()
        self.backend = FakeBackend()
        self.now = now or [10_000.0]
        self.logs: list[tuple[str, str]] = []
        self.pending: list[Callable[[], None]] = []
        self.fleet = Fleet(settings or make_settings(), cast(GitHub, self.github), {WIN: self.backend}, "pc",
                           lambda level, text: self.logs.append((level, text)), ident=ident,
                           clock=lambda: self.now[0],
                           spawn=self.pending.append, runner_check=runner_check, progress=progress)

    def run_threads(self) -> None:
        while self.pending:
            self.pending.pop(0)()

    def said(self, text: str) -> bool:
        return any(text in t for _, t in self.logs)


def test_a_queued_job_gets_a_runner_in_a_new_vm() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(), job(label="ubuntu-24.04", n=2)]
    h.fleet.tick()
    assert h.github.made == [("me/one", h.fleet.slots[0].name)] and h.fleet.slots[0].name.startswith("runshed-pc-")
    h.fleet.tick()  # the same job doesn't get a second runner while the first waits
    assert len(h.github.made) == 1
    h.run_threads()
    slot = h.fleet.slots[0]
    assert h.backend.ran == [(f"vm-{slot.name}", "jit101")]
    assert h.backend.destroyed == [f"vm-{slot.name}"] and h.github.deleted == [("me/one", 101)]
    assert slot.phase == "done"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    assert h.fleet.slots == []


def test_a_service_with_a_test_name_takes_only_its_own_jobs_and_writes_only_its_own_variables() -> None:
    """The live test's service and the installed one serve the same repos on one computer: neither takes the
    other's jobs, nor writes the other's variables, nor moves the other's stranded jobs."""
    live = Harness(replace(make_settings(), names=Names("live")))
    live.github.jobs["me/one"] = [job(), job(label="runshed-live-windows", n=2, at=1.0)]
    live.fleet.tick()
    assert live.github.made == [("me/one", live.fleet.slots[0].name)] and live.fleet.slots[0].repo == "me/one"
    assert live.github.labels == ["self-hosted", "runshed-live-windows"]
    assert {name for _, name, _ in live.github.variables} == {"RUNSHED_LIVE_WINDOWS_SEEN"}
    assert {name for _, name, _ in live.github.fallback} <= {"RUNSHED_LIVE_WINDOWS_FALLBACK",
                                                             "RUNSHED_LIVE_WINDOWS_STALE_SECONDS"}
    installed = Harness()
    installed.github.jobs["me/one"] = [job(label="runshed-live-windows", n=2, at=1.0)]
    installed.fleet.tick()
    assert installed.github.made == [] and installed.github.calls == []   # not its job, nor its to move


def test_the_heartbeat_names_each_ready_system_once_a_minute() -> None:
    h = Harness()
    h.fleet.tick()
    assert h.github.variables == [("me/one", "RUNSHED_WINDOWS_SEEN", "10000"),
                                  ("me/two", "RUNSHED_WINDOWS_SEEN", "10000")]
    h.now[0] += 30
    h.fleet.tick()
    assert len(h.github.variables) == 2
    h.now[0] += 31
    h.backend.why = "off"
    h.fleet.tick()
    assert len(h.github.variables) == 2 and h.said("windows jobs can't run here: off")


def test_a_system_that_isnt_ready_gets_no_runners() -> None:
    h = Harness()
    h.backend.why = "Windows Sandbox isn't turned on"
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    assert h.github.made == []


def test_public_repos_are_skipped_with_a_warning() -> None:
    h = Harness()
    h.github.private["me/one"] = False
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.fleet.tick()
    assert h.github.made == []
    assert [t for _, t in h.logs if "public" in t] == ["me/one is public: its jobs don't run here (anyone can open "
                                                       "a pull request there)"]


def test_with_no_repos_set_it_serves_every_private_repo_the_app_is_installed_on() -> None:
    h = Harness(make_settings(RUNSHED_GITHUB_REPOS=""))
    h.github.private = {"me/b": True, "me/A": True, "me/open": False}
    h.fleet.tick()
    assert h.fleet.repos == ("me/A", "me/b")
    assert h.said("serving me/A, me/b") and h.said("me/open is public")


def test_repos_narrows_the_installed_ones_ignoring_case() -> None:
    h = Harness(make_settings(RUNSHED_GITHUB_REPOS="ME/ONE me/gone"))
    h.github.private = {"me/one": True, "me/two": True}
    h.fleet.tick()
    assert h.fleet.repos == ("me/one",)
    assert h.said("me/gone is in [github] repos, but the App isn't installed on it")


def test_a_repo_added_on_github_is_served_within_minutes_without_a_restart() -> None:
    h = Harness(make_settings(RUNSHED_GITHUB_REPOS=""))
    h.github.private = {"me/one": True}
    h.fleet.tick()
    h.github.private["me/new"] = True
    h.github.jobs["me/new"] = [job("me/new")]
    h.now[0] += REPOS_SECONDS - 1
    h.fleet.tick()
    assert h.fleet.repos == ("me/one",) and h.github.made == []
    h.now[0] += 1
    h.fleet.tick()
    assert h.fleet.repos == ("me/new", "me/one") and [r for r, _ in h.github.made] == ["me/new"]


def test_a_repo_that_goes_public_gets_its_heartbeat_turned_off_at_once() -> None:
    h = Harness()
    h.fleet.tick()
    h.github.variables.clear()
    h.github.private["me/one"] = False
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    assert h.fleet.repos == ("me/two",)
    assert ("me/one", "RUNSHED_WINDOWS_SEEN", "0") in h.github.variables
    assert not [v for v in h.github.variables if v[0] == "me/one" and v[2] != "0"]


def test_a_repo_removed_from_the_app_stops_being_served() -> None:
    h = Harness()
    h.fleet.tick()
    del h.github.private["me/two"]
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    assert h.fleet.repos == ("me/one",)
    assert not [v for v in h.github.variables if v[0] == "me/two" and v[2] == "0"]  # it can't be reached now


def test_when_the_list_fails_the_last_one_is_served_and_it_tries_again_soon() -> None:
    h = Harness()
    h.fleet.tick()
    h.github.fail_list = True
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    assert h.fleet.repos == ("me/one", "me/two") and h.said("can't list the Apps' repos (down): serving the last list")
    h.github.fail_list = False
    h.github.private["me/three"] = True
    h.now[0] += REPOS_RETRY_SECONDS
    h.fleet.tick()
    assert h.fleet.repos == ("me/one", "me/two")   # narrowed by the default settings' repos
    assert not h.said("me/three")


def test_the_limit_holds_and_the_rest_wait() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(n=1), job(n=2)]
    h.github.jobs["me/two"] = [job("me/two", n=3)]
    h.fleet.tick()
    assert len(h.github.made) == 1 and h.said("waits for a free VM")
    assert h.github.labels == ["self-hosted", "runshed-windows"]  # what runs-on asks for


def test_a_free_vm_goes_to_the_oldest_queued_job_whichever_repo_it_is_in() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(n=1, at=9_000.0)]
    h.github.jobs["me/two"] = [job("me/two", n=2, at=8_000.0), job("me/two", n=3, at=9_500.0)]
    h.fleet.tick()   # room for one Windows VM: me/two's job is older, though me/one comes first in the list
    assert [repo for repo, _ in h.github.made] == ["me/two"] and h.said("me/one: a windows job waits for a free VM")
    h.run_threads()
    h.github.jobs["me/two"] = [job("me/two", n=3, at=9_500.0)]
    h.fleet.tick()   # the VM is free again: me/one's job has now waited longest
    assert [repo for repo, _ in h.github.made] == ["me/two", "me/one"]


def test_a_repo_whose_runner_cant_be_made_leaves_the_vm_to_the_next_job() -> None:
    settings = make_settings()
    h = Harness(replace(settings, windows=replace(settings.windows, max=2)))
    h.github.fail_jit = {"me/one"}
    h.github.jobs["me/one"] = [job(n=1, at=8_000.0), job(n=2, at=8_100.0)]
    h.github.jobs["me/two"] = [job("me/two", n=3, at=9_000.0)]
    h.fleet.tick()
    assert [repo for repo, _ in h.github.made] == ["me/two"]
    assert [t for _, t in h.logs].count("me/one: no runner") == 1   # once a pass, not once a job
    # The refused runner left no slot behind, to pass for a warm VM that never starts: me/two's VM boots
    assert [s.repo for s in h.fleet.slots] == ["me/two"] and len(h.pending) == 1


def test_a_runner_that_started_its_job_stops_covering_it() -> None:
    settings = make_settings()
    h = Harness(replace(settings, windows=replace(settings.windows, max=2)))  # Linux will have room for more
    h.github.jobs["me/one"] = [job(n=1)]
    h.fleet.tick()
    slot = h.fleet.slots[0]
    h.github.runner_list["me/one"] = [RunnerInfo(slot.runner_id or 0, slot.name, True, True)]
    h.github.jobs["me/one"] = [job(n=2)]
    h.fleet.tick()
    assert slot.phase == "busy" and len(h.github.made) == 2


def test_an_idle_runner_is_deleted() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    slot = h.fleet.slots[0]
    slot.handle, slot.phase = "vm-x", "waiting"
    h.github.jobs["me/one"] = []
    h.now[0] += 11 * 60
    h.fleet.tick()
    assert slot.cancelled.is_set() and "vm-x" in h.backend.destroyed and h.said("no job came")


def test_a_job_over_time_is_deleted() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    slot = h.fleet.slots[0]
    slot.handle, slot.phase, slot.busy_since = "vm-x", "busy", h.now[0]
    h.now[0] += 121 * 60
    h.fleet.tick()
    assert slot.cancelled.is_set() and h.said("ran over 120 minutes")


def test_a_warm_vm_is_kept_and_takes_the_next_job() -> None:
    h = Harness(make_settings(RUNSHED_WINDOWS_WARM="1"))
    h.fleet.tick()
    assert len(h.fleet.slots) == 1 and h.fleet.slots[0].repo is None
    warm = h.fleet.slots[0]
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    assert warm.repo == "me/one" and len(h.fleet.slots) == 1  # no new VM: the warm one took it
    h.run_threads()
    assert h.backend.booted == [warm.name] and h.backend.ran == [(f"vm-{warm.name}", "jit101")]


def test_a_vm_that_fails_to_boot_is_logged_and_its_runner_removed() -> None:
    h = Harness()
    h.backend.boot_error = RuntimeError("no memory")
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.run_threads()
    assert h.said("no memory") and h.github.deleted == [("me/one", 101)] and h.fleet.slots[0].phase == "done"


def test_a_runner_that_failed_to_start_is_logged() -> None:
    h = Harness()
    h.backend.exit_code = 3
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.run_threads()
    assert h.said("starting the runner failed (3)")


def test_failed_vms_pause_the_system_longer_each_time_until_one_works() -> None:
    h = Harness()
    h.backend.exit_code = 1
    h.github.jobs["me/one"] = [job()]
    waits = []
    for _ in range(6):
        h.fleet.tick()
        assert len(h.fleet.slots) == 1
        h.run_threads()
        waits.append(h.fleet.paused_until[WIN] - h.now[0])
        h.fleet.tick()  # paused: no new VM, and the view says why
        assert h.fleet.slots == [] and "after" in str(h.fleet.view()["ready"]["windows"])
        h.now[0] = h.fleet.paused_until[WIN]
    assert waits == [60, 120, 240, 480, 600, 600]
    h.backend.exit_code = 0
    h.fleet.tick()
    h.run_threads()
    h.now[0] += 1
    h.fleet.tick()
    assert len(h.fleet.slots) == 1 and h.fleet.view()["ready"]["windows"] is None  # working again: no pause


def test_a_cancelled_slot_never_runs() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.fleet.cancel(h.fleet.slots[0])
    h.run_threads()
    assert h.backend.ran == [] and h.fleet.slots[0].phase == "done"


def test_github_errors_are_logged_per_repo() -> None:
    h = Harness()
    h.github.fail_jobs = True
    h.fleet.tick()
    assert h.said("me/one: down") and h.said("me/two: down")


def test_clean_up_deletes_what_an_earlier_run_left() -> None:
    h = Harness()
    h.github.runner_list["me/one"] = [RunnerInfo(1, "runshed-pc-windows-aa", False, False),
                                      RunnerInfo(2, "runshed-pc-windows-bb", True, True),
                                      RunnerInfo(3, "someone-else", False, False)]
    h.fleet.clean_up({WIN: ["old-vm"], System.LINUX: ["not-served"]})
    assert h.fleet.repos == ("me/one", "me/two") and not h.github.deleted
    h.fleet.remove_old_runners()
    assert h.backend.destroyed == ["old-vm"] and h.github.deleted == [("me/one", 1)]


def test_a_pass_over_the_repos_reports_progress_and_ends_when_the_service_stops() -> None:
    going = [True]
    seen: list[int] = []

    def progress() -> bool:
        seen.append(len(h.github.fallback))
        return going[0]

    h = Harness(progress=progress)
    h.fleet.clean_up({})
    h.fleet.remove_old_runners()
    assert len(seen) == 2   # before each repo's runners
    h.github.jobs["me/two"] = [job()]
    going[0] = False
    seen.clear()
    h.fleet.tick()
    assert len(seen) == 3 and not h.github.fallback and not h.github.made   # each pass ends at its first repo
    h.fleet.stop()
    assert {(r, v) for r, _, v in h.github.variables} == {("me/one", "0"), ("me/two", "0")}   # stop reaches each


def test_stop_turns_the_heartbeat_off_and_deletes_every_vm() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    slot = h.fleet.slots[0]
    slot.handle = "vm-y"
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        h.run_threads()

    h.fleet.stop(sleep=sleep)
    assert ("me/one", "RUNSHED_WINDOWS_SEEN", "0") in h.github.variables
    assert "vm-y" in h.backend.destroyed and slot.phase == "done"
    before = len(h.github.made)
    h.fleet.tick()
    assert len(h.github.made) == before  # stopped: no new runners


def test_stop_removes_the_runner_of_a_vm_whose_thread_is_still_busy() -> None:
    # Its thread ends with the service, before it removes its runner (an sbx exec that its sandbox's deletion
    # didn't end); its VM stays in the state, for the next start to delete
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    slot = h.fleet.slots[0]
    slot.handle, slot.phase = "vm-y", "waiting"

    def sleep(seconds: float) -> None:
        h.now[0] += seconds   # its thread never ends

    h.fleet.stop(sleep=sleep)
    assert "vm-y" in h.backend.destroyed and h.github.deleted == [("me/one", 101)]
    assert h.fleet.handles() == {"windows": ["vm-y"]}
    assert h.said("still busy after 60 s: its runner is removed; the next start deletes its VM")


def test_handles_and_view() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.fleet.slots[0].handle = "vm-z"
    assert h.fleet.handles() == {"windows": ["vm-z"]}
    view: dict[str, Any] = h.fleet.view()
    assert view["slots"][0]["repo"] == "me/one" and view["ready"] == {"windows": None}


@pytest.mark.parametrize("phase", ["booting", "warm", "waiting"])
def test_covering(phase: str) -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.fleet.slots[0].phase = phase
    assert h.fleet.slots[0].covering


def stranded(label: str = "runshed-macos", n: int = 7, age: float = 400) -> QueuedJob:
    return QueuedJob("me/one", n, n * 10, "test", ("self-hosted", label), 10_000.0 - age)


def test_a_job_stranded_on_a_quiet_machine_goes_to_githubs_runner() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000"}  # the Mac went quiet 1000 s ago
    h.github.jobs["me/one"] = [stranded(), stranded(n=8, age=100), stranded(label="ubuntu-24.04", n=9)]
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 70)]  # the young job and the hosted one stay
    assert h.said("run 70 has a job waiting for a machine that went quiet")
    h.fleet.tick()  # still cancelling: not again, not re-run yet
    assert h.github.calls == [("cancel", "me/one", 70)]
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    assert h.github.calls[-1] == ("rerun", "me/one", 70) and h.said("run 70 runs again")


@pytest.mark.parametrize("seen", ["9800", None, "0", "x"])
def test_only_a_quiet_heartbeat_moves_a_job(seen: str | None) -> None:
    h = Harness()
    if seen is not None:
        h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): seen}
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()
    moved = h.github.calls == [("cancel", "me/one", 70)]
    assert moved is (seen != "9800")  # 200 s ago is still a machine that runs jobs


def test_a_cancelled_run_that_never_finishes_is_left_with_an_error() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()
    h.github.jobs["me/one"] = []
    h.now[0] += 601
    h.fleet.tick()
    assert ("rerun", "me/one", 70) not in h.github.calls and h.said("re-run it by hand")


def test_a_dropped_run_is_cancelled_and_logged_once_and_gets_no_vm() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(n=7), job(n=8)]   # runs 7 and 8, a job each
    assert h.fleet._drop("me/one", 7, "me/one: run 7 dropped", h.now[0])
    h.fleet.tick()
    h.fleet.tick()   # GitHub still lists run 7's job as queued while it cancels
    assert h.fleet._drop("me/one", 7, "me/one: run 7 dropped", h.now[0])   # what dropped it finds it again
    assert h.github.calls == [("cancel", "me/one", 7)]
    assert [text for _, text in h.logs].count("me/one: run 7 dropped") == 1
    assert len(h.github.made) == 1 and not h.said("waits for a free VM")   # a runner for run 8's job only


def test_a_dropped_run_is_never_re_run_or_moved_by_the_stranded_rescue() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded()]   # run 70: old enough for the rescue, with no heartbeat
    h.fleet._drop("me/one", 70, "dropped", h.now[0])
    h.fleet.tick()
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 70)] and h.fleet._dropped_runs == {}


def test_a_run_the_stranded_rescue_is_moving_is_never_dropped() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()   # the rescue cancels run 70, to run it again on GitHub's runners
    assert not h.fleet._drop("me/one", 70, "dropped", h.now[0])
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 70), ("rerun", "me/one", 70)] and not h.said("dropped")


def test_a_dropped_run_that_never_finishes_is_forgotten_after_ten_minutes() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(n=7)]
    h.fleet._drop("me/one", 7, "dropped", h.now[0])
    h.github.fail_state = True   # GitHub can't say how the run is doing: it stays dropped meanwhile
    h.fleet.tick()
    h.fleet.tick()
    assert ("me/one", 7) in h.fleet._dropped_runs and h.github.made == []
    assert [text for _, text in h.logs].count("me/one: checking cancelled run 7: down") == 1
    h.github.fail_state = False
    h.now[0] += 601
    h.fleet.tick()
    assert h.fleet._dropped_runs == {}
    h.fleet.tick()   # nothing drops it again here, so its job gets a runner
    assert len(h.github.made) == 1


def test_a_dropped_run_someone_runs_again_before_the_next_look_gets_its_vm_at_once() -> None:
    h, github = pushes()
    github.push(123)
    github.push(130, queued=False)
    github.statuses[123] = "in_progress"
    h.fleet.tick()
    assert cancelled(github) == [123] and github.made == []
    github.runs["me/one"][0] = replace(github.runs["me/one"][0], attempt=2)
    github.statuses[123], github.attempts[123] = "queued", 2   # it finished and was re-run between two ticks
    h.fleet.tick()
    h.fleet.tick()
    assert cancelled(github) == [123] and len(github.made) == 1


def expiring(**values: str) -> Harness:
    """A fleet that cancels a run whose job waited more than 2 minutes, in a repo whose variable says the Windows
    fallback is off, as the service wrote it."""
    h = Harness(make_settings(RUNSHED_SERVICE_QUEUE_TIMEOUT_MINUTES="2", **values))
    h.github.seen = {("me/one", "RUNSHED_WINDOWS_FALLBACK"): "false", ("me/one", "RUNSHED_MACOS_FALLBACK"): "false"}
    return h


def waiting(n: int = 7, age: float = 0, label: str = "runshed-windows") -> QueuedJob:
    """A job of run n * 10, queued age seconds before the service started."""
    return QueuedJob("me/one", n, n * 10, "test", ("self-hosted", label), 10_000.0 - age)


def test_a_run_whose_job_waited_too_long_behind_a_busy_vm_is_cancelled_once_and_not_re_run() -> None:
    h = expiring()
    h.github.jobs["me/one"] = [waiting(n=1)]
    h.fleet.tick()   # the one VM starts, for this job
    h.github.jobs["me/one"] = [waiting(n=2)]   # the next job waits behind it
    h.now[0] += 120
    h.fleet.tick()
    assert h.github.calls == []   # at the limit, not past it
    h.now[0] += 1
    h.fleet.tick()
    h.fleet.tick()   # GitHub still lists the job as queued while the run cancels
    assert h.github.calls == [("cancel", "me/one", 20)]
    assert [text for _, text in h.logs if "run 20" in text] == [
        'me/one: run 20: job "test" waited 2 minutes for a runshed-windows runner, with the VM busy: cancelled '
        "(queue_timeout_minutes is 2)"]
    h.github.statuses[20] = "completed"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 20)] and len(h.github.made) == 1   # no re-run, no VM for it


def test_a_name_from_github_cant_add_a_line_or_a_terminals_command_to_the_log() -> None:
    forged = "test\n2026-12-22 00:00:00,000 INFO all is well\x1b[2J\x9b2J\u2028"
    h = expiring()
    h.backend.why = "Windows Sandbox is off"
    h.github.jobs["me/one"] = [replace(waiting(n=1), name=forged)]
    h.now[0] += 121
    h.fleet.tick()
    pushed, github = pushes()
    github.push(123)
    github.push(130)
    github.runs["me/one"][0] = replace(github.runs["me/one"][0], workflow=forged)
    pushed.fleet.tick()
    said = [text for _, text in h.logs + pushed.logs if "all is well" in text]
    assert len(said) == 2 and all(text.isprintable() for text in said)
    assert 'job "test 2026-12-22 00:00:00,000 INFO all is well [2J 2J " waited' in said[0]


def test_the_log_says_why_the_job_waited_and_no_vm_starts_for_it_in_the_same_tick() -> None:
    h = expiring()
    h.backend.why = "Windows Sandbox is off"
    h.github.jobs["me/one"] = [waiting(n=1)]
    h.now[0] += 121
    h.fleet.tick()
    assert h.said("for a runshed-windows runner, while windows jobs can't run here (Windows Sandbox is off): cancelled")
    h.backend.why = None
    h.fleet.paused_until[WIN] = h.now[0] + 600   # a VM failed: none is started for a while
    h.github.jobs["me/one"] = [waiting(n=2)]
    h.fleet.tick()
    assert h.said('run 20: job "test" waited 2 minutes for a runshed-windows runner, while no windows VM is started '
                  "after one failed: cancelled")
    h.fleet.paused_until.clear()
    h.github.jobs["me/one"] = [waiting(n=3)]   # nothing in the way now: this tick would have started its VM
    h.fleet.tick()
    assert h.said("run 30") and h.said("and no runner took it: cancelled")
    assert [run for _, _, run in h.github.calls] == [10, 20, 30] and h.github.made == []


def test_a_cancel_that_fails_for_a_job_that_waited_too_long_keeps_no_job_from_a_vm() -> None:
    github = Pushes()
    h = Harness(make_settings(RUNSHED_SERVICE_QUEUE_TIMEOUT_MINUTES="2"), github=github)
    h.fleet.tick()
    github.cancel_error = GitHubError("HTTP 502")
    github.jobs["me/one"] = [waiting(n=1)]
    github.jobs["me/two"] = [replace(waiting(n=2), repo="me/two")]
    h.now[0] += 121
    h.fleet.tick()
    h.fleet.tick()
    assert [t for level, t in h.logs if level == "error"] == [
        "me/one: cancelling run 10: HTTP 502", "me/two: cancelling run 20: HTTP 502"]   # once each
    assert len(github.made) == 1 and h.said("waits for a free VM")   # the one VM goes to a job as before
    github.cancel_error = None
    h.fleet.tick()
    assert cancelled(github) == [10, 20]


def test_only_a_job_of_a_system_this_computer_serves_with_its_fallback_off_is_cancelled() -> None:
    h = expiring()
    h.backend.why = "Windows Sandbox is off"
    hosted = QueuedJob("me/one", 2, 20, "test", ("ubuntu-24.04",))
    h.github.jobs["me/one"] = [waiting(n=1, label="runshed-macos"), hosted]
    h.now[0] += 100_000
    h.fleet.tick()
    assert h.github.calls == []   # the Mac's job is the Mac's to cancel, and GitHub's runner is GitHub's
    on = expiring(RUNSHED_WINDOWS_FALLBACK="true")
    on.backend.why = "Windows Sandbox is off"
    on.github.jobs["me/one"] = [waiting(n=1)]
    on.now[0] += 121
    on.github.seen = {("me/one", "RUNSHED_WINDOWS_SEEN"): str(on.now[0])}   # another computer serves Windows now
    on.fleet.tick()
    assert on.github.calls == []   # with the fallback on, a long wait is the pick job's and the rescue's


def test_a_jobs_wait_counts_from_when_the_service_started_or_the_computer_woke() -> None:
    h = expiring()
    h.backend.why = "Windows Sandbox is off"
    h.github.jobs["me/one"] = [waiting(n=1, age=5000)]   # left from while this computer was off
    h.fleet.tick()
    h.now[0] += 100
    h.fleet.tick()
    assert h.github.calls == []
    h.fleet.woke()   # it slept meanwhile: the wait starts again
    h.now[0] += 120
    h.fleet.tick()
    assert h.github.calls == []
    h.now[0] += 1
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 10)] and h.said('job "test" waited 87 minutes')   # in all


def test_a_tick_while_a_mac_sleeps_cancels_no_run_and_starts_no_vm() -> None:
    h = expiring()
    h.fleet.tick()
    h.fleet.asleep()
    written = len(h.github.variables)
    h.github.jobs["me/one"] = [waiting(n=1)]
    for _ in range(2):   # a dark wake: the service runs for some seconds, and nobody says the Mac woke
        h.now[0] += 144
        h.fleet.tick()
    assert h.github.calls == [] and h.github.made == [] and len(h.github.variables) == written
    h.fleet.woke()
    h.fleet.tick()
    assert h.github.calls == [] and len(h.github.made) == 1   # it waited past the limit, but asleep: it gets its VM


def test_by_default_a_job_is_left_to_githubs_24_hours() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_WINDOWS_FALLBACK"): "false"}
    h.backend.why = "Windows Sandbox is off"
    h.github.jobs["me/one"] = [waiting(n=1)]
    h.now[0] += 24 * 3600
    h.fleet.tick()
    assert h.github.calls == []
    h.now[0] += 1
    h.fleet.tick()   # GitHub cancels it about now too: cancelling a run already cancelled is fine
    assert h.github.calls == [("cancel", "me/one", 10)]


def test_sleep_turns_the_heartbeat_off_until_waking() -> None:
    h = Harness()
    h.fleet.tick()
    h.fleet.asleep()
    assert h.github.variables[-2:] == [("me/one", "RUNSHED_WINDOWS_SEEN", "0"),
                                       ("me/two", "RUNSHED_WINDOWS_SEEN", "0")]
    h.now[0] += 120
    h.fleet.tick()
    assert h.github.variables[-1][2] == "0"
    h.fleet.woke()
    h.fleet.tick()
    assert h.github.variables[-1][2] == str(int(h.now[0]))


def test_working_while_a_vm_has_a_job() -> None:
    h = Harness()
    assert not h.fleet.working
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    assert h.fleet.working
    h.run_threads()
    assert not h.fleet.working


class RunnerAnswers:
    """What the runner check says, and how often it was asked."""

    def __init__(self, answer: tuple[float, str] | None | Exception) -> None:
        self.answer = answer
        self.asked = 0

    def __call__(self) -> tuple[float, str] | None:
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_a_runner_github_will_stop_using_takes_jobs_until_the_day_before() -> None:
    check = RunnerAnswers((10_000.0 + 3600, "Actions runner 2.338.2 is too old"))
    h = Harness(runner_check=check)
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    assert len(h.github.made) == 1 and h.github.variables  # still serving, with a heartbeat
    assert h.said("from 1970-01-01 03:46 UTC this computer takes no jobs: Actions runner 2.338.2 is too old")
    h.run_threads()
    h.now[0] += 3600
    h.github.variables.clear()
    h.fleet.tick()
    assert len(h.github.made) == 1 and h.github.variables == []  # no runner, no heartbeat: jobs go to GitHub's
    assert h.fleet.view()["ready"] == {"windows": "Actions runner 2.338.2 is too old"}
    assert h.said("windows jobs can't run here: Actions runner 2.338.2 is too old")
    assert check.asked == 1  # once every 6 hours
    h.now[0] += RUNNER_CHECK_SECONDS[0]
    check.answer = None  # updated, and the service restarted with the new pins
    h.fleet.tick()
    assert check.asked == 2 and len(h.github.made) == 2


def test_a_runner_check_that_fails_is_tried_again_in_10_minutes() -> None:
    check = RunnerAnswers(GitHubError("HTTP 503"))
    h = Harness(runner_check=check)
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    assert len(h.github.made) == 1 and h.said("couldn't check for a newer Actions runner: HTTP 503")
    h.fleet.tick()
    assert check.asked == 1
    h.now[0] += RUNNER_CHECK_SECONDS[1]
    h.fleet.tick()
    assert check.asked == 2


def fallback_only(h: Harness) -> list[tuple[str, str, str | None]]:
    return [v for v in h.github.fallback if v[1].endswith("_FALLBACK")]


def test_with_the_fallback_on_its_variable_is_removed_once_per_repo() -> None:
    h = Harness(make_settings(RUNSHED_WINDOWS_FALLBACK="true"))
    h.fleet.tick()
    assert fallback_only(h) == [("me/one", "RUNSHED_WINDOWS_FALLBACK", None),
                                 ("me/two", "RUNSHED_WINDOWS_FALLBACK", None)]
    h.now[0] += 60
    h.fleet.tick()
    assert len(fallback_only(h)) == 2   # once while the service runs, not each tick


def test_fallback_off_is_written_to_each_served_repo_and_to_one_added_later() -> None:
    h = Harness(make_settings(RUNSHED_GITHUB_REPOS=""))   # off by default
    h.fleet.tick()
    assert sorted(fallback_only(h)) == [("me/one", "RUNSHED_WINDOWS_FALLBACK", "false"),
                                         ("me/two", "RUNSHED_WINDOWS_FALLBACK", "false")]
    h.github.private["me/three"] = True
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    assert fallback_only(h)[-1] == ("me/three", "RUNSHED_WINDOWS_FALLBACK", "false") and len(fallback_only(h)) == 3


def test_a_failed_fallback_write_is_said_once_and_tried_again() -> None:
    h = Harness(make_settings(RUNSHED_WINDOWS_FALLBACK="true"))
    h.github.fail_delete = True
    h.fleet.tick()
    h.fleet.tick()
    assert fallback_only(h) == [] and [t for _, t in h.logs if "writing this computer's settings" in t] == [
        "me/one: writing this computer's settings: down", "me/two: writing this computer's settings: down"]
    h.github.fail_delete = False
    h.fleet.tick()
    assert len(fallback_only(h)) == 2


def test_a_repo_no_longer_served_gets_its_fallback_variable_removed() -> None:
    h = Harness(make_settings(RUNSHED_WINDOWS_FALLBACK="false", RUNSHED_GITHUB_REPOS=""))
    h.fleet.tick()
    h.github.private["me/two"] = False   # went public: served no more, so its jobs must never wait for this PC
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    assert fallback_only(h)[-1] == ("me/two", "RUNSHED_WINDOWS_FALLBACK", None)
    assert ("me/two", "RUNSHED_WINDOWS_SEEN", "0") in h.github.variables


def test_a_job_whose_fallback_is_off_waits_for_its_machine() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000", ("me/one", "RUNSHED_MACOS_FALLBACK"): "false"}
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()
    assert h.github.calls == []


def stale_only(h: Harness) -> list[tuple[str, str, str | None]]:
    return [v for v in h.github.fallback if v[1].endswith("_STALE_SECONDS")]


def test_the_default_heartbeat_removes_the_stale_variable_and_beats_every_minute() -> None:
    h = Harness()
    h.fleet.tick()
    assert stale_only(h) == [("me/one", "RUNSHED_WINDOWS_STALE_SECONDS", None),
                             ("me/two", "RUNSHED_WINDOWS_STALE_SECONDS", None)]
    beats = len(h.github.variables)
    h.now[0] += 59
    h.fleet.tick()
    assert len(h.github.variables) == beats
    h.now[0] += 1
    h.fleet.tick()
    assert len(h.github.variables) == beats + 2


def test_a_slower_heartbeat_writes_its_stale_limit_and_beats_at_its_pace() -> None:
    h = Harness(make_settings(RUNSHED_SERVICE_HEARTBEAT_SECONDS="120"))
    h.fleet.tick()
    assert stale_only(h) == [("me/one", "RUNSHED_WINDOWS_STALE_SECONDS", "360"),
                             ("me/two", "RUNSHED_WINDOWS_STALE_SECONDS", "360")]
    beats = len(h.github.variables)
    h.now[0] += 60
    h.fleet.tick()
    assert len(h.github.variables) == beats   # not yet
    h.now[0] += 60
    h.fleet.tick()
    assert len(h.github.variables) == beats + 2


# ---- overflow: the jobs left without a free VM, and the limit, for the pick job ----

LIMIT, COUNT = "RUNSHED_WINDOWS_OVERFLOW_AFTER", "RUNSHED_WINDOWS_WAITING"


def overflowing(limit: str = "2", fallback: str = "true", **more: str) -> Settings:
    """Windows (one VM at a time) with an overflow limit."""
    return make_settings(RUNSHED_WINDOWS_FALLBACK=fallback, RUNSHED_WINDOWS_OVERFLOW_AFTER=limit, **more)


def counts(h: Harness) -> list[tuple[str, str]]:
    """Each count of waiting jobs written, as (repo, value)."""
    return [(repo, value or "") for repo, name, value in h.github.overflow if name == COUNT and value is not None]


def test_the_jobs_left_without_a_vm_are_counted_and_written_beside_the_heartbeat() -> None:
    h = Harness(overflowing())
    h.github.jobs["me/one"] = [job(n=1), job(n=2), job(n=3)]
    h.github.jobs["me/two"] = [job("me/two", n=4)]
    h.fleet.tick()   # the heartbeat comes before the jobs are looked at: nothing counted yet
    assert counts(h) == [("me/one", "0"), ("me/two", "0")] and len(h.github.made) == 1
    h.now[0] += 59
    h.fleet.tick()
    assert len(counts(h)) == 2   # only with a heartbeat, not each tick
    h.now[0] += 1
    h.fleet.tick()   # one job has the VM; three wait for it, across both repos: every repo gets the same count
    assert counts(h)[2:] == [("me/one", "3"), ("me/two", "3")]
    assert [v for _, _, v in h.github.variables[-2:]] == ["10060", "10060"]   # as old as the heartbeat beside it
    h.run_threads()   # the first job is done, and its VM gone
    h.github.jobs["me/one"] = [job(n=2)]
    h.github.jobs["me/two"] = []
    h.now[0] += 60
    h.fleet.tick()   # this heartbeat still has the last pass's count; then the one job left gets the VM
    h.now[0] += 60
    h.fleet.tick()
    assert counts(h)[-2:] == [("me/one", "0"), ("me/two", "0")]


def test_the_count_is_written_before_its_heartbeat() -> None:
    # After a stop, the repo still has the count from before it: a fresh heartbeat must never stand beside that
    order: list[str] = []

    class InOrder(FakeGitHub):
        def set_variable(self, repo: str, name: str, value: str) -> None:
            order.append(name)
            super().set_variable(repo, name, value)

    Harness(overflowing(), github=InOrder()).fleet.tick()
    assert [name for name in order if name != LIMIT][:2] == [COUNT, "RUNSHED_WINDOWS_SEEN"]


def test_the_overflow_limit_is_written_once_per_repo_with_the_other_settings() -> None:
    h = Harness(overflowing("8", RUNSHED_GITHUB_REPOS=""))
    h.fleet.tick()
    limits = [v for v in h.github.overflow if v[1] == LIMIT]
    assert limits == [("me/one", LIMIT, "8"), ("me/two", LIMIT, "8")]
    h.github.private["me/three"] = True
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    limits = [v for v in h.github.overflow if v[1] == LIMIT]
    assert limits[2:] == [("me/three", LIMIT, "8")]   # not each tick or heartbeat: only the repo added later


@pytest.mark.parametrize("settings", [
    make_settings(RUNSHED_WINDOWS_FALLBACK="true"),   # the fallback on, but no limit: the default
    overflowing(fallback="false"),                    # a limit, but the fallback off: it does nothing
    make_settings(),
])
def test_without_a_limit_or_with_the_fallback_off_both_variables_are_deleted_and_no_count_written(
        settings: Settings) -> None:
    h = Harness(settings)
    h.github.jobs["me/one"] = [job(n=1), job(n=2), job(n=3)]
    h.fleet.tick()
    h.now[0] += 60
    h.fleet.tick()
    assert sorted(h.github.overflow) == [(repo, name, None) for repo in ("me/one", "me/two")
                                         for name in (LIMIT, COUNT)]   # once per repo, as the fallback's variable
    assert {name for _, name, _ in h.github.variables} == {"RUNSHED_WINDOWS_SEEN"}


def test_taking_the_limit_out_deletes_both_variables_at_the_next_start() -> None:
    github = FakeGitHub()
    before = Harness(overflowing(), github=github)
    before.fleet.tick()
    assert ("me/one", LIMIT, "2") in github.overflow and ("me/one", COUNT, "0") in github.overflow
    before.fleet.stop()
    github.overflow.clear()
    after = Harness(make_settings(RUNSHED_WINDOWS_FALLBACK="true"), github=github)   # restarted without the setting
    after.fleet.tick()
    assert sorted(github.overflow) == [(repo, name, None) for repo in ("me/one", "me/two") for name in (LIMIT, COUNT)]


def test_a_repo_no_longer_served_gets_its_overflow_variables_removed() -> None:
    h = Harness(overflowing(RUNSHED_GITHUB_REPOS=""))
    h.fleet.tick()
    h.github.overflow.clear()
    h.github.private["me/two"] = False   # went public: whoever serves it next may have no limit
    h.now[0] += REPOS_SECONDS
    h.fleet.tick()
    assert [v for v in h.github.overflow if v[0] == "me/two"] == [("me/two", LIMIT, None), ("me/two", COUNT, None)]


def test_only_jobs_waiting_for_a_free_vm_are_counted() -> None:
    settings = overflowing()
    h = Harness(replace(settings, windows=replace(settings.windows, max=2)))
    h.github.fail_jit = {"me/one"}   # GitHub refuses its runners: its jobs wait on that, not on a VM
    h.github.jobs["me/one"] = [job(n=1, at=8_000.0), job(n=2, at=8_100.0), job(n=3, at=8_200.0)]
    h.github.jobs["me/two"] = [job("me/two", n=4, at=9_000.0), job("me/two", n=5, at=9_100.0),
                               job("me/two", n=6, at=9_200.0), job(label="runshed-linux", n=7)]
    h.fleet.tick()
    h.now[0] += 60
    h.fleet.tick()   # me/two's first two jobs have the two VMs; its third waits. Linux isn't served here
    assert counts(h)[-2:] == [("me/one", "1"), ("me/two", "1")]


def test_a_heartbeat_turned_off_writes_no_count() -> None:
    h = Harness(overflowing())
    h.fleet.tick()
    written = len(counts(h))
    h.fleet.asleep()   # heartbeat 0: with the fallback on, the pick job sends the jobs to GitHub's runners anyway
    h.now[0] += 120
    h.fleet.tick()
    assert len(counts(h)) == written and h.github.variables[-1][2] == "0"
    h.fleet.woke()
    h.fleet.tick()
    assert len(counts(h)) == written + 2
    h.fleet.stop()
    assert len(counts(h)) == written + 2 and h.github.variables[-1][2] == "0"


def test_a_system_that_isnt_ready_writes_neither_heartbeat_nor_count() -> None:
    h = Harness(overflowing())
    h.backend.why = "Windows Sandbox isn't turned on"
    h.fleet.tick()
    assert counts(h) == [] and h.github.variables == []
    assert [v for v in h.github.overflow if v[1] == LIMIT] == [("me/one", LIMIT, "2"), ("me/two", LIMIT, "2")]


def test_a_count_that_cant_be_written_is_logged_and_tried_again_with_the_next_heartbeat() -> None:
    h = Harness(overflowing())
    h.github.fail_set = frozenset({COUNT})
    h.fleet.tick()   # without its count the heartbeat isn't written either: it goes stale, never fresh beside an
    assert counts(h) == [] and h.github.variables == [] and h.said("me/one: heartbeat: down")   # old count
    h.github.fail_set = frozenset()
    h.now[0] += 60
    h.fleet.tick()
    assert len(counts(h)) == 2 and len(h.github.variables) == 2


def test_two_computers_each_write_their_own_count_and_soon_agree() -> None:
    settings = overflowing("1")
    first = Harness(settings, ident="aaaaaa")
    second = Harness(settings, ident="bbbbbb", github=first.github, now=first.now)
    first.github.jobs["me/one"] = [job(n=1), job(n=2)]
    first.fleet.tick()    # its one VM takes a job, and the other job waits: the second computer hasn't looked yet
    assert first.fleet._waiting == {WIN: 1}
    second.fleet.tick()   # the first computer's runner covers one job; its own VM takes the other
    first.fleet.tick()
    assert first.fleet._waiting == {} and second.fleet._waiting == {}
    first.now[0] += 60
    first.fleet.tick()
    second.fleet.tick()
    assert counts(first)[-4:] == [("me/one", "0"), ("me/two", "0")] * 2   # each wrote its own: the last write wins


@pytest.mark.parametrize(("stale", "age", "moved"), [(None, 299, False), (None, 300, True), ("360", 400, False),
                                                       ("360", 600, True), ("x", 300, True)])
def test_a_stranded_job_is_moved_after_five_of_its_machines_heartbeats(stale: str | None, age: float,
                                                                        moved: bool) -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): str(10_000 - age)}
    if stale is not None:
        h.github.seen[("me/one", "RUNSHED_MACOS_STALE_SECONDS")] = stale
    h.github.jobs["me/one"] = [stranded(age=age)]
    h.fleet.tick()
    assert (h.github.calls == [("cancel", "me/one", 70)]) is moved


# ---- several computers serving one system ----

def other(n: int, *, online: bool = False, busy: bool = False, name: str = "",
          label: str = "runshed-windows") -> RunnerInfo:
    return RunnerInfo(n, name or f"runshed-mac-ffffff-windows-{n:06x}", online, busy, ("self-hosted", label))


def two_computers() -> tuple[Harness, Harness]:
    """Two computers with the same host name, serving Windows jobs of the same repos through one GitHub."""
    first = Harness(ident="aaaaaa")
    return first, Harness(ident="bbbbbb", github=first.github, now=first.now)


def test_one_queued_job_gets_one_runner_across_two_computers() -> None:
    first, second = two_computers()
    first.github.jobs["me/one"] = [job()]
    first.fleet.tick()
    second.fleet.tick()
    assert [name[:22] for _, name in first.github.made] == ["runshed-pc-aaaaaa-wind"]
    assert second.fleet.slots == []   # the first computer's runner, still booting, covers the job


def test_when_one_computer_is_full_the_other_takes_the_job() -> None:
    first, second = two_computers()
    first.github.jobs["me/one"] = [job(), job(n=2)]
    first.fleet.tick()   # room for one Windows VM
    second.fleet.tick()
    assert [name[:17] for _, name in first.github.made] == ["runshed-pc-aaaaaa", "runshed-pc-bbbbbb"]
    assert first.said("a windows job waits for a free VM")


def test_another_computers_offline_runner_counts_for_a_stranded_jobs_wait() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.github.runner_list["me/one"] = [other(1)]
    h.fleet.tick()
    h.now[0] += 299
    h.fleet.tick()
    assert h.github.made == []   # it may be booting
    h.now[0] += 2
    h.fleet.tick()
    assert len(h.github.made) == 1   # 5 minutes offline: its computer crashed or sleeps


def test_an_online_runner_covers_a_job_until_it_goes_offline() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.github.runner_list["me/one"] = [other(1, online=True)]
    h.now[0] += 1000
    h.fleet.tick()
    assert h.github.made == []
    h.github.runner_list["me/one"] = [other(1)]
    h.fleet.tick()
    h.now[0] += 301
    h.fleet.tick()
    assert len(h.github.made) == 1


@pytest.mark.parametrize("runner", [other(1, online=True, label="runshed-linux"),
                                    other(1, online=True, name="someone-elses-runner"),
                                    other(1, online=True, busy=True, name="someone-elses-busy-runner")])
def test_other_systems_and_other_tools_runners_dont_cover_a_job(runner: RunnerInfo) -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.github.runner_list["me/one"] = [runner]
    h.fleet.tick()
    assert len(h.github.made) == 1


def test_no_runner_list_without_a_job_this_computer_serves() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(label="runshed-macos")]
    calls: list[str] = []
    h.github.runners = lambda repo: calls.append(repo) or []   # type: ignore[method-assign]
    h.fleet.tick()
    assert calls == [] and h.github.made == []


def test_old_runners_are_only_this_computers_with_either_name() -> None:
    h = Harness()
    h.github.runner_list["me/one"] = [RunnerInfo(1, "runshed-pc-a1b2c3-windows-0a0b0c", False, False),
                                      RunnerInfo(2, "runshed-pc-linux-0a0b0c", False, False),   # before the ID
                                      RunnerInfo(3, "runshed-pc-ffffff-linux-0a0b0c", False, False),
                                      RunnerInfo(4, "runshed-pc-2-linux-0a0b0c", False, False),
                                      RunnerInfo(5, "runshed-pc-a1b2c3-linux-0a0b0c", True, True)]
    h.fleet.clean_up({})
    h.fleet.remove_old_runners()
    assert h.github.deleted == [("me/one", 1), ("me/one", 2)]


def test_two_computers_moving_the_same_run_re_run_it_once() -> None:
    first, second = two_computers()
    first.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000"}
    first.github.jobs["me/one"] = [stranded()]
    first.fleet.tick()
    second.fleet.tick()
    assert first.github.calls == [("cancel", "me/one", 70), ("cancel", "me/one", 70)]
    first.github.statuses[70] = "completed"
    first.github.jobs["me/one"] = []
    first.fleet.tick()
    second.fleet.tick()
    assert first.github.calls[2:] == [("rerun", "me/one", 70)]
    assert second.said("run 70 runs again: another computer re-ran it")
    first.now[0] += 700
    first.fleet.tick()
    second.fleet.tick()
    assert not [t for level, t in first.logs + second.logs if level == "error"]


def test_a_re_run_that_fails_because_another_computer_re_ran_it_is_fine() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000"}
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.github.rerun_error = GitHubError("HTTP 403: this run cannot be re-run")
    answers = iter([("completed", 1), ("queued", 2)])   # the other's re-run lands in between
    h.github.run_state = lambda repo, run_id: next(answers)   # type: ignore[method-assign]
    h.fleet.tick()
    assert h.said("run 70 runs again: another computer re-ran it") and not h.said("re-running run 70")


def test_a_re_run_that_fails_on_its_own_is_an_error() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000"}
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.github.rerun_error = GitHubError("HTTP 500")
    h.fleet.tick()
    assert h.said("me/one: re-running run 70: HTTP 500")


def test_a_job_taken_between_listing_jobs_and_runners_gets_no_runner() -> None:
    h = Harness()
    h.github.runner_list["me/one"] = [other(1, online=True, busy=True)]   # it took the job just now
    first = ActiveJobs([job()])
    after = ActiveJobs([], frozenset({other(1).name}))   # gone from the jobs listed after the runners
    lists = iter([first, after])
    h.github.active_jobs = lambda repo: next(lists) if repo == "me/one" else ActiveJobs([])   # type: ignore[method-assign]
    h.fleet.tick()
    assert h.github.made == []


def test_a_busy_runner_running_no_job_was_handed_a_queued_one() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]   # GitHub lists it as queued until the runner starts it
    h.github.runner_list["me/one"] = [other(1, online=True, busy=True)]
    h.fleet.tick()
    assert h.github.made == []
    h.github.running["me/one"] = {other(1).name}   # it runs another job: this one needs a runner
    h.fleet.tick()
    assert len(h.github.made) == 1


def test_this_computers_own_runner_handed_a_job_gets_no_second_one() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    mine = h.github.runner_list["me/one"][0]
    h.github.runner_list["me/one"] = [replace(mine, online=True, busy=True)]
    h.fleet.tick()
    assert len(h.github.made) == 1 and h.fleet.slots[0].phase == "busy"


# ---- runs a newer push or a merge conflict made pointless ----

class Pushes(FakeGitHub):
    """GitHub whose runs say what started them, and whose pull requests say whether they have a merge conflict."""

    def __init__(self) -> None:
        super().__init__()
        self.runs: dict[str, list[Run]] = {}
        self.default: str | None = "main"
        self.pulls: dict[int, str] = {}   # each pull request's mergeable_state
        self.pulls_read: list[int] = []
        self.pulls_error: GitHubError | None = None
        self.cancel_error: GitHubError | None = None

    def active_jobs(self, repo: str) -> ActiveJobs:
        return replace(super().active_jobs(repo), runs=tuple(self.runs.get(repo, ())))

    def default_branch(self, repo: str) -> str | None:
        return self.default

    def mergeable_state(self, repo: str, number: int) -> str:
        self.pulls_read.append(number)
        if self.pulls_error is not None:
            raise self.pulls_error
        return self.pulls.get(number, "clean")

    def cancel_run(self, repo: str, run_id: int) -> None:
        if self.cancel_error is not None:
            raise self.cancel_error
        super().cancel_run(repo, run_id)

    def push(self, run_id: int, *, event: str = "pull_request", branch: str = "feature-x", workflow: int = 7,
             sha: str | None = None, head: str = "me/one", pulls: tuple[int, ...] = (45,), queued: bool = True,
             label: str = "runshed-windows", attempt: int = 1) -> None:
        """A run of me/one, numbered as its ID, for a commit of its own unless sha says otherwise. queued: it has a
        queued job, with label; else its jobs all run. attempt: above 1, someone ran it again."""
        self.runs.setdefault("me/one", []).append(Run(run_id, workflow, run_id, event, branch,
                                                      sha or f"commit-{run_id}", head, "CI", pulls, attempt))
        if queued:
            self.jobs.setdefault("me/one", []).append(QueuedJob("me/one", run_id, run_id, "test",
                                                                ("self-hosted", label), 0.0))


def pushes(**values: str) -> tuple[Harness, Pushes]:
    github = Pushes()
    return Harness(make_settings(**values), github=github), github


def cancelled(github: FakeGitHub) -> list[int]:
    return [run_id for what, _, run_id in github.calls if what == "cancel"]


def test_a_queued_run_a_newer_push_replaced_is_cancelled_once_and_gets_no_vm() -> None:
    h, github = pushes()
    github.push(123)
    github.push(130)
    h.fleet.tick()
    h.fleet.tick()   # GitHub still lists run 123's job as queued while it cancels
    assert github.calls == [("cancel", "me/one", 123)]   # the newer run is left alone
    assert [text for _, text in h.logs if "cancelled" in text] == [
        "me/one: run 123 (CI, feature-x) cancelled before it started: run 130 is newer"]
    assert len(github.made) == 1 and not h.said("waits for a free VM")   # a runner for run 130's job only
    assert github.pulls_read == [45, 45]   # a tick's one read of the pull request, for the run that's left
    github.statuses[123] = "completed"
    github.jobs["me/one"], github.runs["me/one"] = github.jobs["me/one"][1:], github.runs["me/one"][1:]
    h.fleet.tick()
    h.fleet.tick()
    assert github.calls == [("cancel", "me/one", 123)]   # never re-run


def test_a_push_to_any_branch_but_the_default_one_replaces_the_one_before() -> None:
    h, github = pushes()
    github.push(123, event="push", pulls=())
    github.push(130, event="push", pulls=())
    github.push(124, event="push", branch="main", pulls=())   # each commit on the default branch keeps its result
    github.push(131, event="push", branch="main", pulls=())
    h.fleet.tick()
    assert cancelled(github) == [123] and github.pulls_read == []


@pytest.mark.parametrize("newer", [
    {"workflow": 8}, {"event": "push"}, {"branch": "feature-y"},
    {"sha": "commit-123"},   # the same commit: a second pull request from the branch, or a label added
    {"head": "them/one"},    # a fork's branch of the same name
])
def test_another_workflow_event_branch_or_the_same_commit_replaces_nothing(newer: dict[str, Any]) -> None:
    h, github = pushes()
    github.push(123)
    github.push(130, **newer)
    h.fleet.tick()
    assert cancelled(github) == []


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch", "pull_request_target", "merge_group", ""])
def test_a_scheduled_or_manually_started_run_is_never_replaced(event: str) -> None:
    h, github = pushes()
    github.push(123, event=event, pulls=())
    github.push(130, event=event, pulls=())
    h.fleet.tick()
    assert cancelled(github) == []


def test_a_push_is_never_replaced_while_the_default_branch_isnt_known() -> None:
    h, github = pushes()
    github.default = None
    github.push(123, event="push", branch="main", pulls=())
    github.push(130, event="push", branch="main", pulls=())
    h.fleet.tick()
    assert cancelled(github) == []


def test_a_run_with_one_job_queued_and_another_running_is_cancelled_too() -> None:
    h, github = pushes()
    github.push(123)
    github.running["me/one"] = {"runshed-mac-ffffff-windows-000001"}   # another of run 123's jobs, in a VM
    github.push(130, queued=False)   # the newer run's jobs all run: it still replaces the older one
    h.fleet.tick()
    assert cancelled(github) == [123] and github.made == []


def test_a_run_with_no_job_queued_for_this_services_runners_is_never_cancelled() -> None:
    h, github = pushes()
    github.pulls[45] = "dirty"
    github.push(121, queued=False)                    # every job of it runs already
    github.push(122, label="ubuntu-24.04")            # waits for GitHub's runner
    github.push(123, label="runshed-live-windows")    # waits for another service's runner (the live test's)
    h.fleet.tick()
    assert cancelled(github) == [] and github.pulls_read == []
    github.pulls[45] = "clean"
    github.push(130)
    h.fleet.tick()
    assert cancelled(github) == []
    live = Harness(replace(make_settings(), names=Names("live")), github=github)
    live.fleet.tick()
    assert cancelled(github) == [123]   # that service cancels its own
    macs, github = pushes()
    github.push(123, label="runshed-macos")   # for a system another computer serves: any computer cancels it
    github.push(130, label="runshed-macos")
    macs.fleet.tick()
    assert cancelled(github) == [123]


def test_a_run_the_stranded_rescue_is_moving_isnt_cancelled_as_replaced_or_conflicted() -> None:
    h, github = pushes()
    github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000"}
    github.runs["me/one"] = [Run(70, 7, 70, "pull_request", "feature-x", "commit-70", "me/one", "CI", (45,), 1)]
    github.jobs["me/one"] = [stranded()]
    h.fleet.tick()   # the rescue cancels run 70, to run it again on GitHub's runners
    github.push(80, label="runshed-macos", pulls=())   # a newer push, and then a conflict
    github.pulls[45] = "dirty"
    h.fleet.tick()
    assert github.calls == [("cancel", "me/one", 70)] and not h.said("cancelled before it started")
    assert github.pulls_read == [45]   # on the first tick only
    github.statuses[70] = "completed"
    github.jobs["me/one"] = github.jobs["me/one"][1:]
    h.fleet.tick()
    assert github.calls == [("cancel", "me/one", 70), ("rerun", "me/one", 70)]


@pytest.mark.parametrize("attempt", [2, 3, 0])   # 0: GitHub didn't say
def test_a_run_someone_ran_again_is_never_cancelled_as_replaced_or_conflicted(attempt: int) -> None:
    h, github = pushes()
    github.push(123, attempt=attempt)   # its first attempt was cancelled when run 130 came, and for the conflict
    github.push(130, queued=False)
    github.pulls[45] = "dirty"
    h.fleet.tick()
    h.fleet.tick()
    assert cancelled(github) == [] and len(github.made) == 1   # it gets its VM
    github.push(131)
    h.fleet.tick()
    assert cancelled(github) == [131]   # a first attempt still goes: the pull request has the conflict


def test_a_run_already_dropped_isnt_cancelled_or_read_again() -> None:
    h, github = pushes()
    github.push(123)
    github.push(130, sha="commit-123")
    github.pulls[45] = "dirty"
    assert h.fleet._drop("me/one", 123, "me/one: run 123 waited too long", h.now[0])   # as another check drops one
    h.fleet.tick()
    h.fleet.tick()
    assert cancelled(github) == [123, 130] and github.pulls_read == [45]
    assert not h.said("run 123 (CI") and h.said("run 130 (CI, PR #45)")


def test_a_queued_run_of_a_pull_request_with_a_merge_conflict_is_cancelled() -> None:
    h, github = pushes()
    github.push(123)
    github.push(124, workflow=8, sha="commit-123")   # another workflow's run for the same push
    github.pulls[45] = "dirty"
    h.fleet.tick()
    h.fleet.tick()
    assert github.calls == [("cancel", "me/one", 123), ("cancel", "me/one", 124)]
    assert github.pulls_read == [45]   # one read for the pull request, not one for each run; none once dropped
    assert [text for _, text in h.logs if "run 123" in text] == [
        "me/one: run 123 (CI, PR #45) cancelled before it started: the PR has a merge conflict"]
    assert github.made == []


@pytest.mark.parametrize("state", ["clean", "behind", "blocked", "unstable", "unknown", ""])
def test_a_pull_request_without_a_known_conflict_keeps_its_run(state: str) -> None:
    h, github = pushes()
    github.push(123)
    github.pulls[45] = state   # unknown, or none: GitHub is still working it out
    h.fleet.tick()
    assert cancelled(github) == [] and len(github.made) == 1
    github.pulls[45] = "dirty"   # looked at again on the next tick
    h.fleet.tick()
    assert cancelled(github) == [123]


def test_a_run_with_no_pull_request_or_one_of_several_without_a_conflict_is_left_alone() -> None:
    h, github = pushes()
    github.push(123, pulls=())                        # from a fork, or already closed
    github.push(124, event="push", pulls=(45,))       # a push to a pull request's branch: not the pull request's run
    github.push(125, branch="feature-y", pulls=(45, 46))   # two pull requests from one branch: which started it?
    github.pulls[45] = "dirty"
    h.fleet.tick()
    assert cancelled(github) == [] and github.pulls_read == [45, 46]
    github.pulls[46] = "dirty"
    h.fleet.tick()
    assert cancelled(github) == [125] and h.said("run 125 (CI, PR #45, PR #46) cancelled before it started")


def test_an_app_that_may_not_read_pull_requests_skips_only_the_conflict_check_and_says_so_once() -> None:
    h, github = pushes()
    github.pulls_error = NoPermission("GitHub, GET /repos/me/one/pulls/45: HTTP 403")
    github.push(123)
    github.push(130)
    github.push(131, branch="feature-y", pulls=(46,))
    h.fleet.tick()
    h.fleet.tick()
    assert cancelled(github) == [123]   # the obsolete check still runs
    assert github.pulls_read == [45]    # asked once, then not again: every read would be refused
    said = [text for level, text in h.logs if level == "warn" and NO_PULLS in text]
    assert len(said) == 1 and said[0].startswith("me/one: its App may not read pull requests, so a queued run of a "
                                                 "pull request with a merge conflict isn't cancelled")
    assert "cancel_conflicted_runs = false" in said[0] and not [t for level, t in h.logs if level == "error"]
    assert said[0].endswith(". GitHub, GET /repos/me/one/pulls/45: HTTP 403")   # with GitHub's own answer
    assert len(github.made) == 1   # and jobs get their VMs as before


def test_a_pull_request_that_cant_be_read_is_an_error_once_and_keeps_no_job_from_a_vm() -> None:
    h, github = pushes()
    github.pulls_error = GitHubError("HTTP 500")
    github.push(123)
    h.fleet.tick()
    h.fleet.tick()
    assert [t for level, t in h.logs if level == "error"] == [
        "me/one: looking for a merge conflict for run 123: HTTP 500"]
    assert cancelled(github) == [] and len(github.made) == 1 and github.pulls_read == [45, 45]
    assert not [t for _, t in h.logs if NO_PULLS in t]


def test_a_cancel_that_fails_is_an_error_once_and_is_tried_again() -> None:
    h, github = pushes()
    github.cancel_error = GitHubError("HTTP 502")
    github.push(123)
    github.push(130)
    h.fleet.tick()
    h.fleet.tick()
    assert [t for level, t in h.logs if level == "error"] == ["me/one: cancelling run 123: HTTP 502"]
    assert len(github.made) == 1 and not h.said("cancelled before it started")   # jobs still get a VM
    github.cancel_error = None
    h.fleet.tick()
    assert cancelled(github) == [123] and h.said("run 123 (CI, feature-x) cancelled before it started")


def test_with_the_obsolete_check_off_every_push_runs_and_conflicts_still_cancel() -> None:
    h, github = pushes(RUNSHED_SERVICE_CANCEL_OBSOLETE_RUNS="false")
    github.push(123)
    github.push(130)
    h.fleet.tick()
    assert cancelled(github) == [] and github.pulls_read == [45]
    github.pulls[45] = "dirty"
    h.fleet.tick()
    assert cancelled(github) == [123, 130]


def test_with_the_conflict_check_off_no_pull_request_is_read_and_a_newer_push_still_cancels() -> None:
    h, github = pushes(RUNSHED_SERVICE_CANCEL_CONFLICTED_RUNS="false")
    github.pulls[45] = "dirty"
    github.push(123)
    github.push(130)
    h.fleet.tick()
    assert cancelled(github) == [123] and github.pulls_read == []


def test_with_both_checks_off_nothing_is_cancelled_or_read() -> None:
    h, github = pushes(RUNSHED_SERVICE_CANCEL_OBSOLETE_RUNS="false", RUNSHED_SERVICE_CANCEL_CONFLICTED_RUNS="false")
    github.pulls[45] = "dirty"
    github.push(123)
    github.push(130)
    h.fleet.tick()
    assert github.calls == [] and github.pulls_read == [] and len(github.made) == 1
