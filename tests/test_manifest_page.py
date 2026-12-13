"""The page that creates the App from a manifest, and the github command that uses it."""

from __future__ import annotations

import html
import io
import json
import re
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
    with page(lambda code: "x") as p, pytest.raises(RunshedError, match="No App was created"):
        p.wait(timeout=0.1)


def test_github_command_creates_and_stores_the_app(tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    def browser(url: str) -> bool:
        state = html.unescape(re.search(r"state=([^\"&]+)", get(url)[2])[1])  # type: ignore[index]
        opened.append(get(f"{url}created?code=abc_1&state={state}")[1])
        return True
    monkeypatch.setattr("webbrowser.open", browser)
    http = github_http().on("POST", r"conversions$", reply(201, {"id": 99, "slug": "runshed", "pem": pem}))
    out = io.StringIO()
    code = cli.main(["--home", str(tmp_path), "github"],
                    lambda s, home: Runshed(s, None, http, home), out)  # type: ignore[arg-type]
    assert code == 0, out.getvalue()
    assert opened == ["https://github.com/apps/runshed/installations/new"]
    assert _github.stored(tmp_path) is not None and "--app-id 99 --key" in out.getvalue()
    assert "BEGIN" not in out.getvalue()
