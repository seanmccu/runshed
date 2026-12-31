from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from conftest import make_settings
from fleet_harness import WIN, FakeGitHub, Harness, job, two_computers

from runshed._cancel import NO_PULLS
from runshed._errors import GitHubError, NoPermission
from runshed._github import ActiveJobs, QueuedJob, Run
from runshed._settings import Names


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


def test_the_clock_set_back_makes_no_wait_for_a_cancelled_run_longer() -> None:
    h = Harness()
    c = h.fleet.canceller
    c._moving, c._moved, c._dropped = {("me/one", 1): (h.now[0], 1)}, {("me/one", 2): h.now[0]}, {
        ("me/one", 3): (h.now[0], 1)}
    h.github.statuses = {1: "in_progress", 3: "in_progress"}   # GitHub doesn't end them; the second one is completed
    h.now[0] -= 7200
    h.fleet.tick()
    assert c.serving_since == h.now[0] and c._moving and c._moved and c._dropped
    h.now[0] += 601
    h.fleet.tick()
    assert not (c._moving or c._moved or c._dropped)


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


def test_a_run_that_cant_be_cancelled_keeps_no_other_from_being_moved() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded(n=1), stranded(n=2)]
    cancel, refuses = h.github.cancel_run, [True]

    def refused(repo: str, run_id: int) -> None:
        if run_id == 10 and refuses[0]:
            raise GitHubError("HTTP 500")
        cancel(repo, run_id)

    h.github.cancel_run = refused  # type: ignore[method-assign]
    h.fleet.tick()
    h.fleet.tick()
    assert ("cancel", "me/one", 20) in h.github.calls and ("cancel", "me/one", 10) not in h.github.calls
    assert [t for level, t in h.logs if level == "ERROR"] == [
        "me/one: cancelling run 10, to run it again: HTTP 500"]   # once
    refuses[0] = False
    h.fleet.tick()
    assert ("cancel", "me/one", 10) in h.github.calls


def test_a_run_that_cant_be_read_keeps_no_other_from_being_moved() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded(n=1), stranded(n=2)]
    state = h.github.run_state

    def unread(repo: str, run_id: int, *, missing_ok: bool = False) -> tuple[str, int]:
        if run_id == 10:
            raise GitHubError("HTTP 502")
        return state(repo, run_id, missing_ok=missing_ok)

    h.github.run_state = unread  # type: ignore[method-assign]
    h.fleet.tick()
    assert ("cancel", "me/one", 20) in h.github.calls and ("cancel", "me/one", 10) not in h.github.calls
    h.github.run_state = state  # type: ignore[method-assign]
    h.fleet.tick()
    assert ("cancel", "me/one", 10) in h.github.calls


def move(h: Harness) -> None:
    """The Mac is off, and run 70 has a job with its plain label: the run is cancelled and run again, if it's moved,
    and the new attempt's job is queued for the Mac again."""
    h.github.jobs["me/one"] = [replace(stranded(), queued_at=h.now[0])]
    h.now[0] += 400
    before = len(h.github.calls)
    h.fleet.tick()
    if len(h.github.calls) > before:   # cancelled: it finishes, and is run again
        h.github.jobs["me/one"] = []
        h.github.statuses[70] = "completed"
        h.fleet.tick()
        h.github.jobs["me/one"] = [replace(stranded(), queued_at=h.now[0])]


def test_a_run_whose_job_always_asks_for_the_quiet_machine_is_moved_once_at_most() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000"}
    for _ in range(4):
        move(h)
    assert h.github.calls == [("cancel", "me/one", 70), ("rerun", "me/one", 70)]


def test_the_log_says_once_why_a_moved_run_is_left_and_what_helps() -> None:
    h = Harness()
    move(h)
    assert not h.said("left to wait")   # its new attempt has only just been queued
    move(h)
    move(h)
    assert [t for _, t in h.logs if "left to wait" in t] == [
        "me/one: run 70 was run again once, and a job of it waits for a machine that went quiet again: left to wait. "
        "A job goes to GitHub's runners only when its runs-on comes from the pick job: runshed repo add me/one "
        "prints what to change"]


def test_a_moved_run_is_forgotten_ten_minutes_after_it_finished() -> None:
    h = Harness()
    move(h)
    for _ in range(3):   # its job still waits, for longer than that
        h.now[0] += 601
        h.fleet.tick()
    assert ("me/one", 70) in h.fleet.canceller._moved
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.now[0] += 600
    h.fleet.tick()
    assert ("me/one", 70) in h.fleet.canceller._moved   # another computer may be about to run it again
    h.now[0] += 1
    h.fleet.tick()
    assert h.fleet.canceller._moved == {}


def test_a_moved_run_that_is_gone_or_cant_be_read_for_a_day_is_forgotten() -> None:
    h = Harness()
    move(h)
    h.github.jobs["me/one"] = []
    h.github.fail_state = True
    for _ in range(2):
        h.now[0] += 12 * 3600
        h.fleet.tick()
    assert ("me/one", 70) in h.fleet.canceller._moved
    assert [t for level, t in h.logs if level == "ERROR"] == ["me/one: checking moved run 70: down"]   # once
    h.now[0] += 1
    h.fleet.tick()
    assert h.fleet.canceller._moved == {}
    h.github.fail_state = False
    h.github.statuses[70] = "completed"
    move(h)
    assert ("me/one", 70) in h.fleet.canceller._moved
    h.github.statuses[70] = ""   # deleted: GitHub answers 404
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    assert h.fleet.canceller._moved == {}


