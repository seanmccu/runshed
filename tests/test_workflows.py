from __future__ import annotations

from pathlib import Path

from runshed._workflows import PICK_JOB, Job, Runs, changes, clone_of, jobs, read

PICK = "seanmccu/runshed/.github/workflows/pick.yml@0123456789abcdef0123456789abcdef01234567"


def where(text: str) -> dict[str, tuple[Runs, str]]:
    return {j.name: (j.runs, j.runs_on) for j in jobs("ci.yml", text)}


def test_jobs_say_where_they_run() -> None:
    text = f"""name: CI
on: [push]
jobs:
  # the pick job first
  pick:
    uses: {PICK}  # pinned
    with:
      vars: ${{{{ toJSON(vars) }}}}

  build:
    needs: pick
    runs-on: ${{{{ fromJSON(needs.pick.outputs.windows) }}}}
    steps:
      - run: echo runs-on in a step's text isn't the job's
  matrix:
    needs: [pick]
    strategy:
      matrix:
        runner: ${{{{ fromJSON(needs.pick.outputs.all) }}}}
    runs-on: ${{{{ matrix.runner }}}}
  gate:
    runs-on: ubuntu-latest
  listed:
    runs-on:
      - self-hosted
      - runshed-linux
  old:
    runs-on: [self-hosted, ci-runners-linux]
  reuse:
    uses: ./.github/workflows/other.yml
  nothing:
    steps: []
"""
    assert where(text) == {
        "pick": (Runs.PICK, ""),
        "build": (Runs.PICKED, "${{ fromJSON(needs.pick.outputs.windows) }}"),
        "matrix": (Runs.PICKED, "${{ matrix.runner }}"),
        "gate": (Runs.GITHUB, "ubuntu-latest"),
        "listed": (Runs.RUNSHED, "- self-hosted - runshed-linux"),
        "old": (Runs.OTHER, "[self-hosted, ci-runners-linux]"),
        "reuse": (Runs.CALLS, ""),
        "nothing": (Runs.GITHUB, ""),
    }


def test_without_a_pick_job_nothing_is_picked() -> None:
    text = "jobs:\n  a:\n    runs-on: ${{ fromJSON(needs.pick.outputs.linux) }}\n"
    assert where(text) == {"a": (Runs.GITHUB, "${{ fromJSON(needs.pick.outputs.linux) }}")}


def test_a_pick_job_under_another_id_counts() -> None:
    text = f"jobs:\n    choose:\n        uses: {PICK}\n    a:\n        runs-on: ${{{{ needs.choose.outputs.linux }}}}\n"
    assert where(text) == {"choose": (Runs.PICK, ""), "a": (Runs.PICKED, "${{ needs.choose.outputs.linux }}")}


def test_no_jobs_reads_as_none() -> None:
    assert jobs("x.yml", "name: x\non: push\n") == []
    assert jobs("x.yml", "jobs:\nname: x\n") == []


def test_read_takes_each_workflow_file_in_name_order(tmp_path: Path) -> None:
    flows = tmp_path / ".github" / "workflows"
    flows.mkdir(parents=True)
    (flows / "b.yaml").write_text("jobs:\n  y:\n    runs-on: ubuntu-latest\n", encoding="utf-8")
    (flows / "a.yml").write_text("jobs:\n  x:\n    runs-on: ubuntu-latest\n", encoding="utf-8")
    (flows / "notes.md").write_text("jobs:\n  z:\n", encoding="utf-8")
    assert read(tmp_path) == [Job("a.yml", "x", Runs.GITHUB, "ubuntu-latest"),
                              Job("b.yaml", "y", Runs.GITHUB, "ubuntu-latest")]
    assert read(tmp_path / "missing") == []


def test_clone_of_matches_https_and_ssh_remotes_ignoring_case() -> None:
    assert clone_of("origin\thttps://github.com/Me/Repo.git (fetch)\n", "me/repo")
    assert clone_of("origin\tgit@github.com:me/repo (push)\n", "me/repo")
    assert not clone_of("origin\thttps://github.com/me/repo-two.git (fetch)\n", "me/repo")
    assert not clone_of("", "me/repo")


