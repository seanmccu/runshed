"""Two machines serving one system share its jobs: each job gets one VM, on one of them, and neither machine leaves
the other's job waiting.

Each machine runs one VM at a time ([<system>] max = 1), and a run with two jobs starts: both pass, on two runners,
one of each machine's. Not on Windows: Windows Sandbox runs one sandbox for the whole computer, so two machines on
one computer can't share Windows jobs."""

from __future__ import annotations

from collections.abc import Sequence

from machines import Results, Skip, World

from scenarios import Scenario


def run(world: World, systems: Sequence[str], results: Results) -> None:
    shared = [s for s in systems if s != "windows"]
    if not shared:
        raise Skip("Windows Sandbox runs one sandbox per computer, so two machines on one can't share Windows jobs")
    if "windows" in systems:
        print("     not on windows: Windows Sandbox runs one sandbox per computer", flush=True)
    pc1 = world.machine("pc1", shared, most=1)
    pc2 = world.machine("pc2", shared, most=1)
    pc1.setup()
    pc2.setup()
    pc1.start()
    pc2.start()
    for system in shared:
        run_id = world.github.dispatch(system, count=2)
        done = world.github.wait(run_id)
        runners = [str(j.get("runner_name") or "") for j in world.github.jobs(run_id)]
        results.check(f"{system}: both jobs passed, each in a VM of its own", done.get("conclusion") == "success"
                      and len(runners) == 2 and len(set(runners)) == 2,
                      f"{done.get('conclusion')}, {len(set(runners))} runners for {len(runners)} jobs")
        started = pc1.runners_started(system) + pc2.runners_started(system)
        results.check(f"{system}: the two machines started two VMs between them, one for each job",
                      len(started) == 2, f"they started {len(started)}: pc1 {len(pc1.runners_started(system))}, "
                      f"pc2 {len(pc2.runners_started(system))}")
        results.check(f"{system}: one job on each machine", sorted(
            (pc1.owns(r), pc2.owns(r)) for r in runners) == [(False, True), (True, False)],
                      f"pc1 ran {sum(pc1.owns(r) for r in runners)}, pc2 {sum(pc2.owns(r) for r in runners)}")


SCENARIO = Scenario(run)
