"""One repo: whether it's set up to run its jobs here (repo check), and what to change in its workflows so it is
(repo add), each system's jobs as its fallback setting says. Both only report: they edit nothing."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from . import _github, _workflows
from ._errors import RunshedError
from ._github import GitHub
from ._report import Report
from ._runner import Runner
from ._settings import STALE_DEFAULT, Settings, System

PICK_REPO = "seanmccu/runshed"   # where the pick workflow is, which a served repo's workflows call
# The pick workflow as an Actions policy's patterns see it, at a commit (callers pin one)
PICK_USES = f"{PICK_REPO}/.github/workflows/pick.yml@{'0' * 40}"


def check(github: GitHub, settings: Settings, runner: Runner, report: Report, repo: str, clone: Path, *,
          adding: bool = False) -> list[_workflows.Job] | None:
    """Whether repo is set up to run its jobs here: private, served, and (read in clone, a local clone of it)
    jobs that run on runshed's runners, each system's as its fallback says: a plain runs-on with runshed's label
    when it's off, the pick job's answer when it's on. Where the pick job is used or needed, also whether the repo
    can call it. It only reports. Returns the workflows' jobs, or None when clone isn't a clone of repo. adding: for
    repo add, where no job running here yet is what it's there to fix, not a failure."""
    fallback, served = fallbacks(settings)
    jobs, unread = _clone_jobs(runner, repo, clone)
    # The pick job matters where the workflows call it, or repo add would add it; without them, where a system
    # served here has the fallback on
    pick = (any(fallback[s] for s in served) if jobs is None else
            any(j.runs in (_workflows.Runs.PICK, _workflows.Runs.PICKED) or
                _workflows.route(j, fallback, served) == "pick" for j in jobs))
    report.section(f"Repo {repo}")
    installed = github.installed_repos()
    name = next((n for n in installed if n.lower() == repo.lower()), None)
    if name is None:
        report.bad(f"{repo}: no App here is installed on it (or it's archived, or not there): "
                   f"{install_hint(github, repo.split('/')[0])}")
    elif not installed[name]:
        report.bad(f"{name} is public: runshed never serves it (anyone can open a pull request there)")
    else:
        if name not in _github.served(installed, settings.repos).repos:
            report.bad(f"{name} isn't in [github] repos, which narrows the repos served here: add it there, or "
                       "empty the list")
        else:
            report.good(f"{name}: private, and served here")
        check_org_runners(report, github, name)
        if pick:
            check_actions_policy(report, github, name)
    if pick:
        check_pick_access(report, github)
    report.section("Workflows")
    if jobs is None:
        report.warn(f"workflows not checked: {unread}")
        return None
    _check_workflows(report, repo, clone, jobs, fallback, served, adding=adding)
    return jobs


def fallbacks(settings: Settings) -> tuple[dict[str, bool], list[str]]:
    """Each system's fallback setting, and the systems this computer serves."""
    return {s.value: settings.fallback(s) for s in System}, [s.value for s in settings.serve]



def add(github: GitHub, settings: Settings, runner: Runner, report: Report, repo: str, clone: Path) -> str:
    """repo check, then what to change in clone's workflows for their jobs to run here: each job's runs-on, and
    for a system whose fallback is on its needs and the pick job, pinned to the commit its other workflows use
    (else runshed's main now, from git: the App can't read commits). It edits nothing; "" when there's nothing to
    change."""
    jobs = check(github, settings, runner, report, repo, clone, adding=True)
    if not jobs:
        return ""
    fallback, served = fallbacks(settings)
    uses = next((j.uses for j in jobs if j.runs is _workflows.Runs.PICK), None)
    needed = any(_workflows.route(j, fallback, served) == "pick" for j in jobs)
    if uses is None and needed:
        try:
            heads = runner.run(["git", "ls-remote", f"https://github.com/{PICK_REPO}.git",
                                      "refs/heads/main"], check=False, timeout=60,
                                     env={"GIT_TERMINAL_PROMPT": "0"}).stdout
        except RunshedError:
            heads = ""
        sha = next((line.split()[0] for line in heads.splitlines() if line.endswith("refs/heads/main")), None)
        ref = f"{sha} # main" if sha else "<commit>  # a commit of its main"
        uses = f"{PICK_REPO}/.github/workflows/pick.yml@{ref}"
    return _workflows.changes(jobs, uses or "", fallback, served)



