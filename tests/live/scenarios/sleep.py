"""A Mac that goes to sleep: the service turns its heartbeat off first, and on again once it wakes, and a job that
waited while the Mac slept gets its whole wait again. Meanwhile the service leaves jobs alone. Arm64 Linux jobs start
only 4 minutes after the wake, and macOS jobs don't wait for that.

One machine serves the run's systems with a limit of 2 minutes on a job's wait. A job for each is queued some seconds
before the service looks for jobs again, and the Mac goes to sleep before it does. The Mac wakes 4 minutes later. The
heartbeat in the repo is still 0, as the service left it, then fresh again. The job waited longer than the limit, but
nearly all of it asleep: it isn't cancelled, and passes on the machine in its first attempt.

With arm64 Linux in the run (--system macos --system linux-arm64), whose sandboxes sbx refuses all traffic for some
minutes after a wake, its heartbeat stays 0 and its job gets no VM until the service's wait is over, then it passes.
The macOS job has its VM long before. The limit is 7 minutes then, longer than that wait, and the Mac sleeps for 9.

A sleeping Mac usually wakes for some seconds now and then (a dark wake), and the service runs then: it must neither
cancel the job nor start its VM. Its look for jobs is timed to come due in the first one. macOS decides whether there
is one, so the scenario says how many there were.

It puts the whole computer to sleep, the installed service included, so it runs only with --sleep, and only on a Mac.
Waking it needs root: run it from a terminal on the Mac's desktop, where sudo asks for the password when the scenario
starts. A remote desktop will do.

A SKIP when the Mac only turns its display off and keeps running (a dark wake), as it does while an SSH session to it
is open: it names what kept the Mac from sleeping."""

from __future__ import annotations

import re
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import datetime

from github import variable
from machines import (
    ARM64_LINUX,
    Machine,
    Results,
    Runshed,
    Skip,
    Stop,
    World,
    keep_awake,
    running_macos_vms,
    wait_until,
)

from scenarios import Scenario

LIMIT = 2             # the machine's queue_timeout_minutes
# With arm64 Linux: past WAIT, a look for jobs and a sandbox's start, or the job would be cancelled for its wait
ARM64_LINUX_LIMIT = 7
WAIT = 240            # how long after a wake the service starts no arm64 Linux sandbox (_fleet.WAKE_SECONDS)
POLL = 60             # its poll_seconds: long enough to queue a job and go to sleep between two looks for jobs
DUE = 20              # how long before its next look the job is queued: some seconds into the first dark wake
PAST = 120            # how far past the limit the Mac sleeps, from scheduling the wake to the wake
NOTICE_SECONDS = 40   # to fall asleep: macOS gives programs 30 seconds to answer its notice
AWAKE_SECONDS = 120   # past the wake, for macOS to run this again
RUN_SECONDS = 600     # for a job to start after the wake (the wait, a poll, a VM) and pass
OFF = "going to sleep: heartbeat off"   # what the service logs (_fleet.asleep, _fleet.woke)
ON = "awake again"


def limit(systems: Sequence[str]) -> int:
    """How many minutes a job may wait on the machine that serves systems."""
    return ARM64_LINUX_LIMIT if ARM64_LINUX in systems else LIMIT


def service(systems: Sequence[str]) -> dict[str, object]:
    """The machine's own [service] settings."""
    return {"poll_seconds": POLL, "queue_timeout_minutes": limit(systems)}


def skip(runshed: Runshed) -> str | None:
    return None if sys.platform == "darwin" else "only a Mac's service hears that its computer goes to sleep"


def seconds_in(sysctl: str) -> int:
    """The time in what sysctl kern.sleeptime or kern.waketime printed, in seconds since 1970; 0 when it says none."""
    found = re.search(r"\bsec = (\d+)", sysctl)
    return int(found.group(1)) if found else 0


def last(what: str) -> int:
    """When the Mac last went to sleep ("sleeptime") or woke ("waketime"). A dark wake changes neither."""
    return seconds_in(subprocess.run(["sysctl", f"kern.{what}"], capture_output=True, encoding="utf-8",
                                     check=False).stdout)