def test_needs_and_uses_are_read_in_each_form() -> None:
    text = (f"jobs:\n  pick:\n    uses: {PICK}  # main\n  a:\n    needs: pick\n    runs-on: x\n"
            "  b:\n    needs: [a, 'pick']\n    runs-on: x\n  c:\n    needs:\n      - a\n      - b  # last\n"
            "    runs-on: x\n")
    found = {j.name: j for j in jobs("ci.yml", text)}
    assert found["pick"].uses == PICK
    assert (found["a"].needs, found["b"].needs, found["c"].needs) == (("pick",), ("a", "pick"), ("a", "b"))


def test_a_jobs_system_comes_from_a_plain_runs_on() -> None:
    def system(runs_on: str) -> str | None:
        return Job("ci.yml", "x", Runs.GITHUB, runs_on).system
    assert [system(r) for r in ("ubuntu-24.04", "windows-2022", "macos-15", "[self-hosted, linux]",
                                "${{ matrix.os }}", "my-runner", "")] == [
        "linux", "windows", "macos", "linux", None, None, None]


def test_changes_add_the_pick_job_where_a_workflow_has_none() -> None:
    text = ("jobs:\n  build:\n    runs-on: ubuntu-latest\n  win:\n    needs: [build]\n    runs-on: windows-2022\n"
            "  matrix:\n    needs: build\n    runs-on: ${{ matrix.os }}\n  odd:\n    runs-on: my-runner\n")
    printed = changes(jobs("ci.yml", text), "o/runshed/.github/workflows/pick.yml@abc # main")
    leave = "Leave alone any job that should stay on GitHub's runners: a gate job, a release, a job with secrets."
    assert printed == f"""{leave}

.github/workflows/ci.yml:
  Add the pick job under jobs:

{PICK_JOB.format(uses="o/runshed/.github/workflows/pick.yml@abc # main")}

  Then, in each job that should run here:

  build:   # now runs-on: ubuntu-latest
    needs: pick
    runs-on: ${{{{ fromJSON(needs.pick.outputs.linux) }}}}

  win:   # now runs-on: windows-2022
    needs: [build, pick]
    runs-on: ${{{{ fromJSON(needs.pick.outputs.windows) }}}}

  matrix:   # now runs-on: ${{{{ matrix.os }}}}
    needs: [build, pick]
    runs-on: ${{{{ fromJSON(needs.pick.outputs[matrix.system]) }}}}
    # with the matrix naming each entry's system: system: [linux, windows] (as in runshed's examples/using-pick.yml)

  odd:   # now runs-on: my-runner
    needs: pick
    runs-on: ${{{{ fromJSON(needs.pick.outputs.<linux, windows or macos>) }}}}
    # runshed can't tell this job's system from its runs-on: name it
"""


def test_changes_use_the_pick_job_a_workflow_has_and_skip_the_rest() -> None:
    text = (f"jobs:\n  choose:\n    uses: {PICK}\n  done:\n    needs: choose\n"
            "    runs-on: ${{ fromJSON(needs.choose.outputs.linux) }}\n  gate:\n    needs: [done, choose]\n"
            "    runs-on: ubuntu-latest\n  local:\n    runs-on: [self-hosted, runshed-linux]\n")
    other = "jobs:\n  pick:\n    runs-on: ubuntu-latest\n"   # a job of its own named pick: the new one is renamed
    found = jobs("ci.yml", text) + jobs("other.yml", other)
    printed = changes(found, "u")
    assert "  gate:   # now runs-on: ubuntu-latest\n    needs: [done, choose]\n" \
           "    runs-on: ${{ fromJSON(needs.choose.outputs.linux) }}" in printed
    assert "local:" not in printed and printed.count("Add the pick job") == 1
    assert "  runshed-pick:\n    uses: u\n" in printed and "needs: runshed-pick" in printed
    assert changes(jobs("ci.yml", text)[:2], "u") == ""
