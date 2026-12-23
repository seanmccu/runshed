"""Fakes for the Runner and Http the package is given: they record calls and return scripted answers."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from runshed._errors import CommandFailed, NotRunning
from runshed._http import Response
from runshed._runner import Completed

Answer = Response | Callable[[str, str, Any], Response]


def reply(status: int = 200, body: Any = None, headers: Mapping[str, str] | None = None) -> Response:
    data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    return Response(status, data, dict(headers or {}))


class FakeHttp:
    """Answers by the first rule whose method and URL pattern (a regex, searched) match. Unmatched: 404."""

    def __init__(self) -> None:
        self.rules: list[tuple[str, re.Pattern[str], Answer]] = []
        self.requests: list[tuple[str, str, Any, dict[str, str]]] = []
        self.secrets: list[str | None] = []   # what each request said to keep out of the log

    def on(self, method: str, pattern: str, answer: Answer) -> FakeHttp:
        self.rules.insert(0, (method, re.compile(pattern), answer))
        return self

    def request(self, method: str, url: str, *, json: Any = None, headers: Mapping[str, str] | None = None,
                timeout: float = 30, secret: str | None = None) -> Response:
        self.requests.append((method, url, json, dict(headers or {})))
        self.secrets.append(secret)
        for m, pattern, answer in self.rules:
            if m == method and pattern.search(url):
                return answer(method, url, json) if callable(answer) else answer
        return reply(404, {"message": "Not Found"})

    def calls(self, method: str, pattern: str) -> list[tuple[str, str, Any, dict[str, str]]]:
        return [r for r in self.requests if r[0] == method and re.search(pattern, r[1])]


Script = Completed | Callable[[Sequence[str]], Completed] | Exception


def done(stdout: str = "", returncode: int = 0, stderr: str = "") -> Completed:
    return Completed((), returncode, stdout, stderr)


class FakeRunner:
    """Answers by the first rule whose words all appear, in order, at the start of the command. Unmatched: ok."""

    def __init__(self) -> None:
        self.rules: list[tuple[tuple[str, ...], Script]] = []
        self.calls: list[tuple[str, ...]] = []
        self.secrets: list[str | None] = []   # what each run said to keep out of the log

    def on(self, prefix: Sequence[str], script: Script) -> FakeRunner:
        self.rules.insert(0, (tuple(prefix), script))
        return self

    def run(self, args: Sequence[str], *, input: str | None = None, check: bool = True, timeout: float | None = None,
            env: Mapping[str, str] | None = None, cwd: Path | None = None,
            stop: threading.Event | None = None, secret: str | None = None) -> Completed:
        self.calls.append(tuple(args))
        self.secrets.append(secret)
        result: Completed = done()
        for prefix, script in self.rules:
            if tuple(args[: len(prefix)]) == prefix:
                if isinstance(script, Exception):
                    raise script
                result = script(args) if callable(script) else script
                break
        result = Completed(tuple(args), result.returncode, result.stdout, result.stderr)
        if check and not result.ok:
            raise CommandFailed(args, result.returncode, result.stderr or result.stdout)
        return result

    def interactive(self, args: Sequence[str]) -> int:
        self.calls.append(tuple(args))
        return 0


def missing(name: str) -> NotRunning:
    return NotRunning(f"{name} is not installed or not on PATH")


def github_http() -> FakeHttp:
    """A FakeHttp that signs the App in: owned by me, one installation on me, a token for it."""
    http = FakeHttp()
    http.on("GET", r"/app/installations$", reply(200, [{"id": 7, "account": {"login": "me"}}]))
    http.on("POST", r"/app/installations/7/access_tokens$", reply(201, {"token": "tok"}))
    http.on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": True}, {"full_name": "me/two", "private": True}]}))
    http.on("GET", r"/repos/seanmccu/runshed$", reply(200, {"private": False}))   # the pick workflow's repo
    http.on("GET", r"/repos/[^/]+/[^/]+/actions/permissions$", reply(200, {"enabled": True, "allowed_actions": "all"}))
    http.on("GET", r"/app$", reply(200, {"slug": "runshed", "owner": {"login": "me", "type": "User"},
                                          "permissions": {
        "administration": "write", "actions": "write", "actions_variables": "write", "metadata": "read",
        "pull_requests": "read"}}))
    return http
