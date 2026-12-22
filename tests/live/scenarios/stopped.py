"""A job queued while the machine's service is stopped waits for it, and runs on it once the service starts.

The machine serves, then stops as runshed stop stops it (heartbeat off). A job for each system is queued and stays
queued while it's stopped; once serve starts again, each job runs on the machine's runner and passes, in its first
attempt."""

from __future__ import annotations

import time
from collections.abc import Sequence

from machines import Results, World

from scenarios import Scenario

WAIT_SECONDS = 20   # 4 polls: long enough for a service that wrongly took the job to have done it
RUN_SECONDS = 300   # for the jobs to start and pass once the service is back: a Windows one takes 1 to 4 minutes


def run(world: World, systems: Sequence[str], results: Results) -> None:
    pc = world.machine("pc1", systems)
    pc.setup()
    pc.start()
    results.check("serve stopped as runshed stop stops it", pc.stop())
    runs = {system: world.github.dispatch(system) for system in systems}
    time.sleep(WAIT_SECONDS)
    for system, run_id in runs.items():
        state = world.github.run(run_id)
        results.check(f"{system}: the job waits while the service is stopped", state.get("status") == "queued",
                      f"the run is {state.get('status')}, {state.get('conclusion')}")
    pc.start()
    deadline = time.monotonic() + RUN_SECONDS
    for system, run_id in runs.items():
        done = world.github.wait(run_id, timeout=max(10, deadline - time.monotonic()))
        jobs = world.github.jobs(run_id)
        results.check(f"{system}: once it started, the job passed on the machine's runner, in its first attempt",
                      done.get("conclusion") == "success" and done.get("run_attempt") == 1
                      and bool(jobs) and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      f"{done.get('conclusion')}, attempt {done.get('run_attempt')}")


SCENARIO = Scenario(run)
