"""A Mac that goes to sleep: the service turns its heartbeat off first, and on again once it wakes, and a job that
waited while the Mac slept gets its whole wait again. Meanwhile the service leaves jobs alone.

One machine serves macOS with a limit of 2 minutes on a job's wait. A job is queued some seconds before the service
looks for jobs again, and the Mac goes to sleep before it does. The Mac wakes 4 minutes later. The heartbeat in the
repo is still 0, as the service left it, then fresh again. The job waited longer than the limit, but nearly all of it
asleep: it isn't cancelled, and passes on the machine in its first attempt.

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
from collections.abc import Callable, Sequence
from datetime import datetime

from github import variable
from machines import Machine, Results, Runshed, Skip, Stop, World, keep_awake, running_macos_vms

from scenarios import Scenario

SYSTEM = "macos"
LIMIT = 2             # the machine's queue_timeout_minutes
POLL = 60             # its poll_seconds: long enough to queue a job and go to sleep between two looks for jobs
DUE = 20              # how long before its next look the job is queued: some seconds into the first dark wake
SERVICE = {"poll_seconds": POLL, "queue_timeout_minutes": LIMIT}
ASLEEP = 240          # from scheduling the wake to the wake: well past the limit
NOTICE_SECONDS = 40   # to fall asleep: macOS gives programs 30 seconds to answer its notice
AWAKE_SECONDS = 120   # past the wake, for macOS to run this again
RUN_SECONDS = 600     # for the job to start after the wake (a poll, a VM) and pass
OFF = "going to sleep: heartbeat off"   # what the service logs (_fleet.asleep, _fleet.woke)
ON = "awake again"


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


def dark_wakes(log: str, since: datetime) -> int:
    """How often the Mac woke for some seconds without waking up, since a time, from what pmset -g log printed."""
    found = re.findall(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \S+ DarkWake\s", log, re.MULTILINE)
    return sum(datetime.fromisoformat(when) >= since for when in found)


def wait_until(ok: Callable[[], bool], timeout: float) -> bool:
    deadline = time.time() + timeout   # not monotonic, which stands still while a Mac sleeps
    while not ok():
        if time.time() > deadline:
            return False
        time.sleep(1)
    return True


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


def sleep_now(pc: Machine) -> int:
    """Schedules the wake and puts the Mac to sleep. Returns when it woke, once it has."""
    slept, woke = last("sleeptime"), last("waketime")
    wake = time.time() + ASLEEP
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
    if not wait_until(lambda: last("waketime") > woke and ON in pc.log(), ASLEEP + AWAKE_SECONDS):
        raise Stop(f"the Mac didn't sleep and wake, or the service didn't hear of it, within {ASLEEP + AWAKE_SECONDS} "
                   "s")
    return last("waketime")


def run(world: World, systems: Sequence[str], results: Results) -> None:
    print("     this Mac sleeps for about 4 minutes. Waking it needs root: sudo may ask for your password", flush=True)
    if not root("-v", ask=sys.stdin.isatty()):
        raise Skip("sudo, which schedules the wake, got no password: run it from a terminal on the Mac")
    pc = world.machine("pc1", [SYSTEM], service=SERVICE)
    pc.setup()
    pc.start()
    if not wait_until(lambda: pc.heartbeat() > 0, 2 * POLL):
        raise Stop("pc1 wrote no heartbeat")
    time.sleep(POLL - DUE)   # the service has just looked for jobs: it looks again in POLL seconds
    if running_macos_vms(world.shared):
        raise Stop("a macOS VM started meanwhile: the Mac isn't put to sleep under a job")
    run_id = world.github.dispatch(SYSTEM)
    queued = time.time()
    seen = variable(SYSTEM, "SEEN")
    keep_awake(False)
    try:
        woke = sleep_now(pc)
    finally:
        keep_awake(True)
    # Before the service looks for jobs again, which writes a new heartbeat. The network takes a moment to come back
    left = None
    while left is None and time.time() < woke + POLL / 2:
        left = world.github.variable(seen)
    results.check("the heartbeat was off in the repo while the Mac slept", left == "0", f"{seen} is {left or 'unset'}")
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
    results.check(f"the job waited longer than the {LIMIT} minutes a job may wait, most of it asleep",
                  woke - queued > LIMIT * 60, f"only {woke - queued:.0f} s")
    results.check("the heartbeat came back once the Mac was awake",
                  wait_until(lambda: (world.github.variable(seen) or "0") != "0", 2 * POLL),
                  f"{seen} is {world.github.variable(seen) or 'unset'}")
    done = world.github.wait(run_id, timeout=RUN_SECONDS)
    jobs = world.github.jobs(run_id)
    results.check("the job wasn't cancelled for its wait: it passed on the machine, in its first attempt",
                  done.get("conclusion") == "success" and done.get("run_attempt") == 1 and bool(jobs)
                  and all(pc.owns(str(j.get("runner_name") or "")) for j in jobs),
                  f"the run is {done.get('status')}, {done.get('conclusion')}, attempt {done.get('run_attempt')}")


SCENARIO = Scenario(run, sleeps=True, skip=skip)
