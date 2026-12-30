"""The page that creates the App from a manifest, and the github command that uses it."""

from __future__ import annotations

import html
import io
import json
import re
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fakes import github_http, reply

from runshed import _github, cli
from runshed._app import Runshed
from runshed._errors import RunshedError
from runshed._manifest_page import ManifestPage


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def get(url: str) -> tuple[int, str, str]:
    try:
        with urllib.request.build_opener(NoRedirect).open(url, timeout=10) as answer:
            return answer.status, answer.headers.get("Location") or "", answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Location") or "", error.read().decode()


def page(on_code: Any) -> ManifestPage:
    return ManifestPage(lambda redirect: {"name": "runshed", "redirect_url": redirect}, on_code,
                        "https://github.com/settings/apps/new")


def test_the_page_posts_the_manifest_and_takes_only_githubs_answer() -> None:
    codes: list[str] = []
    with page(lambda code: codes.append(code) or "https://github.com/apps/runshed/installations/new") as p:
        status, _, text = get(p.url)
        assert status == 200
        action = html.unescape(re.search(r'action="([^"]+)"', text)[1])  # type: ignore[index]
        manifest = json.loads(html.unescape(re.search(r'name="manifest" value="([^"]+)"', text)[1]))  # type: ignore[index]
        assert manifest == {"name": "runshed", "redirect_url": p.url + "created"}
        state = action.split("?state=")[1]
        assert get(f"{p.url}created?code=abc&state=wrong")[0] == 400
        assert get(f"{p.url}elsewhere")[0] == 404
        status, location, _ = get(f"{p.url}created?code=abc_1&state={state}")
        assert (status, location) == (303, "https://github.com/apps/runshed/installations/new")
        assert p.wait(timeout=5) == location and codes == ["abc_1"]
        assert get(f"{p.url}created?code=abc_2&state={state}")[0] == 400


def test_a_failed_takeover_is_raised_in_the_command() -> None:
    def fails(code: str) -> str:
        raise RunshedError("taking it over failed")
    with page(fails) as p:
        state = html.unescape(re.search(r"state=([^\"&]+)", get(p.url)[2])[1])  # type: ignore[index]
        assert get(f"{p.url}created?code=abc_1&state={state}")[0] == 500
        with pytest.raises(RunshedError, match="taking it over failed"):
            p.wait(timeout=5)


def test_no_answer_times_out() -> None:
    with page(lambda code: "x") as p, pytest.raises(RunshedError, match="No App was created .* run runshed app again"):
        p.wait(timeout=0.1)


def test_a_connection_that_sends_nothing_doesnt_block_the_page() -> None:
    """A browser opens spare connections ahead of need, and an SSH tunnel or a port check may too."""
    p = page(lambda code: "x")
    p.__enter__()
    idle = socket.create_connection(("127.0.0.1", p.port))
    try:
        with urllib.request.urlopen(p.url, timeout=3) as answer:
            assert answer.status == 200
    finally:
        idle.close()   # before the page: without a thread for each connection, closing it would wait for this one
        p.__exit__(None, None, None)


def test_the_wait_for_the_app_ends_though_a_connection_sends_nothing() -> None:
    p = page(lambda code: "x")
    ended = threading.Event()

    def command() -> None:
        with pytest.raises(RunshedError, match="No App was created"), p:
            p.wait(timeout=1)
        ended.set()
    threading.Thread(target=command, daemon=True).start()
    with socket.create_connection(("127.0.0.1", p.port)):
        assert ended.wait(5)


def state_of(p: ManifestPage) -> str:
    return html.unescape(re.search(r"state=([^\"&]+)", get(p.url)[2])[1])  # type: ignore[index]


def test_two_answers_at_once_are_taken_once() -> None:
    codes: list[str] = []
    second = threading.Event()

    def on_code(code: str) -> str:
        codes.append(code)
        if len(codes) == 2:
            second.set()
        second.wait(0.5)   # time for the other request to get here too
        return "https://next"
    statuses: list[int] = []
    with page(on_code) as p:
        url = f"{p.url}created?code=abc&state={state_of(p)}"
        both = [threading.Thread(target=lambda: statuses.append(get(url)[0])) for _ in range(2)]
        for t in both:
            t.start()
        for t in both:
            t.join(10)
    assert codes == ["abc"] and sorted(statuses) == [303, 400]


