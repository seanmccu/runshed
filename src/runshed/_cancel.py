"""The runs the service cancels on GitHub, for any system. One whose machine went quiet is cancelled only to run again,
on GitHub's runners (the stranded rescue). The others are cancelled for good: a newer push or a merge conflict made
them pointless, or a job of theirs waited too long. A run is handled by one side only. Fleet.tick calls this for each
repo; nothing here knows about VMs."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace

from ._errors import NoPermission, RunshedError
from ._github import ActiveJobs, GitHub, QueuedJob, Run
from ._settings import STALE_BEATS, STALE_DEFAULT, STRANDED_BEATS, Settings, System

# How long a cancelled run may take to finish: before it's re-run, or before a dropped one is forgotten
RERUN_WAIT_SECONDS = 600
# GitHub fails a job that waited this long for a runner: a moved run that can't be read for as long is forgotten
QUEUED_AT_MOST_SECONDS = 24 * 3600
# The start of the line the service logs, once, for an App that may not read pull requests (the live test looks for it)
NO_PULLS = "may not read pull requests"

Once = Callable[[str, int, str], None]   # (key, level, text): logs the text the first time it gets the key
WhyWaiting = Callable[[System, float], str]   # why a job of this system has no runner yet, at this time

log = logging.getLogger(__name__)


def one_line(text: str) -> str:
    """The text as one line of the log. A job's, a workflow's and a branch's name are what their author wrote: a line
    break in one would pass for a line of the service's own, and a terminal acts on control characters. Each such
    character becomes a space."""
    return "".join(c if c.isprintable() else " " for c in text)


class Canceller:
    def __init__(self, settings: Settings, github: GitHub, systems: Collection[System], *, once: Once,
                 why_waiting: WhyWaiting, now: float) -> None:
        self._settings = settings
        self._names = settings.names   # its labels and repo variables
        self._github = github
        self._systems = systems   # those this computer serves
        self._once = once
        self._why_waiting = why_waiting
        self.serving_since = now   # when this service started serving, or the computer last woke (cancel_expired)
        # (repo, run): when it was cancelled, to re-run, and its attempt then (another computer's re-run adds one)
        self._moving: dict[tuple[str, int], tuple[float, int]] = {}
        # (repo, run): when a run that was moved was last seen unfinished. It's moved once (move_stranded)
        self._moved: dict[tuple[str, int], float] = {}
        # (repo, run): when it was dropped, which is cancelled for good and never re-run (drop), and its attempt then
        self._dropped: dict[tuple[str, int], tuple[float, int]] = {}
        self._no_pulls: set[str] = set()   # accounts whose App may not read pull requests: no conflict check there

    def set_back(self, by: float) -> None:
        """The clock was set back: the stored times go back with it (Fleet._set_back)."""
        self.serving_since -= by
        self._moving = {key: (since - by, attempt) for key, (since, attempt) in self._moving.items()}
        self._moved = {key: since - by for key, since in self._moved.items()}
        self._dropped = {key: (since - by, attempt) for key, (since, attempt) in self._dropped.items()}

    # ---- jobs whose machine went quiet ----

    def move_stranded(self, repo: str, jobs: list[QueuedJob], now: float) -> None:
        """A job can't be moved once it's queued: one queued for a machine that went quiet (off, asleep, crashed)
        would wait for it. When such a job has waited STRANDED_BEATS of its system's heartbeats (5 minutes by
        default: from the system's stale limit in the repo, as the other machine may beat at another pace) and the
        heartbeat is as old, its run
        is cancelled, then re-run: the pick job then sends it to GitHub's runner. Any machine's service does this,
        for any system, so the PC moves the Mac's jobs and the Mac the PC's. Not for a system whose fallback is off
        in the repo (RUNSHED_<SYSTEM>_FALLBACK false): its jobs wait for its machine, and a re-run would too.

        A run is moved once. One whose new attempt waits for a quiet machine again most likely has a job with
        runshed's plain label, which no pick job sends elsewhere: moving it again would start all of it over every few
        minutes, without end. It's left to wait, and the log says why, once. A run that can't be read or cancelled
        keeps no other from being moved: it's logged, and tried again on the next tick."""
        beats: dict[System, float | None] = {}
        waits: dict[System, bool] = {}
        limits: dict[System, float] = {}
        runs: set[int] = set()
        for job in jobs:
            if not job.queued_at or "self-hosted" not in job.labels:
                continue
            system = next((s for s in System if self._names.label(s) in job.labels), None)
            if system is None or (repo, job.run_id) in self._moving:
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
            if (repo, run_id) in self._moved:
                self._once(f"left-{repo}-{run_id}", logging.WARNING,
                           f"{repo}: run {run_id} was run again once, and a job of it waits for a machine that went "
                           "quiet again: left to wait. A job goes to GitHub's runners only when its runs-on comes "
                           f"from the pick job: runshed repo add {repo} prints what to change")
                continue
            try:
                _, attempt = self._github.run_state(repo, run_id)
                self._github.cancel_run(repo, run_id)
            except RunshedError as e:
                self._once(f"move-{repo}-{run_id}-{e}", logging.ERROR,
                           f"{repo}: cancelling run {run_id}, to run it again: {e}")
                continue
            self._moving[(repo, run_id)] = (now, attempt)
            log.warning(f"{repo}: run {run_id} has a job waiting for a machine that went quiet: cancelled, "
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

    def rerun_cancelled(self, now: float) -> None:
        """Re-runs each run move_stranded cancelled, once it has finished. Another computer may have moved the same
        run: once its attempt has gone up, that one re-ran it, and there's nothing left to do."""
        self._forget_moved(now)
        for (repo, run_id), (since, attempt) in list(self._moving.items()):
            try:
                status, now_attempt = self._github.run_state(repo, run_id)
                if now_attempt > attempt:
                    self._rerun_by_another(repo, run_id, now)
                elif status == "completed":
                    try:
                        self._github.rerun(repo, run_id)
                    except RunshedError:
                        if self._github.run_state(repo, run_id)[1] <= attempt:
                            raise
                        self._rerun_by_another(repo, run_id, now)
                        continue
                    del self._moving[(repo, run_id)]
                    self._moved[(repo, run_id)] = now
                    log.info(f"{repo}: run {run_id} runs again, on GitHub's runners for the quiet machine")
                elif now - since > RERUN_WAIT_SECONDS:
                    del self._moving[(repo, run_id)]
                    log.error(f"{repo}: run {run_id} was cancelled but didn't finish within "
                              f"{RERUN_WAIT_SECONDS // 60} minutes: re-run it by hand")
            except RunshedError as e:
                log.error(f"{repo}: re-running run {run_id}: {e}")

    def _rerun_by_another(self, repo: str, run_id: int, now: float) -> None:
        del self._moving[(repo, run_id)]
        self._moved[(repo, run_id)] = now
        log.info(f"{repo}: run {run_id} runs again: another computer re-ran it")

    def _forget_moved(self, now: float) -> None:
        """Forgets each moved run once it's gone, or has been finished for RERUN_WAIT_SECONDS. Not as soon as it has
        finished: another computer may have cancelled it to move it too, and forgetting it then would let the two
        move it in turns, without end. One that can't be read is kept until its jobs can't be waiting any more."""
        for (repo, run_id), unfinished in list(self._moved.items()):
            limit = RERUN_WAIT_SECONDS
            try:
                status, _ = self._github.run_state(repo, run_id, missing_ok=True)
            except RunshedError as e:
                status, limit = "unknown", QUEUED_AT_MOST_SECONDS
                self._once(f"moved-{repo}-{run_id}", logging.ERROR, f"{repo}: checking moved run {run_id}: {e}")
            if status == "" or (status in ("completed", "unknown") and now - unfinished > limit):
                del self._moved[(repo, run_id)]
            elif status not in ("completed", "unknown"):
                self._moved[(repo, run_id)] = now

    # ---- runs a newer push or a merge conflict made pointless ----

    def cancel_pointless(self, repo: str, jobs: ActiveJobs, now: float) -> None:
        """Cancels for good (drop) each run that waits for one of this service's runners and whose result nobody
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
                    or key in self._dropped or key in self._moving):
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
                self._once(f"pulls-{owner}", logging.WARNING,
                           f"{repo}: its App {NO_PULLS}, so a queued run of a pull request with a merge conflict "
                           "isn't cancelled: set Pull requests to Read-only in the App's settings, accept the new "
                           "permission on its installation, then runshed restart (or set [service] "
                           f"cancel_conflicted_runs = false). {e}")
            except RunshedError as e:
                self._once(f"pulls-{repo}-{run.run_id}-{e}", logging.ERROR,
                           f"{repo}: looking for a merge conflict for run {run.run_id}: {e}")

    def _drop_pointless(self, repo: str, run: Run, what: str, why: str, now: float) -> bool:
        """Drops a pointless run, and says which and why. Returns whether it's dropped."""
        text = f"{repo}: run {run.run_id} ({run.workflow or 'a workflow'}, {what}) cancelled before it started: {why}"
        return self.drop(repo, run.run_id, text, now)

    # ---- runs cancelled for good ----

    def drop(self, repo: str, run_id: int, text: str, now: float) -> bool:
        """Cancels a queued run for good, and logs text once, as a warning: the run isn't re-run, and no VM is started
        for it. Until the run has finished, the next ticks neither cancel nor log it again, though GitHub still lists
        its jobs as queued while it cancels. Returns whether the run is dropped: never one the stranded rescue is
        moving (move_stranded), which runs again on GitHub's runners. Another computer may have cancelled the run
        first: cancel_run takes that as done. A cancel that fails is logged once and tried again on the next tick:
        until then the run counts as any other, and the repo's jobs get their VMs."""
        key = (repo, run_id)
        if key in self._moving:
            return False
        if key not in self._dropped:
            try:
                _, attempt = self._github.run_state(repo, run_id)
                self._github.cancel_run(repo, run_id)
            except RunshedError as e:
                self._once(f"cancel-{repo}-{run_id}-{e}", logging.ERROR, f"{repo}: cancelling run {run_id}: {e}")
                return False
            self._dropped[key] = (now, attempt)
            log.warning(one_line(text))
        return True

    def kept(self, repo: str, jobs: ActiveJobs) -> ActiveJobs:
        """The repo's jobs without those of a dropped run: nothing starts a runner for one, or moves it."""
        if not any(dropped == repo for dropped, _ in self._dropped):
            return jobs
        return replace(jobs, queued=[j for j in jobs.queued if (repo, j.run_id) not in self._dropped])

    def forget_dropped(self, now: float) -> None:
        """Forgets each dropped run once it has finished or is gone, or after RERUN_WAIT_SECONDS: one that still has
        queued jobs then is dropped again by whatever dropped it. And once its attempt has gone up: it finished, and
        someone ran it again before this looked, so its jobs get their VMs."""
        for (repo, run_id), (since, attempt) in list(self._dropped.items()):
            now_attempt = attempt
            try:
                status, now_attempt = self._github.run_state(repo, run_id, missing_ok=True)
            except RunshedError as e:
                status = "unknown"
                self._once(f"dropped-{repo}-{run_id}", logging.ERROR, f"{repo}: checking cancelled run {run_id}: {e}")
            if status in ("completed", "") or now_attempt > attempt or now - since > RERUN_WAIT_SECONDS:
                del self._dropped[(repo, run_id)]

    def cancel_expired(self, repo: str, jobs: list[QueuedJob], now: float) -> None:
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
            system = next((s for s in self._systems if self._names.label(s) in job.labels), None)
            if system is None or self._settings.fallback(system):
                continue
            if now - max(job.queued_at, self.serving_since) <= limit:
                continue
            self.drop(repo, job.run_id,
                       f'{repo}: run {job.run_id}: job "{job.name}" waited {int(now - job.queued_at) // 60} minutes '
                       f"for a {self._names.label(system)} runner, {self._why_waiting(system, now)}: cancelled "
                       f"(queue_timeout_minutes is {self._settings.queue_timeout_minutes})", now)