def test_two_computers_dont_move_a_run_in_turns_without_end() -> None:
    first, second = two_computers()
    move(first)   # done before the second computer looked, so it knows nothing of it
    for _ in range(4):
        first.now[0] += 400
        for one, other in ((second, first), (first, second)):
            before = len(first.github.calls)
            one.fleet.tick()
            if len(first.github.calls) > before:   # cancelled: the other one sees it finished before it runs again
                first.github.jobs["me/one"] = []
                first.github.statuses[70] = "completed"
                other.fleet.tick()
                one.fleet.tick()
                first.github.jobs["me/one"] = [replace(stranded(), queued_at=first.now[0])]
    assert first.github.calls == [("cancel", "me/one", 70), ("rerun", "me/one", 70)] * 2   # once by each


def test_a_dropped_run_is_cancelled_and_logged_once_and_gets_no_vm() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(n=7), job(n=8)]   # runs 7 and 8, a job each
    assert h.fleet.canceller.drop("me/one", 7, "me/one: run 7 dropped", h.now[0])
    h.fleet.tick()
    h.fleet.tick()   # GitHub still lists run 7's job as queued while it cancels
    assert h.fleet.canceller.drop("me/one", 7, "me/one: run 7 dropped", h.now[0])   # what dropped it finds it again
    assert h.github.calls == [("cancel", "me/one", 7)]
    assert [text for _, text in h.logs].count("me/one: run 7 dropped") == 1
    assert len(h.github.made) == 1 and not h.said("waits for a free VM")   # a runner for run 8's job only


def test_a_dropped_run_is_never_re_run_or_moved_by_the_stranded_rescue() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded()]   # run 70: old enough for the rescue, with no heartbeat
    h.fleet.canceller.drop("me/one", 70, "dropped", h.now[0])
    h.fleet.tick()
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 70)] and h.fleet.canceller._dropped == {}


def test_a_run_the_stranded_rescue_is_moving_is_never_dropped() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()   # the rescue cancels run 70, to run it again on GitHub's runners
    assert not h.fleet.canceller.drop("me/one", 70, "dropped", h.now[0])
    h.github.statuses[70] = "completed"
    h.github.jobs["me/one"] = []
    h.fleet.tick()
    assert h.github.calls == [("cancel", "me/one", 70), ("rerun", "me/one", 70)] and not h.said("dropped")


def test_a_dropped_run_that_never_finishes_is_forgotten_after_ten_minutes() -> None:
    h = Harness()
    h.github.jobs["me/one"] = [job(n=7)]
    h.fleet.canceller.drop("me/one", 7, "dropped", h.now[0])
    h.github.fail_state = True   # GitHub can't say how the run is doing: it stays dropped meanwhile
    h.fleet.tick()
    h.fleet.tick()
    assert ("me/one", 7) in h.fleet.canceller._dropped and h.github.made == []
    assert [text for _, text in h.logs].count("me/one: checking cancelled run 7: down") == 1
    h.github.fail_state = False
    h.now[0] += 601
    h.fleet.tick()
    assert h.fleet.canceller._dropped == {}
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
    said = [text for _, text in h.logs if "all is well" in text]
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
    h.fleet._pause(WIN, 600, "after 1 failed in a row")   # none is started for a while
    h.github.jobs["me/one"] = [waiting(n=2)]
    h.fleet.tick()
    assert h.said('run 20: job "test" waited 2 minutes for a runshed-windows runner, while no windows VM is started '
                  "after 1 failed in a row: cancelled")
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
    assert [t for level, t in h.logs if level == "ERROR"] == [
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


def test_a_job_whose_fallback_is_off_waits_for_its_machine() -> None:
    h = Harness()
    h.github.seen = {("me/one", "RUNSHED_MACOS_SEEN"): "9000", ("me/one", "RUNSHED_MACOS_FALLBACK"): "false"}
    h.github.jobs["me/one"] = [stranded()]
    h.fleet.tick()
    assert h.github.calls == []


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
    assert not [t for level, t in first.logs if level == "ERROR"]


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
    # As another check drops one
    assert h.fleet.canceller.drop("me/one", 123, "me/one: run 123 waited too long", h.now[0])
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
    said = [text for level, text in h.logs if level == "WARNING" and NO_PULLS in text]
    assert len(said) == 1 and said[0].startswith("me/one: its App may not read pull requests, so a queued run of a "
                                                 "pull request with a merge conflict isn't cancelled")
    assert "cancel_conflicted_runs = false" in said[0] and not [t for level, t in h.logs if level == "ERROR"]
    assert said[0].endswith(". GitHub, GET /repos/me/one/pulls/45: HTTP 403")   # with GitHub's own answer
    assert len(github.made) == 1   # and jobs get their VMs as before


def test_a_pull_request_that_cant_be_read_is_an_error_once_and_keeps_no_job_from_a_vm() -> None:
    h, github = pushes()
    github.pulls_error = GitHubError("HTTP 500")
    github.push(123)
    h.fleet.tick()
    h.fleet.tick()
    assert [t for level, t in h.logs if level == "ERROR"] == [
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
    assert [t for level, t in h.logs if level == "ERROR"] == ["me/one: cancelling run 123: HTTP 502"]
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
