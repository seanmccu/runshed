"""With RUNSHED_DEBUG the service's log shows each program and request of a real job, and none of its secrets.

One machine serves each system with RUNSHED_DEBUG=1, and a job runs on each. Its log then has a debug line for the
runner started in the VM, whose single-use config is hidden, and for the requests to GitHub. Nothing in its logs looks
like a runner's config, a GitHub token, an Authorization header or a private key."""

from __future__ import annotations

import re
from collections.abc import Sequence

from machines import Results, World, wait_until

from scenarios import Scenario

LOGGED_SECONDS = 120   # the runner's line comes once its program ends, a little after its job
# How each system's runner gets its config, with *** in its place (_windows.run, _linux.run, _macos.run)
SBX = r"DEBUG ran sbx exec .* --jitconfig '\*\*\*'"
RUNNERS = {"windows": r"DEBUG ran wsb exec .* -JitConfig \*\*\*", "linux": SBX, "linux-arm64": SBX,
           "macos": r"DEBUG ran \S*tart exec .* --jitconfig '\*\*\*'"}
REQUEST = r"DEBUG GET https://api\.github\.com/\S+: HTTP 200 after "
SECRETS = {"a runner's config": r"[A-Za-z0-9+/=]{200,}",   # base64, some thousand characters
           "a GitHub token": r"\bgh[a-z]_\w{10}|\bgithub_pat_", "an Authorization header": r"\bBearer ",
           "a private key": r"PRIVATE KEY"}


def leaks(text: str) -> list[str]:
    """What in a log looks like a secret: its kind only, never its text."""
    return [kind for kind, pattern in SECRETS.items() if re.search(pattern, text)]


def run(world: World, systems: Sequence[str], results: Results) -> None:
    def runner_logged() -> bool:
        return re.search(RUNNERS[system], pc.logs()) is not None

    pc = world.machine("pc1", systems, debug=True)
    pc.setup()
    pc.start()
    runs = {system: world.github.dispatch(system) for system in systems}
    for system, run_id in runs.items():
        done = world.github.wait(run_id)
        results.check(f"{system}: the job passed", done.get("conclusion") == "success",
                      f"the run is {done.get('status')}, {done.get('conclusion')}")
        results.check(f"{system}: the log shows the runner's program, with its config hidden",
                      wait_until(runner_logged, LOGGED_SECONDS))
    results.check("the log shows the requests to GitHub", bool(re.search(REQUEST, pc.logs())))
    pc.stop()
    found = leaks(pc.logs() + pc.log())
    results.check("no secret is in the logs, or in what serve printed", not found, ", ".join(found))


SCENARIO = Scenario(run, needs="after 0.5.0")
