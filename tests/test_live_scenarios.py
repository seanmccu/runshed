"""The live test's scenarios' own parts that need no VM or GitHub (tests/live runs the rest)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "live"))

from scenarios import example_workflow  # noqa: E402 (tests/live's modules import each other by name)

from runshed._settings import Names, System  # noqa: E402


def test_the_example_workflows_ask_only_for_the_tests_runners() -> None:
    live = Names("live")
    probe = example_workflow("runshed-probe.yml")
    labels = set(re.findall(r"runshed-[a-z]+(?:-[a-z]+)?\]", probe))
    assert labels == {live.label(s) + "]" for s in System}
    languages = example_workflow("runshed-languages.yml")
    assert '"runshed-live-{0}"' in languages and '"runshed-{0}"' not in languages
    for system in System:
        assert f"runshed-{system.value}]" not in probe + languages
