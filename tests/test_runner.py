from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from runshed import _runner
from runshed._errors import CommandFailed, NotRunning
from runshed._runner import SubprocessRunner


def test_programs_get_no_window(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, b"", b"")
    monkeypatch.setattr(subprocess, "run", run)
    SubprocessRunner().run(["wsb", "list"])
    assert seen["creationflags"] == _runner.NO_WINDOW
    assert _runner.NO_WINDOW == (0x08000000 if sys.platform == "win32" else 0)


def test_a_real_program_its_output_and_failures() -> None:
    runner = SubprocessRunner()
    done = runner.run([sys.executable, "-c", "import sys; print('hi'); sys.stdout.write(sys.stdin.read())"],
                      input="a\nb\n")
    assert done.ok and done.stdout == "hi\na\nb\n"
    with pytest.raises(CommandFailed):
        runner.run([sys.executable, "-c", "raise SystemExit(3)"])
    with pytest.raises(NotRunning, match="not installed"):
        runner.run(["no-such-program-runshed"])