def install_hint(github: GitHub, owner: str) -> str:
    """How to serve a repo of owner here: install owner's App on it, or make that App first."""
    app = github.app_for(owner)
    if app is None:
        return (f"no App here belongs to {owner}: one App serves one account, so for an organization's repos, "
                f"runshed app --org {owner} makes its own")
    return f"install {owner}'s App on it: {_github.install_url(github.info(app).slug)}"


def check_org_runners(report: Report, github: GitHub, repo: str) -> None:
    """Whether an organization lets repo have its own self-hosted runners, which runshed's are. An organization
    can turn them off (Settings, Actions, Runners); reading that needs a permission the App doesn't ask for, so
    when GitHub won't say, this says where to look."""
    owner = repo.split("/")[0]
    app = github.app_for(owner)
    if app is None or not github.info(app).organization:
        return
    policy = github.call("GET", f"/orgs/{owner}/actions/permissions/self-hosted-runners",
                         ok_statuses=(403, 404), app=app)
    allowed = policy.get("enabled_repositories") if isinstance(policy, dict) else None
    if allowed == "all":
        report.good(f"{owner} lets its repos have their own self-hosted runners")
    elif allowed == "none":
        report.bad(f"{owner} turns off repo-level self-hosted runners, so runshed's can't register: allow them "
                   "in its settings (Actions, Runners), for all repos or for selected ones")
    elif allowed == "selected":
        listed = github.call("GET", f"/orgs/{owner}/actions/permissions/self-hosted-runners/repositories"
                                    "?per_page=100", ok_statuses=(403, 404), app=app)
        repos = listed.get("repositories") if isinstance(listed, dict) else None
        names = {str(r.get("full_name", "")).lower() for r in repos if isinstance(r, dict)} if isinstance(
            repos, list) else set()
        if repo.lower() in names:
            report.good(f"{owner} lets {repo} have its own self-hosted runners")
        else:
            report.bad(f"{owner} lets only selected repos have their own self-hosted runners, and {repo} may not "
                       "be one: add it in its settings (Actions, Runners)")
    else:
        report.say(f"GitHub doesn't tell the App whether {owner} lets {repo} have its own self-hosted runners: "
                   "check its settings (Actions, Runners) allow them, or runshed's runners can't register")


def check_actions_policy(report: Report, github: GitHub, repo: str) -> None:
    """Whether repo's Actions policy (its own, within its organization's) lets it call the pick workflow, which
    is in another account's repo."""
    policy = github.call("GET", f"/repos/{repo}/actions/permissions", ok_statuses=(403, 404))
    if not isinstance(policy, dict):
        report.warn(f"GitHub doesn't tell the App {repo}'s Actions policy: check it lets the repo call the pick "
                    f"workflow ({PICK_REPO})")
        return
    allowed = policy.get("allowed_actions")
    if policy.get("enabled") is False:
        report.bad(f"Actions is off in {repo}: turn it on in its settings (Actions, General)")
    elif allowed == "local_only":
        report.bad(f"{repo} may use only its own account's actions and reusable workflows, so it can't call the "
                   f"pick workflow: allow {PICK_REPO}/.github/workflows/pick.yml@* in its Actions settings (or its "
                   "organization's)")
    elif allowed == "selected":
        chosen = github.call("GET", f"/repos/{repo}/actions/permissions/selected-actions", ok_statuses=(403, 404))
        patterns = chosen.get("patterns_allowed") if isinstance(chosen, dict) else None
        if isinstance(patterns, list) and pick_allowed([str(p) for p in patterns]):
            report.good(f"{repo}'s Actions policy allows the pick workflow ({PICK_REPO})")
        else:
            report.warn(f"{repo} may use only selected actions and reusable workflows, and none of them looks like "
                        f"the pick workflow: allow {PICK_REPO}/.github/workflows/pick.yml@* in its Actions "
                        "settings (or its organization's)")


def pick_allowed(patterns: list[str]) -> bool:
    """Whether an Actions policy's patterns allow the pick workflow: one matches it, and no "!" pattern blocks it.
    A pattern may hold several, separated by commas."""
    words = [w.strip() for p in patterns for w in p.split(",") if w.strip()]
    if any(fnmatchcase(PICK_USES.lower(), w[1:].lower()) for w in words if w.startswith("!")):
        return False
    return any(fnmatchcase(PICK_USES.lower(), w.lower()) for w in words if not w.startswith("!"))


