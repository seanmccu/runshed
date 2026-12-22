"""The service's core: on each tick it finds queued jobs for the systems this computer serves and gives each one a
single-use runner in a fresh VM, writes the heartbeat the pick workflow reads, and deletes VMs whose runner is done,
idle or over time. Nothing here knows how a VM is made: that is a Backend's job (Windows Sandbox, ...).

Each VM lives in its own thread: boot, wait for a runner's JIT config, run the runner until its one job is done,
then delete the VM and the runner's registration. A warm VM is booted before any job is queued, so a job starts
without waiting for the boot.
"""

from __future__ import annotations

import queue
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from ._errors import NoPermission, RunshedError
from ._github import ActiveJobs, GitHub, QueuedJob, Run, RunnerInfo, served
from ._runner import Check
from ._settings import STALE_BEATS, STALE_DEFAULT, STRANDED_BEATS, Settings, System

# How long a cancelled run may take to finish: before it's re-run, or before a dropped one is forgotten
RERUN_WAIT_SECONDS = 600
REPOS_SECONDS = 300          # how often the App's repos (and whether each is private) are listed again
REPOS_RETRY_SECONDS = 60     # after the list failed, when to try again
BACKOFF_SECONDS = (60, 600)   # after a VM fails, no new one for 1 minute, doubling up to 10, until one works
RUNNER_CHECK_SECONDS = (6 * 3600, 600)  # how often the runner's age is checked; after a failure, sooner
# The start of the line the service logs, once, for an App that may not read pull requests (the live test looks for it)
NO_PULLS = "may not read pull requests"


class Backend(Protocol):
    """Makes and deletes the VMs for one system."""

    system: System

    def ready(self) -> str | None:
        """None when it can run jobs now, else why it can't."""
        ...

    def boot(self, name: str) -> str:
        """Starts a clean VM and returns its handle once it can run the runner."""
        ...

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        """Runs the runner in the VM with the JIT config until it exits (after one job); returns non-zero when
        starting it failed (the job's own result is on GitHub)."""
        ...

    def probe(self, handle: str, timeout: float, port: int, public: Sequence[str] = (),
              gateway: Sequence[str] = ()) -> list[Check]:
        """runshed test's checks in the VM, as a job's user would run them: what it can and can't reach. port:
        runshed test's listener on this computer (_listener), which the VM tries and mustn't reach. public: this
        computer's public address's ports that answered from here (address:port, _public), which it mustn't reach
        either. gateway: this computer's default gateway's ports that answered from here (address:port, _gateway),
        which a Linux VM tries too; the others check their own way."""
        ...

    def destroy(self, handle: str) -> None:
        """Deletes the VM. Safe to call twice, or for a VM that is already gone."""
        ...


Log = Callable[[str, str], None]  # (level: info, warn or error, text)
# When this computer must stop taking jobs because GitHub won't send them to its Actions runner, and why; None: not
# while the runner is the newest
RunnerCheck = Callable[[], tuple[float, str] | None]
Spawn = Callable[[Callable[[], None]], None]
# Called before each repo of a pass over the repos, so a long pass (the first, with many repos) can show it's alive:
# the service writes its state. False ends the pass: the service is stopping.
Progress = Callable[[], bool]


