"""HTTP requests (GitHub's API, the downloads, Docker Hub and ghcr.io). Everything that makes one goes through an
Http, so tests can pass a fake.
"""

from __future__ import annotations

import http.client
import json as jsonlib
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from ._errors import GitHubError, NotRunning, masked

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """The body as JSON. One that isn't, such as a proxy's web page, raises GitHubError, as each caller does for
        an answer it can't use."""
        try:
            return jsonlib.loads(self.body or b"null")
        except ValueError as e:
            raise GitHubError(f"HTTP {self.status} with an answer that isn't JSON: {e}") from e


class Http(Protocol):
    def request(self, method: str, url: str, *, json: Any = None, headers: Mapping[str, str] | None = None,
                timeout: float = 30, secret: str | None = None) -> Response:
        """Sends a request. An HTTP error status comes back as a Response; no answer at all, or one that breaks off,
        raises NotRunning.
        secret: a part of the URL that no log or error may show: *** stands in its place. Headers and json are never
        shown, so they need none."""
        ...


class UrllibHttp:
    """The real client, standard library only. Each request gets a debug line in the log, without its query."""

    def request(self, method: str, url: str, *, json: Any = None, headers: Mapping[str, str] | None = None,
                timeout: float = 30, secret: str | None = None) -> Response:
        data = None if json is None else jsonlib.dumps(json).encode()
        sent = {"Accept": "application/json", **(headers or {})}
        if data is not None:
            sent.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, headers=sent, method=method)
        shown = masked(url.partition("?")[0], secret)
        started = time.monotonic()

        def log_it(result: str) -> None:
            log.debug(f"{method} {shown}: {result} after {time.monotonic() - started:.1f} s")

        try:
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    found = Response(resp.status, resp.read(), dict(resp.headers.items()))
            except urllib.error.HTTPError as e:   # its body can break off too
                found = Response(e.code, e.read(), dict(e.headers.items()) if e.headers else {})
        except (OSError, http.client.HTTPException) as e:
            # An HTTPException's own text can have a part of the answer, which no log may show
            reason = getattr(e, "reason", e) if isinstance(e, OSError) else f"a broken answer, {type(e).__name__}"
            log_it(f"no answer ({reason})")
            raise NotRunning(f"{shown} did not answer: {reason}") from e
        log_it(f"HTTP {found.status}")
        return found


class WithGitHubToken:
    """An Http that adds a token to each request to GitHub's API that has none. pin uses it where GITHUB_TOKEN is set
    (CI): without one, every job on a GitHub runner's address shares a limit of 60 requests an hour."""

    def __init__(self, http: Http, token: str) -> None:
        self._http = http
        self._token = token

    def request(self, method: str, url: str, *, json: Any = None, headers: Mapping[str, str] | None = None,
                timeout: float = 30, secret: str | None = None) -> Response:
        sent = dict(headers or {})
        if url.startswith("https://api.github.com/") and not any(k.lower() == "authorization" for k in sent):
            sent["Authorization"] = f"Bearer {self._token}"
        return self._http.request(method, url, json=json, headers=sent, timeout=timeout, secret=secret)
