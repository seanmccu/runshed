"""Reads a repo's workflow files, in a local clone, for where each job runs: from the pick job's answer, on
runshed's runners always, or on GitHub's runners always; and says what to change for a job to run here. runshed has
no YAML parser (standard library only), so this reads the few keys it needs by their indentation, as GitHub's
workflow files are written: a job under jobs:, its runs-on:, uses: and needs. Anything it can't follow is reported
as such, never guessed."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ._settings import System

# The pick workflow, as a job calls it: uses: <owner>/runshed/.github/workflows/pick.yml@<ref>
PICK_USES = re.compile(r"^[\w.-]+/runshed/\.github/workflows/pick\.yml@\S+$")
# Where the examples are: whoever installed runshed from PyPI has no copy of them
EXAMPLES = "https://github.com/seanmccu/runshed/blob/main"
_KEY = re.compile(r"^(\s*)([\w-]+):\s*(.*?)\s*$")
# runshed's label in a runs-on: runshed-<system>, or runshed-${{ <expression> }} (a matrix naming each entry's system).
# The whole label: runshed-linux isn't in runshed-linux-arm64
_RUNSHED = re.compile(rf"\brunshed-(({'|'.join(System)})(?![\w-])|\$\{{\{{)")
# An arm64 runner's label: GitHub's (ubuntu-24.04-arm), or a self-hosted one's (ARM64)
_ARM64 = re.compile(r"(?<![a-z0-9])(arm|arm64|aarch64)(?![a-z0-9])")
# An Intel Mac's label: GitHub's macos-15-intel, macos-15-large and macos-latest-large (-xlarge is arm64), or a
# self-hosted one's (X64)
_INTEL_MAC = re.compile(r"(?<![a-z0-9])(intel|x64|macos-(latest|\d+)-large)(?![a-z0-9])")


class Runs(Enum):
    PICKED = "picked"          # runs-on comes from the pick job's answer
    RUNSHED = "runshed"        # always runs on runshed's runners ([self-hosted, runshed-<system>])
    OTHER = "other"            # always waits for a self-hosted runner that isn't runshed's
    GITHUB = "github"          # always on GitHub's runners
    CALLS = "calls"            # calls another workflow: its jobs pick their own runners
    PICK = "pick"              # the pick job itself


@dataclass(frozen=True)
class Job:
    workflow: str        # the file's name
    name: str            # the job's id
    runs: Runs
    runs_on: str         # runs-on as written, on one line ("" for a job that calls a workflow)
    needs: tuple[str, ...] = ()   # the jobs it waits for
    uses: str = ""       # the workflow it calls, as written (the pick job's: pick.yml at its pinned ref)

    @property
    def system(self) -> str | None:
        """The system a job runs, from its runs-on: linux, linux-arm64, windows or macos; None when runs-on doesn't say
        (an expression, a matrix, a label of its own)."""
        text = self.runs_on.lower()
        if "${{" in text:
            return None
        if label := _RUNSHED.search(text):
            return label.group(1)
        for system, words in (("windows", ("windows",)), ("macos", ("macos",)), ("linux", ("ubuntu", "linux"))):
            if any(w in text for w in words):
                return "linux-arm64" if system == "linux" and _ARM64.search(text) else system
        return None

    @property
    def other_cpu(self) -> str | None:
        """The CPU a job's runs-on asks for when runshed's VM of its system has the other one: arm64 for windows,
        x64 for macos. None when it's the same, and for Linux, whose two CPUs are systems of their own."""
        text = self.runs_on.lower()
        if self.system == "windows" and _ARM64.search(text):
            return "arm64"
        if self.system == "macos" and _INTEL_MAC.search(text):
            return "x64"
        return None


def _strip(value: str) -> str:
    """A value without its trailing comment."""
    return re.sub(r"\s+#.*$", "", value).strip()


def _lines(text: str) -> list[tuple[int, str]]:
    """Each line that holds something, with its indentation; comments and blank lines left out."""
    found = []
    for line in text.replace("\t", "    ").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            found.append((len(line) - len(line.lstrip()), line.rstrip()))
    return found


