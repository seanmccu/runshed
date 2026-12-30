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

LOCAL = {s: f'["self-hosted","runshed-{s}"]' for s in ("linux", "linux-arm64", "windows", "macos")}
HOSTED = {"linux": '"ubuntu-latest"', "linux-arm64": '"ubuntu-26.04-arm"', "windows": '"windows-latest"',
          "macos": '"macos-latest"'}   # the inputs' defaults
# Both kinds of Linux: each case holds for each of them, by its own variables
both_linux = pytest.mark.parametrize("system", ["linux", "linux-arm64"])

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
    """Runs the script with the repo's variables given (LINUX_SEEN="123", MACOS_FALLBACK="false", ...; a system's
    count of waiting jobs is its WAITING, and its overflow limit its OVERFLOW)."""
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    (tmp_path / "run.sh").write_text(script(), encoding="utf-8")
    env = {f"{s}_{what}": "" for s in ("LINUX", "LINUX_ARM64", "WINDOWS", "MACOS")
           for what in ("SEEN", "FALLBACK", "STALE", "WAITING", "OVERFLOW")}
    env |= {f"{variable(s)}_HOSTED": runner.strip('"') for s, runner in HOSTED.items()}
    env |= {"STALE": "180", "EVENT": event, "PR": "7" if event == "pull_request" else "", "REPO": "o/r",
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


def variable(system: str) -> str:
    """A system as the variables name it: linux-arm64 is LINUX_ARM64."""
    return system.upper().replace("-", "_")


def of(system: str, **values: str) -> dict[str, str]:
    """One system's variables, for pick(): of("linux-arm64", SEEN="0") is LINUX_ARM64_SEEN="0"."""
    return {f"{variable(system)}_{what}": value for what, value in values.items()}


def test_a_fresh_heartbeat_picks_the_local_runner(tmp_path: Path) -> None:
    picked = pick(tmp_path, LINUX_SEEN=now(), WINDOWS_SEEN=now(120))
    assert picked.outputs == {**HOSTED, "linux": LOCAL["linux"], "windows": LOCAL["windows"]}
    assert picked.summary == "" and picked.calls == []


def test_a_fresh_arm64_heartbeat_picks_the_arm64_runner_and_no_other(tmp_path: Path) -> None:
    picked = pick(tmp_path, LINUX_ARM64_SEEN=now())
    assert picked.outputs == {**HOSTED, "linux-arm64": '["self-hosted","runshed-linux-arm64"]'}
    assert picked.summary == "" and picked.calls == []


def test_a_system_no_machine_serves_gets_githubs_runner_and_says_nothing(tmp_path: Path) -> None:
    picked = pick(tmp_path, event="pull_request", MACOS_FALLBACK="false", MACOS_HOSTED="macos-15",
                  LINUX_ARM64_FALLBACK="false", LINUX_ARM64_HOSTED="ubuntu-24.04-arm")
    assert picked.outputs == {**HOSTED, "linux-arm64": '"ubuntu-24.04-arm"', "macos": '"macos-15"'}
    assert picked.summary == "" and picked.calls == []


@both_linux
@pytest.mark.parametrize(("seen", "why"), [
    ("0", "the local runner was stopped"),
    ("soon", "the local runner's heartbeat isn't a time"),
    (-600, "the local runner's heartbeat is in the future"),
    (200, "the local runner's heartbeat is 3 min old (over 180 s)"),
    (3 * 86400, "the local runner's heartbeat is 3 days old"),
])
def test_a_stale_heartbeat_falls_back_to_githubs_runner(tmp_path: Path, system: str, seen: str | int, why: str) -> None:
    # A number is seconds ago, taken when the test runs: an age in minutes or days leaves time for slow runners
    picked = pick(tmp_path, **of(system, SEEN=now(seen) if isinstance(seen, int) else seen, HOSTED="ubuntu-24.04"))
    assert picked.outputs[system] == '"ubuntu-24.04"'
    assert "**Some jobs ran on GitHub runners instead of local runners**" in picked.summary
    assert f"| {system} | GitHub runner (`ubuntu-24.04`) | {why}" in picked.summary


def test_the_repos_stale_limit_replaces_the_default(tmp_path: Path) -> None:
    picked = pick(tmp_path, LINUX_SEEN="1000", LINUX_STALE="9999999999", WINDOWS_SEEN=now(600), WINDOWS_STALE="300",
                  MACOS_SEEN=now(100), MACOS_STALE="often", LINUX_ARM64_SEEN=now(600), LINUX_ARM64_STALE="900")
    assert picked.outputs == {**LOCAL, "windows": '"windows-latest"'}
    assert "| windows | GitHub runner (`windows-latest`) | the local runner's heartbeat is 10 min old (over 300 s)" \
        in picked.summary


def test_with_the_fallback_off_a_stale_heartbeat_waits_for_the_machine(tmp_path: Path) -> None:
    picked = pick(tmp_path, MACOS_SEEN="0", MACOS_FALLBACK="false", LINUX_SEEN=now(), LINUX_FALLBACK="false",
                  LINUX_ARM64_SEEN="1000", LINUX_ARM64_FALLBACK="false")
    assert picked.outputs == {**LOCAL, "windows": '"windows-latest"'}
    assert "**Some jobs are waiting for a local runner that is off**" in picked.summary
    assert "| macos | waiting for the local runner | the local runner was stopped" in picked.summary
    assert "| linux-arm64 | waiting for the local runner | the local runner's heartbeat is" in picked.summary


BEHIND = "the local runner is too far behind: 9 jobs wait for a free VM (its overflow_after is 4)"


@both_linux
def test_a_fresh_heartbeat_with_more_jobs_waiting_than_the_limit_overflows_to_githubs_runner(
        tmp_path: Path, system: str) -> None:
    picked = pick(tmp_path, **of(system, SEEN=now(), WAITING="9", OVERFLOW="4", HOSTED="ubuntu-24.04"),
                  WINDOWS_SEEN=now(), WINDOWS_OVERFLOW="4", MACOS_SEEN=now(), MACOS_WAITING="5", MACOS_OVERFLOW="4",
                  MACOS_FALLBACK="false")
    # Windows has no count, and macOS's fallback is off: neither overflows
    assert picked.outputs == {**HOSTED, system: '"ubuntu-24.04"', "windows": LOCAL["windows"],
                              "macos": LOCAL["macos"]}
    assert f"{system}: GitHub runner ubuntu-24.04 ({BEHIND})" in picked.log
    assert "**Some jobs ran on GitHub runners instead of local runners**" in picked.summary
    assert f"| {system} | GitHub runner (`ubuntu-24.04`) | {BEHIND} |" in picked.summary
    assert "| windows | local runner | heartbeat" in picked.summary
    assert "takes new jobs again once no more than its `overflow_after` wait for a free VM." in picked.summary


@both_linux
@pytest.mark.parametrize(("waiting", "limit"), [
    ("4", "4"), ("3", "4"), ("0", "1"),               # at the limit or under it
    ("", "4"), ("9", ""), ("", ""),                   # a variable missing
    ("many", "4"), ("9", "few"), ("9", "0"), ("-9", "4"), ("9.5", "4"), ("9", "4.5"), ("09", "4"), ("9 9", "4"),
])
def test_at_the_limit_or_without_two_numbers_there_is_no_overflow(
        tmp_path: Path, system: str, waiting: str, limit: str) -> None:
    picked = pick(tmp_path, **of(system, SEEN=now(), WAITING=waiting, OVERFLOW=limit))
    assert picked.outputs[system] == LOCAL[system]
    assert picked.summary == "" and f"{system}: local runner (heartbeat" in picked.log


@both_linux
@pytest.mark.parametrize(("waiting", "limit"), [("2", "1"), ("5", "4"), ("10", "9"), ("100", "8")])
def test_one_more_waiting_than_the_limit_is_enough(tmp_path: Path, system: str, waiting: str, limit: str) -> None:
    picked = pick(tmp_path, **of(system, SEEN=now(), WAITING=waiting, OVERFLOW=limit))
    assert picked.outputs[system] == HOSTED[system]
    assert f"{waiting} jobs wait for a free VM (its overflow_after is {limit})" in picked.summary


@both_linux
def test_with_the_fallback_off_there_is_never_overflow(tmp_path: Path, system: str) -> None:
    picked = pick(tmp_path, **of(system, SEEN=now(), FALLBACK="false", WAITING="9", OVERFLOW="4"))
    assert picked.outputs[system] == LOCAL[system] and picked.summary == ""


@both_linux
@pytest.mark.parametrize(("seen", "fallback", "ran", "why"), [
    ("0", "", "GitHub runner (`ubuntu-22.04`)", "the local runner was stopped"),
    ("1000", "", "GitHub runner (`ubuntu-22.04`)", "the local runner's heartbeat is"),
    ("0", "false", "waiting for the local runner", "the local runner was stopped"),
])
def test_a_heartbeat_that_is_off_or_stale_keeps_its_own_reason_whatever_the_count(
        tmp_path: Path, system: str, seen: str, fallback: str, ran: str, why: str) -> None:
    picked = pick(tmp_path, **of(system, SEEN=seen, FALLBACK=fallback, WAITING="9", OVERFLOW="4",
                                  HOSTED="ubuntu-22.04"))
    assert f"| {system} | {ran} | {why}" in picked.summary
    assert "too far behind" not in picked.summary and "overflow_after" not in picked.summary


@both_linux
def test_overflow_comments_on_the_pull_request_and_the_comment_is_taken_back(tmp_path: Path, system: str) -> None:
    picked = pick(tmp_path, event="pull_request", **of(system, SEEN=now(), WAITING="9", OVERFLOW="4"))
    body = picked.body()
    assert body.startswith("<!-- runshed pick: fallback -->\n**Some jobs ran on GitHub runners")
    assert f"| {system} | GitHub runner (`{HOSTED[system][1:-1]}`) | {BEHIND} |" in body
    assert body.endswith("wait for a free VM. This comment is updated on later runs.")
    (tmp_path / "later").mkdir()
    later = pick(tmp_path / "later", event="pull_request", found="123 fallback\n",
                 **of(system, SEEN=now(), WAITING="4", OVERFLOW="4"))
    assert later.body().startswith("<!-- runshed pick: back -->\n**The jobs run on local runners again.**")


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


@both_linux
def test_a_later_fallback_edits_the_same_comment(tmp_path: Path, system: str) -> None:
    picked = pick(tmp_path, event="pull_request", found="123 fallback\n", **of(system, SEEN="0"))
    assert picked.writes()[0][:4] == ["api", "-X", "PATCH", "repos/o/r/issues/comments/123"]
    assert picked.body().startswith("<!-- runshed pick: fallback -->")


def test_waiting_comments_too(tmp_path: Path) -> None:
    picked = pick(tmp_path, event="pull_request", MACOS_SEEN="0", MACOS_FALLBACK="false")
    assert picked.body().startswith("<!-- runshed pick: waiting -->\n**Some jobs are waiting")


@both_linux
@pytest.mark.parametrize(("was", "earlier"), [("fallback", "Earlier runs fell back to GitHub runners."),
                                              ("waiting", "Earlier runs waited for one.")])
def test_back_on_local_runners_edits_the_comment(tmp_path: Path, system: str, was: str, earlier: str) -> None:
    picked = pick(tmp_path, event="pull_request", found=f"123 {was}\n", **of(system, SEEN=now()))
    assert picked.writes()[0][:4] == ["api", "-X", "PATCH", "repos/o/r/issues/comments/123"]
    body = picked.body()
    assert body.startswith(f"<!-- runshed pick: back -->\n**The jobs run on local runners again.** {earlier}")
    assert f"| {system} | local runner | heartbeat" in body and "updated on later runs" not in body
    assert picked.summary == ""


@both_linux
@pytest.mark.parametrize("found", ["", "123 back\n"])
def test_local_runners_with_nothing_to_take_back_make_no_comment(tmp_path: Path, system: str, found: str) -> None:
    picked = pick(tmp_path, event="pull_request", found=found, **of(system, SEEN=now()))
    assert len(picked.calls) == 1 and picked.writes() == []


@both_linux
def test_a_push_writes_the_summary_and_no_comment(tmp_path: Path, system: str) -> None:
    picked = pick(tmp_path, **of(system, SEEN="0"))
    assert "Some jobs ran on GitHub runners" in picked.summary and picked.calls == []


@both_linux
@pytest.mark.parametrize("fails", ["read", "write"])
def test_without_access_to_the_pull_request_it_only_says_so(tmp_path: Path, system: str, fails: str) -> None:
    picked = pick(tmp_path, event="pull_request", fails=fails, **of(system, SEEN="0"))
    assert picked.outputs[system] == HOSTED[system] and "Some jobs ran on GitHub runners" in picked.summary
    assert "::notice::No comment on the pull request: give the pick job pull-requests: write" in picked.log
    assert len(picked.calls) == (1 if fails == "read" else 2)


@pytest.mark.parametrize(("on", "off"), [("linux", "linux-arm64"), ("linux-arm64", "linux")])
def test_an_x64_and_an_arm64_computer_never_answer_for_each_other(tmp_path: Path, on: str, off: str) -> None:
    picked = pick(tmp_path, **of(on, SEEN=now(), FALLBACK="false", OVERFLOW="4"), **of(off, SEEN="0", WAITING="9"))
    assert picked.outputs == {**HOSTED, on: LOCAL[on]}
    assert f"| {on} | local runner | heartbeat" in picked.summary
    assert f"| {off} | GitHub runner (`{HOSTED[off][1:-1]}`) | the local runner was stopped" in picked.summary
    (tmp_path / "waits").mkdir()   # the same with the fallback off for the one that's off, and on for the other
    waits = pick(tmp_path / "waits", **of(on, SEEN=now()), **of(off, SEEN="0", FALLBACK="false"))
    assert waits.outputs == {**HOSTED, on: LOCAL[on], off: LOCAL[off]}
    assert f"| {off} | waiting for the local runner | the local runner was stopped" in waits.summary


@pytest.mark.parametrize("given", [
    {"LINUX_SEEN": "0", "WINDOWS_SEEN": "1000", "MACOS_SEEN": "0", "MACOS_FALLBACK": "false"},   # stale, waiting
    {"LINUX_SEEN": "1000", "LINUX_STALE": "9999999999", "LINUX_WAITING": "9", "LINUX_OVERFLOW": "4"},   # overflow
    {"LINUX_SEEN": "1000", "LINUX_STALE": "9999999999"},   # back on local runners
    {},
])
def test_a_repo_without_arm64_variables_is_told_nothing_about_arm64(tmp_path: Path, given: dict[str, str]) -> None:
    # A workflow from before linux-arm64 calls this one with a repo's variables as they were: only its log and the
    # new output, which that workflow doesn't read, name the new system
    picked = pick(tmp_path, event="pull_request", found="123 fallback\n", **given)
    assert picked.outputs.pop("linux-arm64") == HOSTED["linux-arm64"]
    assert set(picked.outputs) == {"linux", "windows", "macos"}
    assert "arm64" not in picked.summary and "arm64" not in json.dumps(picked.calls)
    assert bool(picked.writes()) == bool(given)


def test_every_system_has_its_own_variables_inputs_and_outputs() -> None:
    """What the script above is given: each name in the workflow is wired to the same system's."""
    text = PICK.read_text(encoding="utf-8")
    ends = {"SEEN": "SEEN", "FALLBACK": "FALLBACK", "STALE": "STALE_SECONDS", "WAITING": "WAITING",
            "OVERFLOW": "OVERFLOW_AFTER"}
    for system, runner in HOSTED.items():
        name = variable(system)
        for what, end in ends.items():
            assert f"          {name}_{what}: ${{{{ fromJSON(inputs.vars).RUNSHED_{name}_{end} }}}}\n" in text
        assert f"          {name}_HOSTED: ${{{{ inputs.{system}-hosted }}}}\n" in text
        assert f"      {system}: ${{{{ steps.pick.outputs.{system} }}}}\n" in text
        assert f"        value: ${{{{ jobs.pick.outputs.{system} }}}}\n" in text
        default = text.split(f"      {system}-hosted:\n", 1)[1].split("default: ", 1)[1].split()[0]
        assert default == runner.strip('"')
