"""The real HTTP client against a server on this computer: no request leaves it."""

from __future__ import annotations

import json
import logging
import socket
import threading
import traceback
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from runshed._errors import NotRunning
from runshed._http import UrllibHttp, WithGitHubToken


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


@pytest.mark.parametrize("answer", [
    b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nPART",
    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 100\r\n\r\nPART",
    b"PART of something that isn't HTTP\r\n\r\n",
], ids=["cut off", "an error status, cut off", "not HTTP"])
def test_a_broken_answer_is_no_answer(answer: bytes, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def serve() -> None:
            with listener.accept()[0] as connection:
                connection.recv(65536)
                connection.sendall(answer)
        threading.Thread(target=serve, daemon=True).start()
        with pytest.raises(NotRunning, match="did not answer: a broken answer"):
            UrllibHttp().request("GET", f"http://127.0.0.1:{listener.getsockname()[1]}/", timeout=5)
    assert "no answer (a broken answer" in caplog.text and "PART" not in caplog.text


SECRET = "made-up-5ecret"


def test_each_request_gets_a_debug_line_without_its_query(server: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    UrllibHttp().request("GET", f"{server}/thing?page=2")
    UrllibHttp().request("GET", f"{server}/missing")
    assert [line.partition(" after ")[0] for line in caplog.messages] == [
        f"GET {server}/thing: HTTP 200", f"GET {server}/missing: HTTP 404"]
    assert all(record.name == "runshed._http" for record in caplog.records)


def test_a_secret_in_a_request_never_reaches_the_log(server: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    http = WithGitHubToken(UrllibHttp(), SECRET)   # which hands on what to hide
    answer = http.request("POST", f"{server}/codes/{SECRET}/use?key={SECRET}", json={"key": SECRET},
                          headers={"Authorization": f"Bearer {SECRET}"}, secret=SECRET)
    assert answer.json()["token"] == f"Bearer {SECRET}"   # it was sent
    assert f"POST {server}/codes/***/use: HTTP 201 after " in caplog.text and SECRET not in caplog.text


def test_a_secret_isnt_in_the_error_of_a_request_nothing_answered(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "runshed")
    with socket.socket() as s:   # a port nothing listens on: bound, never listening
        s.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{s.getsockname()[1]}/codes"
        with pytest.raises(NotRunning, match=r"/codes/\*\*\* did not answer") as failed:
            UrllibHttp().request("GET", f"{url}/{SECRET}?key={SECRET}", timeout=5, secret=SECRET)
    assert SECRET not in "".join(traceback.format_exception(failed.value))
    assert f"GET {url}/***: no answer (" in caplog.text and SECRET not in caplog.text
