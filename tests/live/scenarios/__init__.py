"""The scenarios of the live test, one in each module here. A new one only needs a module: they are found by name.

Each starts from a world of its own: a new folder for its machines, which it makes, and the run's repo. Its module's
docstring says what it checks, and list shows the first paragraph."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from machines import NAME, ROOT, Results, Runshed, World

if TYPE_CHECKING:
    from github import Repo

# The oldest runshed with [test] name, which keeps the test's machines apart from the installed service
NAMES = "after 0.4.0"


@dataclass(frozen=True)
class Scenario:
    # It gets the systems to run on: those this computer serves that the run asked for
    run: Callable[[World, Sequence[str], Results], None]
    needs: str = NAMES   # the oldest runshed it runs on, such as "0.4.0", or "after 0.4.0"
    paid: bool = False   # sends a job to GitHub's runners, which costs Actions minutes: runs only with --paid
    sleeps: bool = False   # puts the whole computer to sleep: runs only with --sleep
    # Why it can't run with a runshed, asked before the run makes anything (its repo); None when it can
    skip: Callable[[Runshed], str | None] | None = None

    def why_not(self, runshed: Runshed, *, paid: bool, sleep: bool = False) -> str | None:
        """Why it doesn't run with this runshed, or None when it does: too old a runshed, paid minutes without --paid,
        or a computer put to sleep without --sleep."""
        return runshed.lacks(self.needs) or (
            "it spends paid Actions minutes on GitHub's runners: --paid runs it" if self.paid and not paid else None
        ) or (self.skip(runshed) if self.skip else None) or (
            "it puts this computer to sleep: --sleep runs it" if self.sleeps and not sleep else None)


@dataclass(frozen=True)
class Found:
    name: str
    about: str   # what it checks
    scenario: Scenario


def every() -> list[Found]:
    """Every scenario, by name."""
    found = []
    for module in pkgutil.iter_modules(__path__):
        loaded = importlib.import_module(f"{__name__}.{module.name}")
        about = " ".join((loaded.__doc__ or "").split("\n\n")[0].split())
        found.append(Found(module.name.replace("_", "-"), about, loaded.SCENARIO))
    return sorted(found, key=lambda each: each.name)


def one_system(systems: Sequence[str]) -> str:
    """The system for a scenario that needs only one: Linux where the run has it, x64 or arm64, whose VMs start the
    fastest."""
    return next((system for system in systems if system in ("linux", "linux-arm64")), systems[0])


def example_workflow(name: str) -> str:
    """A workflow from examples/, with the test's labels in place of runshed's: runshed-live-<system>."""
    text = (ROOT / "examples" / name).read_text(encoding="utf-8")
    for system in ("windows", "linux", "linux-arm64", "macos"):
        text = text.replace(f"runshed-{system}]", f"runshed-{NAME}-{system}]")
    return text.replace('"runshed-{0}"', f'"runshed-{NAME}-{{0}}"')


PICK = "pick.yml"                # the pick workflow, in the run's repo
PICK_CALLER = "live-pick.yml"    # the workflow that calls it there
# A workflow as a served repo's, with the fallback on: the pick job first, then one short job on the runner it picked
# for the system asked for. The pick workflow is the repo's own copy (pick_workflow). When the pick job says GitHub's
# runner, the job runs on ubuntu-slim, GitHub's cheapest, whatever the system: it only says where it ran.
PICK_CALLER_TEXT = """\
name: live pick
run-name: pick for ${{ inputs.system }}
on:
  workflow_dispatch:
    inputs:
      system:
        description: the system whose runner the job takes from the pick job
        required: true
permissions:
  contents: read
jobs:
  pick:
    uses: ./.github/workflows/pick.yml
    with:
      vars: ${{ toJSON(vars) }}
      linux-hosted: ubuntu-slim
      linux-arm64-hosted: ubuntu-slim
      windows-hosted: ubuntu-slim
      macos-hosted: ubuntu-slim
  job:
    needs: pick
    runs-on: ${{ fromJSON(needs.pick.outputs[inputs.system]) }}
    timeout-minutes: 10
    steps:
      - run: echo "on ${{ runner.name }}"
"""


def pick_workflow() -> str:
    """This checkout's pick workflow with the test's names in place of runshed's: it reads the repo variables
    RUNSHED_LIVE_<SYSTEM>_*, which the test's machines write, and answers with their label, runshed-live-<system>."""
    text = (ROOT / ".github" / "workflows" / PICK).read_text(encoding="utf-8")
    for system in ("WINDOWS", "LINUX", "MACOS"):
        text = text.replace(f"RUNSHED_{system}_", f"RUNSHED_{NAME.upper()}_{system}_")
    return text.replace("runshed-$system", f"runshed-{NAME}-$system")


def put_pick(repo: Repo) -> None:
    """Puts the pick workflow and the workflow that calls it into the run's repo: what a paid scenario starts, with
    repo.start(PICK_CALLER, {"system": ...}). A run of it spends paid minutes: its pick job runs on GitHub's
    ubuntu-slim, and so does its job when the pick job sends it to GitHub's runner."""
    repo.put(f".github/workflows/{PICK}", pick_workflow())
    repo.put(f".github/workflows/{PICK_CALLER}", PICK_CALLER_TEXT)


def picked_job(jobs: Sequence[Mapping[str, object]]) -> tuple[str, bool]:
    """Of a run of the calling workflow, the name of the runner its job ran on ("" when it hasn't run) and whether
    that is one of GitHub's: it has no self-hosted label. jobs: the run's, as GitHub lists them."""
    job = next((j for j in jobs if j.get("name") == "job"), {})
    labels = job.get("labels")
    runner = str(job.get("runner_name") or "")
    return runner, bool(runner) and isinstance(labels, list) and "self-hosted" not in labels
