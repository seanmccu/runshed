"""What runshed test checks: a function for each section of its report, which Runshed.test calls in order,
with what it needs. Nothing else runs them."""

from __future__ import annotations

import json
import secrets
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import _gateway, _github, _pin, _public, _repos
from ._errors import GitHubError, NotRunning, RunshedError
from ._fleet import Backend
from ._github import AppInfo, GitHub, StoredApp
from ._http import Http
from ._linux import LinuxHost
from ._listener import HostListener
from ._report import Report
from ._runner import Runner
from ._settings import Settings, System

PROBE_WORKFLOW = "runshed-probe.yml"
LANGUAGES_WORKFLOW = "runshed-languages.yml"   # a job per language, which sets it up as on GitHub's runners
APP_CALLS_AN_HOUR = 5000   # a GitHub App installation's rate limit (each App's), which every machine's service shares
RUNNER_WARN_DAYS = 40   # GitHub stops sending jobs to a runner 63 days after a newer release (_pin.RUNNER_LIFE)
UPDATE_RUNNER = ("update runshed, then run runshed setup and runshed restart; Renovate's pull request has "
                 "the new runner")
VM_CHECK_SECONDS = 600   # the checks in a fresh VM (booting it has its own limit)
RUN_SHOWN_SECONDS = 60   # how long GitHub may answer 404 for a run it has just started, before that's an error


@dataclass(frozen=True)
class Machine:
    """This computer, as the checks that start VMs and workflows need it."""

    name: str   # its host name, as runner names use it
    platform: str
    runner: Runner
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    answering: Callable[[Sequence[str], Sequence[int]], list[str]]   # _public.answering


def served(report: Report, settings: Settings, repos_from: str, fallback_words: str) -> None:
    """The settings: what's served, and where jobs go while this computer is off (both in words)."""
    report.section("Settings")
    report.good(f"serves {', '.join(s.value for s in settings.serve)} jobs of {repos_from}")
    report.good(fallback_words)
    for system in settings.serve:
        unused = settings.overflow_unused(system)
        if unused is not None:
            report.warn(f"[{system.table}] overflow_after = {unused} does nothing, as [{system.table}] fallback is "
                        f"off: {system} jobs wait for this computer however many are queued. Set fallback = true "
                        "too, or take overflow_after out")


def apps(report: Report, github: GitHub, settings: Settings, stored: Sequence[StoredApp]) -> list[AppInfo]:
    """Each App stored here: that it signs in, its permissions, and one per account. Returns those that sign
    in. An App made before runshed asked for Pull requests works without it, so that one missing is a warning,
    and nothing at all with the check that needs it turned off ([service] cancel_conflicted_runs). A permission
    added to an App later counts only once its installation has accepted it: until then GitHub refuses the
    calls that need it, so each is checked on the installation too."""
    infos: list[AppInfo] = []
    for app in stored:
        try:
            info = github.info(app)
        except GitHubError as e:
            report.bad(f"App {app.app_id} can't sign in ({e}): if it's gone from GitHub, run runshed app "
                       f"--remove {app.app_id}")
            continue
        infos.append(info)
        report.good(f"App {info.slug} of {info.owner}; pick its repos at {_github.install_url(info.slug)}")
        try:
            accepted = github.accepted(app)
        except GitHubError:
            accepted = None   # the installation's own problems are reported with the repos, below
        for name, level in _github.PERMISSIONS.items():
            has = info.permissions.get(name)
            if has == level or (level == "read" and has == "write"):
                got = level if accepted is None else accepted.get(name)
                if got == level or (level == "read" and got == "write"):
                    continue
                waits = (f"App {info.slug} has {name}: {level}, but its installation hasn't accepted it (it has "
                         f"{got or 'none'}): open {_github.install_url(info.slug)} and accept the new permission")
                if name != _github.PULLS_PERMISSION:
                    report.bad(waits)
                elif settings.cancel_conflicted_runs:
                    report.warn(f"{waits}, then runshed restart. Until then a queued run of a pull request "
                                "with a merge conflict isn't cancelled")
                continue
            if name != _github.PULLS_PERMISSION:
                report.bad(f"App {info.slug} needs {name}: {level} (it has {has or 'none'}); change it in the "
                           "App's settings, then accept the new permissions on its installation")
            elif settings.cancel_conflicted_runs:
                report.warn(f"App {info.slug} has no {name}: {level}, so a queued run of a pull request with a "
                            "merge conflict isn't cancelled: set Pull requests to Read-only in the App's "
                            "settings, accept the new permission on its installation, then runshed restart (or "
                            "set [service] cancel_conflicted_runs = false)")
    owners = Counter(i.owner.lower() for i in infos)
    for info in infos:
        serving = github.app_for(info.owner) if owners[info.owner.lower()] > 1 else None
        if serving is not None and serving.app_id != info.app_id:
            report.warn(f"App {info.slug} belongs to {info.owner} too, whose repos App {serving.app_id} serves: "
                        f"run runshed app --remove {info.app_id}")
    return infos