def _blocks(lines: list[tuple[int, str]], start: int, indent: int) -> list[tuple[str, str, list[tuple[int, str]]]]:
    """The keys at indent from lines[start] on, until a line less indented: each key, its value on the same line,
    and the lines under it. A list's entries may be at the key's own indentation."""
    found: list[tuple[str, str, list[tuple[int, str]]]] = []
    i = start
    while i < len(lines) and lines[i][0] >= indent:
        depth, line = lines[i]
        if depth == indent and (m := _KEY.match(line)):
            j = i + 1
            while j < len(lines) and (lines[j][0] > indent or
                                      (lines[j][0] == indent and re.match(r"\s*-(\s|$)", lines[j][1]))):
                j += 1
            found.append((m.group(2), _strip(m.group(3)), lines[i + 1:j]))
            i = j
        else:
            i += 1
    return found


def _needs(value: str, under: list[tuple[int, str]]) -> tuple[str, ...]:
    """needs: as one job (needs: pick), a flow list (needs: [a, b]) or a block list (- a)."""
    words = [w.strip().strip("'\"") for w in value.strip("[]").split(",")] if value else []
    words += [_strip(line.strip()[1:]).strip("'\"") for _, line in under if line.strip().startswith("-")]
    return tuple(w for w in words if w)


def jobs(workflow: str, text: str) -> list[Job]:
    """The jobs of one workflow file, and where each runs."""
    lines = _lines(text)
    top = next((i for i, (depth, line) in enumerate(lines) if depth == 0 and re.match(r"^jobs:(\s+#.*)?$", line)), None)
    if top is None or top + 1 >= len(lines) or lines[top + 1][0] == 0:
        return []
    raw = []
    for name, _value, body in _blocks(lines, top + 1, lines[top + 1][0]):
        keys = {key: (value, under) for key, value, under in _blocks(body, 0, body[0][0])} if body else {}
        if "uses" in keys:
            keys["uses"] = (keys["uses"][0].strip("'\""), keys["uses"][1])
        raw.append((name, keys, " ".join(line.strip() for _, line in body)))
    picks = [name for name, keys, _ in raw if PICK_USES.match(keys.get("uses", ("", []))[0])]
    found = []
    for name, keys, whole in raw:
        needs = _needs(*keys.get("needs", ("", [])))
        uses = keys.get("uses", ("", []))[0]
        if name in picks:
            found.append(Job(workflow, name, Runs.PICK, "", needs, uses))
            continue
        if "uses" in keys:
            found.append(Job(workflow, name, Runs.CALLS, "", needs, uses))
            continue
        value, under = keys.get("runs-on", ("", []))
        runs_on = " ".join([value, *(_strip(line.strip()) for _, line in under)]).strip()
        from_pick = any(f"needs.{p}.outputs" in runs_on for p in picks)
        # A matrix can carry the pick job's answers: runs-on: ${{ matrix.runner }}, the matrix built from them
        from_pick = from_pick or ("matrix." in runs_on and any(f"needs.{p}.outputs" in whole for p in picks))
        if from_pick:
            runs = Runs.PICKED
        elif _RUNSHED.search(runs_on):
            runs = Runs.RUNSHED
        elif re.search(r"\bself-hosted\b", runs_on):
            runs = Runs.OTHER
        else:
            runs = Runs.GITHUB
        found.append(Job(workflow, name, runs, runs_on, needs))
    return found


def read(folder: Path) -> list[Job]:
    """The jobs of every workflow in a clone's .github/workflows, file by file in name order."""
    where = folder / ".github" / "workflows"
    files = sorted([*where.glob("*.yml"), *where.glob("*.yaml")], key=lambda p: p.name) if where.is_dir() else []
    return [job for path in files for job in jobs(path.name, path.read_text(encoding="utf-8", errors="replace"))]


def clone_of(remotes: str, repo: str) -> bool:
    """Whether git remote -v's output names repo on GitHub (https or ssh, with or without .git)."""
    owner, name = repo.lower().split("/", 1)
    pattern = re.compile(rf"github\.com[:/]{re.escape(owner)}/{re.escape(name)}(\.git)?/?(\s|$)")
    return any(pattern.search(line.lower()) for line in remotes.splitlines())


PICK_JOB = """\
  pick:
    uses: {uses}
    permissions:
      pull-requests: write   # a comment when jobs fall back to GitHub's runners; leave it out for none
    with:
      vars: ${{{{ toJSON(vars) }}}}"""


