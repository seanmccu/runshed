"""What a command found, line by line: the ok, !! and FAIL lines cli.py prints."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class Level(StrEnum):
    SECTION = "section"  # a heading: "==> Network from inside the sandbox"
    OK = "ok"
    WARN = "warn"        # worth knowing, doesn't fail the command
    FAIL = "fail"        # the command exits with 1
    INFO = "info"


@dataclass(frozen=True)
class Line:
    level: Level
    text: str
    section: str  # the heading it came under ("" before the first one)

    def render(self) -> str:
        """The line as the command line prints it."""
        prefix = {Level.SECTION: "==> ", Level.OK: "    ok ", Level.WARN: "    !! ",
                  Level.FAIL: "    FAIL ", Level.INFO: "    "}[self.level]
        return prefix + self.text


OnLine = Callable[[Line], None]


class Report:
    """Collects lines, and passes each one to on_line as it is added, so long commands show progress."""

    def __init__(self, on_line: OnLine | None = None) -> None:
        self.lines: list[Line] = []
        self._section = ""
        self._on_line = on_line

    def add(self, level: Level, text: str) -> Line:
        if level is Level.SECTION:
            self._section = text
        line = Line(level, text, self._section)
        self.lines.append(line)
        if self._on_line is not None:
            self._on_line(line)
        return line

    def section(self, text: str) -> Line:
        return self.add(Level.SECTION, text)

    def good(self, text: str) -> Line:
        return self.add(Level.OK, text)

    def warn(self, text: str) -> Line:
        return self.add(Level.WARN, text)

    def bad(self, text: str) -> Line:
        return self.add(Level.FAIL, text)

    def say(self, text: str) -> Line:
        return self.add(Level.INFO, text)

    def extend(self, other: Report) -> None:
        """Adds another report's lines (already passed to its own on_line) without repeating them."""
        self.lines.extend(other.lines)

    @property
    def ok(self) -> bool:
        """True when no line failed."""
        return not self.failures

    @property
    def failures(self) -> list[Line]:
        return [line for line in self.lines if line.level is Level.FAIL]

    @property
    def warnings(self) -> list[Line]:
        return [line for line in self.lines if line.level is Level.WARN]
