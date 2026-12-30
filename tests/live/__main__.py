"""Tests runshed in real VMs on this computer, scenario by scenario, beside the installed service and without touching
it. pytest doesn't run it: it needs the systems' VMs, the installed service's GitHub App and gh signed in.

Each run makes a new private repo under the account gh is signed in to, which it never deletes. Each scenario makes
throwaway machines: home folders of their own, each with runshed serve run by the test, the labels runshed-live-<system>
and the installed service's App key read in place. The test's folder is ~/.runshed-live: a folder for each run, which
is deleted once it passes, and what its machines share between runs (the Windows tools, on a Mac Tart's base VM).

  uv run python tests/live list                       what each scenario checks
  uv run python tests/live run                        every scenario, on each system this computer serves
  uv run python tests/live run --only fresh-vm        one scenario (repeat it for more)
  uv run python tests/live run --system linux         on one system
  uv run python tests/live run --system linux-arm64   on a Mac, arm64 Linux: only when it's named
  uv run python tests/live run --keep                 keep each scenario's folder, also if it passed
  uv run python tests/live run --runshed 0.5.0        test that release instead (or a branch, tag, commit or wheel)
  uv run python tests/live run --paid                 also the scenarios that cost Actions minutes on GitHub's runners
  uv run python tests/live run --only sleep --sleep   the scenario that puts this Mac to sleep: from a terminal on it

The steps, and what goes in a pull request: .agents/skills/live-test/SKILL.md"""

from __future__ import annotations

import argparse
import io
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from github import Repo
from install import install
from machines import (
    APP_FOLDER,
    ARM64_LINUX,
    ARM64_LINUX_NEEDS,
    INSTALLED,
    ROOT,
    THIS_CHECKOUT,
    Host,
    Results,
    Runshed,
    Skip,
    Stop,
    World,
    can_serve,
    can_test,
    delete_folder,
    installed_running,
    keep_awake,
    leftovers,
    prepare_macos,
    wait_for_macos_vms,
    wait_for_windows_sandbox,
)
from scenarios import Found, every

TEST_HOME = Path.home() / ".runshed-live"


def commit() -> str:
    """The commit this checkout is at, and whether it has changes."""
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"], capture_output=True,
                          encoding="utf-8", check=False).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, encoding="utf-8", check=False).stdout.strip()
    return f"{head or '?'}{' with changes' if dirty else ''}"


def preflight(systems: Sequence[str]) -> None:
    """What the run needs before it makes a repo: the installed service's App, gh signed in, sbx for Linux."""
    if not any((INSTALLED / APP_FOLDER).glob("**/*.pem")):
        raise SystemExit(f"no GitHub App key in {INSTALLED / APP_FOLDER}: set up runshed first (runshed init)")
    if subprocess.run(["gh", "auth", "status"], capture_output=True, check=False).returncode:
        raise SystemExit("gh isn't signed in: gh auth login")
    if {"linux", ARM64_LINUX} & set(systems) and (
            shutil.which("sbx") is None
            or subprocess.run(["sbx", "version"], capture_output=True, check=False).returncode):
        raise SystemExit("sbx isn't there, which Linux jobs need: leave Linux out with --system")


def scenario(found: Found, folder: Path, repo: Repo, runshed: Runshed, shared: Path, systems: Sequence[str],
             keep: bool) -> Results:
    """Runs a scenario in a world of its own, then the checks after every scenario. Raises Skip, and Stop when
    something after the scenario fails: this one fails then, and the next one runs."""
    print(f"\n== {found.name}: {found.about}", flush=True)
    world = World(folder / found.name, repo, runshed, shared)
    world.folder.mkdir(parents=True)
    results = Results()
    try:
        if "windows" in systems:
            wait_for_windows_sandbox()
        if "macos" in systems:
            wait_for_macos_vms(shared)
        found.scenario.run(world, systems, results)
    except Skip:
        world.close()
        repo.cancel_started()
        delete_folder(world.folder)
        raise
    except Stop as stopped:
        results.check("the scenario ran to its end", False, str(stopped))
    finally:
        world.close()
        repo.cancel_started()
    time.sleep(5)   # GitHub lists a runner a moment longer than it takes to remove
    for what, ok, why in leftovers(world, [r for r in repo.runners() if any(m.owns(r) for m in world.machines)]):
        results.check(what, ok, why)
    if results.failed or keep:
        print(f"     its folder: {world.folder}", flush=True)
    else:
        delete_folder(world.folder)
    return results


def ready_mac(runshed: Runshed, shared: Path) -> None:
    """Sets up what a Mac's macOS machines share."""
    folder = Path(tempfile.mkdtemp(prefix="prepare-", dir=TEST_HOME))
    try:
        prepare_macos(World(folder, Repo("prepare/no-repo"), runshed, shared))
    finally:
        delete_folder(folder)


def report(runshed: Runshed, systems: Sequence[str], outcome: dict[str, str], unrun: Sequence[str]) -> None:
    """What goes in the pull request: no computer names, addresses or names of private repos."""
    print("\n## Live test\n")
    print(f"- Commit: {commit()}, testing runshed {runshed.about}")
    print(f"- Systems: {', '.join(systems)} ({sys.platform})")
    print("\n| Scenario | Result |\n|---|---|")
    for name, result in outcome.items():
        print(f"| {name} | {result} |")
    if unrun:
        print("\nNot run: " + "; ".join(unrun))


