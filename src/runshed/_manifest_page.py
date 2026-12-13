"""The page that creates runshed's GitHub App from a manifest, on 127.0.0.1 for one App.

The browser opens it; it posts the manifest to GitHub, where you check the name and click Create GitHub App. GitHub
sends the browser back with a code, which on_code turns into the App (its ID and key) and answers with the page the
browser goes to next: the App's install page. A random state ties GitHub's answer to this page, so nothing else on
this computer or in the browser can hand it a code. It serves one App, then stops.
"""

from __future__ import annotations

import html
import json
import secrets
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import TracebackType
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ._errors import RunshedError

CALLBACK = "/created"


class ManifestPage:
    """with ManifestPage(manifest_for, on_code, new_app_url) as page: open page.url, then page.wait()."""

    def __init__(self, manifest_for: Callable[[str], dict[str, Any]], on_code: Callable[[str], str],
                 new_app_url: str) -> None:
        self._state = secrets.token_urlsafe(24)
        self._on_code = on_code
        self._new_app_url = new_app_url
        self._done = threading.Event()
        self._next: str | None = None
        self._error: BaseException | None = None
        page = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server's name)
                page._get(self)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass  # quiet: the command says what happens

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/"
        self._manifest = manifest_for(self.url.rstrip("/") + CALLBACK)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> ManifestPage:
        self._thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 trace: TracebackType | None) -> None:
        self._server.shutdown()
        self._server.server_close()

    def wait(self, timeout: float) -> str:
        """Waits until GitHub has sent the browser back and on_code has run; returns the page the browser went to
        next. Raises what on_code raised, or RunshedError after timeout seconds."""
        if not self._done.wait(timeout):
            raise RunshedError(f"No App was created within {int(timeout // 60)} minutes: run runshed "
                                     "github again")
        if self._error is not None:
            raise self._error
        assert self._next is not None
        return self._next

    def _send(self, handler: BaseHTTPRequestHandler, status: int, body: str, location: str | None = None) -> None:
        data = ("<!doctype html><meta charset=\"utf-8\"><title>runshed: GitHub App</title>"
                f"<body style=\"font-family: sans-serif; max-width: 40em; margin: 3em auto\">{body}").encode()
        handler.send_response(status)
        if location:
            handler.send_header("Location", location)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.end_headers()
        handler.wfile.write(data)

    def _get(self, handler: BaseHTTPRequestHandler) -> None:
        url = urlsplit(handler.path)
        if url.path == "/" and not self._done.is_set():
            action = f"{self._new_app_url}?state={self._state}"
            self._send(handler, 200, (
                f"<form method=\"post\" action=\"{html.escape(action)}\">"
                f"<input type=\"hidden\" name=\"manifest\" value=\"{html.escape(json.dumps(self._manifest))}\">"
                f"<p>Creating the GitHub App <b>{html.escape(str(self._manifest.get('name', '')))}</b>. GitHub shows "
                "its settings: check the name (names are global; change it there if it's taken) and click "
                "<b>Create GitHub App</b>.</p><button type=\"submit\">Continue to GitHub</button></form>"
                "<script>document.forms[0].submit()</script>"))
            return
        if url.path != CALLBACK:
            self._send(handler, 404, "<p>Not here.</p>")
            return
        query = parse_qs(url.query)
        code, state = query.get("code", [""])[0], query.get("state", [""])[0]
        if self._done.is_set() or not code or not secrets.compare_digest(state.encode(), self._state.encode()):
            self._send(handler, 400, "<p>This isn't GitHub's answer to this setup. Nothing was done.</p>")
            return
        try:
            self._next = self._on_code(code)
        except Exception as error:  # noqa: BLE001 (handed to wait, which raises it in the command)
            self._error = error
            self._send(handler, 500, "<p>The App was created on GitHub, but taking it over failed: the terminal "
                                     "says why and what to do.</p>")
        else:
            self._send(handler, 303, "<p>Created. On to installing it.</p>", location=self._next)
        finally:
            self._done.set()
