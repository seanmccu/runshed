"""One repo: whether it's set up to run its jobs here (repo check), and what to change in its workflows so it is
(repo add). Both only report: they edit nothing."""

from __future__ import annotations

from pathlib import Path

from . import _github, _workflows
from ._errors import RunshedError
from ._github import GitHub
from ._report import Report
from ._runner import Runner
from ._settings import Settings

PICK_REPO = "seanmccu/runshed"   # where the pick workflow is, which a served repo's workflows call
ACCESS_SETTING = ("Settings, Actions, General, Access: \"Accessible from repositories owned by the user\"")


def check(github: GitHub, settings: Settings, runner: Runner, report: Report, repo: str, clone: Path, *,
          adding: bool = False) -> list[_workflows.Job] | None:
    """Whether repo is set up to run its jobs here: private, served, able to call the pick workflow, and (read
    in clone, a local clone of it) each job's runs-on taken from the pick job. It only reports. Returns the
    workflows' jobs, or None when clone isn't a clone of repo. adding: for repo add, where no pick job yet is
    what it's there to fix, not a failure."""
    report.section(f"Repo {repo}")
    installed = github.installed_repos()
    name = next((n for n in installed if n.lower() == repo.lower()), None)
    if name is None:
        report.bad(f"{repo}: the App isn't installed on it (or it's archived, or not there): install it from "
                   f"{_github.install_url(github.slug())}")
    elif not installed[name]:
        report.bad(f"{name} is public: runshed never serves it (anyone can open a pull request there)")
    elif name not in _github.served(installed, settings.repos).repos:
        report.bad(f"{name} isn't in [github] repos, which narrows the repos served here: add it there, or "
                   "empty the list")
    else:
        report.good(f"{name}: private, and served here")
    check_pick_access(report, github, repo.split("/")[0].lower())
    report.section("Workflows")
    return _check_workflows(runner, report, repo, clone, adding=adding)



def add(github: GitHub, settings: Settings, runner: Runner, report: Report, repo: str, clone: Path) -> str:
    """repo check, then what to change in clone's workflows for their jobs to run here: the pick job, pinned
    to the commit its other workflows use (else runshed's main now, from git: the App can't read commits), and
    each job's needs and runs-on. It edits nothing; "" when there's nothing to change."""
    jobs = check(github, settings, runner, report, repo, clone, adding=True)
    if not jobs:
        return ""
    uses = next((j.uses for j in jobs if j.runs is _workflows.Runs.PICK), None)
    if uses is None:
        try:
            heads = runner.run(["git", "ls-remote", f"https://github.com/{PICK_REPO}.git",
                                      "refs/heads/main"], check=False, timeout=60,
                                     env={"GIT_TERMINAL_PROMPT": "0"}).stdout
        except RunshedError:
            heads = ""
        sha = next((line.split()[0] for line in heads.splitlines() if line.endswith("refs/heads/main")), None)
        ref = f"{sha} # main" if sha else "<commit>  # a commit of its main"
        uses = f"{PICK_REPO}/.github/workflows/pick.yml@{ref}"
    return _workflows.changes(jobs, uses)



def check_pick_access(report: Report, github: GitHub, owner: str) -> None:
    """Whether owner's repos can call the pick workflow: any can while it's public; while it's private, only
    its owner's, with the access setting on."""
    pick = github.call("GET", f"/repos/{PICK_REPO}", ok_statuses=(403, 404))
    if isinstance(pick, dict) and not pick.get("private"):
        report.good(f"the pick workflow ({PICK_REPO}) is public: any repo can call it")
        return
    if owner != PICK_REPO.split("/")[0].lower() or not isinstance(pick, dict):
        report.bad(f"the pick workflow ({PICK_REPO}) is private: {owner}'s repos can't call it")
        return
    access = github.call("GET", f"/repos/{PICK_REPO}/actions/permissions/access", ok_statuses=(403, 404))
    level = access.get("access_level") if isinstance(access, dict) else None
    if level in ("user", "organization", "enterprise"):
        report.good(f"{owner}'s private repos can call the pick workflow ({PICK_REPO})")
    else:
        report.bad(f"{owner}'s other private repos can't call the pick workflow: on {PICK_REPO}, turn on "
                   f"{ACCESS_SETTING}")



def _check_workflows(runner: Runner, report: Report, repo: str, clone: Path, *, adding: bool
                     ) -> list[_workflows.Job] | None:
    try:
        remotes = runner.run(["git", "-C", str(clone), "remote", "-v"], check=False).stdout
    except RunshedError as e:
        report.warn(f"workflows not checked: git isn't there ({e})")
        return None
    if not _workflows.clone_of(remotes, repo):
        report.warn(f"workflows not checked: {clone} isn't a clone of {repo} (run it in one, or give --path)")
        return None
    jobs = _workflows.read(clone)
    if not jobs:
        report.bad(f"no workflow jobs in {clone / '.github' / 'workflows'}")
        return jobs
    if not any(j.runs is _workflows.Runs.PICK for j in jobs):
        if adding:
            report.say("no workflow calls the pick job yet, so every job runs on GitHub's runners")
        else:
            report.bad("no workflow calls the pick job, so every job runs on GitHub's runners: runshed repo "
                       f"add {repo} prints what to add")
    for job in jobs:
        where = f"{job.workflow}: {job.name}"
        match job.runs:
            case _workflows.Runs.PICK:
                report.good(f"{where} is the pick job")
            case _workflows.Runs.PICKED:
                report.good(f"{where} runs where the pick job says")
            case _workflows.Runs.RUNSHED:
                report.say(f"{where} always waits for runshed's runners ({job.runs_on})")
            case _workflows.Runs.OTHER:
                report.warn(f"{where} always waits for a self-hosted runner that isn't runshed's ({job.runs_on})")
            case _workflows.Runs.CALLS:
                report.say(f"{where} calls another workflow, whose jobs pick their own runners")
            case _workflows.Runs.GITHUB:
                report.say(f"{where} always runs on GitHub's runners ({job.runs_on or 'no runs-on'})")
    return jobs