def main() -> int:
    parser = argparse.ArgumentParser(prog="tests/live", description="Tests runshed in real VMs on this computer, "
                                     "beside the installed service.")
    parser.add_argument("what", choices=("run", "list"), help="run the scenarios, or list what each one checks")
    parser.add_argument("--only", action="append", metavar="SCENARIO", help="run only this scenario; repeatable")
    parser.add_argument("--system", action="append", choices=can_test() or None,
                        help="run on this system only; repeatable (default: each one this computer serves, which "
                             "on a Mac leaves out linux-arm64)")
    parser.add_argument("--keep", action="store_true", help="keep each scenario's folder, also if it passed")
    parser.add_argument("--paid", action="store_true",
                        help="also run the scenarios that send a job to GitHub's runners, which costs Actions minutes")
    parser.add_argument("--sleep", action="store_true",
                        help="also run the scenario that puts this Mac to sleep for some minutes, the installed "
                             "service included. It needs you at the Mac: sudo asks for your password")
    parser.add_argument("--runshed", metavar="WHAT",
                        help="the runshed the machines run, instead of this checkout's: a release from PyPI, such as "
                             "0.5.0, a branch, tag or commit of this repo, or a wheel. A scenario that needs a later "
                             "one is skipped")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):   # an agent's console that can't show every character
        sys.stdout.reconfigure(errors="backslashreplace")
    found = every()
    if args.what == "list":
        for each in found:
            print(f"{each.name} (runshed {each.scenario.needs}{', paid' if each.scenario.paid else ''}"
                  f"{', sleeps' if each.scenario.sleeps else ''})\n"
                  f"  {each.about}")
        return 0
    if args.only:
        unknown = set(args.only) - {each.name for each in found}
        if unknown:
            raise SystemExit(f"there is no scenario {', '.join(sorted(unknown))}: list shows them")
        found = [each for each in found if each.name in args.only]
    systems = tuple(args.system or can_serve())
    if not systems:
        raise SystemExit("this computer serves no system runshed runs jobs for")
    preflight(systems)
    TEST_HOME.mkdir(exist_ok=True)
    installed = Path(tempfile.mkdtemp(prefix="install-", dir=TEST_HOME)) if args.runshed else None
    try:
        runshed = install(args.runshed, installed) if installed else THIS_CHECKOUT
        if ARM64_LINUX in systems and (why := runshed.lacks(ARM64_LINUX_NEEDS)):
            raise SystemExit(f"{ARM64_LINUX} {why}")
        return test(args, found, systems, runshed)
    finally:
        if installed:
            delete_folder(installed)


def test(args: argparse.Namespace, found: list[Found], systems: Sequence[str], runshed: Runshed) -> int:
    before = Host.now()
    was_running = installed_running()
    print(f"Testing runshed {runshed.about} ({commit()}) on {', '.join(systems)}", flush=True)
    print(f"The installed service is {'running' if was_running else 'not running'}", flush=True)
    shared = TEST_HOME / "shared"
    for name in ("windows-tools", "downloads", "tart", "macos"):
        (shared / name).mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":   # until the run ends: runshed keeps it awake only while a VM runs
        keep_awake(True)
    if "macos" in systems:
        ready_mac(runshed, shared)
    folder = Path(tempfile.mkdtemp(prefix=time.strftime("run-%Y%m%d-%H%M%S-"), dir=TEST_HOME))
    repo: Repo | None = None   # made when the first scenario runs: a run that skips them all makes none
    outcome: dict[str, str] = {}
    unrun: list[str] = []
    for each in found:
        why = each.scenario.why_not(runshed, paid=args.paid, sleep=args.sleep)
        if not why:
            repo = repo or Repo.make()
            try:
                results = scenario(each, folder, repo, runshed, shared, systems, args.keep)
                outcome[each.name] = (f"FAIL ({len(results.failed)} of {len(results.failed) + len(results.passed)} "
                                      "checks)" if results.failed else f"PASS ({len(results.passed)} checks)")
                continue
            except Skip as itself:
                why = str(itself)
            except Stop as stopped:   # in what follows a scenario: its runs cancelled, the last checks, its folder
                print(f"FAIL {each.name} stopped after its scenario: {stopped}", flush=True)
                outcome[each.name] = "FAIL (it stopped in the checks after it)"
                continue
        print(f"\nSKIP {each.name}: {why}", flush=True)
        outcome[each.name] = f"SKIP: {why}"
        unrun.append(f"{each.name} ({why})")
    after = Host.now()
    changed = before.changes(after)
    host = Results()
    host.check("nothing outside the test's folder changed", not changed, ", ".join(changed))
    if was_running:
        host.check("the installed service kept running throughout", installed_running())
    outcome["this computer, after the run"] = "PASS" if not host.failed else "FAIL: " + "; ".join(host.failed)
    if not any(r.startswith("FAIL") for r in outcome.values()) and not args.keep:
        delete_folder(folder)
    else:
        print(f"\nThe run's folder: {folder}")
    report(runshed, systems, outcome, unrun)
    if repo is not None:
        print(f"\nThe run's repo: https://github.com/{repo.full_name} (settings: "
              f"https://github.com/{repo.full_name}/settings). The run doesn't delete it; once you're done with it:\n"
              f"  gh repo delete {repo.full_name}")
    failed = [name for name, result in outcome.items() if result.startswith("FAIL")]
    print(f"\nFailed: {'; '.join(failed)}" if failed else "\nrunshed passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
