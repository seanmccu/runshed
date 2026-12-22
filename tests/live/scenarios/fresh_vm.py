"""A job runs in a fresh VM on the machine's own runner, and the VM and the runner are gone afterwards.

One machine serves each system. A job for each system runs, finds no trace of an earlier job in its VM, and passes;
then the machine has no VM left for it, and the repo has no runner of the machine's."""

from __future__ import annotations

import time
from collections.abc import Sequence

from machines import Results, World

from scenarios import Scenario

GONE_SECONDS = 180   # after a job, its VM is deleted and its runner removed within a few polls


def run(world: World, systems: Sequence[str], results: Results) -> None:
    pc = world.machine("pc1", systems)
    pc.setup()
    pc.start()
    runs = {system: world.github.dispatch(system) for system in systems}
    for system, run_id in runs.items():
        done = world.github.wait(run_id)
        jobs = world.github.jobs(run_id)
        results.check(f"{system}: the job passed in a fresh VM", done.get("conclusion") == "success",
                      f"the run is {done.get('status')}, {done.get('conclusion')}")
        results.check(f"{system}: it ran on the machine's own runner",
                      bool(jobs) and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      "a runner that isn't this machine's ran it")
    deadline = time.monotonic() + GONE_SECONDS
    while time.monotonic() < deadline:
        live = pc.vms()
        mine = [r for r in world.github.runners() if pc.owns(r)]
        if not live and not mine:
            break
        time.sleep(5)
    results.check("the machine deleted each job's VM", not live, f"{len(live)} still there")
    results.check("the machine removed each job's runner from the repo", not mine, f"{len(mine)} still there")


SCENARIO = Scenario(run)
