from __future__ import annotations

from pathlib import Path

from runshed._paths import home_dir


def test_the_home_folder_is_in_your_profile_unless_named() -> None:
    assert home_dir("runshed", "RUNSHED_HOME", {}) == Path.home() / ".runshed"
    assert home_dir("runshed", "RUNSHED_HOME", {"RUNSHED_HOME": "/x/y"}) == Path("/x/y")
