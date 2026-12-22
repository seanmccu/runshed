from __future__ import annotations

import subprocess
import sys
import threading
import time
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


def test_checks_reads_ok_and_fail_lines_and_a_silent_failure() -> None:
    from runshed._runner import Completed, checks
    out = "noise\nok: a VM\nfail: reached 10.0.0.1\nok:no space\n"
    assert checks(Completed(("x",), 1, out, "")) == [(True, "a VM"), (False, "reached 10.0.0.1")]
    assert checks(Completed(("x",), 0, "ok: fine\n", "")) == [(True, "fine")]
    assert checks(Completed(("x",), 127, "ok: fine\n", "bash: nc: not found")) == [
        (True, "fine"), (False, "the checks exited 127: bash: nc: not found")]
    assert checks(Completed(("x",), 2, "", "")) == [(False, "the checks exited 2: no output")]


def test_a_program_past_its_timeout_fails() -> None:
    with pytest.raises(CommandFailed, match="timed out after 0.5 s"):
        SubprocessRunner().run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)


def test_a_program_run_with_stop_ends_once_it_is_set() -> None:
    runner = SubprocessRunner()
    stop = threading.Event()
    echo = [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"]
    assert runner.run(echo, input="a\nb\n", stop=stop).stdout == "a\nb\n"   # not set: as without it
    with pytest.raises(CommandFailed, match="timed out after 0.5 s"):
        runner.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5, stop=stop)
    timer = threading.Timer(0.5, stop.set)
    timer.start()
    started = time.monotonic()
    done = runner.run([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(30)"], check=False,
                      timeout=60, stop=stop)
    assert not done.ok and done.stdout == "up\n" and time.monotonic() - started < 15
    timer.join()


def test_interactive_returns_the_exit_code() -> None:
    runner = SubprocessRunner()
    assert runner.interactive([sys.executable, "-c", "raise SystemExit(4)"]) == 4
    with pytest.raises(NotRunning, match="not installed"):
        runner.interactive(["no-such-program-runshed"])