def check_shared_settings(report: Report, github: GitHub, settings: Settings, repo: str) -> None:
    """Whether the repo's fallback, stale-limit and overflow-limit variables say what this computer's settings do.
    Each computer serving a system writes them when its service starts, and the last write wins, so computers serving
    one system need the same fallback, overflow_after (or none) and heartbeat_seconds."""
    stale = None if settings.stale_seconds == STALE_DEFAULT else str(settings.stale_seconds)
    for system in settings.serve:
        limit = settings.overflow_after(system)   # None with the fallback off, whatever the setting
        wants: list[tuple[str, str | None, str]] = [
            (settings.names.fallback(system), None if settings.fallback(system) else "false",
             f"[{system.table}] fallback"),
            (settings.names.stale(system), stale, "[service] heartbeat_seconds"),
            (settings.names.overflow_after(system), None if limit is None else str(limit),
             f"[{system.table}] overflow_after")]
        for name, want, setting in wants:
            have = github.variable(repo, name)
            if have != want:
                report.warn(f"{repo}: {name} is {have or 'unset'}, but this computer's {setting} makes it "
                            f"{want or 'unset'}: another computer serving {system} jobs there has other settings, "
                            "or this one's service hasn't started since they changed (runshed restart). Computers "
                            f"serving {system} jobs need the same fallback, overflow_after and heartbeat_seconds")


def check_pick_access(report: Report, github: GitHub) -> None:
    """Whether other repos can call the pick workflow: any repo can, as long as runshed's repo is public."""
    pick = github.call("GET", f"/repos/{PICK_REPO}", ok_statuses=(403, 404))
    if isinstance(pick, dict) and not pick.get("private"):
        report.good(f"the pick workflow ({PICK_REPO}) is public: any repo can call it")
    else:
        report.bad(f"the pick workflow ({PICK_REPO}) isn't public, so other repos can't call it")



def _clone_jobs(runner: Runner, repo: str, clone: Path) -> tuple[list[_workflows.Job] | None, str]:
    """The jobs of the workflows in clone, or None and why they can't be read: git isn't there, or clone isn't a
    clone of repo."""
    try:
        remotes = runner.run(["git", "-C", str(clone), "remote", "-v"], check=False).stdout
    except RunshedError as e:
        return None, f"git isn't there ({e})"
    if not _workflows.clone_of(remotes, repo):
        return None, f"{clone} isn't a clone of {repo} (run it in one, or give --path)"
    return _workflows.read(clone), ""


def _check_workflows(report: Report, repo: str, clone: Path, jobs: list[_workflows.Job],
                     fallback: dict[str, bool], served: list[str], *, adding: bool) -> None:
    if not jobs:
        report.bad(f"no workflow jobs in {clone / '.github' / 'workflows'}")
        return
    if not any(j.runs in (_workflows.Runs.PICKED, _workflows.Runs.RUNSHED) for j in jobs):
        if adding:
            report.say("no job runs here yet")
        else:
            report.bad(f"no job runs on runshed's runners: runshed repo add {repo} prints what to change")
    for job in jobs:
        where = f"{job.workflow}: {job.name}"
        match job.runs:
            case _workflows.Runs.PICK:
                report.good(f"{where} is the pick job")
            case _workflows.Runs.PICKED:
                report.good(f"{where} runs where the pick job says")
            case _workflows.Runs.RUNSHED if _workflows.route(job, fallback, served) == "pick":
                # A matrix doesn't say its systems here: those served with the fallback on
                on = [job.system] if job.system is not None else [s for s in served if fallback[s]]
                tables = " and ".join(dict.fromkeys(f"[{System(s).table}]" for s in on))
                report.say(f"{where} always waits for runshed's runners ({job.runs_on}), though "
                           f"{tables} fallback is on: the pick job would send it to GitHub's "
                           "runners while they're off")
            case _workflows.Runs.RUNSHED:
                report.good(f"{where} runs on runshed's runners ({job.runs_on})")
            case _workflows.Runs.OTHER:
                report.warn(f"{where} always waits for a self-hosted runner that isn't runshed's ({job.runs_on})")
            case _workflows.Runs.CALLS:
                report.say(f"{where} calls another workflow, whose jobs pick their own runners")
            case _workflows.Runs.GITHUB:
                report.say(f"{where} always runs on GitHub's runners ({job.runs_on or 'no runs-on'})")
