"""The errors runshed raises. Each message says what went wrong and what to do about it."""

from __future__ import annotations

from collections.abc import Sequence


def masked(text: str, secret: str | None) -> str:
    """The text with *** in place of a secret, for an error or the log."""
    return text.replace(secret, "***") if secret else text


class RunshedError(Exception):
    """Base class: catch this to handle any error runshed raises on purpose."""


class SettingsError(RunshedError):
    """Settings are missing or wrong. problems lists every one found, not only the first."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


class CommandFailed(RunshedError):
    """A program (wsb, powershell, ...) exited with an error."""

    def __init__(self, args: Sequence[str], returncode: int, output: str) -> None:
        self.args_run = list(args)
        self.returncode = returncode
        self.output = output
        tail = "\n".join(output.strip().splitlines()[-10:])
        super().__init__(f"{' '.join(self.args_run)} failed (exit {returncode})" + (f":\n{tail}" if tail else ""))


class NotRunning(RunshedError):
    """Something a command needs is not installed, not running or does not answer."""


class GitHubError(RunshedError):
    """GitHub refused a request, or its answer can't be used. No answer at all is NotRunning."""


class NoPermission(GitHubError):
    """GitHub refused a request because the App's installation lacks the permission for it."""
