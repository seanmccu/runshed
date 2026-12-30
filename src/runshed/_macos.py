"""macOS jobs in Tart: each job gets a copy-on-write clone of a base VM, deleted when it ends.

setup downloads Tart and softnet (Tart's network filter) at their pinned versions, checked against their sha256, into
the home folder, then builds the base VM once per set of pins: a clone of the pinned Cirrus Labs image where
payload/macos/build.sh adds the Actions runner and turns off every way in but the Tart guest agent. Each job's VM is a
clone of it (instant: APFS copy-on-write), started with no host folder, clipboard or audio.

Its network is softnet's, a packet filter Tart runs on the Mac, outside the VM: the VM reaches the internet but no
private, shared or link-local address. softnet allows the Mac itself (the VM's gateway) by default; runshed blocks
it too, so the VM uses public DNS servers, and the Mac's public address, looked up as the VM starts (_public: a
router's NAT loopback leads home from it). That's why the job may run as the image's admin user with passwordless sudo,
as on GitHub's runners: root in the VM can't change the filter. softnet needs root for that: setup checks it's owned
by root with the setuid bit, and says how to set it.

The runner runs through the guest agent (tart exec), attached, until its one job is done; tart stop and tart delete
then remove the VM.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import stat
import tarfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from . import _public
from ._errors import CommandFailed, NotRunning, RunshedError
from ._http import Http
from ._report import Report
from ._runner import Check, Completed, Runner, checks
from ._settings import MacosSettings, System, Tool

log = logging.getLogger(__name__)

MACOS_FREE_GB = 80     # setup, for the default image: about 27 GB to download, and up to 50 GB on disk
BASE_PREFIX = "runshed-macos-base-"
BUILD_PREFIX = "runshed-macos-build-"
USER = "admin"   # the image's user: passwordless sudo, as on GitHub's macOS runners
RUNNER = f"/Users/{USER}/actions-runner/run.sh"
USER_CHECK = f'[ "$(id -un)" = {USER} ] && sudo -n true'   # in the VM: its guest agent runs commands as USER
LOGIN_SHELL = ("/bin/zsh", "-l", "-c", 'exec "$@"', "zsh")
# What a VM can't reach: every address that isn't on the internet. softnet blocks most of these already, but not the
# Mac (the VM's gateway, on a private subnet): listed, the gateway is blocked too.
BLOCKED = _public.PRIVATE
PULL_SECONDS = 6 * 3600   # tens of GB
BUILD_SECONDS = 1800
BOOT_SECONDS = 300
SHUTDOWN_SECONDS = 180
SHUTDOWN = "/sbin/shutdown"   # by its path: the guest agent's PATH has no /sbin, and sudo keeps it
_JIT = re.compile(r"[A-Za-z0-9+/=]+")
_DONE = ".complete"


def build_script() -> str:
    """payload/macos/build.sh, with LF line endings whatever the checkout did."""
    return files("runshed").joinpath("payload/macos/build.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def probe_script() -> str:
    """payload/macos/probe.sh, runshed test's checks, with LF line endings."""
    return files("runshed").joinpath("payload/macos/probe.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def base_name(macos: MacosSettings) -> str:
    """The base VM for these pins and this build script: a new pin or script means a new base VM."""
    digest = hashlib.sha256()
    for part in (macos.base_image, macos.runner.version, macos.runner.sha256, ",".join(macos.dns), build_script()):
        digest.update(part.encode("utf-8") + b"\0")
    return BASE_PREFIX + digest.hexdigest()[:12]


def tools_dir(data_dir: Path) -> Path:
    return data_dir / "macos"


def tart_home(data_dir: Path) -> Path:
    """Tart's own folder (TART_HOME): its VMs and the images it pulled, apart from any VMs of yours."""
    return data_dir / "tart"


def tart_path(data_dir: Path, tart: Tool) -> Path:
    return tools_dir(data_dir) / f"tart-{tart.version}" / "tart.app" / "Contents" / "MacOS" / "tart"


def softnet_path(data_dir: Path, softnet: Tool) -> Path:
    return tools_dir(data_dir) / f"softnet-{softnet.version}" / "softnet"


def setuid_root(path: Path) -> bool:
    try:
        info = path.stat()
    except OSError:
        return False
    return info.st_uid == 0 and bool(info.st_mode & stat.S_ISUID)


def setuid_commands(path: Path) -> list[str]:
    """What the user runs (it needs their password) so softnet can filter the VMs' network."""
    quoted = "'" + str(path).replace("'", "'\\''") + "'"
    return [f"sudo chown root:wheel {quoted}", f"sudo chmod u+s {quoted}"]


# ---- the downloads ----

@dataclass(frozen=True)
class Download:
    tool: Tool
    url: str
    folder: Path   # where it's unpacked


def downloads(data_dir: Path, macos: MacosSettings) -> list[Download]:
    t, s = macos.tart, macos.softnet
    return [
        Download(t, f"https://github.com/openai/tart/releases/download/{t.version}/tart.tar.gz",
                 tools_dir(data_dir) / f"tart-{t.version}"),
        Download(s, f"https://github.com/openai/softnet/releases/download/{s.version}/softnet.tar.gz",
                 tools_dir(data_dir) / f"softnet-{s.version}"),
    ]


def _fetch(http: Http, d: Download) -> bytes:
    answer = http.request("GET", d.url, timeout=600)
    if not answer.ok:
        raise RunshedError(f"downloading {d.tool.name} {d.tool.version}: HTTP {answer.status} from {d.url}")
    found = hashlib.sha256(answer.body).hexdigest()
    if found != d.tool.sha256:
        raise RunshedError(f"{d.tool.name} {d.tool.version} from {d.url} has sha256 {found}, not the pinned "
                             f"{d.tool.sha256}: not used")
    return answer.body


def prepare(http: Http, data_dir: Path, macos: MacosSettings, report: Report) -> None:
    """Downloads Tart and softnet at their pins, unless they're there; removes other versions. A folder is complete
    only once its marker is written, so a failed download is redone."""
    for d in downloads(data_dir, macos):
        if (d.folder / _DONE).is_file():
            report.good(f"{d.tool.name} {d.tool.version}")
            continue
        body = _fetch(http, d)
        if d.folder.exists():
            _remove(d.folder)
        d.folder.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
            archive.extractall(d.folder, filter="data")
        (d.folder / _DONE).write_text(d.tool.sha256 + "\n", encoding="utf-8")
        report.good(f"{d.tool.name} {d.tool.version} downloaded, sha256 checked")
    keep = {d.folder.name for d in downloads(data_dir, macos)}
    for old in sorted(tools_dir(data_dir).glob("*-*")):
        if old.is_dir() and old.name not in keep and old.name.split("-")[0] in ("tart", "softnet"):
            _remove(old)
            report.good(f"removed {old.name}")


def _remove(folder: Path) -> None:
    """Removes a folder: a softnet owned by root goes too, since the folder is ours."""
    shutil.rmtree(folder)


# ---- the backend ----

@dataclass
class _Vm:
    """A VM that tart run keeps running, in a thread of its own, and the public addresses softnet blocks for it."""

    done: threading.Event
    public: tuple[str, ...] = ()
    result: Completed | None = None


Spawn = Callable[[Callable[[], None]], None]


def _thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


class TartMacos:
    system = System.MACOS
    named = True

    def __init__(self, runner: Runner, data_dir: Path, macos: MacosSettings, *,
                 public: _public.Lookup = _public.missing, spawn: Spawn = _thread,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 path: str | None = None) -> None:
        self._runner = runner
        self._public = public
        self._data_dir = data_dir
        self._macos = macos
        self.settings = macos
        self._spawn = spawn
        self._sleep = sleep
        self._clock = clock
        self._path = path if path is not None else os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        self._vms: dict[str, _Vm] = {}

    @property
    def tart(self) -> Path:
        return tart_path(self._data_dir, self._macos.tart)

    @property
    def softnet(self) -> Path:
        return softnet_path(self._data_dir, self._macos.softnet)

    @property
    def base(self) -> str:
        return base_name(self._macos)

    def _env(self) -> dict[str, str]:
        # Tart finds softnet on PATH (macOS's, so ":" whatever computer the tests run on)
        return {"TART_HOME": str(tart_home(self._data_dir)), "PATH": f"{self.softnet.parent}:{self._path}"}

    def _tart(self, *args: str, timeout: float = 120, check: bool = True, input: str | None = None,
              secret: str | None = None) -> Completed:
        return self._runner.run([str(self.tart), *args], timeout=timeout, check=check, input=input, env=self._env(),
                                secret=secret)

    # ---- what's there ----

    def vms(self, source: str = "local") -> set[str]:
        """The VMs in runshed's own Tart folder (local), or the images it pulled (oci)."""
        out = self._tart("list", "--source", source, "--quiet", timeout=60).stdout
        return {line.strip() for line in out.splitlines() if line.strip()}

    def ready(self) -> str | None:
        if not (self.tart.is_file() and self.softnet.is_file()):
            return "Tart and softnet aren't downloaded for the current pins (run runshed setup)"
        if not setuid_root(self.softnet):
            return (f"softnet isn't owned by root with the setuid bit, so it can't filter the VMs' network: run "
                    f"{' && '.join(setuid_commands(self.softnet))}")
        try:
            if self.base not in self.vms():
                return "its base VM isn't built for the current pins (run runshed setup)"
        except (NotRunning, CommandFailed) as e:
            return f"tart list failed: {e}"
        return None

    # ---- the base VM ----

    def build(self, report: Report) -> None:
        """Builds the base VM for the current pins, unless it's there; removes older ones and the images they came
        from."""
        if not setuid_root(self.softnet):
            raise RunshedError("softnet must be owned by root with the setuid bit, so it can filter the VMs' "
                                 "network. Run these (they ask for your password), then runshed setup again:\n  "
                                 + "\n  ".join(setuid_commands(self.softnet)))
        name = self.base
        have = self.vms()
        if name in have:
            report.good(f"base VM {name} ready")
        else:
            image = self._macos.base_image
            self._tart("pull", image, "--concurrency", "4", timeout=PULL_SECONDS)
            self._build(name)
            report.good(f"base VM {name} built from {image.split('@')[0]}")
        old = sorted(v for v in self.vms() if v.startswith((BASE_PREFIX, BUILD_PREFIX)) and v != name)
        old += sorted(i for i in self.vms("oci") if i != self._macos.base_image)
        for vm in old:
            done = self._tart("delete", vm, check=False, timeout=300)
            if done.ok:
                report.good(f"removed {vm}")
            else:
                report.warn(f"couldn't remove {vm}: {(done.stderr or done.stdout).strip()[:200]}")

    def _build(self, name: str) -> None:
        build = BUILD_PREFIX + name.removeprefix(BASE_PREFIX)
        self.destroy(build)  # one a failed build left
        image = self._macos.base_image
        self._tart("clone", image, build, timeout=PULL_SECONDS)
        try:
            # Runs only the pinned build script, no job: setup needs no lookup
            self._start(build, (), "" if not self._macos.own_image else
                        f": is Tart's guest agent in {image}? runshed reaches a VM only through it")
            # Jobs run as this user, with sudo, as on GitHub's runners: a user's own image may have another
            if not self._tart("exec", build, "sh", "-c", USER_CHECK, check=False).ok:
                raise RunshedError(f"{image} can't run jobs: its guest agent must run as the user {USER}, with "
                                   "passwordless sudo")
            m, r = self._macos, self._macos.runner
            done = self._tart("exec", "-i", build, "sudo", "bash", "-s", "--", r.version, r.sha256, ",".join(m.dns),
                              input=build_script(), check=False, timeout=BUILD_SECONDS)
            if not done.ok or "base ready" not in done.stdout:
                tail = (done.stderr.strip() or done.stdout.strip())[-600:]
                raise RunshedError(f"building the macOS base VM failed ({done.returncode}): {tail}")
            self._shut_down(build)
            self._stop(build)
            self._tart("rename", build, name)
        except BaseException:
            self._discard(build)
            raise

    # ---- each job ----

    def _start(self, name: str, public: tuple[str, ...], hint: str = "") -> None:
        """Starts the VM (tart run, kept running in a thread) and waits until its guest agent answers. softnet's
        list is set here, for the VM's life: the private addresses and the Mac's public ones. hint: what to add when
        the guest agent never answers."""
        vm = _Vm(threading.Event(), public)
        self._vms[name] = vm
        blocked = (*BLOCKED, *(f"{address}/32" for address in public))
        args = ["run", name, "--no-graphics", "--no-audio", "--no-clipboard",
                f"--net-softnet-block={','.join(blocked)}"]

        def keep() -> None:
            try:
                vm.result = self._tart(*args, check=False, timeout=7 * 24 * 3600)
            finally:
                vm.done.set()

        self._spawn(keep)
        deadline = self._clock() + BOOT_SECONDS
        while True:
            if vm.done.is_set():
                out = (vm.result.stderr.strip() or vm.result.stdout.strip()) if vm.result else ""
                raise RunshedError(f"VM {name} stopped while starting: {out[-400:]}")
            if self._answers(name, 30):   # tart exec waits for the guest agent, and a slow boot outlasts one try
                return
            if self._clock() > deadline:
                raise RunshedError(f"VM {name} didn't answer within {BOOT_SECONDS} s{hint}")
            self._sleep(2)

    def _answers(self, name: str, timeout: float) -> bool:
        """Whether the VM's guest agent runs a command."""
        try:
            return self._tart("exec", name, "true", check=False, timeout=timeout).ok
        except CommandFailed:   # the timeout
            return False

    def _shut_down(self, name: str) -> None:
        """Shuts the VM down from inside and waits until it's off, so macOS has written everything to its disk. tart
        stop doesn't wait for a macOS guest to shut down (Tart 2.42 stopped one in under a second): what was still
        only in memory is lost, such as build.sh's launchctl disable, and SSH and screen sharing stay on in every
        job's VM."""
        try:
            done = self._tart("exec", name, "sudo", SHUTDOWN, "-h", "now", check=False, timeout=60)
        except CommandFailed:   # the guest agent stops with the VM, so its answer may never come
            done = None
        # The guest agent drops the call as the VM goes down: one that still answers means the command failed
        if done is not None and not done.ok and self._answers(name, 10):
            out = (done.stderr.strip() or done.stdout.strip())[-400:]
            raise RunshedError(f"VM {name} didn't shut down: {out}")
        vm = self._vms.get(name)
        deadline = self._clock() + SHUTDOWN_SECONDS
        while vm is not None and not vm.done.is_set():
            if self._clock() > deadline:
                raise RunshedError(f"VM {name} didn't shut down within {SHUTDOWN_SECONDS} s")
            self._sleep(1)

    def boot(self, name: str) -> str:
        m = self._macos
        public = self._public()   # first: when it can't be found, no VM starts
        try:
            self._tart("clone", self.base, name, timeout=300)   # one that timed out may have made the VM
            self._tart("set", name, "--cpu", str(m.cpus), "--memory", str(m.memory_mb), "--random-mac",
                       "--random-serial")
            self._start(name, public)
        except BaseException:
            self._discard(name)
            raise
        return name

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        if not _JIT.fullmatch(jit_config):
            raise RunshedError("the runner's JIT config has characters it shouldn't")
        # A warm VM may have waited a while: when the public address changed since it started, softnet blocks the old
        # one, so a new VM takes the job
        vm = self._vms.get(handle)
        if vm is None or not set(self._public()) <= set(vm.public):
            self.destroy(handle)
            self.boot(handle)
        try:
            # The guest agent runs commands as the image's user; a login shell gives the runner its usual
            # environment (Homebrew's PATH, LANG), as on GitHub's runners
            done = self._tart("exec", handle, *LOGIN_SHELL, RUNNER, "--jitconfig", jit_config, check=False,
                              timeout=timeout, secret=jit_config)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"VM {handle}: the job ran over {timeout / 60:g} minutes") from e
        return done.returncode

    def probe(self, handle: str, timeout: float, port: int, public: Sequence[str] = (),
              gateway: Sequence[str] = ()) -> list[Check]:
        """runshed test's checks in the VM, as the image's user, as a job runs. public: the Mac's public address's
        ports that answered from the Mac (address:port), which the checks try too. Not gateway: it's for the Linux jobs'
        sandboxes, and the VM's own gateway is the Mac, which the checks try."""
        if any(not _public.TARGET.fullmatch(target) for target in public):
            raise RunshedError(f"not address:port: {', '.join(public)}")
        try:
            done = self._tart("exec", "-i", handle, *LOGIN_SHELL, "bash", "-s", "--", str(port), ",".join(public),
                              input=probe_script(), check=False, timeout=timeout)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"VM {handle}: the checks ran over {timeout / 60:g} minutes") from e
        return checks(done)

    def _stop(self, name: str) -> None:
        vm = self._vms.pop(name, None)
        self._tart("stop", name, "--timeout", "30", check=False, timeout=120)
        if vm is not None:
            vm.done.wait(60)

    def destroy(self, handle: str) -> None:
        try:
            self._stop(handle)
        except CommandFailed as e:   # the timeout: tart delete may work all the same
            log.warning(f"{handle}: {e}")
        done = self._tart("delete", handle, check=False, timeout=300)
        if not done.ok and handle in self.vms():   # not there: already gone
            raise CommandFailed(done.args, done.returncode, done.stderr or done.stdout)

    def _discard(self, name: str) -> None:
        """Deletes a VM whose start or build failed. When that fails too, it's logged, and the first error stays."""
        try:
            self.destroy(name)
        except RunshedError as e:
            log.error(f"{name}: its start failed; deleting its VM: {e}")