def test_closing_the_page_finishes_taking_an_app_over() -> None:
    """Ctrl+C while the key is on its way: GitHub gives it only once."""
    started, finish = threading.Event(), threading.Event()
    stored: list[str] = []

    def on_code(code: str) -> str:
        started.set()
        finish.wait(5)
        stored.append(code)
        return "https://next"
    with pytest.raises(KeyboardInterrupt), page(on_code) as p:
        url = f"{p.url}created?code=abc&state={state_of(p)}"
        threading.Thread(target=get, args=(url,), daemon=True).start()
        assert started.wait(5)
        threading.Timer(0.3, finish.set).start()
        raise KeyboardInterrupt
    assert stored == ["abc"]


def test_a_request_after_the_page_closed_takes_nothing() -> None:
    codes: list[str] = []
    with page(lambda code: codes.append(code) or "x") as p:
        state = state_of(p)
        late = socket.create_connection(("127.0.0.1", p.port), timeout=5)
        assert get(p.url)[0] == 200   # answered after the late connection was accepted
    with late:
        late.sendall(f"GET /created?code=abc&state={state} HTTP/1.0\r\n\r\n".encode())
        assert b" 400 " in late.makefile("rb").readline()
    assert codes == []


def test_the_page_opens_on_the_port_given() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    with ManifestPage(lambda redirect: {"redirect_url": redirect}, lambda code: "x", "https://x", free) as p:
        assert (p.port, p.url) == (free, f"http://127.0.0.1:{free}/")
        assert get(p.url)[0] == 200 and f"{p.url}created" in html.unescape(get(p.url)[2])


@pytest.mark.parametrize("shares", [False, True])
def test_a_port_in_use_is_an_error(shares: bool) -> None:
    """shares: the other program allows its port to be shared, as http.server does. On Windows that would let the
    page open on it too, and either could get the browser."""
    with socket.socket() as other:
        if shares:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(RunshedError, match=f"can't open the page on port {port}, .* give another --port"):
            ManifestPage(lambda redirect: {}, lambda code: "x", "https://x", port)


def test_no_other_program_can_share_the_pages_port() -> None:
    with page(lambda code: "x") as p, socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            other.bind(("127.0.0.1", p.port))
            other.listen()


def test_without_a_browser_the_tunnel_is_printed_and_none_is_opened(tmp_path: Path, pem: str,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSH_CONNECTION", "192.0.2.1 50000 192.0.2.2 22")
    monkeypatch.setattr("webbrowser.open", lambda url: pytest.fail("no browser is opened over SSH"))
    http = github_http().on("POST", r"conversions$", reply(201, {"id": 99, "slug": "runshed", "pem": pem}))
    out = io.StringIO()

    def wait(self: ManifestPage, timeout: float) -> str:
        """Someone follows what was printed, in the browser at the other end of the tunnel."""
        printed = out.getvalue()
        assert f"ssh -L {self.port}:127.0.0.1:{self.port} <user>@<this computer>" in printed
        assert f"go to {self.url} in" in printed
        state = html.unescape(re.search(r"state=([^\"&]+)", get(self.url)[2])[1])  # type: ignore[index]
        return get(f"{self.url}created?code=abc_1&state={state}")[1]
    monkeypatch.setattr(ManifestPage, "wait", wait)
    code = cli.main(["--home", str(tmp_path), "app"],
                    lambda s, home: Runshed(s, None, http, home), out)  # type: ignore[arg-type]
    assert code == 0, out.getvalue()
    assert [a.app_id for a in _github.stored(tmp_path)] == [99]


def test_github_command_creates_and_stores_the_app(tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    def browser(url: str) -> bool:
        state = html.unescape(re.search(r"state=([^\"&]+)", get(url)[2])[1])  # type: ignore[index]
        opened.append(get(f"{url}created?code=abc_1&state={state}")[1])
        return True
    monkeypatch.setattr("webbrowser.open", browser)
    monkeypatch.setattr(cli, "_has_browser", lambda: True)   # CI's Linux has no desktop
    http = github_http().on("POST", r"conversions$", reply(201, {"id": 99, "slug": "runshed", "pem": pem}))
    out = io.StringIO()
    code = cli.main(["--home", str(tmp_path), "app"],
                    lambda s, home: Runshed(s, None, http, home), out)  # type: ignore[arg-type]
    assert code == 0, out.getvalue()
    assert opened == ["https://github.com/apps/runshed/installations/new"]
    assert _github.stored(tmp_path) is not None and "--app-id 99 --key" in out.getvalue()
    assert "BEGIN" not in out.getvalue()
