from __future__ import annotations

from pathlib import Path

from runshed._workflows import Job, Runs, clone_of, jobs, read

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
      seen: ${{{{ toJSON(vars) }}}}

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
