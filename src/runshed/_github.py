"""runshed's GitHub App and the API calls the service makes with it.

The App's ID and private key live in the home folder (github-app/), never in a repo or a VM. It is installed on the
repos to serve, and its permissions are only what the service needs: Administration (write) to make single-use
runners, Actions (write) for queued jobs and the probe workflow, Variables (write) for the heartbeat.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ._errors import GitHubError, SettingsError
from ._http import Http, Response
from ._keys import private_dir, write_private

API = "https://api.github.com"
NEW_APP_URL = "https://github.com/settings/apps/new"
REPOS_PAGE = 100   # repos per page of the installation's list
PERMISSIONS = {"administration": "write", "actions": "write", "actions_variables": "write", "metadata": "read"}
# The same, in the words of GitHub's form, for an App made by hand
PERMISSIONS_TEXT = "Administration, Actions, Variables: Read and write; Metadata: Read-only"
_CODE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def manifest(name: str, redirect_url: str) -> dict[str, Any]:
    """The App's manifest: PERMISSIONS, no webhook, no events, installable only on your account."""
    return {
        "name": name,
        "url": "https://github.com/seanmccu/runshed",   # the App's homepage: required, and unused
        "hook_attributes": {"url": "https://example.com/unused", "active": False},
        "redirect_url": redirect_url,
        "public": False,
        "default_permissions": dict(PERMISSIONS),
        "default_events": [],
    }


def convert_manifest(http: Http, code: str, api: str = API) -> tuple[int, str, str]:
    """The new App's ID, slug and private key, for the code GitHub sent back after creating it from the manifest.
    A code works once, within an hour. The App's other secrets in the answer are dropped."""
    if not _CODE.fullmatch(code):
        raise GitHubError("GitHub sent back something that isn't a code")
    answer = http.request("POST", f"{api}/app-manifests/{code}/conversions", timeout=30, headers=_HEADERS)
    if not answer.ok:
        raise GitHubError(f"GitHub didn't hand over the new App: HTTP {answer.status} (a code works once, within "
                          "an hour; run runshed github again)")
    data = answer.json()
    app_id, slug, pem = (data.get(k) for k in ("id", "slug", "pem")) if isinstance(data, dict) else (None,) * 3
    if not isinstance(app_id, int) or not isinstance(slug, str) or not isinstance(pem, str) or not slug:
        raise GitHubError("GitHub's answer has no App ID, name and private key")
    return app_id, slug, pem


@dataclass(frozen=True)
class Served:
    """Which of the repos the App is installed on runshed serves."""
    repos: tuple[str, ...]     # served: private, and in [github] repos when that's set
    public: tuple[str, ...]    # would be served, but public: never served (anyone can open a pull request there)
    missing: tuple[str, ...]   # in [github] repos, but the App isn't installed on them


def served(installed: Mapping[str, bool], wanted: Sequence[str]) -> Served:
    """installed: each repo the App is installed on, and whether it's private. wanted: [github] repos; empty
    means all of them. GitHub's repo names ignore case."""
    by_name = {name.lower(): name for name in installed}
    if wanted:
        names = [by_name[w.lower()] for w in wanted if w.lower() in by_name]
        missing = tuple(w for w in wanted if w.lower() not in by_name)
    else:
        names, missing = sorted(installed, key=str.lower), ()
    return Served(tuple(n for n in names if installed[n]), tuple(n for n in names if not installed[n]), missing)


def install_url(slug: str) -> str:
    """Where you pick the repos the App is installed on."""
    return f"https://github.com/apps/{slug}/installations/new"


@dataclass(frozen=True)
class StoredApp:
    app_id: int
    key_file: Path


def app_dir(data_dir: Path) -> Path:
    return data_dir / "github-app"


def stored(data_dir: Path) -> StoredApp | None:
    """The App stored on this computer, or None."""
    folder = app_dir(data_dir)
    try:
        app_id = (folder / "app-id").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    key = folder / "key.pem"
    if not app_id.isdigit() or not key.is_file():
        return None
    return StoredApp(int(app_id), key)


