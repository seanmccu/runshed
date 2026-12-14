"""The pick workflow's script (.github/workflows/pick.yml), run in bash with a fake gh: which runner each system gets,
and the pull request's comment, without reaching GitHub. CI calls the workflow itself too, for its outputs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

PICK = Path(__file__).parent.parent / ".github" / "workflows" / "pick.yml"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the pick job runs in bash on Linux")

LOCAL = {s: f'["self-hosted","runshed-{s}"]' for s in ("linux", "windows", "macos")}

# Stands in for gh: logs each call's arguments as a JSON line, and answers a read of the comments with the lines
# found (one "id state" a comment, what pick.yml's --jq makes of them)
FAKE_GH = """#!{python}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
write = "-X" in args or any(a.startswith("body=") for a in args)
if os.environ.get("FAKE_GH_FAILS") == ("write" if write else "read"):
    sys.exit(1)
if not write:
    sys.stdout.write(os.environ.get("FAKE_GH_FOUND", ""))
"""


def script() -> str:
    """The pick step's run: block, as the runner gets it."""
    lines = PICK.read_text(encoding="utf-8").splitlines()
    start = lines.index("        run: |") + 1
    indent = len(lines[start]) - len(lines[start].lstrip())
    body = []
    for line in lines[start:]:
        if line.strip() and not line.startswith(" " * indent):
            break
        body.append(line[indent:])
    return "\n".join(body).rstrip() + "\n"


@dataclass
class Picked:
    outputs: dict[str, str]
    summary: str
    calls: list[list[str]]
    log: str

    def body(self) -> str:
        """The comment written: the body of the one call that writes."""
        writes = self.writes()
        assert len(writes) == 1, self.calls
        return next(a for a in writes[0] if a.startswith("body=")).removeprefix("body=")

    def writes(self) -> list[list[str]]:
        return [c for c in self.calls if any(a.startswith("body=") for a in c)]


def pick(tmp_path: Path, *, event: str = "push", found: str = "", fails: str = "", **given: str) -> Picked:
    """Runs the script with the repo's variables given (LINUX_SEEN="123", MACOS_FALLBACK="false", ...)."""
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    (tmp_path / "run.sh").write_text(script(), encoding="utf-8")
    env = {name: "" for s in ("LINUX", "WINDOWS", "MACOS") for name in (f"{s}_SEEN", f"{s}_FALLBACK", f"{s}_STALE")}
    env |= {"LINUX_HOSTED": "ubuntu-latest", "WINDOWS_HOSTED": "windows-latest", "MACOS_HOSTED": "macos-latest",
            "STALE": "180", "EVENT": event, "PR": "7" if event == "pull_request" else "", "REPO": "o/r",
            "SHA": "0e8532001a37c67b1c3aeb36829d4fc91926e7c9", "RUN_URL": "https://github.com/o/r/actions/runs/42",
            "GITHUB_RUN_ID": "42", "GH_TOKEN": "fake", "GITHUB_OUTPUT": str(tmp_path / "output"),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"), "FAKE_GH_LOG": str(tmp_path / "gh.log"),
            "FAKE_GH_FOUND": found, "FAKE_GH_FAILS": fails, "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}"}
    env |= given
    done = subprocess.run(["bash", "-e", str(tmp_path / "run.sh")], env=env, capture_output=True, text=True,
                          check=False)
    assert done.returncode == 0, done.stdout + done.stderr

    def read(name: str) -> str:
        path = tmp_path / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    outputs = dict(line.split("=", 1) for line in read("output").splitlines())
    calls = [json.loads(line) for line in read("gh.log").splitlines()]
    return Picked(outputs, read("summary"), calls, done.stdout)


def now(ago: int = 5) -> str:
    return str(int(time.time()) - ago)


def test_a_fresh_heartbeat_picks_the_local_runner(tmp_path: Path) -> None:
    picked = pick(tmp_path, LINUX_SEEN=now(), WINDOWS_SEEN=now(120))
    assert picked.outputs == {"linux": LOCAL["linux"], "windows": LOCAL["windows"], "macos": '"macos-latest"'}
    assert picked.summary == "" and picked.calls == []


def test_a_system_no_machine_serves_gets_githubs_runner_and_says_nothing(tmp_path: Path) -> None:
    picked = pick(tmp_path, event="pull_request", MACOS_FALLBACK="false", MACOS_HOSTED="macos-15")
    assert picked.outputs == {"linux": '"ubuntu-latest"', "windows": '"windows-latest"', "macos": '"macos-15"'}
    assert picked.summary == "" and picked.calls == []


@pytest.mark.parametrize(("seen", "why"), [
    ("0", "the local runner was stopped"),
    ("soon", "the local runner's heartbeat isn't a time"),
    (-600, "the local runner's heartbeat is in the future"),
    (200, "the local runner's heartbeat is 3 min old (over 180 s)"),
    (3 * 86400, "the local runner's heartbeat is 3 days old"),
])
def test_a_stale_heartbeat_falls_back_to_githubs_runner(tmp_path: Path, seen: str | int, why: str) -> None:
    # A number is seconds ago, taken when the test runs: an age in minutes or days leaves time for slow runners
    picked = pick(tmp_path, LINUX_SEEN=now(seen) if isinstance(seen, int) else seen, LINUX_HOSTED="ubuntu-24.04")
    assert picked.outputs["linux"] == '"ubuntu-24.04"'
    assert "**Some jobs ran on GitHub runners instead of local runners**" in picked.summary
    assert f"| linux | GitHub runner (`ubuntu-24.04`) | {why}" in picked.summary


