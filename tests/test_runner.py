from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
import traceback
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


@pytest.mark.parametrize("stop", [None, threading.Event()], ids=["run", "run with stop"])
def test_a_program_the_system_refuses_to_run_fails(stop: threading.Event | None, monkeypatch: pytest.MonkeyPatch,
                                                   caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(subprocess, "Popen", refuse)   # what subprocess.run and call start a program with
    with pytest.raises(CommandFailed, match="the system can't run it: Permission denied"):
        SubprocessRunner().run(["tart", "list"], check=False, stop=stop)
    with pytest.raises(CommandFailed, match="the system can't run it: Permission denied"):
        SubprocessRunner().interactive(["tart", "list"])
    assert caplog.text.count("ran tart list: the system can't run it: Permission denied after ") == 2


SECRET = "made-up-5ecret"
HOLD = "import sys; sys.stdin.read()"


def test_each_program_gets_a_debug_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    runner = SubprocessRunner()
    runner.run([sys.executable, "-c", "pass", "two words"])
    runner.run([sys.executable, "-c", "raise SystemExit(3)\n# a second line"], check=False)
    runner.interactive([sys.executable, "-c", "pass"])
    runner.run([sys.executable, "-c", "pass", "x" * 5000])
    for run in (runner.run, runner.interactive):
        with pytest.raises(NotRunning):
            run(["no-such-program-runshed"])
    passed, failed, interactive, long, *missing = caplog.messages
    assert passed.startswith("ran ") and "'two words': exit 0 after " in passed and passed.endswith(" s")
    assert ": exit 3 after " in failed and "\n" not in failed and ": exit 0 after " in interactive
    assert "xxx...: exit 0 after " in long and len(long) < 1100
    assert [line.partition(" after ")[0] for line in missing] == ["ran no-such-program-runshed: not found"] * 2
    assert all(record.name == "runshed._runner" for record in caplog.records)


def test_a_secret_a_program_gets_never_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    runner = SubprocessRunner()
    runner.run([sys.executable, "-c", HOLD], input=SECRET, env={"RUNSHED_TEST_KEY": SECRET})
    done = runner.run([sys.executable, "-c", "import sys; print(sys.argv[1])", f"--key={SECRET}"], secret=SECRET)
    assert done.stdout == "--key=***\n" and SECRET not in str(done)   # the program got it, and said it
    assert len(caplog.records) == 2 and "'--key=***': exit 0" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("code", ["raise SystemExit(sys.argv[1])", "import time; time.sleep(30)"])
def test_a_secret_isnt_in_a_failed_programs_error_or_its_traceback(code: str, caplog: pytest.LogCaptureFixture
                                                                   ) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    with pytest.raises(CommandFailed) as failed:
        SubprocessRunner().run([sys.executable, "-c", f"import sys; {code}", SECRET], secret=SECRET, timeout=3)
    assert "***" in str(failed.value) and SECRET not in str(failed.value) + "".join(failed.value.args_run)
    assert SECRET not in "".join(traceback.format_exception(failed.value))
    assert "***" in caplog.text and SECRET not in caplog.text
