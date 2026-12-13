"""Reads a repo's workflow files, in a local clone, for where each job runs: from the pick job's answer, on
runshed's runners always, or on GitHub's runners always. runshed has no YAML parser (standard library only), so this
reads the few keys it needs by their indentation, as GitHub's workflow files are written: a job under jobs:, its
runs-on:, uses: and needs. Anything it can't follow is reported as such, never guessed."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

# The pick workflow, as a job calls it: uses: <owner>/runshed/.github/workflows/pick.yml@<ref>
PICK_USES = re.compile(r"^[\w.-]+/runshed/\.github/workflows/pick\.yml@\S+$")
_KEY = re.compile(r"^(\s*)([\w-]+):\s*(.*?)\s*$")


class Runs(Enum):
    PICKED = "picked"          # runs-on comes from the pick job's answer
    RUNSHED = "runshed"        # always waits for runshed's runners ([self-hosted, runshed-<system>])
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
        """The system a job on GitHub's runners runs, from its runs-on: linux, windows or macos; None when
        runs-on doesn't say (an expression, a matrix, a label of its own)."""
        text = self.runs_on.lower()
        if "${{" in text:
            return None
        for system, words in (("windows", ("windows",)), ("macos", ("macos",)), ("linux", ("ubuntu", "linux"))):
            if any(w in text for w in words):
                return system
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
    and the lines under it."""
    found: list[tuple[str, str, list[tuple[int, str]]]] = []
    i = start
    while i < len(lines) and lines[i][0] >= indent:
        depth, line = lines[i]
        if depth == indent and (m := _KEY.match(line)):
            j = i + 1
            while j < len(lines) and lines[j][0] > indent:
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
    top = next((i for i, (depth, line) in enumerate(lines) if depth == 0 and re.match(r"^jobs:\s*$", line)), None)
    if top is None or top + 1 >= len(lines) or lines[top + 1][0] == 0:
        return []
    raw = []
    for name, _value, body in _blocks(lines, top + 1, lines[top + 1][0]):
        keys = {key: (value, under) for key, value, under in _blocks(body, 0, body[0][0])} if body else {}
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
        elif re.search(r"\brunshed-(windows|linux|macos)\b", runs_on):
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
      seen: ${{{{ toJSON(vars) }}}}"""


def changes(found: list[Job], uses: str) -> str:
    """What to change, file by file, for each job on GitHub's runners to run where the pick job says: the pick job
    to add (uses: the pick workflow at its pinned ref) where a workflow has none, then each job's needs and runs-on.
    "" when there's nothing to change."""
    out: list[str] = []
    for workflow in dict.fromkeys(j.workflow for j in found):
        here = [j for j in found if j.workflow == workflow]
        moving = [j for j in here if j.runs is Runs.GITHUB]
        if not moving:
            continue
        pick = next((j.name for j in here if j.runs is Runs.PICK), None)
        out.append(f".github/workflows/{workflow}:")
        if pick is None:
            pick = "pick" if "pick" not in {j.name for j in here} else "runshed-pick"
            job_text = PICK_JOB.format(uses=uses).replace("  pick:", f"  {pick}:", 1)
            out += ["  Add the pick job under jobs:", "", job_text, ""]
        out.append("  Then, in each job that should run here:")
        for job in moving:
            needs = job.needs if pick in job.needs else (*job.needs, pick)
            matrix = "matrix." in job.runs_on
            output = "[matrix.system]" if matrix else f".{job.system or '<linux, windows or macos>'}"
            out += ["", f"  {job.name}:   # now runs-on: {job.runs_on or '(none)'}",
                    f"    needs: {needs[0] if len(needs) == 1 else '[' + ', '.join(needs) + ']'}",
                    f"    runs-on: ${{{{ fromJSON(needs.{pick}.outputs{output}) }}}}"]
            if matrix:
                out.append("    # with the matrix naming each entry's system: system: [linux, windows] (as in "
                           "runshed's examples/using-pick.yml)")
            elif job.system is None:
                out.append("    # runshed can't tell this job's system from its runs-on: name it")
        out.append("")
    if not out:
        return ""
    return ("Leave alone any job that should stay on GitHub's runners: a gate job, a release, a job with "
            "secrets.\n\n" + "\n".join(out).rstrip() + "\n")
