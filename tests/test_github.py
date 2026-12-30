from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from fakes import FakeHttp, github_http, reply

from runshed import _github
from runshed._errors import GitHubError, NoPermission, SettingsError
from runshed._github import GitHub
from runshed._http import Response


def gh(http: FakeHttp, app: _github.StoredApp, now: list[float] | None = None) -> GitHub:
    clock = now or [1_000_000.0]
    return GitHub(http, [app], clock=lambda: clock[0])


def test_manifest_asks_only_for_what_the_service_needs() -> None:
    m = _github.manifest("runshed", "http://127.0.0.1:1/created")
    assert m["default_permissions"] == {"administration": "write", "actions": "write",
                                        "actions_variables": "write", "metadata": "read", "pull_requests": "read"}
    assert _github.PULLS_PERMISSION in _github.PERMISSIONS and "Pull requests: Read-only" in _github.PERMISSIONS_TEXT
    assert m["public"] is False and m["default_events"] == [] and m["hook_attributes"]["active"] is False


def test_the_setup_pages_links_fill_in_what_the_manifest_asks_for() -> None:
    page = (Path(__file__).parents[1] / "docs" / "setup.md").read_text(encoding="utf-8")
    links = re.findall(r"https://github\.com/\S*settings/apps/new\?[^\s)]+", page)
    assert [link.split("?")[0] for link in links] == [_github.new_app_url(), _github.new_app_url("ORGANIZATION")]
    manifest = _github.manifest("runshed", "http://127.0.0.1:1/created")
    for link in links:
        given = dict(parse_qsl(urlsplit(link).query, strict_parsing=True))
        assert (given.pop("url"), given.pop("public"), given.pop("webhook_active")) == (
            manifest["url"], "false", "false")
        assert given == manifest["default_permissions"]


def test_convert_manifest(pem: str) -> None:
    http = FakeHttp().on("POST", r"/app-manifests/abc/conversions$", reply(201, {"id": 5, "slug": "x", "pem": pem}))
    assert _github.convert_manifest(http, "abc") == (5, "x", pem)
    assert http.secrets == ["abc"]   # it's in the URL, and until it's used it gets the key
    with pytest.raises(GitHubError, match="isn't a code"):
        _github.convert_manifest(http, "a b")
    with pytest.raises(GitHubError, match="works once"):
        _github.convert_manifest(FakeHttp(), "zzz")
    bad = FakeHttp().on("POST", r"conversions", reply(201, {"id": "5"}))
    with pytest.raises(GitHubError, match="no App ID"):
        _github.convert_manifest(bad, "abc")


def test_store_and_read_back(tmp_path: Path, pem: str) -> None:
    assert _github.stored(tmp_path) == []
    app = _github.store(tmp_path, 9, pem.replace("\n", "\r\n"))
    assert _github.stored(tmp_path) == [app] and "\r" not in app.key_file.read_text(encoding="utf-8")
    other = _github.store(tmp_path, 12, pem)   # an organization's App, next to it
    assert _github.stored(tmp_path) == [app, other] and other.key_file == tmp_path / "github-app" / "12" / "key.pem"
    with pytest.raises(SettingsError, match="not a private key"):
        _github.store(tmp_path, 9, "hello")
    with pytest.raises(SettingsError, match="a number"):
        _github.store(tmp_path, 0, pem)
    with pytest.raises(SettingsError, match="can't be read"):
        _github.store(tmp_path, 9, "\n".join(f"-----{edge} PRIVATE KEY-----" for edge in ("BEGIN", "END")))