# ---- setup ----

def setup(runner: Runner, http: Http, data_dir: Path, macos: TartMacos, report: Report, *,
          elevate: bool = False) -> bool:
    """Tart and softnet downloaded, softnet made setuid root (elevate: with sudo, which asks for the password),
    and the base VM built. Returns False: no reboot is needed."""
    report.section("Tart and softnet")
    prepare(http, data_dir, macos.settings, report)
    report.section("macOS base VM (Tart)")
    if elevate and not setuid_root(macos.softnet):
        report.say("softnet must be owned by root with the setuid bit to filter the VMs' network: sudo asks for "
                   "your password")
        for command in (["sudo", "chown", "root:wheel", str(macos.softnet)],
                        ["sudo", "chmod", "u+s", str(macos.softnet)]):
            if runner.interactive(command) != 0:
                raise RunshedError(f"{' '.join(command[:3])} ... failed")
        report.good("softnet can filter the VMs' network")
    if macos.base not in macos.vms():
        home = tart_home(data_dir)
        home.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(home).free // 10**9
        image = macos.settings.base_image
        if image not in macos.vms("oci"):
            if macos.settings.own_image:
                report.warn(f"downloading {image} for the base VM: runshed doesn't know its size, and {home} has "
                            f"{free} GB free")
            elif free < MACOS_FREE_GB:
                raise RunshedError(f"building the macOS base VM needs about {MACOS_FREE_GB} GB free; "
                                     f"{home} has {free} GB")
            else:
                report.say("downloading the macOS image (about 27 GB) for the base VM")
    macos.build(report)
    return False

