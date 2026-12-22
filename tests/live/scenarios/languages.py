"""Each language a job sets up as on GitHub's runners does so on the machine's runner, as runshed test --workflow runs
the languages workflow: Python, Node.js, Go, Java, .NET and Rust.

examples/runshed-languages.yml goes into the run's repo with the test's labels, and runs once for each system, with
a job per language. Linux jobs reach each language's sites only because the machine's [service] languages lists
them. Not checked: Python on Windows, whose setup-python needs an administrator (#139), and Rust on
macOS, whose base VM has no rustup (docs/languages.md)."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence

from machines import Results, World

from scenarios import Scenario, example_workflow

WORKFLOW = "runshed-languages.yml"
LANGUAGES = ("python", "node", "go", "java", "dotnet", "rust")
KNOWN = {"windows": ("python",), "macos": ("rust",)}   # what a job there can't set up yet: the docstring


def run(world: World, systems: Sequence[str], results: Results) -> None:
    world.github.put(f".github/workflows/{WORKFLOW}", example_workflow(WORKFLOW))
    pc = world.machine("pc1", systems)
    pc.setup()
    pc.start()
    runs: dict[str, tuple[int, list[str]]] = {}
    for system in systems:   # all at once: each system's VMs are its own
        wanted = [name for name in LANGUAGES if name not in KNOWN.get(system, ())]
        if left := KNOWN.get(system):
            print(f"     {system}: not checked: {', '.join(left)} (a known limitation, docs/languages.md)", flush=True)
        runs[system] = (world.github.start(WORKFLOW, {"system": system, "runner": "runshed",
                                                      "languages": json.dumps(wanted)}), wanted)
    deadline = time.monotonic() + 3600
    for system, (run_id, wanted) in runs.items():
        world.github.wait(run_id, timeout=max(10, deadline - time.monotonic()))
        jobs = {str(j.get("name")): j for j in world.github.jobs(run_id)}
        for name in wanted:
            job = jobs.get(name, {})
            results.check(f"{system}: {name} set up and built on the machine's runner",
                          job.get("conclusion") == "success" and pc.owns(str(job.get("runner_name") or "")),
                          f"{job.get('conclusion', 'no job')}"
                          f"{'' if pc.owns(str(job.get('runner_name') or '')) else ', not on its runner'}")


SCENARIO = Scenario(run)