def repos(report: Report, github: GitHub, settings: Settings, infos: Sequence[AppInfo]) -> None:
    """Each repo served, the ones that can't be, and what the heartbeat costs. infos: the Apps that sign in."""
    report.section("Repos")
    chosen = _github.served(github.installed_repos(), settings.repos)
    for repo in chosen.repos:
        try:
            github.runners(repo)
            report.good(f"{repo}: private, and the App can manage its runners")
            _repos.check_shared_settings(report, github, settings, repo)
        except GitHubError as e:
            report.bad(f"{repo}: {e}")
    for repo in chosen.public:
        # One you named is a mistake to fix; one the App merely reaches (All repositories) is only skipped
        if settings.repos:
            report.bad(f"{repo} is public: runshed never serves it")
        else:
            report.warn(f"{repo} is public: runshed never serves it")
    for repo in chosen.missing:
        report.bad(f"{repo} is in [github] repos, but no App here is installed on it: "
                   f"{_repos.install_hint(github, repo.split('/')[0])}")
    if not chosen.repos:
        pages = ", ".join(f"{i.owner}'s at {_github.install_url(i.slug)}" for i in infos)
        report.bad(f"no repos to serve: install the App on your private repos ({pages})")
    if chosen.repos and any(settings.fallback(s) for s in settings.serve):   # the pick job is only for the fallback
        _repos.check_pick_access(report, github)
    per_owner = Counter(repo.split("/")[0] for repo in chosen.repos)
    for owner, count in per_owner.items():
        heartbeat_cost(report, settings, count, owner if len(per_owner) > 1 else "")


def heartbeat_cost(report: Report, settings: Settings, repos: int, owner: str = "") -> None:
    """The heartbeat writes to every served repo, for each system, every heartbeat_seconds, and once more for a
    system with an overflow limit (its count of waiting jobs): past half the App's limit (which the other
    machines share) say to slow it down. owner: the account whose App this is, when there are several (each has
    its own limit)."""
    if not repos:
        return
    every = settings.heartbeat_seconds
    counted = sum(1 for system in settings.serve if settings.overflow_after(system) is not None)
    writes = round(3600 / every * repos * (len(settings.serve) + counted))
    of = f" of {owner}" if owner else ""
    count = f", {counted} with its count of waiting jobs" if counted else ""
    said = (f"the heartbeat: about {writes} writes an hour ({repos} repos{of}, {len(settings.serve)} "
            f"systems{count}, every {every} s), of {'its' if owner else 'the'} App's {APP_CALLS_AN_HOUR} calls "
            "an hour")
    if writes > APP_CALLS_AN_HOUR / 2:
        report.warn(f"{said}, which your other machines share: raise [service] heartbeat_seconds (jobs then "
                    f"take longer to go to GitHub's runners after a crash, with the fallback on)")
    else:
        report.good(said)


def runner_age(report: Report, http: Http, pinned: str, now: float) -> None:
    """How old the pinned Actions runner is, once a newer one is out."""
    try:
        newer = _pin.newer_runner(http, pinned)
    except (GitHubError, NotRunning) as e:
        report.warn(f"couldn't check for a newer Actions runner: {e}")
        return
    if newer is None:
        report.good(f"Actions runner {pinned} is the newest")
        return
    days = (datetime.fromtimestamp(now, UTC) - newer.published).days
    text = (f"Actions runner {pinned} is pinned and {newer.version} came out {days} days ago: GitHub stops sending "
            f"jobs to older runners after {_pin.RUNNER_LIFE.days} days, and the service stops taking them after "
            f"{_pin.RUNNER_STOP.days} ({UPDATE_RUNNER})")
    if days >= _pin.RUNNER_STOP.days:
        report.bad(text)
    elif days >= RUNNER_WARN_DAYS:
        report.warn(text)
    else:
        report.good(f"Actions runner {pinned} ({newer.version} came out {days} days ago)")


def systems(report: Report, backends: Mapping[System, Backend], host: LinuxHost | None) -> None:
    """Whether each system's VMs can start here. host: a Linux computer that serves Linux jobs."""
    report.section("This computer")
    for system, backend in backends.items():
        why = backend.ready()
        if why is None:
            report.good(f"{system} sandboxes can start")
        else:
            report.bad(f"{system}: {why}")
    if host is not None and host.systemd:   # a container has no lingering: it runs serve itself
        if host.lingers():
            report.good("lingering is on: the service starts at boot, without anyone signed in")
        else:
            report.bad(f"lingering is off, so the service runs only while you're signed in: sudo loginctl "
                       f"enable-linger {host.user} (runshed init does it)")


