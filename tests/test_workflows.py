from __future__ import annotations

from pathlib import Path

import pytest

from runshed._workflows import PICK_JOB, Job, Runs, changes, clone_of, jobs, read, route

PICK = "seanmccu/runshed/.github/workflows/pick.yml@0123456789abcdef0123456789abcdef01234567"
ON = {"linux": True, "windows": True, "macos": True}    # each system's fallback setting
OFF = {"linux": False, "windows": False, "macos": False}
ALL = ("linux", "windows", "macos")                     # the systems served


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
    printed = changes(jobs("ci.yml", text), "o/runshed/.github/workflows/pick.yml@abc # main", ON, ALL)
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
    # with the matrix naming each entry's system: system: [linux, windows], as in
    # https://github.com/seanmccu/runshed/blob/main/examples/using-pick.yml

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
    printed = changes(found, "u", ON, ALL)
    assert "  gate:   # now runs-on: ubuntu-latest\n    needs: [done, choose]\n" \
           "    runs-on: ${{ fromJSON(needs.choose.outputs.linux) }}" in printed
    assert "  local:   # now runs-on: [self-hosted, runshed-linux]\n    needs: choose\n" in printed
    assert "done:" not in printed and printed.count("Add the pick job") == 1
    assert "  runshed-pick:\n    uses: u\n" in printed and "needs: runshed-pick" in printed
    assert changes(jobs("ci.yml", text)[:2], "u", ON, ALL) == ""


def test_a_runs_on_with_runsheds_label_runs_on_runsheds_runners() -> None:
    text = ("jobs:\n  a:\n    runs-on: [self-hosted, runshed-linux]\n"
            "  b:\n    runs-on: [self-hosted, \"runshed-${{ matrix.system }}\"]\n"
            "  c:\n    runs-on: [self-hosted, runshed-linuxish]\n")
    assert [(j.runs, j.system) for j in jobs("ci.yml", text)] == [
        (Runs.RUNSHED, "linux"), (Runs.RUNSHED, None), (Runs.OTHER, "linux")]


def test_an_arm64_linux_job_is_never_read_as_x64_nor_the_other_way_round() -> None:
    def read_as(runs_on: str) -> tuple[Runs, str | None]:
        found, = jobs("ci.yml", f"jobs:\n  a:\n    runs-on: {runs_on}\n")
        return found.runs, found.system
    assert read_as("[self-hosted, runshed-linux-arm64]") == (Runs.RUNSHED, "linux-arm64")
    assert read_as("[self-hosted, runshed-linux]") == (Runs.RUNSHED, "linux")
    assert read_as("[self-hosted, runshed-linux-armv7]")[0] is Runs.OTHER   # not a label of runshed's
    for label in ("ubuntu-24.04-arm", "ubuntu-22.04-arm", "my-linux-arm64", "ubuntu-aarch64"):
        assert read_as(label) == (Runs.GITHUB, "linux-arm64"), label
    for label in ("ubuntu-latest", "ubuntu-24.04", "linux-alarm", "ubuntu-farm-4"):
        assert read_as(label) == (Runs.GITHUB, "linux"), label
    assert read_as("[self-hosted, Linux, ARM64]") == (Runs.OTHER, "linux-arm64")
    assert read_as("macos-15") == (Runs.GITHUB, "macos")


BOTH_LINUX = ("jobs:\n  x64:\n    runs-on: ubuntu-24.04\n  arm:\n    runs-on: ubuntu-24.04-arm\n"
              "  mine:\n    runs-on: [self-hosted, runshed-linux]\n"
              "  mine-arm:\n    runs-on: [self-hosted, runshed-linux-arm64]\n  odd:\n    runs-on: my-runner\n")


def test_a_workflow_with_both_kinds_of_linux_keeps_them_apart() -> None:
    found = jobs("ci.yml", BOTH_LINUX)
    assert [(j.name, j.runs, j.system) for j in found[:4]] == [
        ("x64", Runs.GITHUB, "linux"), ("arm", Runs.GITHUB, "linux-arm64"),
        ("mine", Runs.RUNSHED, "linux"), ("mine-arm", Runs.RUNSHED, "linux-arm64")]
    off = {**OFF, "linux-arm64": False}
    mac = changes(found, "", off, ("macos", "linux-arm64"))
    assert "  arm:   # now runs-on: ubuntu-24.04-arm\n    runs-on: [self-hosted, runshed-linux-arm64]\n" in mac
    assert "  x64:   # now runs-on: ubuntu-24.04\n    # this computer doesn't serve linux jobs" in mac
    assert "runshed-<linux, linux-arm64, windows or macos>" in mac
    pc = changes(found, "", off, ("windows", "linux"))
    assert "  x64:   # now runs-on: ubuntu-24.04\n    runs-on: [self-hosted, runshed-linux]\n" in pc
    assert "  arm:   # now runs-on: ubuntu-24.04-arm\n    # this computer doesn't serve linux-arm64 jobs" in pc
    assert "runshed-<linux, windows or macos>" in pc


