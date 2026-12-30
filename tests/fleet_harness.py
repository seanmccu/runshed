"""A Fleet with a fake GitHub, backend and clock, for the tests of _fleet.py and _cancel.py."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import cast

from conftest import make_settings

from runshed._errors import GitHubError
from runshed._fleet import Backend, Fleet, RunnerCheck
from runshed._github import ActiveJobs, GitHub, Jit, QueuedJob, RunnerInfo
from runshed._settings import Settings, System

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
    named = False

    def __init__(self) -> None:
        self.why: str | None = None
        self.ready_error: Exception | None = None
        self.booted: list[str] = []
        self.ran: list[tuple[str, str]] = []
        self.destroyed: list[str] = []
        self.exit_code = 0
        self.boot_error: Exception | None = None
        self.destroy_error: Exception | None = None

    def ready(self) -> str | None:
        if self.ready_error:
            raise self.ready_error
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
        if self.destroy_error:
            raise self.destroy_error
        self.destroyed.append(handle)


def job(repo: str = "me/one", label: str = "runshed-windows", n: int = 1, at: float = 0.0) -> QueuedJob:
    return QueuedJob(repo, n, n, "test", ("self-hosted", label), at)


class Records(logging.Handler):
    """Keeps each line runshed's modules log, with its level. conftest.py takes it off after the test."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[tuple[str, str]] = []
        logger = logging.getLogger("runshed")
        logger.addHandler(self)
        logger.setLevel(logging.INFO)

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append((record.levelname, record.getMessage()))


class Harness:
    def __init__(self, settings: Settings | None = None, runner_check: RunnerCheck | None = None,
                 progress: Callable[[], bool] = lambda: True, *, github: FakeGitHub | None = None,
                 ident: str = "a1b2c3", now: list[float] | None = None, linux: FakeBackend | None = None,
                 system: System = WIN) -> None:
        self.github = github or FakeGitHub()
        self.backend = FakeBackend()
        self.now = now or [10_000.0]
        self.logs = Records().lines   # another harness's lines too, from when this one was made
        self.pending: list[Callable[[], object]] = []
        backends: dict[System, Backend] = {system: self.backend}
        if linux is not None:
            backends[System.LINUX] = linux
        self.fleet = Fleet(settings or make_settings(), cast(GitHub, self.github), backends, "pc",
                           ident=ident, clock=lambda: self.now[0],
                           spawn=self.pending.append, runner_check=runner_check, progress=progress)

    def run_threads(self) -> None:
        while self.pending:
            self.pending.pop(0)()

    def said(self, text: str) -> bool:
        return any(text in t for _, t in self.logs)


def two_computers() -> tuple[Harness, Harness]:
    """Two computers with the same host name, serving Windows jobs of the same repos through one GitHub."""
    first = Harness(ident="aaaaaa")
    return first, Harness(ident="bbbbbb", github=first.github, now=first.now)
