"""A machine updated from the last release to the runshed under test keeps serving: a job runs on it before the update
and after, each in a fresh VM on its own runner.

The machine runs the newest release on PyPI, set up and serving, and a job for each system passes on it. Then it's
stopped as runshed stop stops it, put on the runshed under test in the same home, set up again, as after an update of
the installed tool, and started: a job for each system passes on it again. Skipped while the last release has no test
names (0.4.0 and older), when the runshed under test is that release, and on a Mac when the two pin another Tart,
softnet or image: each setup would delete the other's from the folder the machines share, and a new softnet needs sudo.
LIVE_UPDATE_FROM updates from another runshed instead, named as --runshed names one: a release, a git ref or a wheel."""

from __future__ import annotations

import os
import time
from collections.abc import Sequence

from install import install, last_release, source
from machines import ARM64_LINUX, ARM64_LINUX_NEEDS, Machine, Results, Runshed, Skip, World, macos_pins

from scenarios import NAMES, Scenario

RUN_SECONDS = 600   # for a job on each system to pass: a Windows one takes 1 to 4 minutes


def jobs_pass(world: World, pc: Machine, systems: Sequence[str], results: Results, when: str) -> None:
    runs = {system: world.github.dispatch(system) for system in systems}
    deadline = time.monotonic() + RUN_SECONDS
    for system, run_id in runs.items():
        done = world.github.wait(run_id, timeout=max(10, deadline - time.monotonic()))
        jobs = world.github.jobs(run_id)
        results.check(f"{system}: {when}, a job passed on the machine's runner", done.get("conclusion") == "success"
                      and bool(jobs) and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      str(done.get("conclusion")))


def start() -> str:
    """The runshed the machine starts on: LIVE_UPDATE_FROM, or the newest release on PyPI."""
    return os.environ.get("LIVE_UPDATE_FROM") or last_release()


def skip(runshed: Runshed) -> str | None:
    last = start()
    release = source(last).release
    if release is not None and Runshed("", last, release).lacks(NAMES):
        return f"{last} has no test names to keep its machine apart from the installed service"
    if release is not None and runshed.release == release:
        return f"the runshed under test is {last}: there is nothing to update to"
    return None


def run(world: World, systems: Sequence[str], results: Results) -> None:
    last = start()
    old = install(last, world.folder)
    if ARM64_LINUX in systems and (why := old.lacks(ARM64_LINUX_NEEDS)):
        why = f"{ARM64_LINUX} {why}, which the machine starts on"
        if not (systems := [system for system in systems if system != ARM64_LINUX]):
            raise Skip(why)
        print(f"     not on {why}", flush=True)
    if "macos" in systems and macos_pins(old) != macos_pins(world.runshed):
        raise Skip(f"{last} pins another Tart, softnet or macOS image, which the machines share")
    pc = world.machine("pc1", systems)
    pc.use(old)
    pc.setup()
    pc.start()
    jobs_pass(world, pc, systems, results, f"on {last}")
    results.check(f"{last} stopped as runshed stop stops it", pc.stop())
    pc.use(world.runshed)
    pc.setup()
    pc.start()
    jobs_pass(world, pc, systems, results, f"updated to {world.runshed.about}")


SCENARIO = Scenario(run, skip=skip)
