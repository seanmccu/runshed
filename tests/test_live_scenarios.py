"""The live test's scenarios' own parts that need no VM or GitHub (tests/live runs the rest)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "live"))

import install  # noqa: E402 (tests/live's modules import each other by name)
from machines import THIS_CHECKOUT, Runshed  # noqa: E402
from scenarios import Scenario, example_workflow  # noqa: E402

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


def test_a_paid_scenario_runs_only_with_paid() -> None:
    def nothing(*_: object) -> None:
        pass

    free, paid = Scenario(nothing), Scenario(nothing, paid=True)
    assert free.why_not(THIS_CHECKOUT, paid=False) is None
    assert "--paid" in (paid.why_not(THIS_CHECKOUT, paid=False) or "")
    assert paid.why_not(THIS_CHECKOUT, paid=True) is None
    # Too old a runshed says so first, whether or not it's paid
    old = Runshed("python", "0.4.0", (0, 4, 0))
    assert "needs runshed after 0.4.0" in (paid.why_not(old, paid=True) or "")
    # And a scenario's own reason, asked before the run makes anything
    mine = Scenario(nothing, skip=lambda runshed: "not here" if runshed is old else None)
    assert mine.why_not(THIS_CHECKOUT, paid=False) is None
    assert mine.why_not(Runshed("python", "0.5.0", (0, 5, 0)), paid=False) is None


def test_the_last_release_is_pypis_newest(tmp_path: Path) -> None:
    answer = tmp_path / "runshed.json"
    answer.write_text('{"info": {"version": "0.5.0"}}', encoding="utf-8")
    assert install.last_release(answer.as_uri()) == "0.5.0"
    answer.write_text('{"info": {"version": "<html>"}}', encoding="utf-8")
    with pytest.raises(SystemExit, match="isn't a release"):
        install.last_release(answer.as_uri())