def test_a_picked_arm64_job_says_an_older_pick_pin_needs_updating() -> None:
    on = {**ON, "linux-arm64": True}
    line = "    runs-on: ${{ fromJSON(needs.pick.outputs.linux-arm64) }}\n"
    hint = "    # the pick job's pin needs a version of the pick workflow with this output: update an older one"
    new = changes(jobs("ci.yml", "jobs:\n  a:\n    runs-on: ubuntu-24.04-arm\n"), "u", on, ("linux-arm64",))
    assert line.strip() in new and hint not in new   # the pick job it adds is runshed's newest
    has = f"jobs:\n  pick:\n    uses: {PICK}\n  a:\n    runs-on: ubuntu-24.04-arm\n  b:\n    runs-on: ubuntu-latest\n"
    old = changes(jobs("ci.yml", has), "u", on, ("linux-arm64",))
    assert line + hint in old and old.count(hint) == 1
    other = jobs("ci.yml", has)[:1] + jobs("x.yml", "jobs:\n  a:\n    runs-on: ubuntu-24.04-arm\n")
    assert hint in changes(other, PICK, on, ("linux-arm64",))   # another workflow's pin, for the pick job it adds


def test_route_follows_each_systems_fallback_and_what_is_served_here() -> None:
    def how(runs_on: str, fallback: dict[str, bool], served: tuple[str, ...] = ("windows",)) -> str:
        return route(Job("ci.yml", "x", Runs.GITHUB, runs_on), fallback, served)
    assert how("windows-2022", OFF) == "plain"
    assert how("windows-2022", {**OFF, "windows": True}) == "pick"
    assert how("ubuntu-latest", OFF) == "skip"   # no machine here serves Linux: a plain runs-on might wait forever
    assert how("ubuntu-latest", {**OFF, "linux": True}) == "pick"   # the pick job sends it where it can run
    assert how("${{ matrix.os }}", OFF) == "plain"
    assert how("${{ matrix.os }}", {**OFF, "linux": True}) == "plain"   # only the systems served here count
    assert how("${{ matrix.os }}", {**OFF, "windows": True}) == "pick"


def test_changes_with_the_fallback_off_give_a_plain_runs_on_and_no_pick_job() -> None:
    text = ("jobs:\n  build:\n    needs: [lint]\n    runs-on: windows-2022\n  matrix:\n    runs-on: ${{ matrix.os }}\n"
            "  odd:\n    runs-on: my-runner\n  mac:\n    runs-on: macos-15\n")
    printed = changes(jobs("ci.yml", text), "", OFF, ("windows", "linux"))
    assert printed.endswith("""Then, in each job that should run here:

  build:   # now runs-on: windows-2022
    runs-on: [self-hosted, runshed-windows]

  matrix:   # now runs-on: ${{ matrix.os }}
    runs-on: [self-hosted, "runshed-${{ matrix.system }}"]
    # with the matrix naming each entry's system: system: [linux, windows], as in
    # https://github.com/seanmccu/runshed/blob/main/docs/workflows.md

  odd:   # now runs-on: my-runner
    runs-on: [self-hosted, runshed-<linux, windows or macos>]
    # runshed can't tell this job's system from its runs-on: name it

  mac:   # now runs-on: macos-15
    # this computer doesn't serve macos jobs, and their fallback is off: run runshed repo add on the computer that \
does, or leave the job on GitHub's runners
""")
    assert "Add the pick job" not in printed and "needs:" not in printed


def test_changes_mix_plain_and_picked_jobs_by_system() -> None:
    text = "jobs:\n  win:\n    runs-on: windows-2022\n  lin:\n    runs-on: ubuntu-24.04\n"
    printed = changes(jobs("ci.yml", text), "u", {**OFF, "linux": True}, ("windows", "linux"))
    assert "  win:   # now runs-on: windows-2022\n    runs-on: [self-hosted, runshed-windows]\n" in printed
    assert "  lin:   # now runs-on: ubuntu-24.04\n    needs: pick\n" \
           "    runs-on: ${{ fromJSON(needs.pick.outputs.linux) }}\n" in printed
    assert printed.count("Add the pick job") == 1


