"""The service's core: on each tick it finds queued jobs for the systems this computer serves and gives each one a
single-use runner in a fresh VM, writes the heartbeat the pick workflow reads, and deletes VMs whose runner is done,
idle or over time. Nothing here knows how a VM is made: that is a Backend's job (Windows Sandbox, ...).

Each VM lives in its own thread: boot, wait for a runner's JIT config, run the runner until its one job is done,
then delete the VM and the runner's registration. A warm VM is booted before any job is queued, so a job starts
without waiting for the boot.
"""

from __future__ import annotations

import logging
import queue
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol

from ._cancel import Canceller
from ._errors import RunshedError
from ._github import ActiveJobs, GitHub, RunnerInfo, served
from ._runner import Check
from ._settings import STALE_BEATS, STALE_DEFAULT, STRANDED_BEATS, Settings, System

REPOS_SECONDS = 300          # how often the App's repos (and whether each is private) are listed again
REPOS_RETRY_SECONDS = 60     # after the list failed, when to try again
BACKOFF_SECONDS = (60, 600)   # after a VM fails, no new one for 1 minute, doubling up to 10, until one works
LEFT_SECONDS = 600   # how often a VM that couldn't be deleted is tried again: longer than one try can take
RUNNER_CHECK_SECONDS = (6 * 3600, 600)  # how often the runner's age is checked; after a failure, sooner

# After the computer wakes, how long a system gets no new VM. On a Mac, sbx refuses a sandbox all its traffic until it
# has fetched its policy again, 2.5 minutes after a wake (docker/sbx-releases#1030), and a job there would fail
WAKE_SECONDS = {System.LINUX_ARM64: 240}

log = logging.getLogger(__name__)


class Backend(Protocol):
    """Makes and deletes the VMs for one system."""

    system: System
    named: bool   # a VM's handle is the name boot is given, so it's known before the VM is there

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
        """Deletes the VM, or raises when it's still there. Safe to call twice, or for a VM that is already gone."""
        ...


# When this computer must stop taking jobs because GitHub won't send them to its Actions runner, and why; None: not
# while the runner is the newest
RunnerCheck = Callable[[], tuple[float, str] | None]
Spawn = Callable[[Callable[[], object]], None]
# Called before each repo of a pass over the repos, so a long pass (the first, with many repos) can show it's alive:
# the service writes its state. False ends the pass: the service is stopping.
Progress = Callable[[], bool]


def thread_spawn(work: Callable[[], object]) -> None:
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


def runner_prefix(host: str, ident: str) -> str:
    """The start of every runner name a computer makes: its host name, then its ID (_app.computer_id)."""
    return f"runshed-{host}-{ident}-"


def why_not_ready(backend: Backend) -> str | None:
    """What keeps a system's jobs from running here now, or None. A check that raises counts as a reason too: it
    mustn't end the pass, or keep the service from starting, which the other systems need."""
    try:
        return backend.ready()
    except Exception as e:  # noqa: BLE001 (whatever it is, it's this system's alone)
        return f"its check failed: {e}"


def _log_error(text: str, e: Exception) -> None:
    """Logs an error that ends one step, not the pass or the stop. One runshed doesn't raise on purpose gets its
    traceback too: its text alone may not say what broke."""
    log.error(f"{text}: {e}", exc_info=None if isinstance(e, RunshedError) else e)