def holders(assertions: str) -> list[str]:
    """What keeps a Mac that's told to sleep in a dark wake, from what pmset -g assertions printed: an SSH session, for
    which macOS's powerd holds NetworkClientActive, and any program that holds that or PreventSystemSleep. Not
    PreventUserIdleSystemSleep, which a remote desktop's server holds: it only stops the sleep of an idle Mac."""
    found = re.findall(r'pid \d+\((.+?)\): \[\w+\] \S+ (?:PreventSystemSleep|NetworkClientActive) named: "(.*?)"',
                       assertions)
    return sorted({"an open SSH session" if name.endswith(".ttyassertion") else str(program)
                   for program, name in found})


def between(log: str, start: str, end: str) -> str | None:
    """The part of a log from the line with start to the line with end after it; None when either isn't there."""
    _, found, rest = log.partition(start)
    part, ended, _ = rest.partition(end)
    return part if found and ended else None


def handled(log: str) -> list[str]:
    """The lines of a machine's log that say it started a job's VM, or cancelled a run."""
    return [line for line in log.splitlines() if re.search(r" runner \S+ for a queued job$|\bcancelled\b", line)]


def start_delay(log: str, system: str) -> float | None:
    """How many seconds after the service heard the Mac wake it started the system's first VM for a job, from a
    machine's log; None when it did neither."""
    _, found, rest = log.partition(OFF)
    times = [re.search(rf"^(\S+ \S+),\d+ INFO {what}$", rest, re.MULTILINE)
             for what in (ON, rf"\S+: {re.escape(system)} runner \S+ for a queued job")]
    if not found or times[0] is None or times[1] is None:
        return None
    awake, started = (datetime.fromisoformat(time.group(1)) for time in times if time)
    return (started - awake).total_seconds()


