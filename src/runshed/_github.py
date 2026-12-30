"""runshed's GitHub Apps and the API calls the service makes with them.

One App per account: yours, and each organization whose repos it serves. Each App is private, so GitHub lets only
the account that owns it install it, and runshed refuses one installed anywhere else. Each App's ID and private
key live in the home folder (github-app/), never in a repo or a VM. An App is installed on the repos to serve, and
its permissions are only what the service needs: Administration (write) to make single-use runners, Actions (write)
for queued jobs and the probe workflow, Variables (write) for the heartbeat, Pull requests (read) to see whether a
queued run's pull request has a merge conflict.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ._errors import GitHubError, NoPermission, SettingsError
from ._http import Http, Response
from ._keys import private_dir, write_private

API = "https://api.github.com"
NEW_APP_URL = "https://github.com/settings/apps/new"
APPS_URL = "https://github.com/settings/apps"
PAGE = 100   # items per page of a list read to its end: the most GitHub gives
CACHED_ANSWERS = 1000   # GET answers kept for their ETag: many times what one pass over the repos reads
PERMISSIONS = {"administration": "write", "actions": "write", "actions_variables": "write", "metadata": "read",
               "pull_requests": "read"}
# The same, in the words of GitHub's form, for an App made by hand
PERMISSIONS_TEXT = "Administration, Actions, Variables: Read and write; Metadata, Pull requests: Read-only"
# Only the check for merge conflicts needs this one ([service] cancel_conflicted_runs): an App made before runshed
# asked for it works without it, and that check is skipped
PULLS_PERMISSION = "pull_requests"
# What GitHub answers, with a 403, when the App's installation lacks the permission a call needs. A 403 can also be a
# rate limit, which says so in other words
_NO_PERMISSION = "resource not accessible by integration"
_CODE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def new_app_url(org: str | None = None) -> str:
    """Where GitHub creates an App from a manifest: one your account owns, or (org) one the organization owns."""
    return NEW_APP_URL if org is None else f"https://github.com/organizations/{org}/settings/apps/new"


def apps_url(org: str | None = None) -> str:
    """The list of the Apps your account owns, or (org) the organization owns."""
    return APPS_URL if org is None else f"https://github.com/organizations/{org}/settings/apps"


def manifest(name: str, redirect_url: str) -> dict[str, Any]:
    """The App's manifest: PERMISSIONS, no webhook, no events, installable only on the account that owns it."""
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
    answer = http.request("POST", f"{api}/app-manifests/{code}/conversions", timeout=30, headers=_HEADERS,
                          secret=code)   # until it's used, it gets the App's private key
    if not answer.ok:
        raise GitHubError(f"GitHub didn't hand over the new App: HTTP {answer.status} (a code works once, within "
                          "an hour; run runshed app again)")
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


def _first_layout(folder: Path) -> StoredApp | None:
    """The App stored before there was one per account: github-app/app-id and github-app/key.pem. It stays there
    (a running service reads its key from there), and a new key of the same App replaces it in place."""
    try:
        app_id = (folder / "app-id").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    key = folder / "key.pem"
    if not app_id.isdigit() or int(app_id) <= 0 or not key.is_file():
        return None
    return StoredApp(int(app_id), key)


def stored(data_dir: Path) -> list[StoredApp]:
    """The Apps stored on this computer, by ID: each in github-app/<ID>/key.pem, and one in the first layout."""
    folder = app_dir(data_dir)
    found: dict[int, StoredApp] = {}
    first = _first_layout(folder)
    if first is not None:
        found[first.app_id] = first
    if folder.is_dir():
        for sub in folder.iterdir():
            if sub.name.isdigit() and int(sub.name) > 0 and (sub / "key.pem").is_file():
                found.setdefault(int(sub.name), StoredApp(int(sub.name), sub / "key.pem"))
    return [found[app_id] for app_id in sorted(found)]


def check_key(app_id: int, pem: str) -> None:
    """Raises SettingsError when these can't be an App's ID and private key, whatever GitHub would say."""
    if app_id <= 0:
        raise SettingsError(["the App ID is a number (the App's settings page, About)"])
    if "PRIVATE KEY-----" not in pem:
        raise SettingsError(["that is not a private key (a .pem from the App's settings page)"])
    load_key(pem)


