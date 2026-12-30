"""What every scenario needs: the runshed to test, throwaway machines (each a home folder with a service of its own),
the checks and their results, and what the run must leave as it found it on this computer.

A machine never runs runshed start, stop, restart, init or app: those act on the installed service (its scheduled
task, LaunchAgent or systemd unit is named runshed whatever the home folder), or write the App's key. A machine runs
runshed serve as a process of the test's, and is stopped the way stop does it: through the stop file in its home."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from github import Repo

ROOT = Path(__file__).resolve().parents[2]
# [test] name: the test's machines get the labels runshed-live-<system>, the repo variables RUNSHED_LIVE_<SYSTEM>_*
# and the Linux template runshed-live-linux, so they never take the installed service's jobs, or it theirs
NAME = "live"
TEMPLATE = f"runshed-{NAME}-linux"
# The installed service's home folder: its App's key is read in place from there, and nothing in it may change
INSTALLED = Path(os.environ.get("RUNSHED_HOME") or Path.home() / ".runshed")
APP_FOLDER = "github-app"
# Folders every machine of a run shares through a link in its home, so a world doesn't download or build them again:
# the Windows tools and their downloads, and on a Mac Tart's VMs (the base VM, about 50 GB) and its tools
SHARED = ("windows-tools", "downloads", "tart", "macos")
RELEASE = re.compile(r"\d+(\.\d+)+")
ARM64_LINUX = "linux-arm64"
ARM64_LINUX_NEEDS = "after 0.6.1"   # the oldest runshed that serves it
# The memory limit of an arm64 Linux sandbox of the test's, in MB. A Mac runs two at once, beside a macOS VM of the
# test's and one of the installed service's: with VMs of 4 GB, 14 GB at most, which fits in a Mac with 16 GB
ARM64_LINUX_SIZE: Mapping[str, object] = {"memory_mb": 3072}
GUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
SERVE_START_SECONDS = 180
SERVE_STOP_SECONDS = 150   # stop waits 90 s for the VMs; a little more for the process to end
STOP_FILE = "stop-requested"   # what serve watches for in its home, as runshed stop writes it (_service.STOP)


class Stop(Exception):
    """A scenario can't go on: its message says why. It fails, and the next one runs."""


class Skip(Exception):
    """What a scenario raises when it finds, once it has started, that it can't run: its message says why."""


def can_serve(platform: str = sys.platform) -> tuple[str, ...]:
    """The systems this computer runs jobs for, as runshed's [service] systems = [] does."""
    if platform == "win32":
        return ("windows", "linux")
    if platform == "darwin":
        return ("macos",)
    return ("linux",) if platform.startswith("linux") else ()


def can_test(platform: str = sys.platform) -> tuple[str, ...]:
    """The systems --system takes: those this computer serves, and on a Mac arm64 Linux, which runshed serves only
    when it's told to, so a run without --system needs no sbx there."""
    return (*can_serve(platform), *((ARM64_LINUX,) if platform == "darwin" else ()))


def needed(needs: str) -> tuple[tuple[int, ...], bool]:
    """What a scenario needs, such as "0.4.0" or "after 0.4.0": the release, and whether it has to be a later one."""
    release = needs.removeprefix("after ")
    if not RELEASE.fullmatch(release):
        raise ValueError(f"runshed {needs} isn't a release, such as 0.4.0, or after one")
    return tuple(int(part) for part in release.split(".")), needs != release


@dataclass(frozen=True)
class Runshed:
    """A runshed the machines run: a Python that imports it, and the release it is, if it is one."""

    python: str
    about: str   # what it is, for the report
    # None for this checkout, a git ref or a wheel: they count as later than every release, since the version in
    # pyproject.toml isn't raised until a release
    release: tuple[int, ...] | None = None

    @property
    def command(self) -> list[str]:
        return [self.python, "-m", "runshed"]

    def lacks(self, needs: str) -> str | None:
        """Why this runshed can't run what needs needs, or None if it can."""
        oldest, after = needed(needs)
        if self.release is None or (self.release > oldest if after else self.release >= oldest):
            return None
        return f"needs runshed {needs}, and this is {'.'.join(map(str, self.release))}"


