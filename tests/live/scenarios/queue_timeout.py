"""A job that waits for a busy machine longer than [service] queue_timeout_minutes has its run cancelled, and only it.

One machine serves each system with one VM at a time and a limit of 2 minutes. A first run's job keeps the VM for
longer than that. A second run's job waits behind it: once it has waited 2 minutes the machine cancels its run, never
re-runs it or starts a VM for it, and says in its log that the VM was busy. The first run passes, and so does a run
started afterwards, when the VM is free."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from machines import Results, Stop, World

from scenarios import Scenario

LIMIT = 2             # the machine's queue_timeout_minutes
HOLD = 200            # how long the first job keeps the VM, in seconds: well past the limit of the job behind it
START_SECONDS = 300   # for a job to start: a Windows one takes 1 to 4 minutes
SLACK = 90            # past the limit, for the service to see it (it looks every 5 s) and GitHub to end the run


def waited(run: dict[str, Any]) -> float:
    """Seconds from when the run was made to when it last changed: for a cancelled run, how long it waited."""
    made, changed = (datetime.fromisoformat(str(run.get(key))) for key in ("created_at", "updated_at"))
    return (changed - made).total_seconds()


def run(world: World, systems: Sequence[str], results: Results) -> None:
    pc = world.machine("pc1", systems, most=1, service={"queue_timeout_minutes": LIMIT})
    pc.setup()
    pc.start()
    first = {system: world.github.dispatch(system, seconds=HOLD) for system in systems}
    deadline = time.monotonic() + START_SECONDS
    for system, run_id in first.items():   # the VM is the first job's before the second is queued
        while not any(j.get("status") == "in_progress" for j in world.github.jobs(run_id)):
            if time.monotonic() > deadline:
                raise Stop(f"{system}: the first job didn't start within {START_SECONDS} s")
            time.sleep(5)
    second = {system: world.github.dispatch(system) for system in systems}
    queued = time.monotonic()
    for system, run_id in second.items():
        done = world.github.wait(run_id, timeout=max(10, queued + LIMIT * 60 + SLACK - time.monotonic()))
        took = waited(done) if done.get("status") == "completed" else 0
        results.check(f"{system}: the run whose job waited {LIMIT} minutes behind a busy VM was cancelled, not sooner",
                      done.get("conclusion") == "cancelled" and took >= LIMIT * 60,
                      f"the run is {done.get('status')}, {done.get('conclusion')}, after {took:.0f} s")
        said = re.search(rf"run {run_id}: job .* waited \d+ minutes for a \S+-{system} runner, with the VM busy: "
                         r"cancelled", pc.log())
        results.check(f"{system}: the machine's log says which job waited, and that the VM was busy", said is not None)
    for system, run_id in first.items():
        done = world.github.wait(run_id, timeout=HOLD + START_SECONDS)
        results.check(f"{system}: the job that had the VM passed", done.get("conclusion") == "success",
                      f"the run is {done.get('status')}, {done.get('conclusion')}")
    after = {system: world.github.dispatch(system) for system in systems}
    for system, run_id in after.items():
        done = world.github.wait(run_id, timeout=START_SECONDS)
        jobs = world.github.jobs(run_id)
        results.check(f"{system}: a job queued once the VM is free runs as usual",
                      done.get("conclusion") == "success" and bool(jobs)
                      and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      f"the run is {done.get('status')}, {done.get('conclusion')}")
        left = world.github.run(second[system])
        ran = [j for j in world.github.jobs(second[system]) if j.get("runner_name")]
        results.check(f"{system}: the cancelled run stayed cancelled: not re-run, and no runner took its job",
                      left.get("conclusion") == "cancelled" and left.get("run_attempt") == 1 and not ran,
                      f"{left.get('conclusion')}, attempt {left.get('run_attempt')}, {len(ran)} jobs on a runner")


SCENARIO = Scenario(run)
