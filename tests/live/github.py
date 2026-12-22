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


def label(system: str) -> str:
    return f"runshed-{NAME}-{system}"


def variable(system: str, what: str) -> str:
    """The repo variable a test machine writes for system: RUNSHED_LIVE_<SYSTEM>_<what>, such as SEEN or WAITING."""
    return f"RUNSHED_{NAME.upper()}_{system.upper()}_{what}"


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
        """Adds a file to the repo's default branch, such as a workflow."""
        api(f"/repos/{self.full_name}/contents/{path}", "PUT",
            {"message": f"The live test's {path}", "content": base64.b64encode(text.encode()).decode(),
             "branch": self.branch})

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
        tag = f"{system}-{''.join(random.choices(string.ascii_lowercase + string.digits, k=8))}"
        return self.start(WORKFLOW, {"label": label(system), "tag": tag, "seconds": str(seconds),
                                     "count": json.dumps(list(range(1, count + 1)))})

    def run(self, run_id: int) -> dict[str, Any]:
        return dict(api(f"/repos/{self.full_name}/actions/runs/{run_id}"))

    def jobs(self, run_id: int) -> list[dict[str, Any]]:
        return list(api(f"/repos/{self.full_name}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", []))

    def wait(self, run_id: int, timeout: float = 1800) -> dict[str, Any]:
        """The run once it's completed, or as it is after timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            run = self.run(run_id)
            if run.get("status") == "completed" or time.monotonic() > deadline:
                return run
            time.sleep(10)

    def cancel_started(self) -> None:
        """Cancels every run started that hasn't completed, so none waits for a machine that's gone."""
        for run_id in self.started:
            if self.run(run_id).get("status") != "completed":
                api(f"/repos/{self.full_name}/actions/runs/{run_id}/cancel", "POST")
        self.started.clear()

    def runners(self) -> list[str]:
        return [str(r.get("name", "")) for r in api(f"/repos/{self.full_name}/actions/runners").get("runners", [])]