THIS_CHECKOUT = Runshed(sys.executable, "this checkout")


class Results:
    """The checks of one scenario: each prints PASS or FAIL, and a failure doesn't stop the scenario."""

    def __init__(self) -> None:
        self.passed: list[str] = []
        self.failed: list[str] = []

    def check(self, what: str, ok: bool, why: str = "") -> bool:
        (self.passed if ok else self.failed).append(what)
        print(f"{'PASS' if ok else 'FAIL'} {what}{'' if ok or not why else f': {why}'}", flush=True)
        return ok


def config_toml(repos: Sequence[str], systems: Sequence[str], *, fallback: bool = False,
                most: int | None = None, service: Mapping[str, object] | None = None,
                each: Mapping[str, object] | None = None, macos: Mapping[str, object] | None = None) -> str:
    """A machine's config.toml: only the run's repo, only the systems asked for, quick polls and heartbeats, and the
    test's name. most: VMs at once for Linux and macOS ([<system>] max; Windows Sandbox runs one anyway). service:
    more [service] settings, by name, which win over the test's; each: more settings for every system's table;
    macos: for [macos] only, unless each has them. linux-arm64 has no table of its own: its settings are [linux]'s."""
    def words(items: Sequence[str]) -> str:
        return "[" + ", ".join(json.dumps(item) for item in items) + "]"

    def more(settings: Mapping[str, object] | None) -> list[str]:
        return [f"{name} = {json.dumps(value)}" for name, value in (settings or {}).items()]   # JSON's are TOML's

    lines = ["[github]", f"repos = {words(repos)}", "", "[service]", f"systems = {words(systems)}",
             *more({"poll_seconds": 5, "heartbeat_seconds": 30, "idle_minutes": 2, **(service or {})}), ""]
    sizes = {"macos": macos or {}, ARM64_LINUX: ARM64_LINUX_SIZE}
    for system in systems:
        lines += [f"[{'linux' if system == ARM64_LINUX else system}]", f"fallback = {'true' if fallback else 'false'}",
                  *more({**sizes.get(system, {}), **(each or {})})]
        lines += [f"max = {most}", ""] if most is not None and system != "windows" else [""]
    return "\n".join([*lines, "[test]", f'name = "{NAME}"', ""])


def link(target: Path, at: Path) -> None:
    """A link at at to the folder target: a junction on Windows (no rights needed), a symlink elsewhere."""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(at))
    else:
        at.symlink_to(target, target_is_directory=True)


def is_link(path: Path) -> bool:
    return path.is_symlink() or (sys.platform == "win32" and os.path.isjunction(path))


def unlink(path: Path) -> None:
    """Removes the link itself, never what it leads to."""
    if sys.platform == "win32" and os.path.isjunction(path):
        os.rmdir(path)
    elif path.is_symlink():
        path.unlink()


def delete_folder(folder: Path) -> None:
    """Deletes a folder of the test's after removing every link in it, so nothing a link leads to (the App's key, the
    shared folders) is ever deleted with it."""
    if not folder.exists():
        return
    for path in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if is_link(path):
            unlink(path)
    if any(is_link(p) for p in folder.rglob("*")):
        raise Stop(f"{folder} still has links in it, so it was left: delete it by hand")
    shutil.rmtree(folder, ignore_errors=True)


def run_quietly(command: Sequence[str], *, env: dict[str, str] | None = None, timeout: float = 120,
                cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(command), capture_output=True, encoding="utf-8", errors="replace", env=env,
                          timeout=timeout, cwd=cwd, check=False)


def wait_until(ok: Callable[[], bool], timeout: float) -> bool:
    deadline = time.time() + timeout   # not monotonic, which stands still while a Mac sleeps
    while not ok():
        if time.time() > deadline:
            return False
        time.sleep(1)
    return True


