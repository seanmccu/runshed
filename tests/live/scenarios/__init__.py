"""The scenarios of the live test, one in each module here. A new one only needs a module: they are found by name.

Each starts from a world of its own: a new folder for its machines, which it makes, and the run's repo. Its module's
docstring says what it checks, and list shows the first paragraph."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from machines import NAME, ROOT, Results, Runshed, World

# The oldest runshed with [test] name, which keeps the test's machines apart from the installed service
NAMES = "after 0.4.0"


@dataclass(frozen=True)
class Scenario:
    # It gets the systems to run on: those this computer serves that the run asked for
    run: Callable[[World, Sequence[str], Results], None]
    needs: str = NAMES   # the oldest runshed it runs on, such as "0.4.0", or "after 0.4.0"
    paid: bool = False   # sends a job to GitHub's runners, which costs Actions minutes: runs only with --paid
    # Why it can't run with a runshed, asked before the run makes anything (its repo); None when it can
    skip: Callable[[Runshed], str | None] | None = None

    def why_not(self, runshed: Runshed, *, paid: bool) -> str | None:
        """Why it doesn't run with this runshed, or None when it does: too old a runshed, or paid minutes without
        --paid."""
        return runshed.lacks(self.needs) or (
            "it spends paid Actions minutes on GitHub's runners: --paid runs it" if self.paid and not paid else None
        ) or (self.skip(runshed) if self.skip else None)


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


def example_workflow(name: str) -> str:
    """A workflow from examples/, with the test's labels in place of runshed's: runshed-live-<system>."""
    text = (ROOT / "examples" / name).read_text(encoding="utf-8")
    for system in ("windows", "linux", "macos"):
        text = text.replace(f"runshed-{system}]", f"runshed-{NAME}-{system}]")
    return text.replace('"runshed-{0}"', f'"runshed-{NAME}-{{0}}"')