def service(report: Report, status: Mapping[str, Any]) -> None:
    """Whether the service runs. status: runshed status."""
    if status["running"]:
        beat = status["heartbeat_seconds_ago"]
        starting = (f", starting: its first pass over {len(status['repos'])} repos"
                    if status["phase"] == "starting" else "")
        report.good(f"the service runs{starting} "
                    f"({'no heartbeat yet' if beat is None else f'heartbeat {beat} s ago'})")
    else:
        report.bad("the service isn't running: runshed start")


def fresh_vms(report: Report, machine: Machine, backends: Mapping[System, Backend],
              public: Callable[[], Sequence[str]]) -> None:
    """A fresh VM on each system this computer serves, with the checks a job would run in it, then deleted:
    no repo, no runner, no workflow. A system that isn't ready was already reported."""
    report.section("A fresh VM on each system")
    public_ports = _public_ports(report, machine, public)
    ready = {system: backend for system, backend in backends.items() if backend.ready() is None}
    sbx = any(system in ready for system in (System.LINUX, System.LINUX_ARM64))
    gateway = _gateway_ports(report, machine) if sbx else []
    with HostListener() as listener:
        for system, backend in ready.items():
            _check_vm(report, machine, system, backend, listener, public_ports, gateway)


def _public_ports(report: Report, machine: Machine, public: Callable[[], Sequence[str]]) -> list[str]:
    """This computer's public address, which every VM is kept from, and its ports that answer from here, as
    address:port: a router's NAT loopback would send a VM's connection to them home (_public)."""
    try:
        found = public()
    except RunshedError as e:
        report.bad(f"{e}: no Windows or macOS job runs until it can be")
        return []
    answered = machine.answering(found, _public.PORTS)
    if answered:
        report.good(f"the public address {', '.join(found)} answers from here on {', '.join(answered)}: each VM "
                    "tries them")
    else:
        report.good(f"the public address {', '.join(found)} answers from here on none of the ports tried, so the "
                    "check that a VM can't reach it proves less")
    return answered


def _gateway_ports(report: Report, machine: Machine) -> list[str]:
    """This computer's default gateway, the router or the computer under a VM, and its ports that answer from
    here, as address:port, which a Linux VM tries (_gateway). sbx accepts a sandbox's every connection and then
    drops it, so only a port that answers proves anything."""
    found = _gateway.default(machine.platform, machine.runner)
    if found is None:
        report.warn("can't find this computer's default gateway, so the Linux VM doesn't try it")
        return []
    answered = machine.answering([found], _gateway.PORTS)
    if answered:
        report.good(f"the default gateway {found} answers from here on {', '.join(answered)}: the Linux VM tries "
                    "them")
    else:
        report.warn(f"the default gateway {found} answers from here on none of the ports tried, so the check that "
                    "a Linux VM can't reach it proves nothing")
    return answered


def _check_vm(report: Report, machine: Machine, system: System, backend: Backend, listener: HostListener,
              public: Sequence[str], gateway: Sequence[str]) -> None:
    started = machine.clock()
    try:
        handle = backend.boot(f"runshed-{machine.name}-test-{secrets.token_hex(3)}")
    except RunshedError as e:
        report.bad(f"{system}: a VM didn't boot: {e}")
        return
    listener.take()
    try:
        found = backend.probe(handle, VM_CHECK_SECONDS, listener.port, public, gateway)
    except RunshedError as e:
        found = [(False, str(e))]
    finally:
        backend.destroy(handle)
    reached = listener.take()
    if reached:
        found.append((False, f"reached runshed's listener on this computer (port {listener.port}), from "
                             f"{', '.join(sorted(set(reached)))}"))
    elif system is not System.WINDOWS:   # Windows checks the host another way (_listener)
        found.append((True, f"not this computer: runshed's listener on port {listener.port} got no connection"))
    report.say(f"{system}: booted, checked and deleted a VM in {machine.clock() - started:.0f} s")
    for ok, text in found:
        if ok:
            report.good(f"{system}: {text}")
        else:
            report.bad(f"{system}: {text}")