def store(data_dir: Path, app_id: int, pem: str) -> StoredApp:
    """Keeps the App's ID and private key (only you can read them)."""
    if app_id <= 0:
        raise SettingsError(["the App ID is a number (the App's settings page, About)"])
    if "PRIVATE KEY-----" not in pem:
        raise SettingsError(["that is not a private key (a .pem from the App's settings page)"])
    load_key(pem)
    folder = private_dir(app_dir(data_dir))
    write_private(folder / "app-id", f"{app_id}\n")
    write_private(folder / "key.pem", pem.replace("\r\n", "\n"))
    return StoredApp(app_id, folder / "key.pem")


def forget(data_dir: Path) -> None:
    """Deletes the stored App ID and key (a key that turned out not to be the App's)."""
    for name in ("app-id", "key.pem"):
        (app_dir(data_dir) / name).unlink(missing_ok=True)


def load_key(pem: str) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError) as e:
        raise SettingsError([f"the App's private key can't be read: {e}"]) from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise SettingsError(["the App's private key is not an RSA key"])
    return key


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id: int, pem: str, now: float) -> str:
    """A JWT that signs in as the App (RS256): valid 9 minutes, backdated 60 seconds for clock drift."""
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iat": int(now) - 60, "exp": int(now) + 540, "iss": str(app_id)},
                             separators=(",", ":")).encode())
    signed = f"{header}.{claims}".encode()
    signature = load_key(pem).sign(signed, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64(signature)}"


@dataclass(frozen=True)
class QueuedJob:
    repo: str
    job_id: int
    run_id: int
    name: str
    labels: tuple[str, ...]
    queued_at: float = 0.0   # when it was queued (Unix time); 0 when GitHub didn't say


@dataclass(frozen=True)
class RunnerInfo:
    runner_id: int
    name: str
    online: bool
    busy: bool


@dataclass(frozen=True)
class Jit:
    runner_id: int
    config: str  # the encoded JIT config the runner starts with: one runner, one job


