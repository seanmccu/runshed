"""Two jobs get two VMs: no VM is ever used for a second job.

One machine serves each system, and a run with two jobs starts for each. Each job fails if it finds the marker an
earlier job leaves in its VM's home folder. Both pass, on two different runners of the machine's. On Windows they run
one after the other (Windows Sandbox runs one at a time); elsewhere they may run side by side."""

from __future__ import annotations

from collections.abc import Sequence

from machines import Results, World

from scenarios import Scenario


def run(world: World, systems: Sequence[str], results: Results) -> None:
    pc = world.machine("pc1", systems)
    pc.setup()
    pc.start()
    runs = {system: world.github.dispatch(system, count=2) for system in systems}
    for system, run_id in runs.items():
        done = world.github.wait(run_id)
        jobs = world.github.jobs(run_id)
        runners = [str(j.get("runner_name") or "") for j in jobs]
        results.check(f"{system}: both jobs passed, each in a VM no job had used",
                      done.get("conclusion") == "success" and len(jobs) == 2,
                      f"the run is {done.get('conclusion')}, with {len(jobs)} jobs")
        results.check(f"{system}: each ran on a runner of its own, both the machine's",
                      len(set(runners)) == 2 and all(pc.owns(r) for r in runners),
                      f"{len(set(runners))} runners, {sum(pc.owns(r) for r in runners)} of them the machine's")


SCENARIO = Scenario(run)
