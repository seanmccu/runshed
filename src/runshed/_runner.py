"""Running programs (wsb, sbx, tart, launchctl, powershell). Everything that runs one goes through a Runner, so tests
can pass a fake that records the calls and returns scripted output. run gives a program no window (NO_WINDOW): the
service has no console, so each program would open one and take the focus.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ._errors import CommandFailed, NotRunning, RunshedError, masked

# The service runs under pythonw, which has no console: on Windows each console program it starts (wsb, powershell)
# would open a window of its own, every few seconds, and take the focus. run captures their output, so they need none.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STOP_POLL_SECONDS = 1   # how often a program run with stop checks it
KILLED_WAIT_SECONDS = 10   # how long the output of a program ended through stop is waited for
SHOWN_CHARS = 1000   # how much of a command the log shows: a PowerShell script in one is longer

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Completed:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class Runner(Protocol):
    def run(self, args: Sequence[str], *, input: str | None = None, check: bool = True,
            timeout: float | None = None, env: Mapping[str, str] | None = None,
            cwd: Path | None = None, stop: threading.Event | None = None,
            secret: str | None = None) -> Completed:
        """Runs a program and returns its output. With check, a non-zero exit raises CommandFailed. A
        program that isn't there raises NotRunning, and one that can't be run or is over its timeout CommandFailed.
        cwd: the folder it runs in (sbx wants a kit as a relative path). stop: once it's set, the program is ended,
        and its exit code is what that gave it. secret: a part of args that no log, error or output may show, such as
        the runner's JIT config: *** stands in its place. input and env are never shown, so they need none."""
        ...

    def interactive(self, args: Sequence[str]) -> int:
        """Runs a program on this terminal (a shell, a log that follows) and returns its exit code."""
        ...


def _log_run(args: Sequence[str], result: str, started: float) -> None:
    """A debug line for a program that was run, on one line whatever is in its arguments. Not its input, its
    environment or its output: a secret could be in each."""
    command = " ".join(shlex.join(args).split())
    if len(command) > SHOWN_CHARS:
        command = command[:SHOWN_CHARS] + "..."
    log.debug(f"ran {command}: {result} after {time.monotonic() - started:.1f} s")


def _not_run(args: Sequence[str], e: OSError, started: float) -> RunshedError:
    """The error for a program the system didn't run: it isn't there, or the system refuses (no permission, no memory
    for a new process). Its line goes in the log."""
    if isinstance(e, FileNotFoundError):
        _log_run(args, "not found", started)
        return NotRunning(f"{args[0]} is not installed or not on PATH")
    why = f"the system can't run it: {e.strerror or e}"
    _log_run(args, why, started)
    return CommandFailed(args, -1, why)


class SubprocessRunner:
    """The real runner. Output is decoded as UTF-8; env adds to this process's environment. Each program gets a debug
    line in the log."""

    def run(self, args: Sequence[str], *, input: str | None = None, check: bool = True,
            timeout: float | None = None, env: Mapping[str, str] | None = None,
            cwd: Path | None = None, stop: threading.Event | None = None,
            secret: str | None = None) -> Completed:
        merged = None if env is None else {**os.environ, **env}
        # Bytes both ways: in text mode Windows would turn each \n of the input into \r\n, which breaks a script
        # copied into Linux (sbx exec -i). Output is decoded as UTF-8 with \r\n read as \n.
        data = None if input is None else input.encode("utf-8")
        shown = tuple(masked(arg, secret) for arg in args)
        started = time.monotonic()
        try:
            if stop is None:
                proc = subprocess.run(list(args), input=data, capture_output=True, timeout=timeout, env=merged,
                                      cwd=cwd, check=False, creationflags=NO_WINDOW)
                code, out, err = proc.returncode, proc.stdout, proc.stderr
            else:
                code, out, err = _run_until(list(args), data, timeout, merged, cwd, stop)
        except OSError as e:
            raise _not_run(shown, e, started) from e
        except subprocess.TimeoutExpired:
            _log_run(shown, "timed out", started)
            # from None: TimeoutExpired's own text has the arguments as they were
            raise CommandFailed(shown, -1, f"timed out after {timeout:g} s") from None
        _log_run(shown, f"exit {code}", started)
        done = Completed(shown, code, masked(_text(out), secret), masked(_text(err), secret))
        if check and not done.ok:
            raise CommandFailed(shown, done.returncode, done.stderr or done.stdout)
        return done

    def interactive(self, args: Sequence[str]) -> int:
        started = time.monotonic()
        try:
            code = subprocess.call(list(args))
            _log_run(args, f"exit {code}", started)
            return code
        except OSError as e:
            raise _not_run(args, e, started) from e


def _run_until(args: list[str], data: bytes | None, timeout: float | None, env: Mapping[str, str] | None,
               cwd: Path | None, stop: threading.Event) -> tuple[int, bytes, bytes]:
    """subprocess.run, but the program is ended once stop is set: its exit code, stdout and stderr."""
    end = None if timeout is None else time.monotonic() + timeout
    with subprocess.Popen(args, stdin=None if data is None else subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, cwd=cwd, creationflags=NO_WINDOW) as proc:
        sending = data
        while True:
            wait = STOP_POLL_SECONDS if end is None else max(0.0, min(STOP_POLL_SECONDS, end - time.monotonic()))
            try:
                out, err = proc.communicate(sending, timeout=wait)
                return proc.returncode, out, err
            except subprocess.TimeoutExpired:
                sending = None   # sent: communicate refuses input a second time
            over = end is not None and time.monotonic() >= end
            if stop.is_set() or over:
                proc.kill()
                try:
                    out, err = proc.communicate(timeout=KILLED_WAIT_SECONDS)
                except subprocess.TimeoutExpired:   # a program it started still holds its output
                    out, err = b"", b""
                if over:
                    raise subprocess.TimeoutExpired(args, timeout or 0, out, err)
                return proc.returncode, out, err


def _text(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")


Check = tuple[bool, str]   # one of runshed test's checks in a VM: passed, and what it says


def checks(done: Completed) -> list[Check]:
    """A probe script's checks from its output: each "ok: ..." or "fail: ..." line. One that exited non-zero
    without saying why is a failed check too."""
    found: list[Check] = []
    for line in done.stdout.splitlines():
        if line.startswith("ok: "):
            found.append((True, line[4:].strip()))
        elif line.startswith("fail: "):
            found.append((False, line[6:].strip()))
    if not done.ok and all(ok for ok, _ in found):
        tail = (done.stderr.strip() or done.stdout.strip())[-300:]
        found.append((False, f"the checks exited {done.returncode}: {tail or 'no output'}"))
    return found