def test_the_repos_stale_limit_replaces_the_default(tmp_path: Path) -> None:
    picked = pick(tmp_path, LINUX_SEEN="1000", LINUX_STALE="9999999999", WINDOWS_SEEN=now(600), WINDOWS_STALE="300",
                  MACOS_SEEN=now(100), MACOS_STALE="often")
    assert picked.outputs == {"linux": LOCAL["linux"], "windows": '"windows-latest"', "macos": LOCAL["macos"]}
    assert "| windows | GitHub runner (`windows-latest`) | the local runner's heartbeat is 10 min old (over 300 s)" \
        in picked.summary


def test_with_the_fallback_off_a_stale_heartbeat_waits_for_the_machine(tmp_path: Path) -> None:
    picked = pick(tmp_path, MACOS_SEEN="0", MACOS_FALLBACK="false", LINUX_SEEN=now(), LINUX_FALLBACK="false")
    assert picked.outputs["macos"] == LOCAL["macos"] and picked.outputs["linux"] == LOCAL["linux"]
    assert "**Some jobs are waiting for a local runner that is off**" in picked.summary
    assert "| macos | waiting for the local runner | the local runner was stopped" in picked.summary


def test_a_fallback_comments_on_the_pull_request(tmp_path: Path) -> None:
    picked = pick(tmp_path, event="pull_request", LINUX_SEEN="1000", WINDOWS_SEEN=now(), MACOS_SEEN="1000",
                  MACOS_FALLBACK="false")
    assert picked.calls[0][:3] == ["api", "--paginate", "repos/o/r/issues/7/comments?per_page=100"]
    assert picked.writes()[0][:2] == ["api", "repos/o/r/issues/7/comments"]
    body = picked.body()
    assert body.startswith("<!-- runshed pick: fallback -->\n**Some jobs ran on GitHub runners")
    assert "Others are waiting for a local runner that is off" in body
    assert "As of [run 42](https://github.com/o/r/actions/runs/42), commit 0e85320:" in body
    assert "| linux | GitHub runner (`ubuntu-latest`) |" in body and "| windows | local runner | heartbeat" in body
    assert body.endswith("This comment is updated on later runs.")


def test_a_later_fallback_edits_the_same_comment(tmp_path: Path) -> None:
    picked = pick(tmp_path, event="pull_request", found="123 fallback\n", LINUX_SEEN="0")
    assert picked.writes()[0][:4] == ["api", "-X", "PATCH", "repos/o/r/issues/comments/123"]
    assert picked.body().startswith("<!-- runshed pick: fallback -->")


def test_waiting_comments_too(tmp_path: Path) -> None:
    picked = pick(tmp_path, event="pull_request", MACOS_SEEN="0", MACOS_FALLBACK="false")
    assert picked.body().startswith("<!-- runshed pick: waiting -->\n**Some jobs are waiting")


@pytest.mark.parametrize(("was", "earlier"), [("fallback", "Earlier runs fell back to GitHub runners."),
                                              ("waiting", "Earlier runs waited for one.")])
def test_back_on_local_runners_edits_the_comment(tmp_path: Path, was: str, earlier: str) -> None:
    picked = pick(tmp_path, event="pull_request", found=f"123 {was}\n", LINUX_SEEN=now())
    assert picked.writes()[0][:4] == ["api", "-X", "PATCH", "repos/o/r/issues/comments/123"]
    body = picked.body()
    assert body.startswith(f"<!-- runshed pick: back -->\n**The jobs run on local runners again.** {earlier}")
    assert "| linux | local runner | heartbeat" in body and "updated on later runs" not in body
    assert picked.summary == ""


@pytest.mark.parametrize("found", ["", "123 back\n"])
def test_local_runners_with_nothing_to_take_back_make_no_comment(tmp_path: Path, found: str) -> None:
    picked = pick(tmp_path, event="pull_request", found=found, LINUX_SEEN=now())
    assert len(picked.calls) == 1 and picked.writes() == []


def test_a_push_writes_the_summary_and_no_comment(tmp_path: Path) -> None:
    picked = pick(tmp_path, LINUX_SEEN="0")
    assert "Some jobs ran on GitHub runners" in picked.summary and picked.calls == []


@pytest.mark.parametrize("fails", ["read", "write"])
def test_without_access_to_the_pull_request_it_only_says_so(tmp_path: Path, fails: str) -> None:
    picked = pick(tmp_path, event="pull_request", fails=fails, LINUX_SEEN="0")
    assert picked.outputs["linux"] == '"ubuntu-latest"' and "Some jobs ran on GitHub runners" in picked.summary
    assert "::notice::No comment on the pull request: give the pick job pull-requests: write" in picked.log
    assert len(picked.calls) == (1 if fails == "read" else 2)
