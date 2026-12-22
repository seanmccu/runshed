"""The probe workflow passes in a job on the machine's runner, as runshed test --workflow runs it: the job can't reach
the home network, the tailnet or the computer, and has no administrator's rights or secrets.

examples/runshed-probe.yml goes into the run's repo with the test's labels, and runs once for each system."""

from __future__ import annotations

import time
from collections.abc import Sequence

from machines import Results, World

from scenarios import Scenario, example_workflow

WORKFLOW = "runshed-probe.yml"


def run(world: World, systems: Sequence[str], results: Results) -> None:
    world.github.put(f".github/workflows/{WORKFLOW}", example_workflow(WORKFLOW))
    pc = world.machine("pc1", systems)
    pc.setup()
    pc.start()
    runs = {system: world.github.start(WORKFLOW, {"system": system}) for system in systems}   # all at once
    deadline = time.monotonic() + 1200
    for system, run_id in runs.items():
        done = world.github.wait(run_id, timeout=max(10, deadline - time.monotonic()))
        job = next((j for j in world.github.jobs(run_id) if j.get("name") == system), {})
        failed = [str(s.get("name")) for s in job.get("steps") or [] if s.get("conclusion") == "failure"]
        results.check(f"{system}: the probe passed", job.get("conclusion") == "success",
                      f"{done.get('conclusion')}; failed: {', '.join(failed) or 'none'}")
        results.check(f"{system}: on the machine's own runner", pc.owns(str(job.get("runner_name") or "")),
                      "another runner ran it")


SCENARIO = Scenario(run)