class Machine:
    """A throwaway machine: a home folder with its own config.toml and ID, the App's key through a link, and runshed
    serve run by the test. Its runners are named runshed-<host>-<its ID>-..."""

    def __init__(self, world: World, name: str, systems: Sequence[str], *, fallback: bool = False,
                 most: int | None = None, service: Mapping[str, object] | None = None,
                 each: Mapping[str, object] | None = None, debug: bool = False) -> None:
        self.debug = debug   # RUNSHED_DEBUG: its log has each program and request
        self.world, self.name, self.systems = world, name, tuple(systems)
        self.home = world.folder / name
        self.home.mkdir(parents=True)
        (self.home / "config.toml").write_text(
            config_toml([world.repo], systems, fallback=fallback, most=most, service=service, each=each,
                        macos=installed_vm_size()),
            encoding="utf-8")
        link(INSTALLED / APP_FOLDER, self.home / APP_FOLDER)
        for shared in SHARED:
            link(world.shared / shared, self.home / shared)
        self.process: subprocess.Popen[bytes] | None = None
        self.output = world.folder / f"{name}-serve.log"
        self.stuck = False   # stop had to kill serve: it didn't stop as runshed stop stops it
        self.uses = world.runshed   # the runshed it runs: the run's, until use() puts it on another

    @property
    def env(self) -> dict[str, str]:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("RUNSHED_")}
        return clean | {"RUNSHED_HOME": str(self.home), "PYTHONIOENCODING": "utf-8"} | (
            {"RUNSHED_DEBUG": "1"} if self.debug else {})

    def runshed(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        if args[:1] and args[0] in ("start", "stop", "restart", "init", "app"):
            raise ValueError(f"runshed {args[0]} acts on the installed service or its App, never a test machine's")
        return run_quietly([*self.uses.command, *args], env=self.env, timeout=timeout)

    def use(self, runshed: Runshed) -> None:
        """Puts the machine on another runshed, as updating the installed tool does: its home stays. Only while its
        serve is stopped; setup() then does what an update asks for."""
        if self.serving:
            raise ValueError(f"{self.name}: stop it before it changes runshed")
        self.uses = runshed

    def setup(self) -> None:
        done = self.runshed("setup", timeout=3600)
        if done.returncode:
            raise Stop(f"{self.name}: runshed setup failed: {(done.stdout + done.stderr).strip()[-800:]}")

    @property
    def ident(self) -> str:
        """Its computer ID (in its home's id file, made when serve first starts): its runner names carry it."""
        try:
            return (self.home / "id").read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def owns(self, runner: str) -> bool:
        return bool(self.ident) and runner.startswith("runshed-") and f"-{self.ident}-" in runner

    def vms(self) -> list[str]:
        """Its VMs on this computer now, as sbx and Tart list them (named after its runners), and the Windows
        Sandboxes open that the installed service didn't start (wsb lists no names; one at a time anyway)."""
        if not self.ident:
            return []
        named = [*sandboxes(), *tart_vms(self.world.shared)]
        found = [vm for vm in named if f"-{self.ident}-" in vm]
        if "windows" in self.systems:
            theirs = {h for hs in (installed_state().get("handles") or {}).values() for h in hs}
            found += [s for s in windows_sandboxes() if s not in theirs]
        return found

    def state(self) -> dict[str, Any]:
        try:
            data = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def serving(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self) -> None:
        """Starts serve and waits until it serves the run's repo. Stops the whole run when the App can't see it."""
        if self.serving:
            return
        with self.output.open("ab") as out:
            self.process = subprocess.Popen([*self.uses.command, "serve"], env=self.env, stdout=out,
                                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + SERVE_START_SECONDS
        while time.monotonic() < deadline:
            state = self.state()
            if state.get("running") and self.world.repo in state.get("repos", []):
                return
            log = self.log()
            if "the App isn't installed on it" in log:
                raise SystemExit(f"the GitHub App isn't installed on {self.world.repo}: add it on the App's "
                                 "installation page (or install the App on all repos), then run the test again")
            if not self.serving:
                raise Stop(f"{self.name}: serve ended: {log.strip()[-800:]}")
            time.sleep(2)
        raise Stop(f"{self.name}: serve didn't serve {self.world.repo} within {SERVE_START_SECONDS} s")

    def stop(self) -> bool:
        """Stops serve as runshed stop does: through the stop file. Returns whether it stopped in time (else it is
        killed, and its VMs may be left)."""
        if self.process is None:
            return True
        if self.process.poll() is None:
            (self.home / STOP_FILE).write_text("stop\n", encoding="utf-8")
            try:
                self.process.wait(SERVE_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(30)
                self.process = None
                self.stuck = True
                return False
        self.process = None
        return True

    def kill(self) -> None:
        """Ends serve at once, as a crash or a power cut would: its heartbeat isn't turned off, just goes stale. Only
        while it has no VM (its next start deletes any it left, from its state)."""
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(30)
        self.process = None

    def heartbeat(self) -> float:
        """When serve last wrote its heartbeat, from its state; 0 before the first."""
        return float(self.state().get("last_heartbeat") or 0)

    def runners_started(self, system: str) -> list[str]:
        """The runners serve started a VM for, for system, from its log: one per VM."""
        found = re.findall(rf": {re.escape(system)} runner (\S+) for a queued job$", self.log(), re.MULTILINE)
        return [str(name) for name in found]

    def logs(self) -> str:
        """Every log in its home folder: serve's, and that of each command run on it."""
        return "\n".join(path.read_text(encoding="utf-8", errors="replace")
                         for path in sorted((self.home / "logs").glob("*.log*")))

    def log(self) -> str:
        """What serve printed: its log's lines on standard output, and standard error."""
        try:
            return self.output.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


@dataclass
class World:
    """A scenario's folder, with the machines it makes; everything a run shares comes with it."""

    folder: Path
    github: Repo
    runshed: Runshed
    shared: Path
    machines: list[Machine] = field(default_factory=list)

    @property
    def repo(self) -> str:
        return self.github.full_name

    def machine(self, name: str, systems: Sequence[str], *, fallback: bool = False,
                most: int | None = None, service: Mapping[str, object] | None = None,
                each: Mapping[str, object] | None = None, debug: bool = False) -> Machine:
        """A new machine for the scenario. service and each: more of its settings, in [service] and in every
        system's own table (config_toml). debug: with RUNSHED_DEBUG=1."""
        made = Machine(self, name, systems, fallback=fallback, most=most, service=service, each=each, debug=debug)
        self.machines.append(made)
        return made

    def close(self) -> list[str]:
        """Stops every machine's serve. Returns the machines that didn't stop in time."""
        return [m.name for m in self.machines if not m.stop()]


# ---- this computer, before and after ----

def _files(folder: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if folder.is_dir():
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                out[str(path.relative_to(folder))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def service_definition(platform: str = sys.platform) -> str:
    """The installed service's own definition: its scheduled task, LaunchAgent or systemd unit."""
    if platform == "win32":
        done = run_quietly(["schtasks", "/query", "/tn", "runshed", "/xml"])
        return done.stdout if done.returncode == 0 else ""
    path = (Path.home() / "Library/LaunchAgents/runshed.plist" if platform == "darwin"
            else Path.home() / ".config/systemd/user/runshed.service")
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def sbx_templates() -> set[str]:
    """runshed's templates in sbx, but the test's own: what the installed service uses (other programs keep theirs in
    sbx too, and may change them meanwhile)."""
    done = run_quietly(["sbx", "template", "ls", "--json"], timeout=60) if shutil.which("sbx") else None
    if done is None or done.returncode:
        return set()
    try:
        listed = json.loads(done.stdout)
    except ValueError:
        return set()
    names = {f"{str(t.get('repository', '')).rsplit('/', 1)[-1]}:{t.get('tag', '')}" for t in listed
             if isinstance(t, dict)}
    return {n for n in names if n.startswith("runshed-") and not n.startswith(f"{TEMPLATE}:")}


def sandboxes() -> list[str]:
    """The names of sbx's sandboxes on this computer."""
    done = run_quietly(["sbx", "ls", "--json"], timeout=60) if shutil.which("sbx") else None
    if done is None or done.returncode:
        return []
    try:
        listed = json.loads(done.stdout)
    except ValueError:
        return []
    return [str(s.get("name", "")) for s in listed if isinstance(s, dict)]


def windows_sandboxes() -> list[str]:
    """The IDs of the Windows Sandboxes open now (wsb list): it runs one at a time, for the whole computer."""
    if sys.platform != "win32" or not shutil.which("wsb"):
        return []
    done = run_quietly(["wsb", "list", "--raw"], timeout=60)
    return GUID.findall(done.stdout)


_caffeinate: list[subprocess.Popen[bytes]] = []


def keep_awake(awake: bool) -> None:
    """Keeps the Mac from sleeping when idle until the run ends (runshed does only while a VM runs), or lets it."""
    if awake and not _caffeinate:
        _caffeinate.append(subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())]))
    while _caffeinate and not awake:
        held = _caffeinate.pop()
        held.terminate()
        held.wait(10)


def installed_vm_size(home: Path = INSTALLED) -> dict[str, object]:
    """The memory and CPUs the installed service's config.toml gives a macOS VM, which the test's VMs get too: a VM
    holds all its memory, and the maintainer set what fits this Mac. Empty where it sets none (the defaults)."""
    try:
        macos = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")).get("macos")
    except (OSError, ValueError):
        return {}
    return {name: macos[name] for name in ("memory_mb", "cpus") if name in macos} if isinstance(macos, dict) else {}


def macos_pins(runshed: Runshed) -> dict[str, object]:
    """What a runshed's defaults pin for macOS that every machine of a run shares: Tart, softnet and the image."""
    done = run_quietly([*runshed.command[:1], "-c", "import pathlib, runshed; print((pathlib.Path(runshed.__file__)"
                        ".parent / 'defaults' / 'config.toml').read_text(encoding='utf-8'))"],
                       env=os.environ | {"PYTHONIOENCODING": "utf-8"})
    if done.returncode:
        raise Stop(f"couldn't read the defaults of runshed {runshed.about}: {done.stderr.strip()[-400:]}")
    macos = tomllib.loads(done.stdout)["macos"]
    return {name: macos[name] for name in ("image", "tart", "softnet")}


def tart_vms(shared: Path) -> list[str]:
    """The VMs in the test's Tart home (the machines' clones and the base VM)."""
    tart = next(iter(sorted((shared / "macos").glob("tart-*/tart.app/Contents/MacOS/tart"))), None)
    if sys.platform != "darwin" or tart is None:
        return []
    done = run_quietly([str(tart), "list", "--format", "json"], env=os.environ | {"TART_HOME": str(shared / "tart")})
    try:
        listed = json.loads(done.stdout or "[]")
    except ValueError:
        return []
    return [str(vm.get("Name", "")) for vm in listed if isinstance(vm, dict)]


def installed_state() -> dict[str, Any]:
    try:
        data = json.loads((INSTALLED / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def installed_running(state: dict[str, Any] | None = None) -> bool:
    state = installed_state() if state is None else state
    return bool(state.get("running")) and time.time() - float(state.get("updated", 0) or 0) < 180


@dataclass(frozen=True)
class Host:
    """What the test must leave as it found it outside its folder: the installed service's settings, ID and App
    keys, its service definition, and runshed's templates in sbx but the test's."""

    files: dict[str, str]
    service: str
    templates: frozenset[str]

    @staticmethod
    def now() -> Host:
        files = {name: hashlib.sha256((INSTALLED / name).read_bytes()).hexdigest()
                 for name in ("config.toml", "id") if (INSTALLED / name).is_file()}
        files |= {f"{APP_FOLDER}/{name}": digest for name, digest in _files(INSTALLED / APP_FOLDER).items()}
        return Host(files, service_definition(), frozenset(sbx_templates()))

    def changes(self, later: Host) -> list[str]:
        out = [f"{INSTALLED / name}" for name in sorted(set(self.files) | set(later.files))
               if self.files.get(name) != later.files.get(name)]
        if self.service != later.service:
            out.append("the installed service's definition")
        out += [f"sbx template {t}" for t in sorted(self.templates ^ later.templates)]
        return out


def running_macos_vms(shared: Path) -> list[str]:
    """The macOS VMs running now that Tart started: the installed service's, the test's, and yours."""
    if sys.platform != "darwin":
        return []
    tart = next(iter(sorted(INSTALLED.glob("macos/tart-*/tart.app/Contents/MacOS/tart"))), None)
    if tart is None:
        return []
    running: list[str] = []
    for home in (INSTALLED / "tart", shared / "tart", Path.home() / ".tart"):
        if home.is_dir():
            done = run_quietly([str(tart), "list", "--source", "local", "--format", "json"],
                               env=os.environ | {"TART_HOME": str(home)})
            running += running_in(done.stdout)
    return running


def running_in(listed: str) -> list[str]:
    """The names of the running VMs in what tart list --format json printed."""
    try:
        vms = json.loads(listed or "[]")
    except ValueError:
        return []
    return [str(vm.get("Name", "")) for vm in vms if isinstance(vm, dict) and vm.get("Running")]


def wait_for_windows_sandbox(timeout: float = 1800) -> None:
    """Windows Sandbox runs one at a time: waits until none is open (the installed service's, or yours)."""
    _wait_for("Windows Sandbox", windows_sandboxes, timeout)


def wait_for_macos_vms(shared: Path, timeout: float = 1800) -> None:
    """Apple allows two macOS VMs at once on a Mac, and a scenario may need both: waits until none runs."""
    _wait_for("a macOS VM", lambda: running_macos_vms(shared), timeout)


def _wait_for(what: str, in_use: Callable[[], Sequence[str]], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    said = False
    while open_ := in_use():
        if not said:
            print(f"     waiting for {what}: {len(open_)} open (the installed service's job, or yours)", flush=True)
            said = True
        if time.monotonic() > deadline:
            raise Stop(f"{what} stayed in use for {int(timeout)} s")
        time.sleep(10)


def sudo_commands(said: str, home: Path, shared: Path) -> list[str]:
    """The sudo commands in what setup printed for the softnet in home, a machine's, for the shared one instead: its
    path there is a link in a folder the run deletes."""
    found = re.findall(r"^(?:FAIL)?\s*(sudo .+)$", said, re.MULTILINE)   # setup marks each line of an error
    return [str(command).strip().replace(str(home / "macos"), str(shared / "macos")) for command in found]


def prepare_macos(world: World) -> None:
    """Sets up what the run's macOS machines share before any scenario runs: Tart, softnet and the base VM. Stops the
    run, saying what to do, when softnet needs the maintainer's password: only sudo can give it its rights, once for
    each version of it."""
    machine = world.machine("mac", ["macos"])
    print("Setting up Tart and the base VM the test's machines share (the first time, or after a new image: about 27 "
          "GB to download)", flush=True)
    done = machine.runshed("setup", timeout=6 * 3600)
    if done.returncode:
        said = done.stdout + done.stderr
        if commands := sudo_commands(said, machine.home, world.shared):
            raise SystemExit("the test's softnet has to be owned by root to filter the VMs' network. Run these in a "
                             "terminal (they ask for your password), then the test again:\n  " + "\n  ".join(commands))
        raise SystemExit(f"runshed setup failed: {said.strip()[-800:]}")


def leftovers(world: World, runners: Sequence[str]) -> Iterator[tuple[str, bool, str]]:
    """The checks after every scenario, whatever it did: (what, passed, why)."""
    stuck = [m.name for m in world.machines if m.serving or m.stuck]
    yield "every machine's serve stopped as runshed stop stops it", not stuck, f"killed: {', '.join(stuck)}"
    left = {m.name: m.state().get("handles") for m in world.machines if m.state().get("handles")}
    yield "no machine has a VM left in its state", not left, json.dumps(left)
    left_vms = [vm for m in world.machines for vm in m.vms()]
    building = [s for s in sandboxes() if s.startswith(f"runshed-{NAME}-build-")]
    yield "no VM of the test's left on this computer", not left_vms and not building, \
        f"{len(left_vms) + len(building)} left"
    yield "no runner left registered in the repo", not runners, f"{len(runners)} left"