def dark_wakes(log: str, since: datetime) -> int:
    """How often the Mac woke for some seconds without waking up, since a time, from what pmset -g log printed."""
    found = re.findall(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \S+ DarkWake\s", log, re.MULTILINE)
    return sum(datetime.fromisoformat(when) >= since for when in found)


def root(*command: str, ask: bool = False) -> bool:
    """Runs a command with sudo. ask: sudo may ask for the password, in this terminal."""
    return subprocess.run(["sudo", *([] if ask else ["-n"]), *command], check=False).returncode == 0


def fell_asleep(before: int) -> bool:
    """Whether the Mac went to sleep since before, its last sleep. Counts its own seconds, not the clock's: asleep,
    this stands still too, and goes on after the wake."""
    for _ in range(NOTICE_SECONDS):
        time.sleep(1)
        if last("sleeptime") > before:
            return True
    return False


def sleep_now(pc: Machine, asleep: int) -> int:
    """Schedules the wake, asleep seconds from now, and puts the Mac to sleep. Returns when it woke, once it has."""
    slept, woke = last("sleeptime"), last("waketime")
    wake = time.time() + asleep
    if not root("pmset", "schedule", "wake", datetime.fromtimestamp(wake).strftime("%m/%d/%y %H:%M:%S")):
        raise Stop("pmset didn't schedule the wake, so the Mac wasn't put to sleep")
    if subprocess.run(["pmset", "sleepnow"], check=False).returncode:
        raise Stop("pmset didn't put the Mac to sleep")
    if not fell_asleep(slept):
        held = holders(subprocess.run(["pmset", "-g", "assertions"], capture_output=True, encoding="utf-8",
                                      check=False).stdout)
        subprocess.run(["caffeinate", "-u", "-t", "2"], check=False)   # the display on again
        raise Skip("the Mac turned its display off but kept running (a dark wake). Close what keeps it from sleeping, "
                   f"then run it again: {', '.join(held) or 'pmset -g assertions lists nothing that does'}")
    if not wait_until(lambda: last("waketime") > woke and ON in pc.log(), asleep + AWAKE_SECONDS):
        raise Stop(f"the Mac didn't sleep and wake, or the service didn't hear of it, within {asleep + AWAKE_SECONDS} "
                   "s")
    return last("waketime")


def beats(world: World, seen: str) -> bool:
    """Whether a machine writes a heartbeat to the repo, in its variable seen, within two of its looks for jobs."""
    return wait_until(lambda: (world.github.variable(seen) or "0") != "0", 2 * POLL)


def run(world: World, systems: Sequence[str], results: Results) -> None:
    asleep_seconds = limit(systems) * 60 + PAST
    print(f"     this Mac sleeps for about {asleep_seconds // 60} minutes. Waking it needs root: sudo may ask for your "
          "password", flush=True)
    if not root("-v", ask=sys.stdin.isatty()):
        raise Skip("sudo, which schedules the wake, got no password: run it from a terminal on the Mac")
    pc = world.machine("pc1", systems, service=service(systems))
    pc.setup()
    pc.start()
    if not wait_until(lambda: pc.heartbeat() > 0, 2 * POLL):
        raise Stop("pc1 wrote no heartbeat")
    time.sleep(POLL - DUE)   # the service has just looked for jobs: it looks again in POLL seconds
    if running_macos_vms(world.shared):
        raise Stop("a macOS VM started meanwhile: the Mac isn't put to sleep under a job")
    runs = {system: world.github.dispatch(system) for system in systems}
    queued = time.time()
    seen = {system: variable(system, "SEEN") for system in systems}
    keep_awake(False)
    try:
        woke = sleep_now(pc, asleep_seconds)
    finally:
        keep_awake(True)
    # Before the service looks for jobs again, which writes a new heartbeat. The network takes a moment to come back
    left: dict[str, str | None] = dict.fromkeys(systems)
    while None in left.values() and time.time() < woke + POLL / 2:
        left = {system: world.github.variable(name) for system, name in seen.items()}
    for system, value in left.items():
        results.check(f"{system}: the heartbeat was off in the repo while the Mac slept", value == "0",
                      f"{seen[system]} is {value or 'unset'}")
    power_log = subprocess.run(["pmset", "-g", "log"], capture_output=True, encoding="utf-8", errors="replace",
                               check=False).stdout
    short = dark_wakes(power_log, datetime.fromtimestamp(int(queued)))
    without = "" if short else ". So this run doesn't show that the service leaves jobs alone in one"
    print(f"     dark wakes during the sleep: {short}{without}", flush=True)
    asleep = between(pc.log(), OFF, ON)
    results.check("the service heard the Mac go to sleep, turned the heartbeat off, and heard it wake",
                  asleep is not None and "heartbeat:" not in asleep,
                  "its log doesn't say so" if asleep is None else "writing the heartbeat failed")
    did = handled(asleep or "")
    results.check("while the Mac slept, the service started no VM and cancelled no run", asleep is not None and not did,
                  "; ".join(did) or "its log doesn't say when it slept")
    results.check(f"the jobs waited longer than the {limit(systems)} minutes a job may wait, most of it asleep",
                  woke - queued > limit(systems) * 60, f"only {woke - queued:.0f} s")
    for system in systems:
        if system != ARM64_LINUX:
            results.check(f"{system}: the heartbeat came back once the Mac was awake", beats(world, seen[system]),
                          f"{seen[system]} is {world.github.variable(seen[system]) or 'unset'}")
    if ARM64_LINUX in systems:
        time.sleep(max(0.0, woke + 2 * POLL - time.time()))   # past a heartbeat, and well within the wait
        value = world.github.variable(seen[ARM64_LINUX])
        results.check(f"{ARM64_LINUX}: the heartbeat was still off {time.time() - woke:.0f} s after the wake",
                      value == "0", f"{seen[ARM64_LINUX]} is {value or 'unset'}")
    for system, run_id in runs.items():
        done = world.github.wait(run_id, timeout=RUN_SECONDS)
        jobs = world.github.jobs(run_id)
        results.check(f"{system}: the job wasn't cancelled for its wait: it passed on the machine, first attempt",
                      done.get("conclusion") == "success" and done.get("run_attempt") == 1 and bool(jobs)
                      and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                      f"the run is {done.get('status')}, {done.get('conclusion')}, attempt {done.get('run_attempt')}")
        delay = start_delay(pc.log(), system)
        took = "its log doesn't say when" if delay is None else f"after {delay:.0f} s"
        if system == ARM64_LINUX:
            results.check(f"{system}: the job got its VM only {WAIT} s after the wake, once sbx lets traffic through",
                          delay is not None and delay >= WAIT - 1, took)
            results.check(f"{system}: the heartbeat came back once the wait was over", beats(world, seen[system]),
                          f"{seen[system]} is {world.github.variable(seen[system]) or 'unset'}")
        else:
            results.check(f"{system}: the job got its VM as soon as the service looked for jobs after the wake",
                          delay is not None and delay <= 2 * POLL, took)


SCENARIO = Scenario(run, sleeps=True, skip=skip)
