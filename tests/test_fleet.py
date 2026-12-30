from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest
from conftest import make_settings
from fleet_harness import WIN, FakeBackend, FakeGitHub, Harness, job, two_computers

from runshed._errors import CommandFailed, GitHubError
from runshed._fleet import LEFT_SECONDS, REPOS_RETRY_SECONDS, REPOS_SECONDS, RUNNER_CHECK_SECONDS
from runshed._github import ActiveJobs, RunnerInfo
from runshed._settings import Names, Settings, System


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


def test_a_system_whose_check_fails_isnt_ready_and_the_others_go_on() -> None:
    linux = FakeBackend()
    h = Harness(make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux"), linux=linux)
    linux.ready_error = CommandFailed(["sbx", "secret", "ls"], -1, "timed out after 60 s")
    h.github.jobs["me/one"] = [job(), job(label="runshed-linux", n=2)]
    h.fleet.tick()
    assert [slot.system for slot in h.fleet.slots] == [WIN]
    assert {name for _, name, _ in h.github.variables} == {"RUNSHED_WINDOWS_SEEN"}
    why = h.fleet.view()["ready"]
    assert why["windows"] is None and why["linux"].startswith("its check failed: sbx secret ls failed")
    assert h.said("linux jobs can't run here: its check failed: sbx secret ls failed")
    linux.ready_error = None
    h.fleet.tick()
    assert [slot.system for slot in h.fleet.slots] == [WIN, System.LINUX]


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


class Unexpected(Exception):
    """An error runshed doesn't raise on purpose."""


def break_call(h: Harness, monkeypatch: pytest.MonkeyPatch, call: str, repo: str = "me/one") -> None:
    """From now on, this call to GitHub raises Unexpected for the repo."""
    works = getattr(h.github, call)

    def broken(of: str, *args: Any) -> Any:
        if of == repo:
            raise Unexpected("odd")
        return works(of, *args)
    monkeypatch.setattr(h.github, call, broken)


@pytest.mark.parametrize("call", ["active_jobs", "jit_runner", "set_variable", "delete_variable"])
def test_one_repos_unexpected_error_leaves_the_other_repos_served(call: str, monkeypatch: pytest.MonkeyPatch,
                                                                  caplog: pytest.LogCaptureFixture) -> None:
    h = Harness()   # one Windows VM at a time: me/one's job, the older one, would get it
    h.github.jobs["me/two"] = [job("me/two", n=2, at=9_000.0)]
    if call == "jit_runner":
        h.github.jobs["me/one"] = [job(at=8_000.0)]
    break_call(h, monkeypatch, call)
    h.fleet.tick()
    assert [s.repo for s in h.fleet.slots] == ["me/two"]
    assert ("me/two", "RUNSHED_WINDOWS_SEEN", "10000") in h.github.variables
    assert "me/one: " in caplog.text and "odd" in caplog.text
    if call != "delete_variable":   # said once, without it
        assert "Traceback" in caplog.text


def test_when_the_list_of_repos_fails_unexpectedly_the_last_one_is_served(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    h.fleet.tick()
    h.github.jobs["me/one"] = [job()]
    h.now[0] += REPOS_SECONDS

    def broken() -> dict[str, bool]:
        raise Unexpected("odd")
    monkeypatch.setattr(h.github, "installed_repos", broken)
    h.fleet.tick()
    assert h.said("can't list the Apps' repos (odd)") and [r for r, _ in h.github.made] == ["me/one"]


def test_a_repo_that_goes_public_isnt_served_though_its_heartbeat_fails_unexpectedly(
        monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    h.fleet.tick()
    h.github.private["me/one"] = False
    h.now[0] += REPOS_SECONDS
    break_call(h, monkeypatch, "set_variable")
    h.fleet.tick()
    assert h.fleet.repos == ("me/two",)


def test_a_vm_whose_runner_cant_be_removed_gives_its_place_back(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()   # one Windows VM at a time
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    break_call(h, monkeypatch, "delete_runner")
    h.run_threads()
    h.github.jobs["me/one"] = [job(n=2)]
    h.github.runner_list.clear()
    h.fleet.tick()
    assert len(h.github.made) == 2


def test_a_vm_whose_deletion_fails_unexpectedly_gives_its_place_back(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()

    def no_fork(handle: str) -> None:
        raise BlockingIOError(35, "Resource temporarily unavailable")
    monkeypatch.setattr(h.backend, "destroy", no_fork)
    h.run_threads()
    assert h.fleet.slots[0].phase == "done" and h.github.deleted == [("me/one", 101)]


def test_neither_kind_of_linux_takes_the_others_jobs() -> None:
    """A Mac that serves arm64 Linux and a computer that serves x64 Linux, each with a job of both kinds queued."""
    queued = [job(label="runshed-linux", n=1), job(label="runshed-linux-arm64", n=2)]
    for platform, system in (("darwin", System.LINUX_ARM64), ("linux", System.LINUX)):
        h = Harness(make_settings(platform=platform, RUNSHED_SERVICE_SYSTEMS=system.value), system=system)
        h.github.jobs["me/one"] = queued
        h.fleet.tick()
        assert len(h.github.made) == 1 and h.github.labels == ["self-hosted", f"runshed-{system}"]
        assert h.github.made[0][1].startswith(f"runshed-pc-a1b2c3-{system}-")
        assert {name for _, name, _ in h.github.variables} == {Names().seen(system)}


def test_clean_up_deletes_what_an_earlier_run_left() -> None:
    h = Harness()
    h.github.runner_list["me/one"] = [RunnerInfo(1, "runshed-pc-windows-aa", False, False),
                                      RunnerInfo(2, "runshed-pc-windows-bb", True, True),
                                      RunnerInfo(3, "someone-else", False, False)]
    h.fleet.clean_up({WIN: ["old-vm"]})
    assert h.fleet.repos == ("me/one", "me/two") and not h.github.deleted
    h.fleet.remove_old_runners()
    assert h.backend.destroyed == ["old-vm"] and h.github.deleted == [("me/one", 1)]


STUCK = CommandFailed(["sbx", "rm"], -1, "timed out after 300 s")


def test_a_vm_that_cant_be_deleted_stays_in_the_state_and_is_tried_again() -> None:
    h = Harness()   # one Windows VM at a time
    h.github.jobs["me/one"] = [job()]
    h.backend.destroy_error = STUCK
    h.fleet.tick()
    h.run_threads()
    vm = f"vm-{h.backend.booted[0]}"
    assert h.fleet.handles() == {"windows": [vm]} and h.fleet.slots[0].phase == "done"
    assert h.said("deleting its VM, which is tried again every 10 minutes") and h.said("done after 0 s")
    assert not h.said("VM and runner deleted")
    h.github.jobs["me/one"] = [job(n=2)]
    h.fleet.tick()
    assert len(h.github.made) == 2   # it doesn't keep its VM's place
    h.github.jobs["me/one"] = []
    h.run_threads()   # the second one can't be deleted either
    second = f"vm-{h.backend.booted[1]}"
    h.now[0] += LEFT_SECONDS - 1
    h.fleet.tick()
    assert h.pending == []
    h.now[0] += 1
    h.fleet.tick()
    assert len(h.pending) == 2   # threads, which the pass doesn't wait for
    h.run_threads()
    assert h.fleet.handles() == {"windows": [vm, second]}
    assert len([t for _, t in h.logs if f"{vm.removeprefix('vm-')}: deleting" in t or f"{vm}: deleting" in t]) == 1
    h.backend.destroy_error = None
    h.now[0] += LEFT_SECONDS
    h.fleet.tick()
    h.run_threads()
    assert h.backend.destroyed == [vm, second] and h.fleet.handles() == {} and h.said(f"{vm}: its VM is deleted now")


def test_the_log_doesnt_say_a_runner_is_deleted_that_wasnt(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    break_call(h, monkeypatch, "delete_runner")
    h.run_threads()
    assert h.said("done after 0 s") and not h.said("VM and runner deleted") and h.fleet.handles() == {}


def test_a_vm_left_from_an_earlier_run_that_cant_be_deleted_stays_in_the_state() -> None:
    linux = FakeBackend()
    h = Harness(linux=linux)   # Linux isn't served any more
    h.backend.destroy_error = linux.destroy_error = STUCK
    h.fleet.clean_up({WIN: ["old"], System.LINUX: ["not-served"]})
    assert h.fleet.handles() == {"windows": ["old"], "linux": ["not-served"]}
    for vm in ("old", "not-served"):
        assert h.said(f"{vm}, left from an earlier run: deleting its VM")
    h.backend.destroy_error = linux.destroy_error = None
    h.now[0] += LEFT_SECONDS
    h.fleet.tick()
    h.run_threads()
    assert (h.backend.destroyed, linux.destroyed) == (["old"], ["not-served"]) and h.fleet.handles() == {}


@pytest.mark.parametrize("named", [True, False])
def test_a_vm_is_in_the_state_while_it_boots_where_its_handle_is_known(named: bool, monkeypatch: pytest.MonkeyPatch
                                                                      ) -> None:
    h = Harness()
    h.backend.named = named
    seen: list[dict[str, list[str]]] = []

    def boot(name: str) -> str:
        seen.append(h.fleet.handles())
        raise CommandFailed(["sbx", "create"], -1, "timed out after 300 s")
    monkeypatch.setattr(h.backend, "boot", boot)
    h.backend.destroy_error = STUCK
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.run_threads()
    expected = {"windows": [h.fleet.slots[0].name]} if named else {}
    assert seen == [expected] and h.fleet.handles() == expected   # and after, when what it left can't be deleted


def test_stop_says_the_next_start_deletes_a_vm_that_still_boots() -> None:
    h = Harness()
    h.backend.named = True
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.fleet.stop(wait=0)
    assert h.said("its runner is removed; the next start deletes its VM")
    assert h.fleet.handles() == {"windows": [h.fleet.slots[0].name]}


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


def test_stop_deletes_every_vm_and_runner_whatever_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings()
    h = Harness(replace(settings, windows=replace(settings.windows, max=2)))
    h.github.jobs = {"me/one": [job()], "me/two": [job("me/two", n=2)]}
    h.fleet.tick()
    for slot in h.fleet.slots:
        slot.handle = f"vm-{slot.repo}"
    tried: list[str] = []

    def destroy(handle: str) -> None:
        tried.append(handle)
        raise Unexpected("odd")
    monkeypatch.setattr(h.backend, "destroy", destroy)
    for call in ("set_variable", "delete_runner"):
        break_call(h, monkeypatch, call)
    h.fleet.stop(wait=0)
    assert tried == ["vm-me/one", "vm-me/two"]
    assert ("me/two", "RUNSHED_WINDOWS_SEEN", "0") in h.github.variables
    assert [repo for repo, _ in h.github.deleted] == ["me/two"]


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


def test_a_heartbeat_being_written_as_the_mac_falls_asleep_doesnt_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    write, notices = h.github.set_variable, []

    def slow(repo: str, name: str, value: str) -> None:
        if name.endswith("_SEEN") and not notices:   # macOS's notice comes in its own thread, while the pass writes
            notices.append(threading.Thread(target=h.fleet.asleep))
            notices[0].start()
            notices[0].join(0.5)
            assert h.fleet.sleeping
        write(repo, name, value)
    monkeypatch.setattr(h.github, "set_variable", slow)
    h.fleet.tick()
    notices[0].join(10)
    assert {repo: value for repo, _, value in h.github.variables} == {"me/one": "0", "me/two": "0"}
    assert [repo for repo, _, value in h.github.variables if value != "0"] == ["me/one"]   # then the pass ended


@pytest.mark.parametrize("goes_on", [True, False])
def test_a_heartbeat_cut_short_by_a_short_sleep_is_due_again(goes_on: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()

    def nap() -> bool:   # between two repos
        if h.github.variables and not naps:
            naps.append(True)
            h.fleet.asleep()
            h.fleet.woke()
            return goes_on
        return True
    naps: list[bool] = []
    monkeypatch.setattr(h.fleet, "_progress", nap)
    h.fleet.tick()
    assert {value for _, _, value in h.github.variables[-2:]} == {"0"} and h.fleet.last_heartbeat == 0
    h.now[0] += 15
    h.fleet.tick()
    assert [(repo, value) for repo, _, value in h.github.variables[-2:]] == [("me/one", "10015"), ("me/two", "10015")]


def test_the_heartbeat_goes_off_in_every_repo_when_the_mac_sleeps_as_the_service_stops() -> None:
    h = Harness()
    h.fleet.tick()
    h.fleet._progress = lambda: False
    h.fleet.asleep()
    assert [(repo, value) for repo, _, value in h.github.variables[-2:]] == [("me/one", "0"), ("me/two", "0")]


@pytest.mark.parametrize("call", ["active_jobs", "runners", "jit_runner"])
def test_a_pass_under_way_as_the_mac_falls_asleep_starts_no_vm(call: str, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings()
    h = Harness(replace(settings, windows=replace(settings.windows, max=2)))
    h.github.jobs = {"me/one": [job()], "me/two": [job("me/two", n=2)]}
    works, asked = getattr(h.github, call), []

    def asleep_meanwhile(repo: str, *args: Any) -> Any:
        asked.append(repo)
        h.fleet.asleep()
        return works(repo, *args)
    monkeypatch.setattr(h.github, call, asleep_meanwhile)
    ended: list[float] = []
    monkeypatch.setattr(h.fleet, "_expire", ended.append)
    h.fleet.tick()
    assert (ended == []) is (call != "jit_runner")   # nothing after the repos either, once it's asleep
    assert set(asked) == {"me/one"} and h.fleet.slots == [] and h.pending == []
    assert [repo for repo, _ in h.github.deleted] == [repo for repo, _ in h.github.made]   # no runner is left either
    monkeypatch.setattr(h.github, call, works)
    h.fleet.woke()
    h.fleet.tick()
    assert [s.repo for s in h.fleet.slots] == ["me/one", "me/two"]


def test_a_pass_that_a_sleep_interrupts_before_the_first_repo_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()

    def nap() -> None:   # the check of the system lasts until the Mac is awake again: the pass's time is from before
        h.fleet.asleep()
        h.fleet.woke()
    monkeypatch.setattr(h.backend, "ready", nap)
    h.fleet.tick()
    assert h.fleet.repos == ()   # not even listed
    monkeypatch.undo()
    h.fleet.tick()
    assert h.fleet.repos == ("me/one", "me/two")


def test_no_warm_vm_starts_once_the_mac_falls_asleep(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings()
    h = Harness(replace(settings, windows=replace(settings.windows, max=2, warm=2)))
    monkeypatch.setattr(h.fleet, "_spawn", lambda work: (h.pending.append(work), h.fleet.asleep()))
    h.fleet.tick()
    assert len(h.pending) == 1


def ahead(h: Harness) -> None:
    """The clock turns out to be two hours ahead, and is set back: 15 seconds later, the next pass."""
    h.now[0] += 15 - 7200
    h.fleet.tick()


def test_a_clock_set_back_doesnt_stop_the_heartbeat() -> None:
    h = Harness()
    h.fleet.tick()
    ahead(h)
    assert h.github.variables[-1] == ("me/two", "RUNSHED_WINDOWS_SEEN", "2815") and h.said("the clock was set back")
    beats = len(h.github.variables)
    h.now[0] += 15
    h.fleet.tick()
    assert len(h.github.variables) == beats   # once, not on every pass


def test_a_clock_set_back_doesnt_keep_the_repos_from_being_listed_or_the_runner_from_being_checked() -> None:
    check = RunnerAnswers(GitHubError("HTTP 503"))
    h = Harness(runner_check=check)
    h.github.fail_list = True   # no network yet
    h.fleet.clean_up({})   # before the first pass
    h.github.fail_list = False
    ahead(h)
    h.now[0] += REPOS_RETRY_SECONDS
    h.fleet.tick()
    assert h.fleet.repos == ("me/one", "me/two") and check.asked == 1
    ahead(h)
    h.now[0] += RUNNER_CHECK_SECONDS[1]
    h.fleet.tick()
    assert check.asked == 2


def test_a_clock_set_back_makes_no_pause_or_wait_longer() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.backend.exit_code = 1
    h.backend.destroy_error = STUCK
    h.fleet.tick()
    h.run_threads()   # a pause of 60 s, and a VM to delete in 10 minutes
    h.backend.exit_code, h.backend.destroy_error = 0, None
    ahead(h)
    assert len(h.github.made) == 1   # the pause isn't shorter either
    h.now[0] += 60
    h.fleet.tick()
    assert len(h.github.made) == 2
    h.now[0] += LEFT_SECONDS
    h.fleet.tick()
    h.run_threads()
    assert f"vm-{h.backend.booted[0]}" in h.backend.destroyed


@pytest.mark.parametrize("phase", ["waiting", "busy"])
def test_a_vm_over_its_time_is_deleted_after_the_clock_was_set_back(phase: str) -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.fleet.tick()
    h.github.jobs["me/one"] = []
    slot = h.fleet.slots[0]
    slot.handle, slot.phase, slot.busy_since = "vm-x", phase, h.now[0]
    ahead(h)
    assert slot.created == h.now[0] and not slot.cancelled.is_set()
    settings = make_settings()
    h.now[0] += 60 * (settings.idle_minutes if phase == "waiting" else settings.job_timeout_minutes) + 1
    h.fleet.tick()
    assert slot.cancelled.is_set()


def test_an_offline_runner_covers_a_job_no_longer_after_the_clock_was_set_back() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job()]
    h.github.runner_list["me/one"] = [other(1)]
    h.fleet.tick()
    ahead(h)
    assert h.github.made == []
    h.now[0] += 300
    h.fleet.tick()
    assert len(h.github.made) == 1


def mac() -> tuple[Harness, FakeBackend]:
    """A Mac that serves macOS and arm64 Linux jobs, with a job queued for each: the harness, and sbx's backend."""
    sbx = FakeBackend()
    sbx.system = System.LINUX_ARM64
    h = Harness(make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="macos linux-arm64"), system=System.MACOS)
    h.fleet._backends[System.LINUX_ARM64] = sbx
    h.github.jobs["me/one"] = [job(label="runshed-macos", n=1), job(label="runshed-linux-arm64", n=2)]
    return h, sbx


def test_after_a_wake_only_arm64_linux_jobs_wait_until_sbx_lets_traffic_through() -> None:
    h, sbx = mac()
    h.fleet.asleep()
    h.fleet.woke()
    h.fleet.tick()
    assert [s.system for s in h.fleet.slots] == [System.MACOS]
    beats = {name for _, name, value in h.github.variables if value != "0"}
    assert beats == {"RUNSHED_MACOS_SEEN"}   # with the fallback on, new jobs go to GitHub's runners meanwhile
    ready = h.fleet.view()["ready"]
    assert ready == {"macos": None, "linux-arm64": "no new VM for 240 s after this computer woke"}
    h.now[0] += 239
    h.fleet.tick()
    assert [s.system for s in h.fleet.slots] == [System.MACOS]
    h.now[0] += 1
    h.fleet.tick()
    h.run_threads()
    assert len(sbx.booted) == 1 and h.fleet.view()["ready"]["linux-arm64"] is None
    h.now[0] += 60
    h.fleet.tick()   # the next heartbeat has it again
    assert h.github.variables[-1][:2] == ("me/two", "RUNSHED_LINUX_ARM64_SEEN")


def test_a_job_that_fails_just_after_a_wake_doesnt_end_its_wait() -> None:
    h, sbx = mac()
    h.fleet.tick()
    sbx.exit_code = 1
    h.fleet.asleep()
    h.fleet.woke()
    h.run_threads()   # the job that ran as the Mac slept fails: alone, that's a pause of 60 s
    assert h.fleet.paused_until[System.LINUX_ARM64] == h.now[0] + 240


def test_the_wait_after_a_wake_is_set_before_a_pass_can_start_a_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    h, _ = mac()
    h.fleet.asleep()
    pause, asleep = h.fleet._pause, []
    monkeypatch.setattr(h.fleet, "_pause", lambda *args: (asleep.append(h.fleet.sleeping), pause(*args)))
    h.fleet.woke()
    assert asleep == [True] and not h.fleet.sleeping


def test_a_wake_pauses_no_other_system() -> None:
    h = Harness()
    h.fleet.asleep()
    h.fleet.woke()
    assert h.fleet.paused_until == {}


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


@pytest.mark.parametrize("error", [GitHubError("HTTP 503"), ValueError("HTTP 503")])
def test_a_runner_check_that_fails_is_tried_again_in_10_minutes(error: Exception) -> None:
    check = RunnerAnswers(error)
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


# ---- several computers serving one system ----

def other(n: int, *, online: bool = False, busy: bool = False, name: str = "",
          label: str = "runshed-windows") -> RunnerInfo:
    return RunnerInfo(n, name or f"runshed-mac-ffffff-windows-{n:06x}", online, busy, ("self-hosted", label))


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
