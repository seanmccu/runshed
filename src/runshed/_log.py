"""Where runshed's log goes: a file for each run, serve.log for the service, and the trace on standard error. Only
cli.py calls this, and nothing else adds a handler: a module logs through logging.getLogger(__name__), below LOGGER.

Each run writes logs/<time>-<command>-<process>.log in the home folder, at debug level: two runs at the same time never
write one file, which logging doesn't support. The newest KEEP of each command are kept, so a script that asks for the
status every minute doesn't push out the log of a setup that failed. Once serve has its lock it goes on in serve.log,
rotated by size and at info level: its polling at debug level would push out what it did within hours.

What never gets here: what a program is given on standard input, its environment and its output, a request's query,
headers and body, and any secret that _runner and _http are told of.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

LOGGER = logging.getLogger("runshed")
KEEP = 10   # how many logs of each command are kept, this run's included
SERVICE = "serve.log"
SERVICE_BYTES, SERVICE_OLD = 1_000_000, 3   # serve.log's size, and how many older ones stay beside it
FORMAT = "%(asctime)s %(levelname)s %(message)s"   # the time is this computer's

log = logging.getLogger(__name__)


def folder(home: Path) -> Path:
    return home / "logs"


def service_file(home: Path) -> Path:
    return folder(home) / SERVICE


def debug_wanted(env_var: str, environ: Mapping[str, str] = os.environ) -> bool:
    """Whether env_var (RUNSHED_DEBUG) asks for the trace: any value but 0 and an empty one."""
    return environ.get(env_var, "") not in ("", "0")


def _unprinted(record: logging.LogRecord) -> bool:
    """Not a line that was printed: the screen has it already."""
    return not getattr(record, "printed", False)


class RunLog:
    """This run's log, from the start of a command to close. debug: --verbose or RUNSHED_DEBUG, which the service's
    file follows too. trace: with debug, where each line goes as it happens (None under pythonw)."""

    def __init__(self, home: Path, command: str, *, debug: bool = False, trace: TextIO | None = None) -> None:
        self._home = home
        self._debug = debug
        self.path: Path | None = None   # the file, or None when it can't be written
        self.problem = ""               # why it can't
        self.close()   # an earlier run's in this process (tests)
        LOGGER.setLevel(logging.DEBUG)
        if trace is not None:
            self._add(logging.StreamHandler(trace), screen=True)
        path = folder(home) / f"{time.strftime('%Y%m%d-%H%M%S')}-{command}-{os.getpid()}.log"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._add(logging.FileHandler(path, encoding="utf-8", errors="backslashreplace"))
        except OSError as e:
            self.problem = f"can't write a log to {path}: {e.strerror or e}"
            return
        self.path = path
        _remove_old(path.parent, command)

    def _add(self, handler: logging.Handler, *, screen: bool = False) -> None:
        handler.setFormatter(logging.Formatter(FORMAT))
        if screen:
            handler.addFilter(_unprinted)
        LOGGER.addHandler(handler)

    def to_service(self, echo: TextIO | None) -> None:
        """From here on this run is the service: its lines go to serve.log, at most 4 files of 1 MB, and to echo
        (standard output: docker logs, a terminal; None under pythonw, which has none). At info level, or at debug level
        with debug. The trace ends: they have the same lines, and nothing may rotate where a service's standard error
        goes."""
        path = service_file(self._home)
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=SERVICE_BYTES, backupCount=SERVICE_OLD,
                                                       encoding="utf-8", errors="backslashreplace")
        log.info(f"the log goes on in {path}")
        self.close()
        self._add(handler)
        if echo is not None:
            self._add(logging.StreamHandler(echo), screen=True)
        LOGGER.setLevel(logging.DEBUG if self._debug else logging.INFO)
        self.path = path

    def close(self) -> None:
        for handler in list(LOGGER.handlers):
            LOGGER.removeHandler(handler)
            handler.close()


def _remove_old(logs: Path, command: str) -> None:
    """Deletes the command's logs but the newest KEEP. One that can't be deleted stays: on Windows, that of a run
    that hasn't ended."""
    found: list[tuple[float, Path]] = []
    for path in logs.glob(f"[0-9]*-{command}-*.log"):
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:   # another run deleted it
            continue
    for _, path in sorted(found, reverse=True)[KEEP:]:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            log.debug(f"couldn't delete {path}: {e}")


class Printed:
    """Standard output or standard error, whose lines go to the log too. stream: None under pythonw, which has
    neither: then the log alone gets them."""

    def __init__(self, stream: TextIO | None) -> None:
        self._stream = stream
        self._line = ""

    def write(self, text: str) -> int:
        if self._stream is not None:
            self._stream.write(text)
        *lines, self._line = (self._line + text).split("\n")
        for line in lines:
            if line.strip():
                log.info(line, extra={"printed": True})
        return len(text)

    def flush(self) -> None:
        if self._stream is not None:
            self._stream.flush()
