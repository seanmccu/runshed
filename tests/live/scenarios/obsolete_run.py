"""A queued run that a newer push replaced is cancelled before it gets a VM, and the newest push's run passes.

One machine serves one system, one VM at a time. A new pull request's run keeps that VM busy while two more pushes to
the pull request queue a run each: the service cancels the middle one, which never gets a runner, and the last one
passes once the VM is free. The middle one is then run again by hand, while the last one still waits: the service
leaves it alone, and it passes too. The same for pushes to a branch with no pull request: only the newest push's run
gets a VM. The pull request's first run, whose job had started, runs to its end. On one system only, Linux where the
computer serves it: the check doesn't depend on which system the jobs are for."""

from __future__ import annotations

from collections.abc import Sequence

from github import PULL_BRANCHES, PUSH_BRANCHES, pushed_text, pushed_workflow, tag
from machines import Results, Stop, World

from scenarios import Scenario

HOLD = 120            # how long the pull request's first run keeps the VM, so that later pushes queue behind it
START_SECONDS = 600   # for that run's job to start: a Windows VM takes 1 to 4 minutes
CANCEL_SECONDS = 90   # a replaced run is cancelled within a few polls of the push that replaced it
RUN_SECONDS = 1200    # for the runs that are left to get the VM, one after the other, and pass


def run(world: World, systems: Sequence[str], results: Results) -> None:
    system = "linux" if "linux" in systems else systems[0]
    repo = world.github
    repo.put(f".github/workflows/{pushed_workflow(system)}", pushed_text(system, HOLD))
    pc = world.machine("pc1", [system], most=1)
    pc.setup()
    pc.start()
    pull, branch = PULL_BRANCHES + tag(), PUSH_BRANCHES + tag()
    repo.branch_from(pull)
    commit = repo.commit(pull, "pushed.txt", "1\n")
    repo.pull_request(pull)
    first = repo.pushed(pull, commit, "pull_request")
    if not repo.running(first, START_SECONDS):
        raise Stop(f"{system}: the pull request's first run didn't start on a runner within {START_SECONDS} s")
    middle = repo.pushed(pull, repo.commit(pull, "pushed.txt", "2\n"), "pull_request")
    last = repo.pushed(pull, repo.commit(pull, "pushed.txt", "3\n"), "pull_request")
    repo.branch_from(branch)   # a push itself, when GitHub starts a run for a new branch
    repo.commit(branch, "pushed.txt", "1\n")
    repo.commit(branch, "pushed.txt", "2\n")
    newest = repo.pushed(branch, repo.commit(branch, "pushed.txt", "3\n"), "push")

    def never_ran(run_id: int) -> tuple[bool, str]:
        done = repo.wait(run_id, timeout=CANCEL_SECONDS)
        ran = [str(j.get("runner_name")) for j in repo.jobs(run_id) if j.get("runner_name")]
        return done.get("conclusion") == "cancelled" and not ran, (
            f"run {run_id} is {done.get('status')}, {done.get('conclusion')}{', and got a runner' if ran else ''}")

    ok, why = never_ran(middle)
    results.check(f"{system}: the pull request's middle push was cancelled before it got a runner", ok, why)
    said = f"run {middle} (pushed, {pull}) cancelled before it started: run {last} is newer"
    results.check("the service's log says which run replaced it", said in pc.log(), f"no line with: {said}")
    if ok:   # only a finished run can be run again
        repo.rerun(middle)
        waits = repo.run(last).get("status") != "completed"
        results.check(f"{system}: the middle push's run was run again while the newer one still waited", waits,
                      f"run {last} had finished: this shows nothing")
    older = [int(each["id"]) for each in repo.runs(branch) if int(each["id"]) != newest]
    checked = [never_ran(run_id) for run_id in older]
    results.check(f"{system}: each older push to a branch was cancelled before it got a runner",
                  len(older) >= 2 and all(ok for ok, _ in checked),
                  "; ".join(why for ok, why in checked if not ok) or f"{len(older)} older runs, not 2 or more")
    for what, run_id in (("the pull request's last push", last), ("the branch's newest push", newest),
                         ("the pull request's first run, which had started,", first),
                         ("the middle push's run, run again by hand,", middle)):
        done = repo.wait(run_id, timeout=RUN_SECONDS)
        jobs = repo.jobs(run_id)
        results.check(f"{system}: {what} passed on the machine's runner",
                      done.get("conclusion") == "success" and bool(jobs)
                      and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      f"run {run_id} is {done.get('status')}, {done.get('conclusion')}")
    started = pc.runners_started(system)
    results.check(f"{system}: the machine started a VM only for the four runs that were left", len(started) == 4,
                  f"it started {len(started)}")


SCENARIO = Scenario(run)
