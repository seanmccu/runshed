"""A queued run of a pull request that gets a merge conflict is cancelled before it gets a VM.

One machine serves one system, one VM at a time, and a job keeps that VM busy. A pull request is opened, so its run
queues behind the job; then a change that conflicts with it lands on its base branch. The service reads the pull
request, finds the conflict and cancels the run, which never gets a runner, and its log says why. The run is then run
again by hand, with the conflict still there: the service leaves it alone, and it passes. So does the job that kept
the VM busy. On one system only, Linux where the computer serves it.

A SKIP when the App the test uses, the installed service's, has no Pull requests: Read-only permission: the service
then skips this check, and says so in its log."""

from __future__ import annotations

import time
from collections.abc import Sequence

from github import BASE_BRANCHES, PULL_BRANCHES, pushed_text, pushed_workflow, tag
from machines import Results, Skip, Stop, World

from scenarios import Scenario

HOLD = 150             # how long a job keeps the VM busy, so that the pull request's run queues behind it
START_SECONDS = 600    # for that job to start: a Windows VM takes 1 to 4 minutes
CANCEL_SECONDS = 120   # GitHub works out the conflict within some seconds of the push, and the service polls
RUN_SECONDS = 600      # for the run that was run again to get the VM and pass
# What the service logs, once, when its App may not read pull requests (_cancel.NO_PULLS)
NO_PULLS = "may not read pull requests"
NO_PERMISSION = ("the App the test uses has no Pull requests: Read-only permission, which this check needs: add it "
                 "in the App's settings and accept it on its installation (docs/setup.md, A permission a newer "
                 "runshed asks for)")


def run(world: World, systems: Sequence[str], results: Results) -> None:
    system = "linux" if "linux" in systems else systems[0]
    repo = world.github
    repo.put(f".github/workflows/{pushed_workflow(system)}", pushed_text(system, 0))   # its run needs no wait
    pc = world.machine("pc1", [system], most=1)
    pc.setup()
    pc.start()
    base, pull = BASE_BRANCHES + tag(), PULL_BRANCHES + tag()
    repo.branch_from(base)
    repo.branch_from(pull, base)
    holder = repo.dispatch(system, seconds=HOLD)
    if not repo.running(holder, START_SECONDS):
        raise Stop(f"{system}: the job that keeps the VM busy didn't start on a runner within {START_SECONDS} s")
    commit = repo.commit(pull, "conflict.txt", "the pull request's line\n")
    number = repo.pull_request(pull, base)
    queued = repo.pushed(pull, commit, "pull_request")
    repo.commit(base, "conflict.txt", "the base branch's line\n")   # the same new file, with other text
    deadline = time.monotonic() + CANCEL_SECONDS
    while True:
        if NO_PULLS in pc.log():
            for line in pc.log().splitlines():
                if NO_PULLS in line:
                    print(f"     the service said: {line}", flush=True)   # with GitHub's own answer
            raise Skip(NO_PERMISSION)
        done = repo.run(queued)
        if done.get("status") == "completed" or time.monotonic() > deadline:
            break
        time.sleep(5)
    ran = [str(j.get("runner_name")) for j in repo.jobs(queued) if j.get("runner_name")]
    results.check(f"{system}: the run of the pull request with a merge conflict was cancelled before it got a runner",
                  done.get("conclusion") == "cancelled" and not ran,
                  f"run {queued} is {done.get('status')}, {done.get('conclusion')}"
                  f"{', and got a runner' if ran else ''}")
    said = f"run {queued} (pushed, PR #{number}) cancelled before it started: the PR has a merge conflict"
    results.check("the service's log says it was the conflict", said in pc.log(), f"no line with: {said}")
    again = done.get("conclusion") == "cancelled"   # only a finished run can be run again
    if again:
        repo.rerun(queued)
    kept = repo.wait(holder, timeout=HOLD + 300)
    results.check(f"{system}: the job that kept the VM busy passed", kept.get("conclusion") == "success",
                  f"run {holder} is {kept.get('status')}, {kept.get('conclusion')}")
    if again:
        done = repo.wait(queued, timeout=RUN_SECONDS)
        jobs = repo.jobs(queued)
        results.check(f"{system}: the cancelled run, run again by hand, passed on the machine's runner",
                      done.get("conclusion") == "success" and bool(jobs)
                      and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      f"run {queued} is {done.get('status')}, {done.get('conclusion')}, attempt "
                      f"{done.get('run_attempt')}")
    started = pc.runners_started(system)
    results.check(f"{system}: the machine started a VM for each of those two only", len(started) == 2,
                  f"it started {len(started)}")


SCENARIO = Scenario(run)