def test_the_token_is_reused_until_near_its_end(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/repos/me/one$", reply(200, {"private": True}))
    now = [1_000_000.0]
    client = gh(http, app, now)
    assert client.repo("me/one") == client.repo("me/one") == {"private": True}
    assert len(http.calls("POST", "access_tokens")) == 1
    assert http.calls("GET", "/repos/me/one$")[0][3]["Authorization"] == "Bearer tok"
    now[0] += 3400
    client.repo("me/one")
    assert len(http.calls("POST", "access_tokens")) == 2


def reinstalled(http: FakeHttp) -> None:
    """The App was uninstalled and installed again: GitHub takes only the new installation's token."""
    http.on("GET", r"/app/installations$", reply(200, [{"id": 8, "account": {"login": "me"}}]))
    http.on("POST", r"/app/installations/8/access_tokens$", reply(201, {"token": "new"}))


def takes(http: FakeHttp, good: list[str], answer: Response) -> Callable[[str, str, object], Response]:
    """An answer only for a request with the token in good, else the 401 GitHub gives for one it doesn't know."""
    return lambda *_: (answer if http.requests[-1][3]["Authorization"] == f"Bearer {good[0]}"
                       else reply(401, {"message": "Bad credentials"}))


def test_a_token_github_no_longer_takes_is_replaced(app: _github.StoredApp) -> None:
    http, good = github_http(), ["tok"]
    http.on("GET", r"/repos/me/one$", takes(http, good, reply(200, {"private": True})))
    http.on("PATCH", r"/variables/X$", takes(http, good, reply(204)))
    client = gh(http, app)
    assert client.repo("me/one") == {"private": True}
    good[0] = "new"
    reinstalled(http)
    client.set_variable("me/one", "X", "1")   # sent again at once: GitHub did nothing for the first
    assert [r[2] for r in http.calls("PATCH", "/variables/X$")] == [{"name": "X", "value": "1"}] * 2
    assert client.repo("me/one") == {"private": True}
    assert len(http.calls("GET", "/repos/me/one$")) == 2   # the new token is kept
    assert len(http.calls("POST", "access_tokens")) == 2


def test_a_call_github_never_signs_in_is_sent_twice_at_most(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/repos/me/one$", reply(401, {"message": "Bad credentials"}))
    with pytest.raises(GitHubError, match="HTTP 401"):
        gh(http, app).repo("me/one")
    assert len(http.calls("GET", "/repos/me/one$")) == 2


def test_a_token_another_thread_renewed_meanwhile_is_kept(app: _github.StoredApp) -> None:
    http, good = github_http(), ["new"]
    client = gh(http, app)
    renewing = [True]

    def answer(method: str, url: str, json: object) -> Response:
        if renewing[0]:   # while this request is on its way with the old token, another call renews it
            renewing[0] = False
            reinstalled(http)
            client.repo("me/two")
            return reply(401, {"message": "Bad credentials"})
        return takes(http, good, reply(200, {"private": True}))(method, url, json)

    http.on("GET", r"/repos/me/two$", takes(http, good, reply(200, {"private": True})))
    http.on("GET", r"/repos/me/one$", answer)
    assert client.repo("me/one") == {"private": True}
    assert len(http.calls("POST", "access_tokens")) == 2   # the first, and the other call's


def test_the_app_must_have_one_installation(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/app/installations$", reply(200, []))
    with pytest.raises(GitHubError, match="0 installations"):
        gh(http, app).repo("me/one")


def test_an_app_installed_on_another_account_is_refused(app: _github.StoredApp) -> None:
    """A private App can be installed only on its owner; one made public could be installed by anyone. runshed
    never serves that account's repos."""
    http = github_http().on("GET", r"/app/installations$", reply(200, [{"id": 7, "account": {"login": "them"}}]))
    with pytest.raises(GitHubError, match="installed on them, not on me, which owns it"):
        gh(http, app).repo("me/one")
    assert not http.calls("POST", "access_tokens")


def org_http(pem_apps: dict[int, str]) -> FakeHttp:
    """Two Apps: 42 owned by me, 43 by the organization acme, each installed on its owner, each with its token. A
    JWT names its App in its claims (iss)."""
    import json

    def app_of(headers: dict[str, str]) -> int:
        claims = headers["Authorization"].split()[1].split(".")[1]
        return int(json.loads(base64.urlsafe_b64decode(claims + "==="))["iss"])

    http = FakeHttp()

    def answer(method: str, url: str, _json: object) -> object:
        app_id = app_of(http.requests[-1][3])
        owner = pem_apps[app_id]
        if url.endswith("/app"):
            return reply(200, {"slug": f"runshed-{owner}", "owner": {"login": owner, "type": "Organization" if
                                                                     owner == "acme" else "User"},
                               "permissions": {}})
        if url.endswith("/app/installations"):
            return reply(200, [{"id": app_id * 10, "account": {"login": owner}}])
        return reply(201, {"token": f"tok-{owner}"})

    http.on("GET", r"/app$", answer)
    http.on("GET", r"/app/installations$", answer)
    http.on("POST", r"/access_tokens$", answer)
    http.on("GET", r"/installation/repositories\?", lambda *_: reply(200, {"repositories": [
        {"full_name": f"{'me' if http.requests[-1][3]['Authorization'] == 'Bearer tok-me' else 'acme'}/one",
         "private": True},
        {"full_name": "someone/else", "private": True}]}))   # not the owner's: never served
    http.on("GET", r"/repos/[^/]+/one$", reply(200, {"private": True}))
    return http


def test_each_account_is_served_through_its_own_app(tmp_path: Path, pem: str) -> None:
    mine, acme = _github.store(tmp_path, 42, pem), _github.store(tmp_path, 43, pem)
    http = org_http({42: "me", 43: "acme"})
    client = GitHub(http, [mine, acme], clock=lambda: 1_000_000.0)
    assert client.installed_repos() == {"me/one": True, "acme/one": True}
    assert client.app_for("ACME") == acme and client.app_for("me") == mine and client.app_for("other") is None
    client.repo("acme/one")
    client.repo("me/one")
    tokens = {r[1].rsplit("/", 2)[-2]: r[3]["Authorization"] for r in http.requests if r[1].endswith("/one")}
    assert tokens == {"acme": "Bearer tok-acme", "me": "Bearer tok-me"}
    assert [i.organization for i in client.apps()] == [False, True]
    assert len(http.calls("POST", "access_tokens")) == 2   # one token each, reused


def test_no_app_at_all_is_a_settings_problem() -> None:
    with pytest.raises(SettingsError, match="run runshed app"):
        GitHub(FakeHttp(), [])


def test_a_get_is_cached_by_etag(app: _github.StoredApp) -> None:
    answers = [reply(200, {"private": True}, {"ETag": '"v1"'}), reply(304)]
    http = github_http().on("GET", r"/repos/me/one$", lambda *_: answers.pop(0))
    client = gh(http, app)
    assert client.repo("me/one") == {"private": True}
    assert client.repo("me/one") == {"private": True}
    assert http.calls("GET", "/repos/me/one$")[1][3]["If-None-Match"] == '"v1"'


def test_only_the_answers_used_last_are_kept(app: _github.StoredApp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_github, "CACHED_ANSWERS", 2)
    http = github_http().on("GET", r"/repos/me/\w+$", lambda *_: (
        reply(304) if "If-None-Match" in http.requests[-1][3] else reply(200, {"private": True}, {"ETag": '"v1"'})))
    client = gh(http, app)
    for name in ("a", "b", "a", "c", "a", "b"):   # c takes the place of b: a was used after it
        assert client.repo(f"me/{name}") == {"private": True}
    assert [(r[1][-1], "If-None-Match" in r[3]) for r in http.calls("GET", r"/repos/me/\w+$")] == [
        ("a", False), ("b", False), ("a", True), ("c", False), ("a", True), ("b", False)]


def test_errors_say_what_failed(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/repos/me/one$", reply(403, {"message": "no"}))
    with pytest.raises(GitHubError, match="HTTP 403"):
        gh(http, app).repo("me/one")


def test_an_answer_that_isnt_json_is_a_github_error(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/repos/me/one$", reply(200, b"<html>a proxy's sign-in page</html>"))
    with pytest.raises(GitHubError, match="HTTP 200 with an answer that isn't JSON"):
        gh(http, app).repo("me/one")


def test_queued_jobs_come_from_queued_and_running_runs(app: _github.StoredApp) -> None:
    http = github_http()
    http.on("GET", r"runs\?status=queued", reply(200, {"workflow_runs": [{"id": 1}]}))
    http.on("GET", r"runs\?status=in_progress", reply(200, {"workflow_runs": [{"id": 2}]}))
    http.on("GET", r"runs/1/jobs", reply(200, {"jobs": [{"id": 10, "status": "queued", "name": "a",
                                                         "labels": ["self-hosted", "Runshed-Windows"]}]}))
    http.on("GET", r"runs/2/jobs", reply(200, {"jobs": [{"id": 20, "status": "completed", "labels": []},
                                                        {"id": 21, "status": "queued", "labels": ["ubuntu-24.04"]},
                                                        {"id": 22, "status": "in_progress", "runner_name": "r1"},
                                                        {"id": 23, "status": "in_progress", "runner_name": None}]}))
    jobs = gh(http, app).active_jobs("me/one")
    assert [(j.job_id, j.run_id, j.labels) for j in jobs.queued] == [
        (10, 1, ("self-hosted", "runshed-windows")), (21, 2, ("ubuntu-24.04",))]
    assert jobs.running == {"r1"}


def queued(n: int) -> dict[str, Any]:
    return {"id": n, "status": "queued", "labels": ["self-hosted", "runshed-linux"]}


@pytest.mark.parametrize(("before", "requests"), [(98, 1), (100, 2), (250, 3)])
def test_a_queued_job_past_a_runs_first_100_is_seen(app: _github.StoredApp, before: int, requests: int) -> None:
    listed = [*({"id": n, "status": "completed"} for n in range(before)), queued(1000)]

    def page(_method: str, url: str, _json: object) -> Response:
        query = dict(parse_qsl(urlsplit(url).query))
        size, start = int(query["per_page"]), int(query["page"]) - 1
        return reply(200, {"jobs": listed[start * size:(start + 1) * size]})

    http = github_http()
    http.on("GET", r"runs\?status=queued", reply(200, {"workflow_runs": []}))
    http.on("GET", r"runs\?status=in_progress", reply(200, {"workflow_runs": [{"id": 1}]}))
    http.on("GET", r"runs/1/jobs", page)
    assert [j.job_id for j in gh(http, app).active_jobs("me/one").queued] == [1000]
    assert len(http.calls("GET", r"runs/1/jobs")) == requests


def test_a_job_that_two_pages_list_counts_once_as_it_was_read_last(app: _github.StoredApp,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_github, "PAGE", 2)
    pages = {"1": [queued(12), queued(11)], "2": [queued(11), {"id": 12, "status": "completed"}], "3": []}
    http = github_http().on("GET", r"runs\?status=", reply(200, {"workflow_runs": [{"id": 1}]}))
    http.on("GET", r"runs/1/jobs", lambda _m, url, _j: reply(200, {"jobs": pages[url.rsplit("page=", 1)[1]]}))
    assert [j.job_id for j in gh(http, app).active_jobs("me/one").queued] == [11]


def test_a_run_that_starts_between_the_two_lists_has_its_queued_job_once(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"runs\?status=(queued|in_progress)", reply(200, {"workflow_runs": [{"id": 1}]}))
    http.on("GET", r"runs/1/jobs", reply(200, {"jobs": [queued(10)]}))
    jobs = gh(http, app).active_jobs("me/one")
    assert [j.job_id for j in jobs.queued] == [10] and [run.run_id for run in jobs.runs] == [1]
    asked = [urlsplit(r[1]).path.rsplit("/", 1)[1] for r in http.requests if "/runs" in r[1]]
    assert asked == ["runs", "runs", "jobs"]   # its jobs are read after both lists: the later answer


def test_runners_jit_and_delete(app: _github.StoredApp) -> None:
    http = github_http()
    http.on("GET", r"/actions/runners\?", reply(200, {"runners": [
        {"id": 3, "name": "r", "status": "online", "busy": True,
         "labels": [{"id": 1, "name": "self-hosted", "type": "read-only"}, {"id": 2, "name": "Runshed-Linux"}, "x"]},
        {"id": 5, "name": "s", "status": "offline", "busy": False}]}))
    http.on("POST", r"generate-jitconfig$", reply(201, {"runner": {"id": 4}, "encoded_jit_config": "abc="}))
    http.on("DELETE", r"/actions/runners/4$", reply(404))
    client = gh(http, app)
    listed = client.runners("me/one")
    assert listed[0].busy and listed[0].labels == ("self-hosted", "runshed-linux")
    assert not listed[1].online and listed[1].labels == ()
    jit = client.jit_runner("me/one", "runshed-pc-windows-1", ["runshed-windows"])
    assert (jit.runner_id, jit.config) == (4, "abc=")
    assert http.calls("POST", "generate-jitconfig")[0][2]["labels"] == ["runshed-windows"]
    client.delete_runner("me/one", 4)  # already gone: fine
    http.on("POST", r"generate-jitconfig$", reply(201, {"runner": {"id": 4}}))
    with pytest.raises(GitHubError, match="no runner or config"):
        client.jit_runner("me/one", "x", ["y"])


def test_set_variable_updates_or_creates(app: _github.StoredApp) -> None:
    http = github_http().on("PATCH", r"/variables/X$", reply(204))
    gh(http, app).set_variable("me/one", "X", "1")
    assert not http.calls("POST", "/variables$")
    http.on("PATCH", r"/variables/X$", reply(404)).on("POST", r"/variables$", reply(201))
    gh(http, app).set_variable("me/one", "X", "2")
    assert http.calls("POST", "/variables$")[0][2] == {"name": "X", "value": "2"}
    http.on("POST", r"/variables$", reply(403))
    with pytest.raises(GitHubError, match="setting X"):
        gh(http, app).set_variable("me/one", "X", "3")


def test_the_app_stored_first_stays_where_it_is(tmp_path: Path, pem: str) -> None:
    """Before one App per account: github-app/app-id and github-app/key.pem. A running service reads that key, so
    it isn't moved; a new key of the same App replaces it there."""
    folder = tmp_path / "github-app"
    folder.mkdir()
    (folder / "app-id").write_text("5\n", encoding="utf-8")
    (folder / "key.pem").write_text(pem, encoding="utf-8")
    first = _github.StoredApp(5, folder / "key.pem")
    assert _github.stored(tmp_path) == [first]
    assert _github.store(tmp_path, 5, pem) == first
    org = _github.store(tmp_path, 8, pem)
    assert _github.stored(tmp_path) == [first, org]


def test_remove_deletes_one_app_in_either_layout(tmp_path: Path, pem: str) -> None:
    folder = tmp_path / "github-app"
    folder.mkdir()
    (folder / "app-id").write_text("5\n", encoding="utf-8")
    (folder / "key.pem").write_text(pem, encoding="utf-8")
    [first] = _github.stored(tmp_path)
    org, other = _github.store(tmp_path, 8, pem), _github.store(tmp_path, 9, pem)
    for app in (first, org):   # a write that was cut off: a key too
        (app.key_file.parent / "key.pem.tmp").write_text(pem, encoding="utf-8")
    _github.remove(tmp_path, 8)
    assert _github.stored(tmp_path) == [first, other] and not org.key_file.parent.exists()
    _github.remove(tmp_path, 5)
    assert _github.stored(tmp_path) == [other] and [p.name for p in folder.iterdir()] == ["9"]


def test_remove_deletes_an_app_stored_in_both_layouts(tmp_path: Path, pem: str) -> None:
    folder = _github.store(tmp_path, 5, pem).key_file.parent.parent
    (folder / "app-id").write_text("5\n", encoding="utf-8")
    (folder / "key.pem").write_text(pem, encoding="utf-8")
    _github.remove(tmp_path, 5)
    assert _github.stored(tmp_path) == [] and list(folder.iterdir()) == []


def test_fingerprint_is_the_public_keys_whatever_the_file_looks_like(pem: str) -> None:
    found = _github.fingerprint(pem)
    # As GitHub's docs work it out with openssl: the SHA-256 of the public key's DER, which its PEM holds as base64
    public = _github.load_key(pem).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    der = base64.b64decode("".join(public.splitlines()[1:-1]))
    assert found == f"SHA256:{base64.b64encode(hashlib.sha256(der).digest()).decode()}"
    pkcs1 = _github.load_key(pem).private_bytes(serialization.Encoding.PEM,   # how GitHub writes it
                                                serialization.PrivateFormat.TraditionalOpenSSL,
                                                serialization.NoEncryption()).decode()
    assert pkcs1 != pem and _github.fingerprint(pkcs1) == found


def test_accepted_is_what_the_apps_one_installation_may_do(app: _github.StoredApp) -> None:
    def accepted(installations: object) -> dict[str, str] | None:
        return gh(github_http().on("GET", r"/app/installations$", reply(200, installations)), app).accepted(app)

    assert accepted([{"id": 7, "permissions": {"metadata": "read", "actions": "write"}}]) == {
        "metadata": "read", "actions": "write"}
    assert accepted([{"id": 7}]) is None   # GitHub listed none: nothing is claimed
    assert accepted([]) is None and accepted([{"id": 7, "permissions": {}}, {"id": 8, "permissions": {}}]) is None


def test_apps_dispatch_and_runs(app: _github.StoredApp) -> None:
    http = github_http()
    http.on("POST", r"/dispatches$", reply(200, {"workflow_run_id": 7, "run_url": "api", "html_url": "page"}))
    client = gh(http, app)
    [info] = client.apps()
    assert (info.slug, info.owner, info.organization) == ("runshed", "me", False)
    assert info.permissions["administration"] == "write"
    assert len(http.calls("GET", "/app$")) == 1 and client.apps() == [info]   # read once
    assert client.dispatch("me/one", "p.yml", "main", {"system": "windows"}) == (7, "page")
    [(_, _, body, _)] = http.calls("POST", r"/dispatches$")
    assert body == {"ref": "main", "inputs": {"system": "windows"}, "return_run_details": True}
    for answer in (reply(204), reply(200, {"workflow_run_id": "7"})):   # no run ID: never a guess at the run
        http.on("POST", r"/dispatches$", answer)
        with pytest.raises(GitHubError, match="didn't say which run it started"):
            client.dispatch("me/one", "p.yml", "main", {"system": "windows"})


def test_variables_runs_cancel_and_rerun(app: _github.StoredApp) -> None:
    http = github_http()
    http.on("GET", r"/actions/variables/RUNSHED_MACOS_SEEN$", reply(200, {"name": "x", "value": "123"}))
    http.on("GET", r"/actions/runs/5$", reply(200, {"status": "completed", "run_attempt": 2}))
    http.on("GET", r"/actions/runs/6$", reply(200, {"status": "queued"}))
    http.on("POST", r"/actions/runs/5/cancel$", reply(409, {"message": "Cannot cancel a completed run"}))
    http.on("POST", r"/actions/runs/5/rerun$", reply(201, {}))
    gh = _github.GitHub(http, [app])
    assert gh.variable("me/one", "RUNSHED_MACOS_SEEN") == "123"
    assert gh.variable("me/one", "RUNSHED_OTHER") is None
    assert gh.run_state("me/one", 5) == ("completed", 2)
    assert gh.run_state("me/one", 6) == ("queued", 0)
    gh.cancel_run("me/one", 5)
    gh.rerun("me/one", 5)
    assert [r[1].rsplit("/", 1)[-1] for r in http.requests if r[0] == "POST" and "/runs/" in r[1]] == [
        "cancel", "rerun"]


def test_queued_at_is_read_from_the_job() -> None:
    assert _github._timestamp("2026-12-12T21:00:00Z") == 1797109200.0
    assert _github._timestamp(None) == 0.0 and _github._timestamp("soon") == 0.0


def test_installed_repos_reads_every_page(app: _github.StoredApp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_github, "PAGE", 2)   # a full page asks for the next; a short one ends the list
    pages = {"1": [{"full_name": "me/a", "private": True}, {"full_name": "me/b", "private": False}],
             "2": [{"full_name": "me/c", "private": True},
                   {"full_name": "me/old", "private": True, "archived": True}], "3": []}
    http = github_http().on("GET", r"/installation/repositories\?", lambda _m, url, _j: reply(200, {
        "repositories": pages[url.rsplit("page=", 1)[1]]}))
    assert gh(http, app).installed_repos() == {"me/a": True, "me/b": False, "me/c": True}
    assert len(http.calls("GET", r"/installation/repositories\?")) == 3


def test_installed_repos_fails_on_an_odd_answer(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/installation/repositories\?", reply(200, {"total_count": 1}))
    with pytest.raises(GitHubError, match="not what it should be"):
        gh(http, app).installed_repos()


def test_served_keeps_private_repos_narrowed_by_the_list() -> None:
    installed = {"me/b": True, "me/A": True, "me/open": False}
    assert _github.served(installed, ()) == _github.Served(("me/A", "me/b"), ("me/open",), ())
    assert _github.served(installed, ("me/a", "me/open", "me/x")) == _github.Served(("me/A",), ("me/open",),
                                                                                   ("me/x",))
    assert _github.install_url("runshed") == "https://github.com/apps/runshed/installations/new"


def test_each_listed_run_keeps_what_says_whether_a_newer_one_replaces_it(app: _github.StoredApp) -> None:
    http = github_http()
    http.on("GET", r"runs\?status=queued", reply(200, {"workflow_runs": [
        {"id": 1, "workflow_id": 7, "run_number": 31, "event": "pull_request", "head_branch": "feature-x",
         "head_sha": "abc", "name": "CI", "head_repository": {"full_name": "me/one"}, "run_attempt": 2,
         "pull_requests": [{"number": 45, "head": {"ref": "feature-x"}}, {"number": 46}, {"id": 9}, "x"]},
        {"id": 2, "workflow_id": 7, "run_number": 32, "event": "push", "head_branch": None, "head_sha": None,
         "head_repository": None, "pull_requests": None}]}))
    http.on("GET", r"runs\?status=in_progress", reply(200, {"workflow_runs": [{"id": 2}, {"id": 3}]}))
    http.on("GET", r"runs/[23]/jobs", reply(200, {"jobs": []}))
    http.on("GET", r"runs/1/jobs", reply(200, {"jobs": [{"id": 10, "status": "queued", "labels": ["self-hosted"]}]}))
    jobs = gh(http, app).active_jobs("me/one")
    first, second, third = jobs.runs   # one that changed lists in between is there once, as it was listed last
    assert first == _github.Run(1, 7, 31, "pull_request", "feature-x", "abc", "me/one", "CI", (45, 46), 2)
    assert second == _github.Run(2) and third == _github.Run(3)
    assert {j.run_id for j in jobs.queued} == {1}   # which of the runs has a queued job


def test_a_pull_requests_mergeable_state_is_read_and_cached_by_etag(app: _github.StoredApp) -> None:
    answers = [reply(200, {"number": 45, "mergeable": None, "mergeable_state": "unknown"}, {"ETag": '"v1"'}),
               reply(200, {"number": 45, "mergeable": False, "mergeable_state": "dirty"}, {"ETag": '"v2"'}),
               reply(304), reply(200, {"number": 45, "mergeable": None})]
    http = github_http().on("GET", r"/repos/me/one/pulls/45$", lambda *_: answers.pop(0))
    client = gh(http, app)
    assert [client.mergeable_state("me/one", 45) for _ in range(4)] == ["unknown", "dirty", "dirty", ""]
    sent = [r[3].get("If-None-Match") for r in http.calls("GET", "/pulls/45$")]
    assert sent == [None, '"v1"', '"v2"', '"v2"']


def test_an_app_that_may_not_read_pull_requests_is_told_apart_from_other_errors(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/pulls/45$", reply(403, {"message": "Resource not accessible by integration"}))
    with pytest.raises(NoPermission, match="HTTP 403") as refused:
        gh(http, app).mergeable_state("me/one", 45)
    assert "GitHub accepts" not in str(refused.value)
    # GitHub names the permissions that would do in a header, which the error passes on
    http.on("GET", r"/pulls/45$", reply(403, {"message": "Resource not accessible by integration"},
                                        {"X-Accepted-GitHub-Permissions": "pull_requests=read"}))
    with pytest.raises(NoPermission, match=r"integration.* \(GitHub accepts: pull_requests=read\)$"):
        gh(http, app).mergeable_state("me/one", 45)
    for answer in (reply(403, {"message": "API rate limit exceeded for installation ID 7."}),
                   reply(404, {"message": "Not Found"}), reply(500)):
        http.on("GET", r"/pulls/45$", answer)
        with pytest.raises(GitHubError) as e:
            gh(http, app).mergeable_state("me/one", 45)
        assert not isinstance(e.value, NoPermission)


def test_the_list_of_installed_repos_names_each_ones_default_branch(app: _github.StoredApp) -> None:
    http = github_http().on("GET", r"/installation/repositories\?", reply(200, {"repositories": [
        {"full_name": "me/one", "private": True, "default_branch": "main"},
        {"full_name": "me/two", "private": True, "default_branch": "trunk"},
        {"full_name": "me/three", "private": True}]}))
    client = gh(http, app)
    assert client.default_branch("me/one") is None   # not listed yet, and never a call of its own
    client.installed_repos()
    assert [client.default_branch(f"me/{name}") for name in ("one", "two", "three")] == ["main", "trunk", None]
    assert not http.calls("GET", r"/repos/me/")
