"""A machine that is too far behind sends new jobs to GitHub's runners through the pick job, and gets them again once
it has caught up.

One machine serves one system, with its fallback on, one VM at a time and overflow_after = 1. Four jobs that each
keep their VM busy are queued for it, so more than one waits for a free VM: the machine writes that count to the repo
beside its heartbeat. A workflow started then, whose pick job is this checkout's pick.yml, runs its job on GitHub's
runner. The jobs that were queued all run on the machine. Once the count is back to 0, the same workflow runs its job
on the machine.

On Linux when the run has it, else on the run's first system: one system shows it, and each run of the workflow costs
paid minutes. About 3 minutes of GitHub's ubuntu-slim runner in all: the two pick jobs, and the one job that overflows.
With the count broken, it stops before any of them."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from github import variable
from machines import Results, World

from scenarios import PICK_CALLER, Scenario, picked_job, put_pick

LIMIT = 1             # the machine's overflow_after
JOBS = 4              # one gets the VM and three wait: over the limit until two of them are done
BUSY_SECONDS = 45     # how long each keeps its VM: over the limit for two jobs' lengths, three heartbeats and more
HEARTBEAT = 30        # the machines' heartbeat_seconds (machines.config_toml)
# For a count to reach the repo: a pass over the jobs, then the next heartbeat, and as much again to spare
COUNT_SECONDS = 4 * HEARTBEAT
PICKED_SECONDS = 600  # for the pick job, then the job on the runner it picked: a Windows one takes 1 to 4 minutes
DRAIN_SECONDS = 1800  # for the queued jobs to run, one after another


def wait_for(read: Callable[[], str | None], ok: Callable[[str | None], bool], timeout: float) -> str | None:
    """What read gives once ok accepts it, or what it gives after timeout seconds."""
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if ok(value) or time.monotonic() > deadline:
            return value
        time.sleep(3)


def number(value: str | None) -> int:
    return int(value) if value is not None and value.isdigit() else -1


def run(world: World, systems: Sequence[str], results: Results) -> None:
    system = "linux" if "linux" in systems else systems[0]
    if len(systems) > 1:
        print(f"     on {system} only: one system shows it, and each run of the pick job costs paid minutes",
              flush=True)
    put_pick(world.github)
    pc = world.machine("pc1", [system], fallback=True, most=1, each={"overflow_after": LIMIT})
    pc.setup()
    pc.start()
    limit_name, count_name = variable(system, "OVERFLOW_AFTER"), variable(system, "WAITING")

    def count() -> str | None:
        return world.github.variable(count_name)

    limit = wait_for(lambda: world.github.variable(limit_name), lambda v: v is not None, COUNT_SECONDS)
    results.check(f"{system}: the machine wrote its overflow limit to the repo", limit == str(LIMIT),
                  f"{limit_name} is {limit or 'unset'}")
    busy = world.github.dispatch(system, count=JOBS, seconds=BUSY_SECONDS)
    waiting = wait_for(count, lambda v: number(v) > LIMIT, COUNT_SECONDS)
    if not results.check(f"{system}: with {JOBS} jobs for one VM, the machine wrote that more than {LIMIT} wait for "
                         "a free VM", number(waiting) > LIMIT, f"{count_name} is {waiting or 'unset'}"):
        return   # no workflow is started: its job would only wait behind the others
    behind = world.github.start(PICK_CALLER, {"system": system})
    done = world.github.wait(behind, timeout=PICKED_SECONDS)
    runner, hosted = picked_job(world.github.jobs(behind))
    if not results.check(f"{system}: while the machine was behind, the pick job sent a new job to GitHub's runner",
                         done.get("conclusion") == "success" and hosted and not pc.owns(runner),
                         f"the run is {done.get('status')}, {done.get('conclusion')}; its job ran on "
                         f"{runner or 'no runner'}"):
        return
    done = world.github.wait(busy, timeout=DRAIN_SECONDS)
    runners = [str(j.get("runner_name") or "") for j in world.github.jobs(busy)]
    results.check(f"{system}: the jobs already queued stayed, and all ran on the machine",
                  done.get("conclusion") == "success" and len(runners) == JOBS and all(pc.owns(r) for r in runners),
                  f"the run is {done.get('status')}, {done.get('conclusion')}; {sum(pc.owns(r) for r in runners)} of "
                  f"{len(runners)} jobs ran on the machine")
    waiting = wait_for(count, lambda v: number(v) == 0, COUNT_SECONDS)
    results.check(f"{system}: once it had caught up, the machine wrote that no job waits", number(waiting) == 0,
                  f"{count_name} is {waiting or 'unset'}")
    caught_up = world.github.start(PICK_CALLER, {"system": system})
    done = world.github.wait(caught_up, timeout=PICKED_SECONDS)
    runner, hosted = picked_job(world.github.jobs(caught_up))
    results.check(f"{system}: caught up, the pick job sent a new job to the machine again",
                  done.get("conclusion") == "success" and pc.owns(runner) and not hosted,
                  f"the run is {done.get('status')}, {done.get('conclusion')}; its job ran on "
                  f"{runner or 'no runner'}")


SCENARIO = Scenario(run, needs="after 0.4.0", paid=True)