def probe(report: Report, machine: Machine, github: GitHub, settings: Settings, *, running: bool,
          mine: str, timeout: float) -> None:
    """Runs the probe workflow on each system served, then the languages workflow, in [github] probe_repo
    through GitHub. running: whether the service runs, which takes their jobs.
    mine: the start of this computer's runner names."""
    report.section("Probe workflow")
    repo = settings.probe_repo
    if not repo:
        report.bad("--workflow needs [github] probe_repo: a private repo with the probe workflow")
        return
    if not running:
        report.bad("the probe needs the service running")
        return
    ref = str(github.repo(repo).get("default_branch", "main"))
    for system in settings.serve:
        started = machine.clock()
        # Only the run this dispatch started: another computer may start one at the same time
        run_id, url = github.dispatch(repo, PROBE_WORKFLOW, ref, {"system": system.value})
        if not _wait_for_run(machine, github, repo, run_id, started, started + timeout):
            report.bad(f"{system}: the probe didn't finish within {timeout / 60:g} minutes ({url})")
            continue
        # A run whose jobs were all skipped (a probe workflow without this system's job) can still say success
        job = next((j for j in github.run_jobs(repo, run_id) if j.get("name") == system.value), None)
        if job is None or job.get("conclusion") == "skipped":
            report.bad(f"{system}: the probe workflow in {repo} has no {system} job that ran: copy "
                       f"examples/{PROBE_WORKFLOW} from runshed ({url})")
            continue
        runner = str(job.get("runner_name") or "")
        # Another computer serving the same system can have an idle runner that GitHub gives the job to
        if not runner.startswith(mine):
            elsewhere = f"on {runner or 'no runner'}, not on this computer ({mine}...)"
            if job.get("conclusion") == "success":
                report.warn(f"{system}: the probe passed {elsewhere}, so it checked another computer: GitHub gives "
                            f"a job to any idle runner with its label; run the test again ({url})")
            else:
                report.bad(f"{system}: probe {job.get('conclusion')} {elsewhere} ({url})")
        elif job.get("conclusion") == "success":
            report.good(f"{system}: probe passed on {runner} ({url})")
        else:
            report.bad(f"{system}: probe {job.get('conclusion')} on {runner} ({url})")
    languages(report, machine, github, settings, repo, ref, mine, timeout * 2)


def languages(report: Report, machine: Machine, github: GitHub, settings: Settings, repo: str, ref: str,
              mine: str, timeout: float) -> None:
    """Runs the languages workflow on each system served: a job per language set up as on GitHub's runners, each
    listed language's job on this computer's runners, with how long its setup and the whole job took."""
    report.section("Languages workflow")
    if not github.has_workflow(repo, LANGUAGES_WORKFLOW):
        report.warn(f"{repo} has no {LANGUAGES_WORKFLOW}, so the languages aren't checked: copy "
                    f"examples/{LANGUAGES_WORKFLOW} from runshed")
        return
    wanted = list(settings.languages)
    for system in settings.serve:
        started = machine.clock()
        run_id, url = github.dispatch(repo, LANGUAGES_WORKFLOW, ref, {
            "system": system.value, "runner": "runshed", "languages": json.dumps(wanted)})
        if not _wait_for_run(machine, github, repo, run_id, started, started + timeout):
            report.bad(f"{system}: the languages workflow didn't finish within {timeout / 60:g} minutes ({url})")
            continue
        jobs = {str(j.get("name")): j for j in github.run_jobs(repo, run_id)}
        unchecked = [name for name in wanted if name not in jobs]
        if unchecked:
            report.warn(f"{system}: {LANGUAGES_WORKFLOW} has no job for {', '.join(unchecked)}, so "
                        f"{'it isn' if len(unchecked) == 1 else 'they aren'}'t checked ({url})")
        for name in (n for n in wanted if n in jobs):
            job, runner = jobs[name], str(jobs[name].get("runner_name") or "")
            setup = sum(_github.seconds(s) for s in job.get("steps") or []
                        if isinstance(s, dict) and str(s.get("name", "")).startswith("Install"))
            took = f"set up in {setup:.0f} s, the job took {_github.seconds(job):.0f} s"
            if job.get("conclusion") != "success":
                report.bad(f"{system}: {name} {job.get('conclusion')} on {runner or 'no runner'} ({url})")
            elif not runner.startswith(mine):
                report.warn(f"{system}: {name} passed on {runner}, not on this computer ({mine}...), so it "
                            f"checked another computer; {took} ({url})")
            else:
                report.good(f"{system}: {name} {took}")


def _wait_for_run(machine: Machine, github: GitHub, repo: str, run_id: int, started: float,
                  deadline: float) -> bool:
    """Whether the run, dispatched at started, completed before the deadline. GitHub can answer 404 for a run
    it has just started: that's waited out for RUN_SHOWN_SECONDS, and after that it's GitHub's error, as for a
    repo the App can't read."""
    while machine.clock() < deadline:
        shown = machine.clock() >= started + RUN_SHOWN_SECONDS
        if github.run_state(repo, run_id, missing_ok=not shown)[0] == "completed":
            return True
        machine.sleep(10)
    return False