def store(data_dir: Path, app_id: int, pem: str) -> StoredApp:
    """Keeps an App's ID and private key (only you can read them), next to the Apps of other accounts. A new key
    of an App already stored replaces its old one."""
    check_key(app_id, pem)
    root = private_dir(app_dir(data_dir))
    first = _first_layout(root)
    key = first.key_file if first is not None and first.app_id == app_id else (
        private_dir(root / str(app_id)) / "key.pem")
    write_private(key, pem.replace("\r\n", "\n"))
    return StoredApp(app_id, key)


def remove(data_dir: Path, app_id: int) -> None:
    """Deletes an App's ID and private key from this computer, in either layout. The other Apps stay."""
    root = app_dir(data_dir)
    first = _first_layout(root)
    if first is not None and first.app_id == app_id:
        (root / "key.pem.tmp").unlink(missing_ok=True)   # a write that was cut off (write_private): a key too
        first.key_file.unlink()
        (root / "app-id").unlink()
    if (root / str(app_id)).is_dir():
        shutil.rmtree(root / str(app_id))


def fingerprint(pem: str) -> str:
    """What GitHub calls this key on the App's settings page, which lists one key per computer."""
    public = load_key(pem).public_key().public_bytes(serialization.Encoding.DER,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo)
    return f"SHA256:{base64.b64encode(hashlib.sha256(public).digest()).decode()}"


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
class Run:
    """A queued or in-progress workflow run, as GitHub's list of runs gives it."""

    run_id: int
    workflow_id: int = 0
    run_number: int = 0            # counts up with each run of its workflow
    event: str = ""                # what started it: push, pull_request, schedule, workflow_dispatch, ...
    head_branch: str = ""          # the branch it runs for: a pull request's own branch
    head_sha: str = ""             # the commit it runs for: a newer push has another
    head_repo: str = ""            # the repo that branch is in: a fork's, for a pull request from one
    workflow: str = ""             # the workflow's name, for the log
    pulls: tuple[int, ...] = ()    # the open pull requests from its branch, by number; none from a fork
    attempt: int = 0               # 1, and one more each time someone, or the stranded rescue, runs it again


@dataclass(frozen=True)
class ActiveJobs:
    """A repo's jobs in queued and in-progress runs."""

    queued: list[QueuedJob]
    running: frozenset[str] = frozenset()   # the runners running the in-progress jobs, by name
    runs: tuple[Run, ...] = ()              # those runs; one with a queued job is the run_id of a job in queued


@dataclass(frozen=True)
class RunnerInfo:
    runner_id: int
    name: str
    online: bool
    busy: bool
    labels: tuple[str, ...] = ()   # lower case, as GitHub lists them: self-hosted, runshed-linux, ...


@dataclass(frozen=True)
class Jit:
    runner_id: int
    config: str  # the encoded JIT config the runner starts with: one runner, one job


@dataclass(frozen=True)
class AppInfo:
    """A stored App as GitHub knows it."""
    app_id: int
    slug: str
    owner: str                  # the account that owns it: the only one it may be installed on, whose repos it serves
    organization: bool          # whether that account is an organization
    permissions: dict[str, str]


def app_url(info: AppInfo) -> str:
    """The App's own settings page, with its private keys."""
    return f"{apps_url(info.owner if info.organization else None)}/{info.slug}"


_REPO_PATH = re.compile(r"/repos/([^/?]+)/")