class Fleet:
    def __init__(self, settings: Settings, github: GitHub, backends: Mapping[System, Backend], host: str,
                 *, ident: str, clock: Callable[[], float] = time.time, spawn: Spawn = thread_spawn,
                 runner_check: RunnerCheck | None = None, progress: Progress = lambda: True) -> None:
        self._settings = settings
        self._names = settings.names   # its labels and repo variables
        self._github = github
        self._backends = {s: b for s, b in backends.items() if s in settings.serve}
        self._all_backends = backends   # with those of systems not served any more, to delete the VMs they left
        # The VMs that couldn't be deleted, by system and handle, and when to try each again (_delete)
        self._left: dict[tuple[System, str], float] = {}
        self._host = host
        self._ident = ident   # this computer's ID (_app.computer_id): runner names carry it, so they never clash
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
        self._latest = clock()   # the time at the start of the last pass, or of the service (_set_back)
        self.stopping = False
        self.repos: tuple[str, ...] = ()       # the repos served now
        self._repos_next = 0.0                 # when to list them again
        self._warned: set[str] = set()
        self._failures: dict[System, int] = {}
        self.paused_until: dict[System, float] = {}   # no new VM for the system before then (_pause)
        self._paused_after: dict[System, str] = {}     # and after what, in words
        self.sleeping = False
        self._cut = False   # the computer fell asleep since the pass began: the pass ends, also when it's awake again
        self._beating = threading.Lock()   # held for each write of a heartbeat (_heartbeat)
        self.canceller = Canceller(settings, github, self._backends, once=self._once,
                                   why_waiting=self._why_waiting, now=clock())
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
        if now < self._latest:
            self._set_back(self._latest - now)
        self._latest = now
        with self._lock:
            self._cut = self.sleeping
            self.slots = [s for s in self.slots if s.phase != "done"]
        self.ready = {system: why_not_ready(backend) for system, backend in self._backends.items()}
        self._check_runner(now)
        if self.runner_stops is not None and now >= self.runner_stops[0]:
            self.ready = {system: self.runner_stops[1] for system in self.ready}
        for system, why in self.ready.items():
            if why:
                self._once(f"ready-{system}-{why}", logging.WARNING, f"{system} jobs can't run here: {why}")
        if self.stopping or self._cut:   # asleep: a dark wake, which ends again within seconds (asleep)
            return
        self._delete_left(now)
        self._list_repos(now)
        self._write_repo_settings()
        if now - self.last_heartbeat >= self._settings.heartbeat_seconds:
            self._heartbeat(now)
        wants: list[Want] = []
        for repo in self._each():
            try:
                jobs = self._github.active_jobs(repo)
                # The checks that drop runs (Canceller.drop) go here, before anything counts the queued jobs
                self.canceller.cancel_pointless(repo, jobs, now)
                self.canceller.cancel_expired(repo, jobs.queued, now)
                jobs = self.canceller.kept(repo, jobs)
                wants += self._fill(repo, jobs, now)
                self.canceller.move_stranded(repo, jobs.queued, now)
            except Exception as e:  # noqa: BLE001 (the other repos' jobs still get their VMs)
                _log_error(repo, e)
        if self._cut:
            return
        self._hand_out(wants, now)
        self.canceller.rerun_cancelled(now)
        self.canceller.forget_dropped(now)
        self._expire(now)
        self._keep_warm(now)

    def _each(self) -> Iterator[str]:
        """The served repos, for a pass that calls GitHub for each: the pass ends early when the computer falls asleep,
        or when progress says the service is stopping."""
        for repo in self.repos:
            if self._cut or not self._progress():
                return
            yield repo

    def _set_back(self, by: float) -> None:
        """The clock was set back, as on a computer that starts hours ahead until it has the network's time. Every
        stored time goes back with it: what waits for one would otherwise wait for hours more. The heartbeat is due at
        once, since the one on GitHub lies ahead too. A step back shorter than the time between two passes isn't
        seen, and makes a wait only that much longer."""
        log.info(f"the clock was set back about {by:.0f} s")
        self.last_heartbeat = 0.0
        self._repos_next -= by
        self._runner_next_check -= by
        with self._lock:   # the VMs' threads write these
            self.paused_until = {system: until - by for system, until in self.paused_until.items()}
            self._left = {key: at - by for key, at in self._left.items()}
        self._offline_since = {key: since - by for key, since in self._offline_since.items()}
        for slot in list(self.slots):
            slot.created -= by
            slot.assigned_at = None if slot.assigned_at is None else slot.assigned_at - by
            slot.busy_since = None if slot.busy_since is None else slot.busy_since - by
        self.canceller.set_back(by)

    def _check_runner(self, now: float) -> None:
        """GitHub stops sending jobs to a runner 63 days after a newer release; a job queued for one would wait. So
        from a little before then, every system here counts as not ready: no heartbeat, so with the fallback on, the
        pick job sends jobs to GitHub's runners, and jobs already queued are moved there. With it off, they wait."""
        if self._runner_check is None or now < self._runner_next_check:
            return
        try:
            self.runner_stops = self._runner_check()
        except Exception as e:  # noqa: BLE001 (a failed check mustn't end every pass)
            self._runner_next_check = now + RUNNER_CHECK_SECONDS[1]
            log.warning(f"couldn't check for a newer Actions runner: {e}")
            return
        self._runner_next_check = now + RUNNER_CHECK_SECONDS[0]
        if self.runner_stops is not None and now < self.runner_stops[0]:
            when, why = self.runner_stops
            self._once(f"runner-{why}", logging.WARNING,
                       f"from {time.strftime('%Y-%m-%d %H:%M', time.gmtime(when))} UTC this computer takes no jobs: "
                       f"{why}")

    def _once(self, key: str, level: int, text: str) -> None:
        """Logs text the first time it gets the key. level: one of logging's."""
        if key not in self._warned:
            self._warned.add(key)
            log.log(level, text)

    def _list_repos(self, now: float) -> None:
        """Every few minutes, the repos to serve: the private ones the App is installed on, narrowed by [github]
        repos when it's set. So installing the App on a repo, or removing it, needs no restart. A repo that leaves
        the list but can still be reached (it went public) gets its heartbeat turned off at once, so with the
        fallback on, the pick job sends its jobs to GitHub's runners."""
        if now < self._repos_next:
            return
        try:
            installed = self._github.installed_repos()
        except Exception as e:  # noqa: BLE001 (the last list still serves)
            self._repos_next = now + REPOS_RETRY_SECONDS
            log.error(f"can't list the Apps' repos ({e}): serving the last list")
            return
        self._repos_next = now + REPOS_SECONDS
        chosen = served(installed, self._settings.repos)
        for repo in chosen.public:
            self._once(f"public-{repo}", logging.WARNING,
                       f"{repo} is public: its jobs don't run here (anyone can open a pull request there)")
        for repo in chosen.missing:
            self._once(f"missing-{repo}", logging.WARNING,
                       f"{repo} is in [github] repos, but the App isn't installed on it")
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
                    except Exception as e:  # noqa: BLE001 (the new list still counts)
                        _log_error(f"{repo}: heartbeat", e)
            if repo not in chosen.repos:
                self._settings_written.discard(repo)
        self.repos = chosen.repos
        log.info(f"serving {', '.join(self.repos)}" if self.repos else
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
            except Exception as e:  # noqa: BLE001 (the pass goes on)
                self._once(f"settings-{repo}-{e}", logging.ERROR, f"{repo}: writing this computer's settings: {e}")
                continue
            self._settings_written.add(repo)

    def _systems_up(self) -> list[System]:
        """Systems that can run jobs now: ready, and not paused after a failure or a wake. A long pause stops the
        heartbeat, so with the fallback on, new jobs go to GitHub's runners meanwhile."""
        now = self._clock()
        return [s for s, why in self.ready.items() if why is None and self.paused_until.get(s, 0) <= now]

    def _pause(self, system: System, seconds: float, after: str) -> None:
        """No new VM for the system for that long. A pause that already lasts longer stays: a job that was running when
        the computer slept can fail just after it wakes. The caller holds the lock."""
        until = self._clock() + seconds
        if until > self.paused_until.get(system, 0):
            self.paused_until[system], self._paused_after[system] = until, after

    def _outcome(self, slot: Slot, failed: bool) -> None:
        with self._lock:
            if not failed:
                self._failures.pop(slot.system, None)
                return
            n = self._failures.get(slot.system, 0) + 1
            self._failures[slot.system] = n
            wait = min(BACKOFF_SECONDS[0] * 2 ** (n - 1), BACKOFF_SECONDS[1])
            self._pause(slot.system, wait, f"after {n} failed in a row")
        log.warning(f"{slot.system}: {n} failed in a row: no new VM for {wait} s")

    def _heartbeat(self, now: float, value: str | None = None) -> None:
        """Tells the pick workflow in each repo which systems run here now (value "0": none of them). For a system
        with an overflow limit, also how many of its jobs the last pass had no free VM for, across the repos: the same
        number to every repo, written before the heartbeat, so a fresh heartbeat never stands beside a count from
        before a stop. A heartbeat of "0" writes no count: the pick job doesn't read one beside it. It goes to every
        repo, while a pass's ends when the computer falls asleep or the service stops.

        asleep runs in another thread than the pass. The lock is held from the check to the end of a write, so none
        of the pass's lands after asleep's "0". asleep waits for one write at most, not for a round of them."""
        systems = list(self._backends) if value == "0" else self._systems_up()
        for repo in self.repos if value == "0" else self._each():
            for system in systems:
                with self._beating:
                    if value is None and self._cut:
                        return
                    try:
                        if value is None and self._settings.overflow_after(system) is not None:
                            self._github.set_variable(repo, self._names.waiting(system),
                                                      str(self._waiting.get(system, 0)))
                        self._github.set_variable(repo, self._names.seen(system), value or str(int(now)))
                    except Exception as e:  # noqa: BLE001 (neither the pass nor stop may end here)
                        _log_error(f"{repo}: heartbeat", e)
        with self._beating:
            if value == "0" or not self._cut:   # cut short, it isn't sent: woke makes the next one due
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
            jobs = self.canceller.kept(repo, self._github.active_jobs(repo))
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
            if self._cut:
                return
            if want.repo in failed:
                continue
            if not self._room(want.system):
                waiting[want.system] = waiting.get(want.system, 0) + 1
                self._once(f"full-{want.repo}-{want.system}-{int(now) // 300}", logging.INFO,
                           f"{want.repo}: a {want.system} job waits for a free VM "
                           f"({self._settings.max(want.system)} at once)")
                continue
            try:
                self._assign(want.repo, want.system, now)
            except Exception as e:  # noqa: BLE001 (the other repos' jobs still get their VMs)
                failed.add(want.repo)
                _log_error(want.repo, e)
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

    # ---- sleep (a Mac) ----

    def asleep(self) -> None:
        """The computer is about to sleep: its heartbeat goes to 0, so with the fallback on, the pick workflow sends
        new jobs to GitHub's runners until it wakes. A pass under way ends before its next repo, heartbeat, runner or
        VM (_cut). Until woke, a tick starts no VM and cancels no run: a sleeping
        Mac wakes for some seconds now and then (a dark wake) and doesn't say so, and this service runs then. It
        would count the time asleep as a job's wait (Canceller.cancel_expired), or start a job's VM just before the
        Mac sleeps again."""
        with self._lock:
            self.sleeping = self._cut = True
        log.info("going to sleep: heartbeat off")
        self._heartbeat(self._clock(), "0")

    def woke(self) -> None:
        with self._lock:   # before sleeping ends: a pass may run now, in another thread
            for system in self._backends:
                if system in WAKE_SECONDS:
                    self._pause(system, WAKE_SECONDS[system], "after this computer woke")
        self.sleeping = False
        self.canceller.serving_since = self._clock()   # jobs queued while it slept get their whole wait again
        self.last_heartbeat = 0.0   # the next tick sends it
        log.info("awake again")
        for system in self._backends:
            if system in WAKE_SECONDS:
                log.info(f"{system}: no new VM for {WAKE_SECONDS[system]} s after this computer woke")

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

    def _why_waiting(self, system: System, now: float) -> str:
        """Why a job of this system has no runner yet, for the log."""
        why = self.ready.get(system)
        if why:
            return f"while {system} jobs can't run here ({why})"
        if self.paused_until.get(system, 0) > now:
            return f"while no {system} VM is started {self._paused_after.get(system, '')}".rstrip()
        if not self._room(system):
            most = self._settings.max(system)
            return "with the VM busy" if most == 1 else f"with all {most} VMs busy"
        return "and no runner took it"

    def _assign(self, repo: str, system: System, now: float) -> None:
        warm = next((s for s in self.slots if s.system is system and s.repo is None and s.phase in ("booting", "warm")),
                    None)
        # The runner first: a slot made before it, when GitHub refuses one, would never start, yet pass for warm
        name = warm.name if warm else self._slot_name(system)
        # A JIT runner gets only the labels it's given: without self-hosted, runs-on: [self-hosted, ...] never matches
        jit = self._github.jit_runner(repo, name, ["self-hosted", self._names.label(system)])
        if self._cut:   # the computer fell asleep meanwhile
            self._github.delete_runner(repo, jit.runner_id)
            return
        slot = warm or self._new_slot(system, now, start=False, name=name)
        slot.repo, slot.runner_id, slot.assigned_at = repo, jit.runner_id, now
        slot.jit.put(jit.config)
        log.info(f"{repo}: {system} runner {slot.name} for a queued job")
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
                if self._cut or not self._room(system, for_warm=True):
                    break
                self._new_slot(system, now, start=True)

    def _expire(self, now: float) -> None:
        idle = self._settings.idle_minutes * 60
        limit = self._settings.job_timeout_minutes * 60
        for slot in list(self.slots):
            if slot.phase == "waiting" and slot.assigned_at is not None and now - slot.assigned_at > idle:
                log.info(f"{slot.name}: no job came for {self._settings.idle_minutes} minutes; deleting it")
                self.cancel(slot)
            elif slot.phase == "busy" and slot.busy_since is not None and now - slot.busy_since > limit:
                log.warning(f"{slot.name}: its job ran over {self._settings.job_timeout_minutes} minutes; "
                            "deleting it")
                self.cancel(slot)

    def cancel(self, slot: Slot) -> None:
        slot.cancelled.set()
        if slot.handle is not None:
            self._delete(slot.system, slot.handle, slot.name)

    def _handle(self, slot: Slot) -> str | None:
        """What the slot's VM is deleted by, already while it boots where that is known: a boot can take minutes, and
        one that fails can leave a VM."""
        return slot.handle or (slot.name if self._backends[slot.system].named else None)

    def _delete(self, system: System, handle: str, what: str) -> bool:
        """Deletes a VM and says whether that worked. One that can't be deleted is kept in _left, and so in the state
        file: _delete_left tries it again, and so does the next start. It doesn't keep its VM's place: one that never
        goes would stop its system for good. what: the VM, in words, for the log, which says only the first failure."""
        key = (system, handle)
        try:
            self._all_backends[system].destroy(handle)
        except Exception as e:  # noqa: BLE001 (the VM's place, or the other VMs, wait on it)
            with self._lock:
                again = key in self._left
                self._left[key] = self._clock() + LEFT_SECONDS
            if not again:
                _log_error(f"{what}: deleting its VM, which is tried again every {LEFT_SECONDS // 60} minutes and at "
                           "the next start", e)
            return False
        with self._lock:
            again = self._left.pop(key, None) is not None
        if again:
            log.info(f"{what}: its VM is deleted now")
        return True

    def _delete_left(self, now: float) -> None:
        """Tries again to delete the VMs that couldn't be, each in a thread of its own: one try can take minutes, which
        the pass doesn't wait for."""
        with self._lock:
            due = [key for key, at in self._left.items() if at <= now]
            for key in due:
                self._left[key] = now + LEFT_SECONDS
        for system, handle in due:
            self._spawn(partial(self._delete, system, handle, handle))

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
                    log.warning(f"{slot.name}: starting the runner failed ({slot.exit_code})")
                self._outcome(slot, slot.exit_code != 0)
        except Exception as e:  # noqa: BLE001 (a thread's last word: logged, and the VM still goes)
            slot.error = str(e)
            log.error(f"{slot.name}: {e}")
            if not slot.cancelled.is_set():
                self._outcome(slot, True)
        finally:
            handle = self._handle(slot)
            deleted = handle is None or self._delete(slot.system, handle, slot.name)
            if slot.repo is not None and slot.runner_id is not None:
                try:
                    self._github.delete_runner(slot.repo, slot.runner_id)
                except Exception as e:  # noqa: BLE001 (the VM's place is freed all the same)
                    deleted = False
                    _log_error(f"{slot.name}: removing its runner", e)
            if slot.repo is not None:
                took = int(self._clock() - slot.created)
                log.info(f"{slot.name}: done after {took} s" + ("; VM and runner deleted" if deleted else ""))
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
        """Deletes VMs a previous run left (a crash, a reboot, a delete that failed), also of a system that isn't
        served any more, and lists the repos to serve. Then remove_old_runners, which takes a GitHub call per repo."""
        for system, handles in old_handles.items():
            for handle in handles:
                self._delete(system, handle, f"{handle}, left from an earlier run")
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
                        log.info(f"{repo}: removed runner {runner.name}, left from an earlier run")
            except RunshedError as e:
                log.warning(f"{repo}: looking for runners left from an earlier run: {e}")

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
            left = "; the next start deletes its VM" if self._handle(slot) is not None else ""
            if slot.repo is not None and slot.runner_id is not None:
                try:
                    self._github.delete_runner(slot.repo, slot.runner_id)
                    log.warning(f"{slot.name}: still busy after {wait:g} s: its runner is removed{left}")
                except Exception as e:  # noqa: BLE001 (the other runners still go)
                    _log_error(f"{slot.name}: still busy after {wait:g} s; removing its runner", e)
            elif left:
                log.warning(f"{slot.name}: still busy after {wait:g} s{left}")

    def handles(self) -> dict[str, list[str]]:
        """Each system's VMs, for the state file: what to clean up after a crash. The live ones, those that boot where
        their handle is known, and those that couldn't be deleted."""
        found = [(s.system, self._handle(s)) for s in list(self.slots) if s.phase != "done"]
        with self._lock:   # after the slots: a VM that can't be deleted is in _left before its slot is done
            found += self._left
        out: dict[str, list[str]] = {}
        for system, handle in dict.fromkeys(found):
            if handle is not None:
                out.setdefault(system.value, []).append(handle)
        return out

    def view(self) -> dict[str, Any]:
        now = self._clock()
        ready = {s.value: why or (f"no new VM for {int(self.paused_until[s] - now)} s "
                                  f"{self._paused_after.get(s, '')}".rstrip() if self.paused_until.get(s, 0) > now
                                  else None)
                 for s, why in self.ready.items()}
        return {"slots": [s.view() for s in self.slots], "ready": ready,
                "last_heartbeat": self.last_heartbeat, "last_tick": self.last_tick}