@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_quoted_uses_is_the_pick_job_all_the_same(quote: str) -> None:
    text = (f"jobs:\n  pick:\n    uses: {quote}{PICK}{quote}  # pinned\n  a:\n    needs: pick\n"
            "    runs-on: ${{ fromJSON(needs.pick.outputs.linux) }}\n")
    found = jobs("ci.yml", text)
    assert [j.runs for j in found] == [Runs.PICK, Runs.PICKED]
    assert found[0].uses == PICK   # repo add prints it for another workflow


def test_a_comment_after_jobs_hides_no_job() -> None:
    assert list(where("jobs:  # what CI runs\n  a:\n    runs-on: ubuntu-latest\n")) == ["a"]


def test_a_list_at_its_keys_own_indentation_is_read() -> None:
    text = ("jobs:\n  a:\n    needs:\n    - build\n    - lint  # last\n    runs-on:\n    - self-hosted\n"
            "    - runshed-linux\n    steps:\n    - uses: actions/checkout@v6\n    - run: ls\n"
            "  b:\n    runs-on: ubuntu-latest\n")
    found = jobs("ci.yml", text)
    assert [(j.name, j.runs, j.needs) for j in found] == [
        ("a", Runs.RUNSHED, ("build", "lint")), ("b", Runs.GITHUB, ())]


def test_repo_add_keeps_a_need_written_at_its_keys_own_indentation() -> None:
    text = "jobs:\n  a:\n    needs:\n    - build\n    runs-on: ubuntu-latest\n"
    assert "needs: [build, pick]" in changes(jobs("ci.yml", text), "u", ON, ALL)


@pytest.mark.parametrize("fallback", [ON, OFF], ids=["fallback-on", "fallback-off"])
@pytest.mark.parametrize(("label", "needs", "has"), [
    ("windows-11-arm", "arm64", "windows VMs are x64"), ("windows-11-vs2026-arm", "arm64", "windows VMs are x64"),
    ("macos-15-intel", "x64", "macos VMs are arm64"), ("macos-26-intel", "x64", "macos VMs are arm64"),
    ("macos-15-large", "x64", "macos VMs are arm64"), ("macos-latest-large", "x64", "macos VMs are arm64")])
def test_repo_add_offers_no_runner_with_another_cpu(label: str, needs: str, has: str,
                                                    fallback: dict[str, bool]) -> None:
    printed = changes(jobs("ci.yml", f"jobs:\n  a:\n    runs-on: {label}\n"), "u", fallback, ALL)
    assert printed.endswith(f"  a:   # now runs-on: {label}\n    # it needs {needs}, and runshed's {has}: "
                            "leave the job on GitHub's runners\n")
    assert "Add the pick job" not in printed


@pytest.mark.parametrize(("label", "system"), [
    ("windows-2025-vs2026", "windows"), ("macos-latest", "macos"), ("macos-26", "macos"),
    ("macos-15-xlarge", "macos"), ("macos-latest-xlarge", "macos")])
def test_repo_add_still_offers_a_runner_with_the_same_cpu(label: str, system: str) -> None:
    printed = changes(jobs("ci.yml", f"jobs:\n  a:\n    runs-on: {label}\n"), "", OFF, ALL)
    assert f"    runs-on: [self-hosted, runshed-{system}]\n" in printed


PLAIN = ("jobs:\n  lin:\n    needs: build\n    runs-on: [self-hosted, runshed-linux]\n"
         "  win:\n    runs-on: [self-hosted, runshed-windows]\n")
PLAIN_MATRIX = "jobs:\n  a:\n    runs-on: [self-hosted, \"runshed-${{ matrix.system }}\"]\n"


def test_a_plain_label_gets_the_pick_jobs_lines_once_its_systems_fallback_is_on() -> None:
    printed = changes(jobs("ci.yml", PLAIN), "u", {**OFF, "linux": True}, ALL)
    assert printed.count("Add the pick job") == 1 and "  pick:\n    uses: u\n" in printed
    assert printed.endswith("  lin:   # now runs-on: [self-hosted, runshed-linux]\n    needs: [build, pick]\n"
                            "    runs-on: ${{ fromJSON(needs.pick.outputs.linux) }}\n")   # and win is left alone
    matrix = changes(jobs("ci.yml", PLAIN_MATRIX), "u", {**OFF, "linux": True}, ALL)
    assert "    runs-on: ${{ fromJSON(needs.pick.outputs[matrix.system]) }}\n" in matrix


def test_a_plain_label_with_the_fallback_off_is_left_alone() -> None:
    assert changes(jobs("ci.yml", PLAIN), "", OFF, ALL) == ""
    assert changes(jobs("ci.yml", PLAIN), "", OFF, ("macos",)) == ""   # served by another computer: still right
    assert changes(jobs("ci.yml", PLAIN_MATRIX), "", {**OFF, "linux": True}, ("windows",)) == ""