class GitHub:
    """GitHub's API as runshed's Apps, one per account, each through its one installation, on the account that owns
    it. A repo's calls go through the App of the repo's owner. Safe to use from several threads.
    GET answers are cached with their ETag: GitHub doesn't count a 304 against the rate limit. The CACHED_ANSWERS used
    last are kept: each run has paths of its own, which nothing asks for once it's over."""

    def __init__(self, http: Http, apps: Sequence[StoredApp], api: str = API,
                 clock: Callable[[], float] = time.time) -> None:
        if not apps:
            raise SettingsError(["no GitHub App on this computer yet: run runshed app"])
        self._http = http
        self._apps = tuple(apps)
        self._api = api
        self._clock = clock
        self._lock = threading.Lock()
        self._infos: dict[int, AppInfo] = {}
        self._tokens: dict[int, tuple[str, float]] = {}
        self._etags: OrderedDict[tuple[int, str], tuple[str, Any]] = OrderedDict()   # the one used last at the end
        self._default_branches: dict[str, str] = {}   # each installed repo's, as installed_repos last listed them

    # ---- signing in ----

    def _jwt(self, app: StoredApp) -> str:
        return app_jwt(app.app_id, app.key_file.read_text(encoding="utf-8"), self._clock())

    def _as_app(self, app: StoredApp, method: str, path: str) -> Any:
        answer = self._http.request(method, self._api + path, timeout=30,
                                    headers={**_HEADERS, "Authorization": f"Bearer {self._jwt(app)}"})
        if not answer.ok:
            raise GitHubError(f"GitHub, {method} {path} as App {app.app_id}: HTTP {answer.status} "
                              f"{answer.text[:300]}")
        return answer.json()

    def info(self, app: StoredApp) -> AppInfo:
        """The App's name, owner and permissions on GitHub (read once)."""
        with self._lock:
            known = self._infos.get(app.app_id)
        if known is not None:
            return known
        data = self._as_app(app, "GET", "/app")
        owner = data.get("owner") if isinstance(data, dict) else None
        login = owner.get("login") if isinstance(owner, dict) else None
        if not isinstance(data, dict) or not data.get("slug") or not isinstance(login, str) or not login:
            raise GitHubError(f"GitHub didn't name App {app.app_id} or the account that owns it")
        perms = data.get("permissions")
        found = AppInfo(app.app_id, str(data["slug"]), login, isinstance(owner, dict) and
                        owner.get("type") == "Organization",
                        {str(k): str(v) for k, v in perms.items()} if isinstance(perms, dict) else {})
        with self._lock:
            self._infos[app.app_id] = found
        return found

    def accepted(self, app: StoredApp) -> dict[str, str] | None:
        """The permissions the App's installation has: what a call as the App may do. An App's own permissions
        (info) change when they're saved in its settings, but its installation keeps the old ones until the account
        it's installed on accepts the new. None when the App isn't installed exactly once, or GitHub lists none."""
        installs = self._as_app(app, "GET", "/app/installations")
        if not isinstance(installs, list) or len(installs) != 1 or not isinstance(installs[0], dict):
            return None
        perms = installs[0].get("permissions")
        return {str(k): str(v) for k, v in perms.items()} if isinstance(perms, dict) else None

    def apps(self) -> list[AppInfo]:
        """Each stored App as GitHub knows it. Raises GitHubError when one can't sign in."""
        return [self.info(app) for app in self._apps]

    def app_for(self, owner: str) -> StoredApp | None:
        """The App the account owner (yours, or an organization) owns, or None: the one its repos' calls go
        through. When two are stored for one account, the first. Raises GitHubError when none matches and one
        couldn't say who owns it."""
        failed: list[str] = []
        for app in self._apps:
            try:
                if self.info(app).owner.lower() == owner.lower():
                    return app
            except GitHubError as e:
                failed.append(str(e))
        if failed:
            raise GitHubError("; ".join(failed))
        return None

    def _serving(self) -> list[tuple[StoredApp, AppInfo]]:
        """The App each account's repos are served through: the first stored for it."""
        found: dict[str, tuple[StoredApp, AppInfo]] = {}
        for app in self._apps:
            info = self.info(app)
            found.setdefault(info.owner.lower(), (app, info))
        return list(found.values())

    def _route(self, path: str) -> StoredApp:
        """The App a call goes through: for a repo's path, its owner's App; else (or for a repo of an account with
        no App here, such as a public one it only reads) the first."""
        match = _REPO_PATH.match(path)
        app = self.app_for(match.group(1)) if match else None
        return app or self._apps[0]

    def _installation_token(self, app: StoredApp) -> str:
        with self._lock:
            token = self._tokens.get(app.app_id)
            if token is not None and token[1] > self._clock() + 300:
                return token[0]
        info = self.info(app)
        installs = self._as_app(app, "GET", "/app/installations")
        if not isinstance(installs, list) or len(installs) != 1 or not isinstance(installs[0], dict):
            count = len(installs) if isinstance(installs, list) else "no"
            raise GitHubError(f"App {info.slug} has {count} installations; install it once, on {info.owner}, on "
                              "the repos to serve")
        account = installs[0].get("account")
        login = account.get("login") if isinstance(account, dict) else None
        if not isinstance(login, str) or login.lower() != info.owner.lower():
            # A private App can't be installed elsewhere; one made public could be, by anyone. Never serve that.
            where = login if isinstance(login, str) and login else "an account GitHub didn't name"
            raise GitHubError(f"App {info.slug} is installed on {where}, not on "
                              f"{info.owner}, which owns it: runshed serves only the owner's repos (uninstall it "
                              "there, and keep the App private)")
        answer = self._as_app(app, "POST", f"/app/installations/{int(installs[0]['id'])}/access_tokens")
        token_text = answer.get("token") if isinstance(answer, dict) else None
        if not token_text:
            raise GitHubError("GitHub returned no installation token")
        with self._lock:
            # valid an hour; renewed 5 minutes early
            self._tokens[app.app_id] = (str(token_text), self._clock() + 3600)
        return str(token_text)

    def call(self, method: str, path: str, body: Any = None, *, ok_statuses: tuple[int, ...] = (),
             app: StoredApp | None = None) -> Any:
        """A request as an App's installation: app's, else the one _route picks. Raises GitHubError unless it
        succeeds (or its status is in ok_statuses, which returns None)."""
        app = app or self._route(path)
        key = (app.app_id, path)
        cached = None
        if method == "GET":
            with self._lock:
                cached = self._etags.get(key)
                if cached is not None:
                    self._etags.move_to_end(key)
        answer = self.send(method, path, body, etag=cached[0] if cached else None, app=app)
        if answer.status == 304 and cached is not None:
            return cached[1]
        if answer.status in ok_statuses:
            return None
        if not answer.ok:
            refused = answer.status == 403 and _NO_PERMISSION in answer.text.lower()
            # GitHub names the permissions that would do in a header: said too, since the body doesn't
            wants = {k.lower(): v for k, v in answer.headers.items()}.get("x-accepted-github-permissions")
            raise (NoPermission if refused else GitHubError)(
                f"GitHub, {method} {path}: HTTP {answer.status} {answer.text[:300]}"
                + (f" (GitHub accepts: {wants})" if refused and wants else ""))
        data = answer.json()
        etag = {k.lower(): v for k, v in answer.headers.items()}.get("etag")
        if method == "GET" and etag:
            with self._lock:
                self._etags[key] = (etag, data)
                self._etags.move_to_end(key)
                while len(self._etags) > CACHED_ANSWERS:
                    self._etags.popitem(last=False)
        return data

    def send(self, method: str, path: str, body: Any = None, *, etag: str | None = None,
             app: StoredApp | None = None) -> Response:
        """The request as an App's installation (app's, else the one _route picks), and GitHub's answer as it
        came. A 401 says GitHub no longer takes the token, as after the App was uninstalled and installed again: the
        request is sent once more, with a new one. That's safe for any method: GitHub did nothing for the first."""
        app = app or self._route(path)

        def answer(token: str) -> Response:
            headers = {**_HEADERS, "Authorization": f"Bearer {token}"}
            if etag:
                headers["If-None-Match"] = etag
            return self._http.request(method, self._api + path, json=body, headers=headers, timeout=30)

        token = self._installation_token(app)
        first = answer(token)
        if first.status != 401:
            return first
        with self._lock:
            if self._tokens.get(app.app_id, ("", 0.0))[0] == token:   # else another thread has renewed it already
                del self._tokens[app.app_id]
        return answer(self._installation_token(app))

    def _pages(self, path: str, key: str, app: StoredApp | None = None) -> Iterator[Any]:
        """Each item of a list GitHub gives in pages, under key in each answer. The next page is read only
        when one is full, so a short list costs one request."""
        page, joined = 1, "&" if "?" in path else "?"
        while True:
            data = self.call("GET", f"{path}{joined}per_page={PAGE}&page={page}", app=app)
            items = data.get(key) if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise GitHubError(f"GitHub's list of {key}, {path}, is not what it should be")
            yield from items
            if len(items) < PAGE:
                return
            page += 1

    # ---- what the service asks ----

    def repo(self, repo: str) -> dict[str, Any]:
        data = self.call("GET", f"/repos/{repo}")
        if not isinstance(data, dict):
            raise GitHubError(f"GitHub's answer about {repo} is not what it should be")
        return data

    def installed_repos(self) -> dict[str, bool]:
        """The repos the Apps are installed on, each through the App of its owner: each one's owner/name, and
        whether it's private. An archived repo is left out: it runs no jobs, and its variables can't be written.
        Raises GitHubError when an App can't list them, so a repo is never dropped because of a failed call. The
        list names each repo's default branch too, which default_branch then knows without a call of its own."""
        found: dict[str, bool] = {}
        branches: dict[str, str] = {}
        for app, info in self._serving():
            for repo in self._pages("/installation/repositories", "repositories", app):
                name = repo.get("full_name") if isinstance(repo, dict) else None
                # Only the owner's repos: an installation on the owner has no others
                if (isinstance(name, str) and name.split("/")[0].lower() == info.owner.lower()
                        and not repo.get("archived")):
                    found[name] = bool(repo.get("private"))
                    if isinstance(repo.get("default_branch"), str):
                        branches[name] = repo["default_branch"]
        with self._lock:
            self._default_branches = branches
        return found

    def default_branch(self, repo: str) -> str | None:
        """The repo's default branch as installed_repos last listed it, or None: not listed (yet). No call."""
        with self._lock:
            return self._default_branches.get(repo)

    def active_jobs(self, repo: str) -> ActiveJobs:
        """The repo's queued jobs, the runners running its jobs in progress, and the runs they belong to. A run is in
        progress once its first job (the pick job) has started, so queued jobs are looked for in queued and
        in-progress runs. A run that starts between the two lists is in both, so each run's jobs are read once, after
        both. Each job counts once too, as it was read last: a list that changes between two pages can repeat one."""
        jobs: dict[int, QueuedJob] = {}
        running: set[str] = set()
        found: dict[int, Run] = {}
        for status in ("queued", "in_progress"):
            runs = self.call("GET", f"/repos/{repo}/actions/runs?status={status}&per_page=50")
            for run in runs.get("workflow_runs", []) if isinstance(runs, dict) else []:
                found[int(run["id"])] = _run(run)
        for run_id in found:
            for job in self._pages(f"/repos/{repo}/actions/runs/{run_id}/jobs?filter=latest", "jobs"):
                job_id = int(job["id"])
                jobs.pop(job_id, None)
                if job.get("status") == "queued":
                    jobs[job_id] = QueuedJob(repo, job_id, run_id, str(job.get("name", "")),
                                             tuple(str(label).lower() for label in job.get("labels", [])),
                                             _timestamp(job.get("created_at")))
                elif job.get("status") == "in_progress" and job.get("runner_name"):
                    running.add(str(job["runner_name"]))
        return ActiveJobs(list(jobs.values()), frozenset(running), tuple(found.values()))

    def mergeable_state(self, repo: str, number: int) -> str:
        """What GitHub says about merging a pull request: "dirty" when it has a merge conflict, "clean", "behind",
        "blocked" and others when it has none, and "unknown" while GitHub works it out, which this read starts
        (also "" when it gave none). Cached with its ETag, as every read: one whose pull request and base branch
        haven't changed doesn't count against the rate limit. Raises NoPermission when the App may not read pull
        requests."""
        data = self.call("GET", f"/repos/{repo}/pulls/{number}")
        state = data.get("mergeable_state") if isinstance(data, dict) else None
        return state if isinstance(state, str) else ""

    def runners(self, repo: str) -> list[RunnerInfo]:
        data = self.call("GET", f"/repos/{repo}/actions/runners?per_page=100")
        return [RunnerInfo(int(r["id"]), str(r["name"]), r.get("status") == "online", bool(r.get("busy")),
                           tuple(str(label.get("name", "")).lower() for label in r.get("labels", [])
                                 if isinstance(label, dict)))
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

    def run_state(self, repo: str, run_id: int, *, missing_ok: bool = False) -> tuple[str, int]:
        """The run's status (queued, in_progress, completed, ...) and its attempt, which a re-run adds one to.
        missing_ok: a 404 gives ("", 0), for a run GitHub has only just started: it can answer 404 for it for some
        seconds."""
        data = self.call("GET", f"/repos/{repo}/actions/runs/{run_id}", ok_statuses=(404,) if missing_ok else ())
        if not isinstance(data, dict):
            return "", 0
        attempt = data.get("run_attempt")
        return str(data.get("status", "")), attempt if isinstance(attempt, int) else 0

    def cancel_run(self, repo: str, run_id: int) -> None:
        """Cancels a workflow run; one that has already finished is fine."""
        self.call("POST", f"/repos/{repo}/actions/runs/{run_id}/cancel", ok_statuses=(202, 409))

    def rerun(self, repo: str, run_id: int) -> None:
        """Runs a finished workflow run again, all its jobs, with the repo's variables as they are now."""
        self.call("POST", f"/repos/{repo}/actions/runs/{run_id}/rerun", ok_statuses=(201,))

    def dispatch(self, repo: str, workflow: str, ref: str, inputs: dict[str, str]) -> tuple[int, str]:
        """Starts a workflow, and returns the ID and page of the run it started: GitHub says which when asked
        (return_run_details), so a run someone else started at the same time is never taken for it."""
        data = self.call("POST", f"/repos/{repo}/actions/workflows/{quote(workflow)}/dispatches",
                         {"ref": ref, "inputs": inputs, "return_run_details": True}, ok_statuses=(204,))
        run_id = data.get("workflow_run_id") if isinstance(data, dict) else None
        if not isinstance(run_id, int):
            raise GitHubError(f"GitHub started {workflow} in {repo} but didn't say which run it started")
        return run_id, str(data.get("html_url", ""))

    def has_workflow(self, repo: str, workflow: str) -> bool:
        """Whether the repo has the workflow file (on its default branch)."""
        return self.call("GET", f"/repos/{repo}/actions/workflows/{quote(workflow)}", ok_statuses=(404,)) is not None

    def run_jobs(self, repo: str, run_id: int) -> list[dict[str, Any]]:
        data = self.call("GET", f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        return [j for j in jobs if isinstance(j, dict)]


def seconds(job_or_step: dict[str, Any]) -> float:
    """How long a run's job or step took, from GitHub's started_at and completed_at; 0 when it has no times."""
    start, end = _timestamp(job_or_step.get("started_at")), _timestamp(job_or_step.get("completed_at"))
    return end - start if start and end >= start else 0.0


def _run(run: Mapping[str, Any]) -> Run:
    """A run from GitHub's list of runs. What GitHub left out stays empty, and then nothing is concluded from it."""
    def number(key: str) -> int:
        value = run.get(key)
        return value if isinstance(value, int) else 0

    def text(value: object) -> str:
        return value if isinstance(value, str) else ""

    head = run.get("head_repository")
    pulls = run.get("pull_requests")
    return Run(int(run["id"]), number("workflow_id"), number("run_number"), text(run.get("event")),
               text(run.get("head_branch")), text(run.get("head_sha")),
               text(head.get("full_name")) if isinstance(head, dict) else "", text(run.get("name")),
               tuple(p["number"] for p in pulls if isinstance(p, dict) and isinstance(p.get("number"), int))
               if isinstance(pulls, list) else (), number("run_attempt"))


def _timestamp(text: object) -> float:
    """GitHub's ISO 8601 time as Unix time; 0 when it isn't one."""
    if not isinstance(text, str):
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
