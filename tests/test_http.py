"""The real HTTP client against a server on this computer: no request leaves it."""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from runshed._errors import NotRunning
from runshed._http import UrllibHttp


class Handler(BaseHTTPRequestHandler):
    def _answer(self, status: int, body: bytes, **headers: str) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (http.server's name)
        if self.path == "/missing":
            self._answer(404, b'{"message": "Not Found"}')
        else:
            self._answer(200, json.dumps({"accept": self.headers["Accept"]}).encode(), ETag='"abc"')

    def do_POST(self) -> None:  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self._answer(201, json.dumps({"got": json.loads(body), "type": self.headers["Content-Type"],
                                      "token": self.headers.get("Authorization")}).encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_a_get_returns_status_body_and_headers(server: str) -> None:
    response = UrllibHttp().request("GET", f"{server}/thing")
    assert response.ok and response.json() == {"accept": "application/json"}
    assert response.headers["ETag"] == '"abc"'


def test_a_post_sends_json_and_headers(server: str) -> None:
    response = UrllibHttp().request("POST", f"{server}/thing", json={"a": 1}, headers={"Authorization": "Bearer x"})
    assert response.status == 201
    assert response.json() == {"got": {"a": 1}, "type": "application/json", "token": "Bearer x"}


def test_an_http_error_is_a_response_not_an_exception(server: str) -> None:
    response = UrllibHttp().request("GET", f"{server}/missing")
    assert response.status == 404 and not response.ok and response.json()["message"] == "Not Found"


def test_no_answer_raises_not_running() -> None:
    with socket.socket() as s:   # a port nothing listens on: bound, never listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        with pytest.raises(NotRunning, match="did not answer"):
            UrllibHttp().request("GET", f"http://127.0.0.1:{port}/", timeout=5)