class GitHub:
    """GitHub's API as runshed's App, through its installation on your account. Safe to use from several threads.
    GET answers are cached with their ETag: GitHub doesn't count a 304 against the rate limit."""

    def __init__(self, http: Http, app: StoredApp, api: str = API, clock: Callable[[], float] = time.time) -> None:
        self._http = http
        self._app = app
        self._api = api
        self._clock = clock
        self._lock = threading.Lock()
        self._token: tuple[str, float] | None = None
        self._etags: dict[str, tuple[str, Any]] = {}

    # ---- signing in ----

    def _jwt(self) -> str:
        return app_jwt(self._app.app_id, self._app.key_file.read_text(encoding="utf-8"), self._clock())

    def _as_app(self, method: str, path: str) -> Any:
        answer = self._http.request(method, self._api + path, timeout=30,
                                    headers={**_HEADERS, "Authorization": f"Bearer {self._jwt()}"})
        if not answer.ok:
            raise GitHubError(f"GitHub, {method} {path}: HTTP {answer.status} {answer.text[:300]}")
        return answer.json()

    def slug(self) -> str:
        """The App's name on GitHub."""
        data = self._as_app("GET", "/app")
        if not isinstance(data, dict) or not data.get("slug"):
            raise GitHubError("GitHub didn't name the App")
        return str(data["slug"])

    def granted(self) -> dict[str, str]:
        """The permissions the App has on GitHub."""
        data = self._as_app("GET", "/app")
        perms = data.get("permissions") if isinstance(data, dict) else None
        return {str(k): str(v) for k, v in perms.items()} if isinstance(perms, dict) else {}

    def _installation_token(self) -> str:
        with self._lock:
            if self._token is not None and self._token[1] > self._clock() + 300:
                return self._token[0]
        installs = self._as_app("GET", "/app/installations")
        if not isinstance(installs, list) or len(installs) != 1 or not isinstance(installs[0], dict):
            count = len(installs) if isinstance(installs, list) else "no"
            raise GitHubError(f"the App has {count} installations; install it once, on your account, on the repos "
                              "to serve")
        answer = self._as_app("POST", f"/app/installations/{int(installs[0]['id'])}/access_tokens")
        token = answer.get("token") if isinstance(answer, dict) else None
        if not token:
            raise GitHubError("GitHub returned no installation token")
        with self._lock:
            self._token = (str(token), self._clock() + 3600)  # valid an hour; renewed 5 minutes early
        return str(token)

    def call(self, method: str, path: str, body: Any = None, *, ok_statuses: tuple[int, ...] = ()) -> Any:
        """A request as the App's installation. Raises GitHubError unless it succeeds (or its status is in
        ok_statuses, which returns None)."""
        cached = None
        if method == "GET":
            with self._lock:
                cached = self._etags.get(path)
        answer = self.send(method, path, body, etag=cached[0] if cached else None)
        if answer.status == 304 and cached is not None:
            return cached[1]
        if answer.status in ok_statuses:
            return None
        if not answer.ok:
            raise GitHubError(f"GitHub, {method} {path}: HTTP {answer.status} {answer.text[:300]}")
        data = answer.json()
        etag = {k.lower(): v for k, v in answer.headers.items()}.get("etag")
        if method == "GET" and etag:
            with self._lock:
                self._etags[path] = (etag, data)
        return data

    def send(self, method: str, path: str, body: Any = None, *, etag: str | None = None) -> Response:
        """The request as the App's installation, and GitHub's answer as it came."""
        headers = {**_HEADERS, "Authorization": f"Bearer {self._installation_token()}"}
        if etag:
            headers["If-None-Match"] = etag
        return self._http.request(method, self._api + path, json=body, headers=headers, timeout=30)

    # ---- what the service asks ----

    def repo(self, repo: str) -> dict[str, Any]:
        data = self.call("GET", f"/repos/{repo}")
        if not isinstance(data, dict):
            raise GitHubError(f"GitHub's answer about {repo} is not what it should be")
        return data

    def is_private(self, repo: str) -> bool:
        return bool(self.repo(repo).get("private"))

    def installed_repos(self) -> dict[str, bool]:
        """The repos the App is installed on: each one's owner/name, and whether it's private. An archived repo is
        left out: it runs no jobs, and its variables can't be written."""
        found: dict[str, bool] = {}
        page = 1
        while True:
            data = self.call("GET", f"/installation/repositories?per_page={REPOS_PAGE}&page={page}")
            repos = data.get("repositories") if isinstance(data, dict) else None
            if not isinstance(repos, list):
                raise GitHubError("GitHub's list of the App's repos is not what it should be")
            for repo in repos:
                if isinstance(repo, dict) and repo.get("full_name") and not repo.get("archived"):
                    found[str(repo["full_name"])] = bool(repo.get("private"))
            if len(repos) < REPOS_PAGE:
                return found
            page += 1

    def queued_jobs(self, repo: str) -> list[QueuedJob]:
        """The repo's queued jobs. A run is in progress once its first job (the pick job) has started, so queued
        jobs are looked for in queued and in-progress runs."""
        jobs: list[QueuedJob] = []
        for status in ("queued", "in_progress"):
            runs = self.call("GET", f"/repos/{repo}/actions/runs?status={status}&per_page=50")
            for run in runs.get("workflow_runs", []) if isinstance(runs, dict) else []:
                path = f"/repos/{repo}/actions/runs/{int(run['id'])}/jobs?filter=latest&per_page=100"
                listed = self.call("GET", path)
                for job in listed.get("jobs", []) if isinstance(listed, dict) else []:
                    if job.get("status") == "queued":
                        jobs.append(QueuedJob(repo, int(job["id"]), int(run["id"]), str(job.get("name", "")),
                                              tuple(str(label).lower() for label in job.get("labels", [])),
                                              _timestamp(job.get("created_at"))))
        return jobs

    def runners(self, repo: str) -> list[RunnerInfo]:
        data = self.call("GET", f"/repos/{repo}/actions/runners?per_page=100")
        return [RunnerInfo(int(r["id"]), str(r["name"]), r.get("status") == "online", bool(r.get("busy")))
                for r in (data.get("runners", []) if isinstance(data, dict) else [])]

    def jit_runner(self, repo: str, name: str, labels: list[str]) -> Jit:
        """A single-use runner for the repo: registered now, deleted by GitHub after its one job."""
        data = self.call("POST", f"/repos/{repo}/actions/runners/generate-jitconfig",
                         {"name": name, "runner_group_id": 1, "labels": labels, "work_folder": "_work"})
        runner = data.get("runner") if isinstance(data, dict) else None
        config = data.get("encoded_jit_config") if isinstance(data, dict) else None
        if not isinstance(runner, dict) or not isinstance(config, str) or not config:
            raise GitHubError(f"GitHub's answer for a new runner in {repo} has no runner or config")
        return Jit(int(runner["id"]), config)

    def delete_runner(self, repo: str, runner_id: int) -> None:
        """Removes a runner's registration; one already gone is fine."""
        self.call("DELETE", f"/repos/{repo}/actions/runners/{runner_id}", ok_statuses=(404,))

    def set_variable(self, repo: str, name: str, value: str) -> None:
        """Sets a repo's Actions variable, creating it the first time."""
        body = {"name": name, "value": value}
        answer = self.send("PATCH", f"/repos/{repo}/actions/variables/{name}", body)
        if answer.status == 404:
            answer = self.send("POST", f"/repos/{repo}/actions/variables", body)
        if not answer.ok:
            raise GitHubError(f"GitHub, setting {name} in {repo}: HTTP {answer.status} {answer.text[:300]}")

    def delete_variable(self, repo: str, name: str) -> None:
        """Deletes a repo's Actions variable; one that isn't there is fine."""
        self.call("DELETE", f"/repos/{repo}/actions/variables/{name}", ok_statuses=(404,))

    def variable(self, repo: str, name: str) -> str | None:
        """A repo's Actions variable, or None when it has none by that name."""
        data = self.call("GET", f"/repos/{repo}/actions/variables/{name}", ok_statuses=(404,))
        return str(data.get("value", "")) if isinstance(data, dict) else None

    def run_status(self, repo: str, run_id: int) -> str:
        """queued, in_progress, completed, ..."""
        data = self.call("GET", f"/repos/{repo}/actions/runs/{run_id}")
        return str(data.get("status", "")) if isinstance(data, dict) else ""

    def cancel_run(self, repo: str, run_id: int) -> None:
        """Cancels a workflow run; one that has already finished is fine."""
        self.call("POST", f"/repos/{repo}/actions/runs/{run_id}/cancel", ok_statuses=(202, 409))

    def rerun(self, repo: str, run_id: int) -> None:
        """Runs a finished workflow run again, all its jobs, with the repo's variables as they are now."""
        self.call("POST", f"/repos/{repo}/actions/runs/{run_id}/rerun", ok_statuses=(201,))

    def dispatch(self, repo: str, workflow: str, ref: str, inputs: dict[str, str]) -> None:
        self.call("POST", f"/repos/{repo}/actions/workflows/{quote(workflow)}/dispatches",
                  {"ref": ref, "inputs": inputs}, ok_statuses=(204,))

    def run_jobs(self, repo: str, run_id: int) -> list[dict[str, Any]]:
        data = self.call("GET", f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        return [j for j in jobs if isinstance(j, dict)]

    def workflow_runs(self, repo: str, workflow: str) -> list[dict[str, Any]]:
        data = self.call("GET", f"/repos/{repo}/actions/workflows/{quote(workflow)}/runs?event=workflow_dispatch"
                                "&per_page=10")
        runs = data.get("workflow_runs", []) if isinstance(data, dict) else []
        return [r for r in runs if isinstance(r, dict)]


def _timestamp(text: object) -> float:
    """GitHub's ISO 8601 time as Unix time; 0 when it isn't one."""
    if not isinstance(text, str):
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
