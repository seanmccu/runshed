"""The run's repo on GitHub, through gh as you are signed in to it: made new and private for each run, given the
test's workflow, and never deleted by the run. The machines reach it through the GitHub App, as any served repo."""

from __future__ import annotations

import base64
import json
import random
import string
import subprocess
import time
from datetime import datetime
from typing import Any

from machines import NAME, Stop

PREFIX = "runshed-live-test-"
WORKFLOW = "live.yml"
# The test's workflow: count jobs (a JSON list, one job each), each on a runner with the label given, which says
# whether the VM is fresh (no marker in its home folder) and then leaves one, for a later job in the same VM to find.
# seconds: how long each job then waits, to keep its VM busy
WORKFLOW_TEXT = """\
name: live
run-name: ${{ inputs.tag }}
on:
  workflow_dispatch:
    inputs:
      label:
        description: the runners' label
        required: true
      tag:
        description: what the live test finds the run by
        required: true
      count:
        description: the jobs, as a JSON list
        default: "[1]"
      seconds:
        description: how long each job waits before it ends
        default: "0"
permissions:
  contents: read
jobs:
  job:
    strategy:
      matrix:
        n: ${{ fromJSON(inputs.count) }}
    runs-on: ${{ fromJSON(format('["self-hosted","{0}"]', inputs.label)) }}
    timeout-minutes: 20
    steps:
      - name: fresh
        shell: bash
        run: |
          if [ -e "$HOME/runshed-live-marker" ]; then echo "used before"; exit 1; fi
          echo "${{ matrix.n }}" > "$HOME/runshed-live-marker"
          echo "fresh VM"
      - name: wait
        shell: bash
        env:
          WAIT: ${{ inputs.seconds }}
        run: sleep "$WAIT"
"""

# Where the pushed workflow's branches are: a push to one under PUSH_BRANCHES starts a run, a pull request from one
# under PULL_BRANCHES does, and no other push does (the default branch's, or a pull request's base branch under
# BASE_BRANCHES)
PUSH_BRANCHES = "live-push/"
PULL_BRANCHES = "live-pr/"
BASE_BRANCHES = "live-base/"
# The pushed workflow: one job on a runner with the label given, for each push to a branch under PUSH_BRANCHES and
# for each push to a pull request. Only the run a new pull request starts waits, so it holds its VM while the runs
# of later pushes queue behind it; those end at once. Another pull request's job is skipped, so it takes no VM: an app
# installed on every repo of the account, such as Renovate, opens one in the run's repo a few minutes after it's made.
# Adding the file to the default branch starts no run.
PUSHED_TEXT = """\
name: pushed
on:
  push:
    branches: ["{branches}**"]
  pull_request:
permissions:
  contents: read
jobs:
  job:
    if: github.event_name == 'push' || startsWith(github.head_ref, '{pulls}')
    runs-on: [self-hosted, "{label}"]
    timeout-minutes: 20
    steps:
      - name: wait
        shell: bash
        run: sleep ${{{{ github.event.action == 'opened' && {seconds} || 0 }}}}
"""


def label(system: str) -> str:
    return f"runshed-{NAME}-{system}"


def variable(system: str, what: str) -> str:
    """The repo variable a test machine writes for system: RUNSHED_LIVE_<SYSTEM>_<what>, such as SEEN or WAITING."""
    return f"RUNSHED_{NAME.upper()}_{system.upper().replace('-', '_')}_{what}"


def pushed_workflow(system: str) -> str:
    """The name of the pushed workflow's file for system's test runners."""
    return f"pushed-{system}.yml"


def pushed_text(system: str, seconds: int) -> str:
    """The pushed workflow for system's test runners, whose first run of a pull request waits seconds."""
    return PUSHED_TEXT.format(branches=PUSH_BRANCHES, pulls=PULL_BRANCHES, label=label(system), seconds=int(seconds))


def tag() -> str:
    """A few letters and digits no other run or branch of the test has."""
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=8))


def gh(*args: str, input: str | None = None, timeout: float = 120) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, encoding="utf-8", errors="replace", input=input,
                          timeout=timeout, check=False)
    if done.returncode:
        raise Stop(f"gh {' '.join(args[:3])} failed: {(done.stderr or done.stdout).strip()[:400]}")
    return done.stdout


