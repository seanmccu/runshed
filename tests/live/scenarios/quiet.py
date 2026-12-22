"""A machine that goes quiet, with its fallback off: its job waits for it, no other machine's service moves it, and
it runs on the machine once it's back.

The machine's serve is killed, as a crash would end it, so its heartbeat goes stale instead of off. A job for its
system then waits past the time after which a stranded job would be moved with the fallback on (5 heartbeats of 30 s).
Where the computer serves another system, a second machine serves that one meanwhile: its service is the one that
would move the job. Once the first machine serves again, the job passes on it, in its first attempt."""

from __future__ import annotations

import time
from collections.abc import Sequence

from machines import Results, Stop, World

from scenarios import Scenario

HEARTBEAT = 30            # the machines' heartbeat_seconds (machines.config_toml)
STRANDED = HEARTBEAT * 5  # how long a job waits before another service would move it, with the fallback on
MARGIN = 60               # and a few polls more
RUN_SECONDS = 300         # for the job to start and pass once the machine is back: 1 to 4 minutes


def run(world: World, systems: Sequence[str], results: Results) -> None:
    quiet, *others = systems
    pc1 = world.machine("pc1", [quiet])
    pc2 = world.machine("pc2", others) if others else None
    pc1.setup()
    pc1.start()
    if pc2 is not None:
        pc2.setup()
        pc2.start()
    else:
        print(f"     no other system here, so no other machine's service watches {quiet}'s job", flush=True)
    deadline = time.monotonic() + 3 * HEARTBEAT
    while not pc1.heartbeat() and time.monotonic() < deadline:
        time.sleep(2)
    if not pc1.heartbeat():
        raise Stop("pc1 wrote no heartbeat")
    pc1.kill()
    run_id = world.github.dispatch(quiet)
    time.sleep(STRANDED + MARGIN)
    state = world.github.run(run_id)
    results.check(f"{quiet}: the job still waits for its quiet machine, not cancelled or moved",
                  state.get("status") == "queued" and state.get("run_attempt") == 1,
                  f"the run is {state.get('status')}, {state.get('conclusion')}, attempt {state.get('run_attempt')}")
    pc1.start()
    done = world.github.wait(run_id, timeout=RUN_SECONDS)
    jobs = world.github.jobs(run_id)
    results.check(f"{quiet}: once the machine is back, the job passed on it, in its first attempt",
                  done.get("conclusion") == "success" and done.get("run_attempt") == 1 and bool(jobs)
                  and all(pc1.owns(str(j.get("runner_name") or "")) for j in jobs),
                  f"{done.get('conclusion')}, attempt {done.get('run_attempt')}")


SCENARIO = Scenario(run)