def thread_spawn(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


@dataclass
class Slot:
    """One VM and, once a job needs it, the single-use runner in it."""

    name: str
    system: System
    created: float
    repo: str | None = None
    runner_id: int | None = None
    handle: str | None = None
    phase: str = "booting"   # booting, warm (no runner yet), waiting (runner up, no job yet), busy, done
    assigned_at: float | None = None
    busy_since: float | None = None
    exit_code: int | None = None
    error: str | None = None
    jit: queue.Queue[str] = field(default_factory=queue.Queue, repr=False)
    cancelled: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def covering(self) -> bool:
        """Has a runner that hasn't started a job yet."""
        return self.repo is not None and self.phase in ("booting", "warm", "waiting")

    def view(self) -> dict[str, Any]:
        return {"name": self.name, "system": self.system.value, "phase": self.phase, "repo": self.repo,
                "created": self.created, "error": self.error}


@dataclass(frozen=True)
class Want:
    """A queued job no runner covers yet: it needs a VM of its system."""

    queued_at: float   # when it was queued; when GitHub didn't say, the tick that saw it
    repo: str
    system: System


def one_line(text: str) -> str:
    """The text as one line of the log. A job's, a workflow's and a branch's name are what their author wrote: a line
    break in one would pass for a line of the service's own, and a terminal acts on control characters. Each such
    character becomes a space."""
    return "".join(c if c.isprintable() else " " for c in text)


def runner_prefix(host: str, ident: str) -> str:
    """The start of every runner name a computer makes: its host name, then its ID (_app.computer_id)."""
    return f"runshed-{host}-{ident}-"


class Fleet:
    def __init__(self, settings: Settings, github: GitHub, backends: Mapping[System, Backend], host: str,
                 log: Log, *, ident: str, clock: Callable[[], float] = time.time, spawn: Spawn = thread_spawn,
                 runner_check: RunnerCheck | None = None, progress: Progress = lambda: True) -> None:
        self._settings = settings
        self._names = settings.names   # its labels and repo variables
        self._github = github
        self._backends = {s: b for s, b in backends.items() if s in settings.serve}
        self._host = host
        self._ident = ident   # this computer's ID (_app.computer_id): runner names carry it, so they never clash
        self._log = log
        self._clock = clock
        self._spawn = spawn
        self._progress = progress
        self._lock = threading.Lock()
        self.slots: list[Slot] = []
        self.ready: dict[System, str | None] = {}
        self.last_heartbeat = 0.0
        self._settings_written: set[str] = set()   # repos whose variables say this computer's fallback and stale limit
        self._waiting: dict[System, int] = {}   # each system's jobs the last _hand_out had no free VM for
        self.last_tick = 0.0
        self.stopping = False
        self.repos: tuple[str, ...] = ()       # the repos served now
        self._repos_next = 0.0                 # when to list them again
        self._warned: set[str] = set()
        self._failures: dict[System, int] = {}
        self.paused_until: dict[System, float] = {}
        self.sleeping = False
        # (repo, run): when it was cancelled, to re-run, and its attempt then (another computer's re-run adds one)
        self._cancelled_runs: dict[tuple[str, int], tuple[float, int]] = {}
        # (repo, run): when it was dropped, which is cancelled for good and never re-run (_drop), and its attempt then
        self._dropped_runs: dict[tuple[str, int], tuple[float, int]] = {}
        self._no_pulls: set[str] = set()   # accounts whose App may not read pull requests: no conflict check there
        self._serving_since = clock()   # when this service started serving, or the computer last woke (_cancel_expired)
        self._offline_since: dict[tuple[str, int], float] = {}   # (repo, runner): another computer's, seen offline
        self._runner_check = runner_check
        self._runner_next_check = 0.0
        self.runner_stops: tuple[float, str] | None = None   # what the last runner check said

    @property
    def prefix(self) -> str:
        """The start of every runner name this computer makes: its host name, then its ID."""
        return runner_prefix(self._host, self._ident)

    # ---- the loop ----

    def tick(self) -> None:
        now = self._clock()
        self.last_tick = now
        with self._lock:
            self.slots = [s for s in self.slots if s.phase != "done"]
        self.ready = {system: backend.ready() for system, backend in self._backends.items()}
        self._check_runner(now)
        if self.runner_stops is not None and now >= self.runner_stops[0]:
            self.ready = {system: self.runner_stops[1] for system in self.ready}
        for system, why in self.ready.items():
            if why:
                self._once(f"ready-{system}-{why}", "warn", f"{system} jobs can't run here: {why}")
        if self.stopping or self.sleeping:   # asleep: a dark wake, which ends again within seconds (asleep)
            return
        self._list_repos(now)
        self._write_repo_settings()
        if now - self.last_heartbeat >= self._settings.heartbeat_seconds:
            self._heartbeat(now)
        wants: list[Want] = []
        for repo in self._each():
            try:
                jobs = self._github.active_jobs(repo)
                # The checks that drop runs (_drop) go here, before anything counts the queued jobs
                self._cancel_pointless(repo, jobs, now)
                self._cancel_expired(repo, jobs.queued, now)
                jobs = self._kept(repo, jobs)
                wants += self._fill(repo, jobs, now)
                self._move_stranded(repo, jobs.queued, now)
            except RunshedError as e:
                self._log("error", f"{repo}: {e}")
        self._hand_out(wants, now)
        self._rerun_cancelled(now)
        self._forget_dropped(now)
        self._expire(now)
        self._keep_warm(now)

    def _each(self) -> Iterator[str]:
        """The served repos, for a pass that calls GitHub for each: the pass ends early when progress says the
        service is stopping. Not once stop has begun: its heartbeat must reach every repo."""
        for repo in self.repos:
            if not self.stopping and not self._progress():
                return
            yield repo

    def _check_runner(self, now: float) -> None:
        """GitHub stops sending jobs to a runner 63 days after a newer release; a job queued for one would wait. So
        from a little before then, every system here counts as not ready: no heartbeat, so with the fallback on, the
        pick job sends jobs to GitHub's runners, and jobs already queued are moved there. With it off, they wait."""
        if self._runner_check is None or now < self._runner_next_check:
            return
        try:
            self.runner_stops = self._runner_check()
        except RunshedError as e:
            self._runner_next_check = now + RUNNER_CHECK_SECONDS[1]
            self._log("warn", f"couldn't check for a newer Actions runner: {e}")
            return
        self._runner_next_check = now + RUNNER_CHECK_SECONDS[0]
        if self.runner_stops is not None and now < self.runner_stops[0]:
            when, why = self.runner_stops
            self._once(f"runner-{why}", "warn", f"from {time.strftime('%Y-%m-%d %H:%M', time.gmtime(when))} UTC this "
                                               f"computer takes no jobs: {why}")

    def _once(self, key: str, level: str, text: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            self._log(level, text)

    def _list_repos(self, now: float) -> None:
        """Every few minutes, the repos to serve: the private ones the App is installed on, narrowed by [github]
        repos when it's set. So installing the App on a repo, or removing it, needs no restart. A repo that leaves
        the list but can still be reached (it went public) gets its heartbeat turned off at once, so with the
        fallback on, the pick job sends its jobs to GitHub's runners."""
        if now < self._repos_next:
            return
        try:
            installed = self._github.installed_repos()
        except RunshedError as e:
            self._repos_next = now + REPOS_RETRY_SECONDS
            self._log("error", f"can't list the Apps' repos ({e}): serving the last list")
            return
        self._repos_next = now + REPOS_SECONDS
        chosen = served(installed, self._settings.repos)
        for repo in chosen.public:
            self._once(f"public-{repo}", "warn", f"{repo} is public: its jobs don't run here (anyone can open a "
                                                 "pull request there)")
        for repo in chosen.missing:
            self._once(f"missing-{repo}", "warn", f"{repo} is in [github] repos, but the App isn't installed on it")
        if chosen.repos == self.repos:
            return
        for repo in self.repos:
            if repo not in chosen.repos and repo in installed:
                for system in self._backends:
                    try:
                        self._github.set_variable(repo, self._names.seen(system), "0")
                        self._github.delete_variable(repo, self._names.fallback(system))   # not served: never wait
                        self._github.delete_variable(repo, self._names.stale(system))
                        self._github.delete_variable(repo, self._names.overflow_after(system))
                        self._github.delete_variable(repo, self._names.waiting(system))
                    except RunshedError as e:
                        self._log("error", f"{repo}: heartbeat: {e}")
            if repo not in chosen.repos:
                self._settings_written.discard(repo)
        self.repos = chosen.repos
        self._log("info", f"serving {', '.join(self.repos)}" if self.repos else
                  "no repos to serve: install the App on your private repos")

    def _write_repo_settings(self) -> None:
        """Tells the pick workflow in each served repo, for each system served here, what this computer's settings
        are: whether a stale heartbeat sends the jobs to GitHub's runners (no variable, the default) or leaves them
        waiting (RUNSHED_<SYSTEM>_FALLBACK false), and how old a heartbeat may get before it counts as off (no
        variable: 180 s, the default; else RUNSHED_<SYSTEM>_STALE_SECONDS). And for a system with an overflow limit
        (its fallback on and overflow_after set), the limit: RUNSHED_<SYSTEM>_OVERFLOW_AFTER, which the pick job
        compares with the count the heartbeat writes (RUNSHED_<SYSTEM>_WAITING). Without a limit both are deleted, so
        a count left from when there was one never sends a job to GitHub's runners. Once per repo while the service
        runs, and again for a repo added later; one that fails is tried again on the next tick."""
        stale = self._settings.stale_seconds
        for repo in self._each():
            if repo in self._settings_written:
                continue
            try:
                for system in self._backends:
                    if self._settings.fallback(system):
                        self._github.delete_variable(repo, self._names.fallback(system))
                    else:
                        self._github.set_variable(repo, self._names.fallback(system), "false")
                    if stale == STALE_DEFAULT:
                        self._github.delete_variable(repo, self._names.stale(system))
                    else:
                        self._github.set_variable(repo, self._names.stale(system), str(stale))
                    limit = self._settings.overflow_after(system)
                    if limit is None:
                        self._github.delete_variable(repo, self._names.overflow_after(system))
                        self._github.delete_variable(repo, self._names.waiting(system))
                    else:
                        self._github.set_variable(repo, self._names.overflow_after(system), str(limit))
            except RunshedError as e:
                self._once(f"settings-{repo}-{e}", "error", f"{repo}: writing this computer's settings: {e}")
                continue
            self._settings_written.add(repo)

    def _systems_up(self) -> list[System]:
        """Systems that can run jobs now: ready, and not waiting after a failure. A long wait stops the heartbeat,
        so with the fallback on, new jobs go to GitHub's runners meanwhile."""
        now = self._clock()
        return [s for s, why in self.ready.items() if why is None and self.paused_until.get(s, 0) <= now]

    def _outcome(self, slot: Slot, failed: bool) -> None:
        with self._lock:
            if not failed:
                self._failures.pop(slot.system, None)
                return
            n = self._failures.get(slot.system, 0) + 1
            self._failures[slot.system] = n
            wait = min(BACKOFF_SECONDS[0] * 2 ** (n - 1), BACKOFF_SECONDS[1])
            self.paused_until[slot.system] = self._clock() + wait
        self._log("warn", f"{slot.system}: {n} failed in a row: no new VM for {wait} s")

    def _heartbeat(self, now: float, value: str | None = None) -> None:
        """Tells the pick workflow in each repo which systems run here now (value "0": none of them). For a system
        with an overflow limit, also how many of its jobs the last pass had no free VM for, across the repos: the same
        number to every repo, written before the heartbeat, so a fresh heartbeat never stands beside a count from
        before a stop. A heartbeat of "0" writes no count: the pick job doesn't read one beside it."""
        if value is None and self.sleeping:
            return
        systems = list(self._backends) if value == "0" else self._systems_up()
        for repo in self._each():
            for system in systems:
                try:
                    if value is None and self._settings.overflow_after(system) is not None:
                        self._github.set_variable(repo, self._names.waiting(system),
                                                  str(self._waiting.get(system, 0)))
                    self._github.set_variable(repo, self._names.seen(system), value or str(int(now)))
                except RunshedError as e:
                    self._log("error", f"{repo}: heartbeat: {e}")
        self.last_heartbeat = now

    def _fill(self, repo: str, jobs: ActiveJobs, now: float) -> list[Want]:
        """The repo's queued jobs for a system served here that no runner covers yet, for _hand_out. What
        already covers a job: this computer's VMs whose runner hasn't started one, other computers' idle runners
        (_others), as GitHub gives a queued job to any idle runner with its labels, and any computer's busy runner
        that runs none of the jobs in progress: GitHub marks a runner busy when it hands it a job, and lists the job
        as queued until the runner starts it, which can take a minute."""
        up = self._systems_up()
        mine = [s for s in self.slots if s.repo == repo]
        if not mine and not any(self._names.label(system) in j.labels for j in jobs.queued for system in up):
            return []
        listed = self._github.runners(repo)
        by_id = {r.runner_id: r for r in listed}
        for slot in mine:
            info = by_id.get(slot.runner_id or -1)
            if info is not None and info.busy and slot.phase in ("waiting", "booting"):
                slot.phase, slot.busy_since = "busy", now
        others = self._others(repo, listed, now)

        def short(jobs: ActiveJobs) -> dict[System, int]:
            handed = [r for r in listed if r.busy and r.name.startswith("runshed-") and r.name not in jobs.running]
            return {system: sum(1 for j in jobs.queued if self._names.label(system) in j.labels)
                    - sum(1 for s in mine if s.system is system and s.covering)
                    - sum(1 for r in others + handed if self._names.label(system) in r.labels) for system in up}

        missing = short(jobs)
        if any(n > 0 for n in missing.values()):
            # A runner may have taken a job between the two lists: busy in the runners while the job was still
            # queued in the jobs. Jobs listed after the runners say which jobs are in progress now.
            jobs = self._kept(repo, self._github.active_jobs(repo))
            missing = short(jobs)
        wants: list[Want] = []
        for system in up:
            if missing[system] <= 0:
                continue
            # What covers a job isn't tied to it: count the oldest as covered, and the newest as the ones short
            queued = sorted(j.queued_at or now for j in jobs.queued if self._names.label(system) in j.labels)
            wants += [Want(at, repo, system) for at in queued[-missing[system]:]]
        return wants

    def _hand_out(self, wants: list[Want], now: float) -> None:
        """Gives the jobs short of a runner, from every repo, a VM each while their system has room: oldest queued
        first, so a busy repo early in the list can't keep a later one's jobs waiting. The jobs left without one
        because their system is full are counted, for the next heartbeat (_heartbeat): not those of a repo GitHub
        refused a runner for, which wait on that, not on a VM."""
        failed: set[str] = set()
        waiting: dict[System, int] = {}
        for want in sorted(wants, key=lambda w: w.queued_at):
            if want.repo in failed:
                continue
            if not self._room(want.system):
                waiting[want.system] = waiting.get(want.system, 0) + 1
                self._once(f"full-{want.repo}-{want.system}-{int(now) // 300}", "info",
                           f"{want.repo}: a {want.system} job waits for a free VM "
                           f"({self._settings.max(want.system)} at once)")
                continue
            try:
                self._assign(want.repo, want.system, now)
            except RunshedError as e:
                failed.add(want.repo)
                self._log("error", f"{want.repo}: {e}")
        self._waiting = waiting

    def _others(self, repo: str, listed: Sequence[RunnerInfo], now: float) -> list[RunnerInfo]:
        """Other computers' runshed runners in the repo that will take a queued job: idle, and online, or offline
        for less than a stranded job's wait. GitHub lists a runner as soon as it's made, offline while its VM boots;
        one left by a computer that crashed or sleeps stays listed offline for up to a day, and mustn't keep jobs
        waiting that long."""
        limit = self._settings.stale_seconds * STRANDED_BEATS / STALE_BEATS
        counted: list[RunnerInfo] = []
        idle: set[tuple[str, int]] = set()
        for runner in listed:
            if not runner.name.startswith("runshed-") or runner.name.startswith(self.prefix) or runner.busy:
                continue
            key = (repo, runner.runner_id)
            idle.add(key)
            if runner.online:
                self._offline_since.pop(key, None)
                counted.append(runner)
            elif now - self._offline_since.setdefault(key, now) < limit:
                counted.append(runner)
        for key in [k for k in self._offline_since if k[0] == repo and k not in idle]:
            del self._offline_since[key]
        return counted

    # ---- jobs whose machine went quiet ----

    def _move_stranded(self, repo: str, jobs: list[QueuedJob], now: float) -> None:
        """A job can't be moved once it's queued: one queued for a machine that went quiet (off, asleep, crashed)
        would wait for it. When such a job has waited STRANDED_BEATS of its system's heartbeats (5 minutes by
        default: from the system's stale limit in the repo, as the other machine may beat at another pace) and the
        heartbeat is as old, its run
        is cancelled, then re-run: the pick job then sends it to GitHub's runner. Any machine's service does this,
        for any system, so the PC moves the Mac's jobs and the Mac the PC's. Not for a system whose fallback is off
        in the repo (RUNSHED_<SYSTEM>_FALLBACK false): its jobs wait for its machine, and a re-run would too."""
        beats: dict[System, float | None] = {}
        waits: dict[System, bool] = {}
        limits: dict[System, float] = {}
        runs: set[int] = set()
        for job in jobs:
            if not job.queued_at or "self-hosted" not in job.labels:
                continue
            system = next((s for s in System if self._names.label(s) in job.labels), None)
            if system is None or (repo, job.run_id) in self._cancelled_runs:
                continue
            if system not in limits:
                limits[system] = self._stranded_after(repo, system)
            if now - job.queued_at < limits[system]:
                continue
            if system not in waits:   # the fallback is off for it: the job waits for its machine, as asked
                waits[system] = self._github.variable(repo, self._names.fallback(system)) == "false"
            if waits[system]:
                continue
            if system not in beats:
                beats[system] = self._seen(repo, system)
            beat = beats[system]
            if beat is None or now - beat >= limits[system]:
                runs.add(job.run_id)
        for run_id in sorted(runs):
            _, attempt = self._github.run_state(repo, run_id)
            self._github.cancel_run(repo, run_id)
            self._cancelled_runs[(repo, run_id)] = (now, attempt)
            self._log("warn", f"{repo}: run {run_id} has a job waiting for a machine that went quiet: cancelled, "
                              "to run again on GitHub's runners")

    def _stranded_after(self, repo: str, system: System) -> float:
        """Seconds after which a job left on a quiet machine of this system is moved: STRANDED_BEATS of its
        heartbeats, from the stale limit its machine wrote to the repo (the default when there's none)."""
        value = self._github.variable(repo, self._names.stale(system))
        stale = int(value) if value and value.isdigit() and int(value) > 0 else STALE_DEFAULT
        return stale * STRANDED_BEATS / STALE_BEATS

    def _seen(self, repo: str, system: System) -> float | None:
        """When the system's machine last said it runs jobs (its heartbeat), or None: never, or it stopped."""
        value = self._github.variable(repo, self._names.seen(system))
        try:
            seen = float(value or 0)
        except ValueError:
            return None
        return seen or None

    def _rerun_cancelled(self, now: float) -> None:
        """Re-runs each run _move_stranded cancelled, once it has finished. Another computer may have moved the same
        run: once its attempt has gone up, that one re-ran it, and there's nothing left to do."""
        for (repo, run_id), (since, attempt) in list(self._cancelled_runs.items()):
            try:
                status, now_attempt = self._github.run_state(repo, run_id)
                if now_attempt > attempt:
                    self._rerun_by_another(repo, run_id)
                elif status == "completed":
                    try:
                        self._github.rerun(repo, run_id)
                    except RunshedError:
                        if self._github.run_state(repo, run_id)[1] <= attempt:
                            raise
                        self._rerun_by_another(repo, run_id)
                        continue
                    del self._cancelled_runs[(repo, run_id)]
                    self._log("info", f"{repo}: run {run_id} runs again, on GitHub's runners for the quiet machine")
                elif now - since > RERUN_WAIT_SECONDS:
                    del self._cancelled_runs[(repo, run_id)]
                    self._log("error", f"{repo}: run {run_id} was cancelled but didn't finish within "
                                       f"{RERUN_WAIT_SECONDS // 60} minutes: re-run it by hand")
            except RunshedError as e:
                self._log("error", f"{repo}: re-running run {run_id}: {e}")

    def _rerun_by_another(self, repo: str, run_id: int) -> None:
        del self._cancelled_runs[(repo, run_id)]
        self._log("info", f"{repo}: run {run_id} runs again: another computer re-ran it")

    # ---- runs a newer push or a merge conflict made pointless ----

    def _cancel_pointless(self, repo: str, jobs: ActiveJobs, now: float) -> None:
        """Cancels for good (_drop) each run that waits for one of this service's runners and whose result nobody
        wants any more: a newer push replaced it, or its pull request has a merge conflict, so it has to be pushed
        again anyway. Such a run would hold a VM for its whole length while the runs that matter wait. GitHub cancels
        only a whole run, so its jobs that already run stop with it, as with a workflow's own concurrency and
        cancel-in-progress. Any computer serving the repo does this, for any system: nothing here depends on which
        one would run the job, and two cancelling the same run is harmless. A run with no job queued for runshed is
        never touched, nor is one that was run again: whoever re-ran it wants its result, whatever came after it.
        Nothing that fails here keeps the repo's other jobs from a VM."""
        check_obsolete, check_conflicted = self._settings.cancel_obsolete_runs, self._settings.cancel_conflicted_runs
        if not (check_obsolete or check_conflicted) or not jobs.runs:
            return
        labels = {self._names.label(system) for system in System}
        waiting = {j.run_id for j in jobs.queued if "self-hosted" in j.labels and labels.intersection(j.labels)}
        runs = [run for run in jobs.runs if run.run_id in waiting and run.attempt == 1]
        if runs and check_obsolete:
            runs = self._cancel_obsolete(repo, runs, jobs.runs, now)
        if runs and check_conflicted:
            self._cancel_conflicted(repo, runs, now)

    def _cancel_obsolete(self, repo: str, waiting: list[Run], runs: Sequence[Run], now: float) -> list[Run]:
        """Drops each waiting run that a newer run, queued or in progress, replaced: one of the same workflow, for
        the same event and branch, with a higher run number and another commit. Returns the waiting runs it left.
        Only for a pull request's runs, and a push's on any branch but the default one, where each commit keeps its
        own result: never a scheduled or manually started run. A run for the same commit replaces nothing (one push
        starts a run for each pull request from its branch), and the branch of a fork is another branch."""
        default = self._github.default_branch(repo)

        def group(run: Run) -> tuple[int, str, str, str] | None:
            replaceable = run.event == "pull_request" or (
                run.event == "push" and default is not None and run.head_branch != default)
            if not replaceable or not run.workflow_id or not run.head_branch or not run.head_sha:
                return None   # what GitHub didn't say: nothing is concluded from it
            return run.workflow_id, run.event, run.head_repo, run.head_branch

        left: list[Run] = []
        for run in waiting:
            mine = group(run)
            newer = [other for other in runs if mine is not None and group(other) == mine
                     and other.run_number > run.run_number and other.head_sha != run.head_sha]
            if not newer or not self._drop_pointless(
                    repo, run, run.head_branch, f"run {max(newer, key=lambda r: r.run_number).run_id} is newer", now):
                left.append(run)
        return left

    def _cancel_conflicted(self, repo: str, waiting: list[Run], now: float) -> None:
        """Drops each waiting run of a pull request that has a merge conflict (mergeable_state dirty): GitHub
        starts no run for such a pull request, so this is a run queued before its base branch moved. One read for
        each pull request, cached by its ETag. Anything but dirty leaves the run for the next tick: GitHub says
        unknown while it works the answer out after the base branch moved. A run lists every open pull request from
        its branch, and doesn't say which one started it: it goes only when each of them has a conflict. One with
        none listed (a pull request from a fork, or one already closed) is left alone. An App made before runshed
        asked for Pull requests may not read them: then this is skipped for its account, with one line in the log."""
        owner = repo.split("/")[0].lower()
        states: dict[int, str] = {}
        for run in waiting:
            key = (repo, run.run_id)
            if (owner in self._no_pulls or run.event != "pull_request" or not run.pulls
                    or key in self._dropped_runs or key in self._cancelled_runs):
                continue
            try:
                for number in run.pulls:
                    if number not in states:
                        states[number] = self._github.mergeable_state(repo, number)
                    if states[number] != "dirty":
                        break
                else:
                    pulls = ", ".join(f"PR #{number}" for number in run.pulls)
                    self._drop_pointless(repo, run, pulls, "the PR has a merge conflict", now)
            except NoPermission as e:
                self._no_pulls.add(owner)
                self._once(f"pulls-{owner}", "warn",
                           f"{repo}: its App {NO_PULLS}, so a queued run of a pull request with a merge conflict "
                           "isn't cancelled: set Pull requests to Read-only in the App's settings, accept the new "
                           "permission on its installation, then runshed restart (or set [service] "
                           f"cancel_conflicted_runs = false). {e}")
            except RunshedError as e:
                self._once(f"pulls-{repo}-{run.run_id}-{e}", "error",
                           f"{repo}: looking for a merge conflict for run {run.run_id}: {e}")

    def _drop_pointless(self, repo: str, run: Run, what: str, why: str, now: float) -> bool:
        """Drops a pointless run, and says which and why. Returns whether it's dropped."""
        text = f"{repo}: run {run.run_id} ({run.workflow or 'a workflow'}, {what}) cancelled before it started: {why}"
        return self._drop(repo, run.run_id, text, now)

    # ---- runs cancelled for good ----

    def _drop(self, repo: str, run_id: int, text: str, now: float) -> bool:
        """Cancels a queued run for good, and logs text once, as a warning: the run isn't re-run, and no VM is started
        for it. Until the run has finished, the next ticks neither cancel nor log it again, though GitHub still lists
        its jobs as queued while it cancels. Returns whether the run is dropped: never one the stranded rescue is
        moving (_move_stranded), which runs again on GitHub's runners. Another computer may have cancelled the run
        first: cancel_run takes that as done. A cancel that fails is logged once and tried again on the next tick:
        until then the run counts as any other, and the repo's jobs get their VMs."""
        key = (repo, run_id)
        if key in self._cancelled_runs:
            return False
        if key not in self._dropped_runs:
            try:
                _, attempt = self._github.run_state(repo, run_id)
                self._github.cancel_run(repo, run_id)
            except RunshedError as e:
                self._once(f"cancel-{repo}-{run_id}-{e}", "error", f"{repo}: cancelling run {run_id}: {e}")
                return False
            self._dropped_runs[key] = (now, attempt)
            self._log("warn", one_line(text))
        return True

    def _kept(self, repo: str, jobs: ActiveJobs) -> ActiveJobs:
        """The repo's jobs without those of a dropped run: nothing starts a runner for one, or moves it."""
        if not any(dropped == repo for dropped, _ in self._dropped_runs):
            return jobs
        return replace(jobs, queued=[j for j in jobs.queued if (repo, j.run_id) not in self._dropped_runs])

    def _forget_dropped(self, now: float) -> None:
        """Forgets each dropped run once it has finished or is gone, or after RERUN_WAIT_SECONDS: one that still has
        queued jobs then is dropped again by whatever dropped it. And once its attempt has gone up: it finished, and
        someone ran it again before this looked, so its jobs get their VMs."""
        for (repo, run_id), (since, attempt) in list(self._dropped_runs.items()):
            now_attempt = attempt
            try:
                status, now_attempt = self._github.run_state(repo, run_id, missing_ok=True)
            except RunshedError as e:
                status = "unknown"
                self._once(f"dropped-{repo}-{run_id}", "error", f"{repo}: checking cancelled run {run_id}: {e}")
            if status in ("completed", "") or now_attempt > attempt or now - since > RERUN_WAIT_SECONDS:
                del self._dropped_runs[(repo, run_id)]

    def _cancel_expired(self, repo: str, jobs: list[QueuedJob], now: float) -> None:
        """Cancels the run of a job that has waited for a runner longer than [service] queue_timeout_minutes, so CI
        fails sooner than GitHub's 24 hours: behind a busy computer, or on one that can't run jobs. Only a job of a
        system this computer serves, with its fallback off: with it on, the pick job and the stranded rescue send
        the jobs to GitHub's runners instead. A job's wait counts from when it was queued, or from when this service
        started serving or the computer woke, whichever is later: a job left from while the computer was off runs
        when it comes back, and isn't cancelled the moment it does. The whole run goes, as GitHub cancels no single
        job, and it isn't re-run: it would only wait again."""
        limit = self._settings.queue_timeout_minutes * 60
        for job in sorted(jobs, key=lambda j: j.queued_at):
            if not job.queued_at or "self-hosted" not in job.labels:
                continue
            system = next((s for s in self._backends if self._names.label(s) in job.labels), None)
            if system is None or self._settings.fallback(system):
                continue
            if now - max(job.queued_at, self._serving_since) <= limit:
                continue
            self._drop(repo, job.run_id,
                       f'{repo}: run {job.run_id}: job "{job.name}" waited {int(now - job.queued_at) // 60} minutes '
                       f"for a {self._names.label(system)} runner, {self._why_waiting(system, now)}: cancelled "
                       f"(queue_timeout_minutes is {self._settings.queue_timeout_minutes})", now)

    def _why_waiting(self, system: System, now: float) -> str:
        """Why a job of this system has no runner yet, for the log."""
        why = self.ready.get(system)
        if why:
            return f"while {system} jobs can't run here ({why})"
        if self.paused_until.get(system, 0) > now:
            return f"while no {system} VM is started after one failed"
        if not self._room(system):
            most = self._settings.max(system)
            return "with the VM busy" if most == 1 else f"with all {most} VMs busy"
        return "and no runner took it"

    # ---- sleep (a Mac) ----

    def asleep(self) -> None:
        """The computer is about to sleep: its heartbeat goes to 0, so with the fallback on, the pick workflow sends
        new jobs to GitHub's runners until it wakes. Until woke, a tick starts no VM and cancels no run: a sleeping
        Mac wakes for some seconds now and then (a dark wake) and doesn't say so, and this service runs then. It
        would count the time asleep as a job's wait (_cancel_expired), or start a job's VM just before the Mac sleeps
        again."""
        self.sleeping = True
        self._log("info", "going to sleep: heartbeat off")
        self._heartbeat(self._clock(), "0")

    def woke(self) -> None:
        self.sleeping = False
        self._serving_since = self._clock()   # jobs queued while it slept get their whole wait again
        self.last_heartbeat = 0.0   # the next tick sends it
        self._log("info", "awake again")

    @property
    def working(self) -> bool:
        """A VM is starting or running a job."""
        return any(s.repo is not None and s.phase != "done" for s in self.slots)

    def _room(self, system: System, *, for_warm: bool = False) -> bool:
        live = [s for s in self.slots if s.system is system and s.phase != "done"]
        if len(live) < self._settings.max(system):
            return True
        # A warm VM without a runner yet counts as room for a job: it will take it
        return not for_warm and any(s.repo is None for s in live)

    def _assign(self, repo: str, system: System, now: float) -> None:
        warm = next((s for s in self.slots if s.system is system and s.repo is None and s.phase in ("booting", "warm")),
                    None)
        # The runner first: a slot made before it, when GitHub refuses one, would never start, yet pass for warm
        name = warm.name if warm else self._slot_name(system)
        # A JIT runner gets only the labels it's given: without self-hosted, runs-on: [self-hosted, ...] never matches
        jit = self._github.jit_runner(repo, name, ["self-hosted", self._names.label(system)])
        slot = warm or self._new_slot(system, now, start=False, name=name)
        slot.repo, slot.runner_id, slot.assigned_at = repo, jit.runner_id, now
        slot.jit.put(jit.config)
        self._log("info", f"{repo}: {system} runner {slot.name} for a queued job")
        if warm is None:
            self._start(slot)

    def _slot_name(self, system: System) -> str:
        return f"{self.prefix}{system.value}-{secrets.token_hex(3)}"

    def _new_slot(self, system: System, now: float, *, start: bool, name: str | None = None) -> Slot:
        slot = Slot(name or self._slot_name(system), system, now)
        with self._lock:
            self.slots.append(slot)
        if start:
            self._start(slot)
        return slot

    def _start(self, slot: Slot) -> None:
        self._spawn(lambda: self._life(slot))

    def _keep_warm(self, now: float) -> None:
        for system in self._systems_up():
            warm = sum(1 for s in self.slots if s.system is system and s.repo is None and s.phase != "done")
            for _ in range(max(0, self._settings.warm(system) - warm)):
                if not self._room(system, for_warm=True):
                    break
                self._new_slot(system, now, start=True)

    def _expire(self, now: float) -> None:
        idle = self._settings.idle_minutes * 60
        limit = self._settings.job_timeout_minutes * 60
        for slot in list(self.slots):
            if slot.phase == "waiting" and slot.assigned_at is not None and now - slot.assigned_at > idle:
                self._log("info", f"{slot.name}: no job came for {self._settings.idle_minutes} minutes; deleting it")
                self.cancel(slot)
            elif slot.phase == "busy" and slot.busy_since is not None and now - slot.busy_since > limit:
                self._log("warn", f"{slot.name}: its job ran over {self._settings.job_timeout_minutes} minutes; "
                                  "deleting it")
                self.cancel(slot)

    def cancel(self, slot: Slot) -> None:
        slot.cancelled.set()
        if slot.handle is not None:
            self._destroy(slot)

    def _destroy(self, slot: Slot) -> None:
        if slot.handle is None:
            return
        try:
            self._backends[slot.system].destroy(slot.handle)
        except RunshedError as e:
            self._log("error", f"{slot.name}: deleting its VM: {e}")

    # ---- one VM's life, in its own thread ----

    def _life(self, slot: Slot) -> None:
        backend = self._backends[slot.system]
        try:
            slot.handle = backend.boot(slot.name)
            if slot.cancelled.is_set():
                return
            slot.phase = "warm" if slot.repo is None else "waiting"
            jit = self._wait_for_jit(slot)
            if jit is None:
                return
            if slot.phase != "busy":
                slot.phase = "waiting"
            slot.exit_code = backend.run(slot.handle, jit, self._settings.job_timeout_minutes * 60)
            if not slot.cancelled.is_set():
                if slot.exit_code != 0:
                    self._log("warn", f"{slot.name}: starting the runner failed ({slot.exit_code})")
                self._outcome(slot, slot.exit_code != 0)
        except Exception as e:  # noqa: BLE001 (a thread's last word: logged, and the VM still goes)
            slot.error = str(e)
            self._log("error", f"{slot.name}: {e}")
            if not slot.cancelled.is_set():
                self._outcome(slot, True)
        finally:
            self._destroy(slot)
            if slot.repo is not None and slot.runner_id is not None:
                try:
                    self._github.delete_runner(slot.repo, slot.runner_id)
                except RunshedError as e:
                    self._log("error", f"{slot.name}: removing its runner: {e}")
            if slot.repo is not None:
                took = int(self._clock() - slot.created)
                self._log("info", f"{slot.name}: done after {took} s; VM and runner deleted")
            slot.phase = "done"

    def _wait_for_jit(self, slot: Slot) -> str | None:
        while not slot.cancelled.is_set():
            try:
                return slot.jit.get(timeout=1)
            except queue.Empty:
                continue
        return None

    # ---- starting and stopping ----

    def clean_up(self, old_handles: Mapping[System, list[str]]) -> None:
        """Deletes VMs a previous run left (a crash, a reboot) and lists the repos to serve. Then
        remove_old_runners, which takes a GitHub call per repo."""
        for system, handles in old_handles.items():
            backend = self._backends.get(system)
            if backend is None:
                continue
            for handle in handles:
                try:
                    backend.destroy(handle)
                except RunshedError as e:
                    self._log("warn", f"left from an earlier run: {handle}: {e}")
        self._list_repos(self._clock())

    def remove_old_runners(self) -> None:
        """Deletes this computer's idle runners, left from an earlier run: those with its prefix, and those named
        before runner names had its ID (the host name, then the system)."""
        systems = "|".join(s.value for s in System)
        old = re.compile(rf"runshed-{re.escape(self._host)}-({systems})-[0-9a-f]+")
        for repo in self._each():
            try:
                for runner in self._github.runners(repo):
                    if (runner.name.startswith(self.prefix) or old.fullmatch(runner.name)) and not runner.busy:
                        self._github.delete_runner(repo, runner.runner_id)
                        self._log("info", f"{repo}: removed runner {runner.name}, left from an earlier run")
            except RunshedError as e:
                self._log("warn", f"{repo}: looking for runners left from an earlier run: {e}")

    def stop(self, wait: float = 60, *, sleep: Callable[[float], None] = time.sleep) -> None:
        """Stops taking jobs: from now on they wait, or with the fallback on, the pick workflow sends them to
        GitHub's runners. Then deletes every VM (a job running in one fails) and waits up to wait seconds for their
        threads. A thread still busy then ends with the service, before it removes its runner: so its runner is
        removed here. Its VM stays in handles, for the next start to delete."""
        self.stopping = True
        self._heartbeat(self._clock(), "0")
        for slot in list(self.slots):
            self.cancel(slot)
        deadline = self._clock() + wait
        while any(s.phase != "done" for s in self.slots) and self._clock() < deadline:
            sleep(0.5)
        for slot in [s for s in self.slots if s.phase != "done"]:
            left = "; the next start deletes its VM" if slot.handle is not None else ""
            if slot.repo is not None and slot.runner_id is not None:
                try:
                    self._github.delete_runner(slot.repo, slot.runner_id)
                    self._log("warn", f"{slot.name}: still busy after {wait:g} s: its runner is removed{left}")
                except RunshedError as e:
                    self._log("error", f"{slot.name}: still busy after {wait:g} s; removing its runner: {e}")
            elif left:
                self._log("warn", f"{slot.name}: still busy after {wait:g} s{left}")

    def handles(self) -> dict[str, list[str]]:
        """Each system's live VMs, for the state file: what to clean up after a crash."""
        out: dict[str, list[str]] = {}
        for slot in self.slots:
            if slot.handle is not None and slot.phase != "done":
                out.setdefault(slot.system.value, []).append(slot.handle)
        return out

    def view(self) -> dict[str, Any]:
        now = self._clock()
        ready = {s.value: why or (f"no new VM for {int(self.paused_until[s] - now)} s after "
                                  f"{self._failures.get(s, 0)} failed in a row" if self.paused_until.get(s, 0) > now
                                  else None)
                 for s, why in self.ready.items()}
        return {"slots": [s.view() for s in self.slots], "ready": ready,
                "last_heartbeat": self.last_heartbeat, "last_tick": self.last_tick}