def route(job: Job, fallback: Mapping[str, bool], served: Collection[str]) -> str:
    """How a job should run here: "pick", where the pick job says, for a system whose fallback is on; "plain",
    always on runshed's runners, for a system served here with the fallback off; "skip" for a system with the
    fallback off that this computer doesn't serve, whose jobs would wait for a computer that may not be there;
    "cpu" for a job that needs another CPU than runshed's VM of its system has; "keep" for a job that stays as it is:
    one with runshed's plain label and the fallback off, or one that isn't on GitHub's runners or runshed's. A job
    whose system runs-on doesn't say goes through the pick job when any system served here has the fallback on.
    fallback: each system's setting; served: the systems this computer serves."""
    if job.runs is Runs.RUNSHED:
        on = [job.system] if job.system is not None else served
        return "pick" if any(fallback.get(s, False) for s in on) else "keep"
    if job.runs is not Runs.GITHUB:
        return "keep"
    if job.other_cpu:
        return "cpu"
    if job.system is None:
        return "pick" if any(fallback.get(s, False) for s in served) else "plain"
    if fallback.get(job.system, False):
        return "pick"
    return "plain" if job.system in served else "skip"


def changes(found: list[Job], uses: str, fallback: Mapping[str, bool], served: Collection[str]) -> str:
    """What to change, file by file, for each job to run here as its system's fallback says (route): for a job on
    GitHub's runners whose system's fallback is off, a plain runs-on with runshed's label; for one whose fallback is
    on, and one that has the plain label though it's on, where the pick job says, with the pick job to add (uses:
    the pick workflow at its pinned ref) where a workflow has none. "" when there's nothing to change."""
    out: list[str] = []
    # What to put for a job whose system runs-on doesn't say: arm64 Linux only where it's served
    unknown = f"<linux, {'linux-arm64, ' if 'linux-arm64' in served else ''}windows or macos>"
    pinned = any(j.runs is Runs.PICK for j in found)   # uses is then the pin the repo has, which may be an old one
    for workflow in dict.fromkeys(j.workflow for j in found):
        here = [j for j in found if j.workflow == workflow]
        moving = [(j, how) for j in here if (how := route(j, fallback, served)) != "keep"]
        if not moving:
            continue
        pick = next((j.name for j in here if j.runs is Runs.PICK), None)
        out.append(f".github/workflows/{workflow}:")
        if pick is None and any(how == "pick" for _, how in moving):
            pick = "pick" if "pick" not in {j.name for j in here} else "runshed-pick"
            job_text = PICK_JOB.format(uses=uses).replace("  pick:", f"  {pick}:", 1)
            out += ["  Add the pick job under jobs:", "", job_text, ""]
        out.append("  Then, in each job that should run here:")
        for job, how in moving:
            matrix = "matrix." in job.runs_on
            out += ["", f"  {job.name}:   # now runs-on: {job.runs_on or '(none)'}"]
            if how == "cpu":
                out.append(f"    # it needs {job.other_cpu}, and runshed's {job.system} VMs are "
                           f"{'x64' if job.other_cpu == 'arm64' else 'arm64'}: leave the job on GitHub's runners")
                continue
            if how == "skip":
                out.append(f"    # this computer doesn't serve {job.system} jobs, and their fallback is off: run "
                           "runshed repo add on the computer that does, or leave the job on GitHub's runners")
                continue
            if how == "pick" and pick is not None:
                needs = job.needs if pick in job.needs else (*job.needs, pick)
                output = "[matrix.system]" if matrix else f".{job.system or unknown}"
                out += [f"    needs: {needs[0] if len(needs) == 1 else '[' + ', '.join(needs) + ']'}",
                        f"    runs-on: ${{{{ fromJSON(needs.{pick}.outputs{output}) }}}}"]
                if pinned and job.system == "linux-arm64":
                    out.append(f"    # the {pick} job's pin needs a version of the pick workflow with this output: "
                               "update an older one")
            else:
                label = ("${{ matrix.system }}" if matrix else job.system or unknown)
                out.append(f"    runs-on: [self-hosted, \"runshed-{label}\"]" if matrix else
                           f"    runs-on: [self-hosted, runshed-{label}]")
            if matrix:
                out += ["    # with the matrix naming each entry's system: system: [linux, windows], as in",
                        f"    # {EXAMPLES}/{'examples/using-pick.yml' if how == 'pick' else 'docs/workflows.md'}"]
            elif job.system is None:
                out.append("    # runshed can't tell this job's system from its runs-on: name it")
        out.append("")
    if not out:
        return ""
    return ("Leave alone any job that should stay on GitHub's runners: a gate job, a release, a job with "
            "secrets.\n\n" + "\n".join(out).rstrip() + "\n")