def api(path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
    args = ["api", "-X", method, "-H", "Accept: application/vnd.github+json", path]
    out = gh(*args, "--input", "-", input=json.dumps(body)) if body is not None else gh(*args)
    return json.loads(out) if out.strip() else None


def repo_name(now: datetime | None = None, letters: str | None = None) -> str:
    """runshed-live-test-<date>-<time>-<4 letters>: new for each run."""
    when = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    return PREFIX + when + "-" + (letters or "".join(random.choices(string.ascii_lowercase, k=4)))


class Repo:
    def __init__(self, full_name: str, branch: str = "main") -> None:
        self.full_name, self.branch = full_name, branch
        self.started: list[int] = []   # the runs started, to cancel any still going after a scenario
        self.branches: list[str] = []  # the branches made: a push to one may have started a run

    @staticmethod
    def make() -> Repo:
        """A new private repo under the account gh is signed in to, with the test's workflow. Its name is printed
        before it's made."""
        owner = api("/user")["login"]
        repo = Repo(f"{owner}/{repo_name()}")
        print(f"The run's repo: {repo.full_name} (new, private; the run never deletes it)", flush=True)
        gh("repo", "create", repo.full_name, "--private", "--description",
           "runshed's live test: a run's throwaway repo (tests/live in seanmccu/runshed)")
        if not api(f"/repos/{repo.full_name}").get("private"):
            raise SystemExit(f"{repo.full_name} isn't private: stopped before any job")
        api(f"/repos/{repo.full_name}/contents/.github/workflows/{WORKFLOW}", "PUT",
            {"message": "The live test's workflow", "content": base64.b64encode(WORKFLOW_TEXT.encode()).decode()})
        repo.branch = str(api(f"/repos/{repo.full_name}").get("default_branch") or "main")
        return repo

    def put(self, path: str, text: str) -> None:
        """Adds a file to the repo's default branch, such as a workflow. One already there with that text stays."""
        self.commit(self.branch, path, text)

    def commit(self, branch: str, path: str, text: str, patience: float = 60) -> str:
        """Writes a file on a branch, as a commit of its own, and returns the commit: a push to the branch. A file
        already there with that text makes no commit, and the branch's newest one is returned. Just after a commit,
        GitHub may still answer with the branch from before it, and then refuses the write, as it names no blob to
        replace (422) or an old one (409): both are done again, for up to patience seconds."""
        deadline = time.monotonic() + patience
        while True:
            try:
                return self._commit(branch, path, text)
            except Stop as refused:
                stale = "HTTP 409" in str(refused) or "\"sha\" wasn't supplied" in str(refused)
                if not stale or time.monotonic() > deadline:
                    raise
                time.sleep(2)

    def _commit(self, branch: str, path: str, text: str) -> str:
        at = f"/repos/{self.full_name}/contents/{path}"
        try:
            had = api(f"{at}?ref={branch}")
        except Stop:   # not there yet
            had = None
        body = {"message": f"The live test's {path}", "content": base64.b64encode(text.encode()).decode(),
                "branch": branch}
        if isinstance(had, dict):
            if base64.b64decode(str(had.get("content", ""))).decode() == text:
                return self.head(branch)
            body["sha"] = str(had.get("sha", ""))
        return str(api(at, "PUT", body)["commit"]["sha"])

    def head(self, branch: str) -> str:
        """The branch's newest commit."""
        return str(api(f"/repos/{self.full_name}/git/ref/heads/{branch}")["object"]["sha"])

    def branch_from(self, name: str, base: str | None = None) -> str:
        """Makes the branch name at base's newest commit (base: the default branch) and returns that commit. Making
        one under PUSH_BRANCHES is itself a push that starts the pushed workflow."""
        sha = self.head(base or self.branch)
        self.branches.append(name)
        api(f"/repos/{self.full_name}/git/refs", "POST", {"ref": f"refs/heads/{name}", "sha": sha})
        return sha

    def pull_request(self, head: str, base: str | None = None) -> int:
        """Opens a pull request from the branch head into base (the default branch) and returns its number."""
        made = api(f"/repos/{self.full_name}/pulls", "POST",
                   {"title": f"The live test's {head}", "head": head, "base": base or self.branch})
        return int(made["number"])

    def runs(self, branch: str) -> list[dict[str, Any]]:
        """The runs for a branch, a pull request's from it included, newest first."""
        listed = api(f"/repos/{self.full_name}/actions/runs?branch={branch}&per_page=100")
        return [run for run in listed.get("workflow_runs", []) if isinstance(run, dict)]

    def pushed(self, branch: str, commit: str, event: str, timeout: float = 180) -> int:
        """The run a push started for its commit, by a push or pull_request event: GitHub takes some seconds to
        start one. Every run of the branch found on the way counts as started, so cancel_started ends it."""
        deadline = time.monotonic() + timeout
        while True:
            found = self.adopt(branch)
            mine = [run for run in found if run.get("head_sha") == commit and run.get("event") == event]
            if mine:
                return int(mine[0]["id"])
            if time.monotonic() > deadline:
                raise Stop(f"GitHub started no {event} run for {commit[:12]} on {branch} within {int(timeout)} s")
            time.sleep(5)

    def adopt(self, branch: str) -> list[dict[str, Any]]:
        """The branch's runs, each counted as started from now on."""
        found = self.runs(branch)
        self.started += [int(run["id"]) for run in found if int(run["id"]) not in self.started]
        return found

    def variable(self, name: str) -> str | None:
        """The repo's Actions variable by that name, or None when it has none (or GitHub didn't answer)."""
        done = subprocess.run(["gh", "api", f"/repos/{self.full_name}/actions/variables/{name}"],
                              capture_output=True, encoding="utf-8", errors="replace", timeout=120, check=False)
        if done.returncode:
            return None
        try:
            return str(json.loads(done.stdout)["value"])
        except (ValueError, KeyError, TypeError):
            return None

    def start(self, workflow: str, inputs: dict[str, str]) -> int:
        """Starts a workflow and returns its run's ID: GitHub says which run (return_run_details), so no other run
        is taken for it."""
        deadline = time.monotonic() + 120
        while True:   # a workflow just added can't be started for a few seconds
            try:
                data = api(f"/repos/{self.full_name}/actions/workflows/{workflow}/dispatches", "POST",
                           {"ref": self.branch, "inputs": inputs, "return_run_details": True})
                break
            except Stop:
                if time.monotonic() > deadline:
                    raise
                time.sleep(5)
        run_id = data.get("workflow_run_id") if isinstance(data, dict) else None
        if not isinstance(run_id, int):
            raise Stop(f"GitHub started {workflow} but didn't say which run")
        self.started.append(run_id)
        return run_id

    def dispatch(self, system: str, count: int = 1, seconds: int = 0) -> int:
        """Starts the test's workflow with count jobs for system's test runners, each waiting seconds before it
        ends; returns its run's ID."""
        return self.start(WORKFLOW, {"label": label(system), "tag": f"{system}-{tag()}", "seconds": str(seconds),
                                     "count": json.dumps(list(range(1, count + 1)))})

    def rerun(self, run_id: int, timeout: float = 60) -> None:
        """Runs a finished run again, as Re-run on its page does, and returns once GitHub shows the new attempt:
        until then it still answers with the old one, which is completed."""
        before = int(self.run(run_id).get("run_attempt") or 1)
        api(f"/repos/{self.full_name}/actions/runs/{run_id}/rerun", "POST")
        self.started += [run_id] if run_id not in self.started else []
        deadline = time.monotonic() + timeout
        while int(self.run(run_id).get("run_attempt") or 1) <= before:
            if time.monotonic() > deadline:
                raise Stop(f"GitHub didn't start run {run_id} again within {int(timeout)} s")
            time.sleep(2)

    def run(self, run_id: int) -> dict[str, Any]:
        return dict(self._of_run(f"/repos/{self.full_name}/actions/runs/{run_id}"))

    def jobs(self, run_id: int) -> list[dict[str, Any]]:
        return list(self._of_run(f"/repos/{self.full_name}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", []))

    @staticmethod
    def _of_run(path: str, patience: float = 60) -> Any:
        """What GitHub says at a run's path. It can answer 404 for a run it has only just started, for some seconds:
        a failed read is tried again for up to patience seconds before it stops the scenario."""
        deadline = time.monotonic() + patience
        while True:
            try:
                return api(path)
            except Stop:
                if time.monotonic() > deadline:
                    raise
                time.sleep(5)

    def wait(self, run_id: int, timeout: float = 1800) -> dict[str, Any]:
        """The run once it's completed, or as it is after timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            run = self.run(run_id)
            if run.get("status") == "completed" or time.monotonic() > deadline:
                return run
            time.sleep(10)

    def running(self, run_id: int, timeout: float = 600) -> bool:
        """Waits until a job of the run runs on a runner, and returns whether one does within timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            if any(j.get("status") == "in_progress" and j.get("runner_name") for j in self.jobs(run_id)):
                return True
            if self.run(run_id).get("status") == "completed" or time.monotonic() > deadline:
                return False
            time.sleep(5)

    def cancel_started(self) -> None:
        """Cancels every run started that hasn't completed, so none waits for a machine that's gone: those the test
        started itself, and those a push to one of its branches started. A run that finishes just before its
        cancel is fine: GitHub refuses that with a 409, which the service takes the same way. When another cancel
        fails, the rest are still cancelled, and then Stop says which failed."""
        for branch in self.branches:
            self.adopt(branch)
        self.branches.clear()
        started, self.started = self.started, []
        failed: list[str] = []
        for run_id in started:
            try:
                if self.run(run_id).get("status") != "completed":
                    api(f"/repos/{self.full_name}/actions/runs/{run_id}/cancel", "POST")
            except Stop as refused:
                if "HTTP 409" not in str(refused):
                    failed.append(f"run {run_id}: {refused}")
        if failed:
            raise Stop("couldn't cancel " + "; ".join(failed))

    def runners(self) -> list[str]:
        return [str(r.get("name", "")) for r in api(f"/repos/{self.full_name}/actions/runners").get("runners", [])]
