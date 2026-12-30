"""Linux jobs in sbx (Docker Sandboxes): each job gets a new microVM made from a template, deleted when it ends.

setup builds the template once per set of pins: a throwaway sandbox from the pinned base image (sbx's shell image,
with Docker inside), where payload/linux/build.sh adds the runner and what GitHub's Ubuntu runners have that the
image lacks; sbx template save keeps it. Each job's sandbox is made from it in about 5 seconds, with no host folder.

Its network is sbx's policy, enforced outside the VM: what sbx's global rules allow (GitHub, package registries),
and the sites of the languages its jobs set up ([service] languages), allowed in that sandbox only: nothing else.
sbx's proxy connects an allowed name to wherever it resolves, a private address or the host's own localhost too, so
each job's sandbox also gets a deny rule, scoped to it, for the private ranges and this computer's public address
(PRIVATE): never the host, the home network or the tailnet, whatever a name leads to. A deny wins over an allow, and
sbx deletes the rules with the sandbox. runshed never adds a rule for every sandbox: it would reach any other
sandbox on the computer, an agent's too. Since the policy holds outside the VM, the job may run as a user with sudo,
as on GitHub's runners. A secret set for every sandbox would reach jobs, so Linux jobs don't run while one exists.

sbx stops a sandbox once nothing is attached to it, so the runner runs attached (sbx exec) until its job is done.
Deleting the sandbox should end that sbx exec, but sbx doesn't always (0.55.0): destroy ends it itself.

The host is the Windows PC, a Linux computer, or a Mac with Apple silicon, whose sandboxes run arm64 jobs
(System.LINUX_ARM64: sbx runs nothing for x64 there). On Linux, sbx needs KVM and you in the kvm group, and the service
runs without anyone signed in (lingering); LinuxHost checks those, and setup asks sudo for what's missing. In a
container, systemd doesn't run, so there is no lingering to turn on, and /dev/kvm and the kvm group come from the
container's settings (--device, --group-add), which setup can't change.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import platform as platform_module
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import _public, _service
from ._errors import CommandFailed, NotRunning, RunshedError
from ._listener import HostListener
from ._report import Report
from ._runner import Check, Completed, Runner, checks
from ._settings import LinuxSettings, System

log = logging.getLogger(__name__)

REGISTRY = "docker.io/library/"  # where sbx keeps saved templates
RUNNER = "/home/agent/actions-runner/run.sh"
BUILD_SECONDS = 1800
_JIT = re.compile(r"[A-Za-z0-9+/=]+")
NO_POLICY = ("sbx's global network policy isn't set up: run sbx policy init balanced (what Linux jobs may reach: "
             "GitHub, package registries; runshed never sets sbx's rules)")
NOT_SIGNED_IN = "sbx isn't signed in to Docker: run sbx login (its sign-in can end)"
NO_SBX = "sbx isn't installed (install Docker Sandboxes, then run sbx login)"
NO_SBX_ON_A_MAC = ("sbx isn't installed, or isn't on the PATH: run brew trust docker/tap, brew install "
                   "docker/tap/sbx, sbx login and sbx policy init balanced")
X64 = ("x86_64", "amd64")   # a Linux computer runs x64 jobs only
# What a job's sandbox is denied, whatever name leads there: the private ranges, and IPv6's loopback, unique local
# and link-local ones. Not IPv4-mapped addresses (::ffff:0:0/96): sbx then refuses every connection.
PRIVATE = (*_public.PRIVATE, "::1/128", "fc00::/7", "fe80::/10")
RULE_SECONDS = 60
READ_SECONDS = 3   # how long runshed test's second listener waits for a connection's first bytes


def _data_listener() -> HostListener:
    return HostListener(read_seconds=READ_SECONDS)
KVM = Path("/dev/kvm")


def build_script() -> str:
    """payload/linux/build.sh, with LF line endings whatever the checkout did: bash in the sandbox needs them."""
    return files("runshed").joinpath("payload/linux/build.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def probe_script() -> str:
    """payload/linux/probe.sh, runshed test's checks, with LF line endings."""
    return files("runshed").joinpath("payload/linux/probe.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def template_tag(linux: LinuxSettings) -> str:
    """The template for these pins and this build script: a new pin or script means a new template."""
    digest = hashlib.sha256()
    for part in (linux.base_image, *linux.template_pins, build_script()):
        digest.update(part.encode("utf-8") + b"\0")
    return f"{linux.names.linux_template}:{digest.hexdigest()[:12]}"


def _json(done: Completed, what: str) -> Any:
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise RunshedError(f"{what} didn't give JSON: {done.stdout.strip()[:200]}") from None


SECRET_LISTS = ("secrets", "custom_secrets")
SHADOWED = "shadowed_services"   # runshed doesn't know what an entry in it would mean, so it has to be empty
# How many environment variables of this process sbx could import as secrets. It hasn't, so they aren't in its store
NOT_IMPORTED = "env_only_count"


def _secret_names(answer: str) -> list[str] | None:
    """The names in sbx secret ls --json's answer, or None when any of it isn't in the shape runshed knows: an object
    with the list secrets, and maybe custom_secrets, whose entries each have a name or an env, SHADOWED with nothing in
    it, and NOT_IMPORTED with any number. null is an empty list."""
    try:
        data = json.loads(answer)
    except ValueError:
        return None
    known = {*SECRET_LISTS, SHADOWED, NOT_IMPORTED}
    if not isinstance(data, dict) or "secrets" not in data or not data.keys() <= known:
        return None
    if data.get(SHADOWED) or not isinstance(data.get(NOT_IMPORTED, 0), int):
        return None
    found: list[str] = []
    for entries in (data.get(key) for key in SECRET_LISTS):
        if entries is None:
            continue
        if not isinstance(entries, list):
            return None
        for entry in entries:
            name = (entry.get("name") or entry.get("env")) if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                return None
            found.append(name)
    return found


def _can_open(path: Path) -> bool:
    return os.access(path, os.R_OK | os.W_OK)


@dataclass
class LinuxHost:
    """The Linux computer that serves Linux jobs (on Windows there is none: Windows Sandbox and sbx need no more)."""

    runner: Runner
    user: str = field(default_factory=getpass.getuser)
    machine: str = field(default_factory=platform_module.machine)
    kvm: Path = KVM
    can_open: Callable[[Path], bool] = _can_open
    systemd: bool = field(default_factory=_service.systemd_running)   # False in a container

    def in_kvm_group(self) -> bool:
        """Whether you are in the kvm group, as the group list says (a session started before you joined isn't)."""
        done = self.runner.run(["id", "-nG", self.user], check=False, timeout=30)
        return "kvm" in done.stdout.split()

    def lingers(self) -> bool:
        """Whether systemd starts your services at boot, without anyone signed in."""
        done = self.runner.run(["loginctl", "show-user", self.user, "--property=Linger", "--value"], check=False,
                               timeout=30)
        return done.ok and done.stdout.strip() == "yes"

    def problem(self) -> str | None:
        """What keeps sbx's sandboxes from starting here, or None."""
        if self.machine.lower() not in X64:
            return f"runshed serves Linux jobs on x64 computers only, and this one is {self.machine}"
        if not self.kvm.exists():
            if not self.systemd:
                return "there is no KVM (/dev/kvm) in this container: give it the device (--device /dev/kvm)"
            return ("there is no KVM (/dev/kvm): turn on virtualization (Intel VT-x or AMD-V) in the computer's "
                    "firmware settings, or nested virtualization when this is a VM")
        if not self.can_open(self.kvm):
            if not self.systemd:
                return ("this container can't open /dev/kvm: add the computer's kvm group to it (--group-add with "
                        "the group's ID, from getent group kvm on the computer)")
            return ("this session can't open /dev/kvm: runshed init adds you to the kvm group, then reboot (signing "
                    "out isn't enough while lingering keeps your services running)")
        return None


@dataclass
class MacHost:
    """The Mac that serves arm64 Linux jobs."""

    # The kernel's version names the CPU it was built for, also to a Python that runs through Rosetta, whose
    # platform.machine() says x86_64 on Apple silicon
    kernel: str = field(default_factory=lambda: platform_module.version())

    def problem(self) -> str | None:
        """What keeps sbx's sandboxes from starting here, or None."""
        if "ARM64" not in self.kernel.upper():
            return "arm64 Linux jobs need a Mac with Apple silicon, and this one has an Intel CPU"
        return None


class SbxLinux:
    named = True

    def __init__(self, runner: Runner, linux: LinuxSettings, host: LinuxHost | MacHost | None = None,
                 public: _public.Lookup = _public.missing,
                 listener: Callable[[], HostListener] = _data_listener,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.system = System.LINUX_ARM64 if linux.arm64 else System.LINUX
        self._runner = runner
        self._linux = linux
        self.host = host   # a Linux computer's or a Mac's checks; None on Windows
        self._public = public
        self._listener = listener   # probe's second port on this computer, which an allowed name leads to
        self._sleep = sleep
        self._attached: dict[str, threading.Event] = {}   # each sandbox's runner, ended when it's set (destroy)
        self._denied: dict[str, tuple[str, ...]] = {}   # the public addresses each sandbox's deny rule has

    def _sbx(self, *args: str, timeout: float = 120, check: bool = True, input: str | None = None,
             stop: threading.Event | None = None, secret: str | None = None) -> Completed:
        return self._runner.run(["sbx", *args], timeout=timeout, check=check, input=input, stop=stop, secret=secret)

    @property
    def template(self) -> str:
        return template_tag(self._linux)

    # ---- what's there ----

    def version(self) -> str | None:
        found = re.search(r"v?(\d+\.\d+\.\d+)", self._sbx("version", check=False, timeout=60).stdout)
        return found.group(1) if found else None

    def templates(self) -> set[str]:
        """Saved templates as repo:tag, without the registry."""
        data = _json(self._sbx("template", "ls", "--json", timeout=60), "sbx template ls")
        return {f"{str(t.get('repository', '')).removeprefix(REGISTRY)}:{t.get('tag', '')}"
                for t in data if isinstance(t, dict)} if isinstance(data, list) else set()

    def global_secrets(self) -> list[str]:
        """Secrets sbx hands to every sandbox: they would reach CI jobs. An answer runshed can't read in full is an
        error, so Linux counts as not ready. The error never has the answer's text: it's about secrets."""
        done = self._sbx("secret", "ls", "--global", "--json", check=False, timeout=60)
        if not done.ok:
            raise RunshedError(f"sbx secret ls failed (exit {done.returncode}): run sbx secret ls --global to see why")
        found = _secret_names(done.stdout)
        if found is None:
            raise RunshedError("runshed can't read sbx's list of secrets for every sandbox (sbx secret ls --global "
                               "--json), so it can't tell that there are none. It's tested with sbx "
                               f"{self._linux.sbx.version}: see which one sbx version says")
        return found

    def sbx_problem(self) -> str | None:
        """Whether sbx is installed and signed in: None when it is. sbx renews its Docker sign-in by itself while
        it's used; when Docker refuses, sbx drops the sign-in and sbx ls fails at once (#84)."""
        try:
            self._sbx("ls", timeout=60)
        except NotRunning:
            return NO_SBX_ON_A_MAC if isinstance(self.host, MacHost) else NO_SBX
        except CommandFailed as e:
            if "not signed in" in e.output.lower():
                return NOT_SIGNED_IN
            return f"sbx ls failed (run sbx login?): {e.output.strip()[:200]}"
        done = self._sbx("policy", "ls", check=False, timeout=60)
        if "not been initialized" in done.stdout + done.stderr:
            return NO_POLICY
        return None

    def ready(self) -> str | None:
        """An sbx that doesn't answer is a reason too, so it never stops start or test for the other systems."""
        try:
            return self._problem()
        except RunshedError as e:
            return f"sbx doesn't answer as it should: {e}"

    def _problem(self) -> str | None:
        if self.host is not None and (why := self.host.problem()) is not None:
            return why
        if (why := self.sbx_problem()) is not None:
            return why
        secrets = self.global_secrets()
        if secrets:
            return (f"sbx has secrets for every sandbox ({', '.join(secrets)}), which jobs would get: scope them to "
                    "their sandbox (sbx secret set --sandbox <name>) or remove them")
        if self.template not in self.templates():
            return "its template isn't built for the current pins (run runshed setup)"
        return None

    # ---- the template ----

    def build(self, report: Report) -> None:
        """Builds the template for the current pins, unless it's there; removes older ones."""
        version = self.version()
        if version != self._linux.sbx.version:
            report.warn(f"sbx {version or '(unknown version)'} is installed; runshed is tested with "
                        f"{self._linux.sbx.version}")
        secrets = self.global_secrets()
        if secrets:
            raise RunshedError(f"sbx has secrets for every sandbox ({', '.join(secrets)}), which CI jobs would get. "
                                 "Scope them to their sandbox (sbx secret set --sandbox <name>) or remove them, then "
                                 "run runshed setup again")
        tag = self.template
        if tag not in self.templates():
            self._build(tag)
            report.good(f"template {tag} built from {self._linux.base_image.split('@')[0]}")
        else:
            report.good(f"template {tag} ready")
        mine = f"{self._linux.names.linux_template}:"   # its own templates only: never another service's
        for old in sorted(t for t in self.templates() if t.startswith(mine) and t != tag):
            done = self._sbx("template", "rm", "--force", REGISTRY + old, check=False, timeout=300)
            if done.ok:
                report.good(f"removed the old template {old}")
            else:
                report.warn(f"couldn't remove the old template {old}: {(done.stderr or done.stdout).strip()[:200]}")

    def _build(self, tag: str) -> None:
        name = self._linux.names.linux_build + tag.rsplit(':', 1)[1]
        self._sbx("rm", "-f", name, check=False)  # one a failed build left
        self._sbx("create", "--name", name, "--no-progress", "-t", self._linux.base_image, "shell",
                  timeout=BUILD_SECONDS)
        try:
            # The PATH sbx exec gives, which the runner starts with: build.sh puts rustup's folder before it
            path = self._sbx("exec", name, "printenv", "PATH", timeout=300).stdout.strip()
            done = self._sbx("exec", "-i", name, "sudo", "bash", "-s", "--", *self._linux.template_pins, path,
                             input=build_script(), check=False, timeout=BUILD_SECONDS)
            if not done.ok or "template ready" not in done.stdout:
                tail = (done.stderr.strip() or done.stdout.strip())[-600:]
                raise RunshedError(f"building the Linux template failed ({done.returncode}): {tail}")
            self._sbx("stop", name, timeout=300)
            self._sbx("--no-input", "template", "save", name, REGISTRY + tag, timeout=BUILD_SECONDS)
        finally:
            self._sbx("rm", "-f", name, check=False, timeout=300)

    # ---- each job ----

    def boot(self, name: str) -> str:
        """A sandbox from the template, denied the private ranges and this computer's public address (looked up now,
        before the sandbox: no address, no job), and allowed its languages' sites ([service] languages). Both rules
        are scoped to the sandbox, and sbx deletes them with it; the deny wins over any allow. When any of it fails,
        sbx create too (one that timed out may have made the sandbox), the sandbox is deleted."""
        public = self._public()
        rules = [("deny", (*PRIVATE, *(f"{address}/32" for address in public)), "denying it the private addresses")]
        if self._linux.sites:
            rules.append(("allow", self._linux.sites, "allowing it its languages' sites"))
        try:
            self._sbx("create", "--name", name, "--no-progress", "-t", REGISTRY + self.template,
                      "--cpus", str(self._linux.cpus), "--memory", f"{self._linux.memory_mb}m", "shell", timeout=300)
            for verb, resources, what in rules:
                try:
                    self._sbx("policy", verb, "network", "--sandbox", name, ",".join(resources),
                              timeout=RULE_SECONDS)
                except RunshedError as e:
                    why = e.output.strip()[:200] if isinstance(e, CommandFailed) else str(e)
                    raise RunshedError(f"sandbox {name}: {what} failed, so it was deleted: {why}") from e
        except BaseException:
            try:
                self.destroy(name)
            except RunshedError as e:
                log.error(f"{name}: its start failed; deleting its sandbox: {e}")
            raise
        self._denied[name] = public
        return name

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        if not _JIT.fullmatch(jit_config):
            raise RunshedError("the runner's JIT config has characters it shouldn't")
        # A warm sandbox may have waited a while: the public address is looked up again, and when it changed since the
        # sandbox was made, a new sandbox takes the job
        denied = self._denied.get(handle)
        if denied is None or not set(self._public()) <= set(denied):
            self.destroy(handle)
            self.boot(handle)
        ended = self._attached[handle] = threading.Event()
        try:
            done = self._sbx("exec", handle, RUNNER, "--jitconfig", jit_config, check=False, timeout=timeout,
                             stop=ended, secret=jit_config)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"sandbox {handle}: the job ran over {timeout / 60:g} minutes") from e
        finally:
            if self._attached.get(handle) is ended:
                del self._attached[handle]
        return done.returncode

    def probe(self, handle: str, timeout: float, port: int, public: Sequence[str] = (),
              gateway: Sequence[str] = ()) -> list[Check]:
        """runshed test's checks in the sandbox, as the user a job runs as. public: this computer's public address's
        ports that answered from it (address:port), which the checks try too: sbx's policy allows names, not
        addresses, so it should refuse them. gateway: this computer's default gateway's ports that answered from it
        (address:port, _gateway), which the checks try too: the router, or the computer under a VM.

        An allowed name that leads to this computer: the sandbox also gets localhost allowed, for this check only, on
        a second port of runshed's, which sbx's proxy, on this computer, would connect it to. Its deny rule must
        refuse it, so nothing gets through. sbx's proxy still opens the connection before it refuses, and sends
        nothing: so this port counts what's sent, while port stays strict about any connection."""
        if any(not _public.TARGET.fullmatch(target) for target in (*public, *gateway)):
            raise RunshedError(f"not address:port: {', '.join((*public, *gateway))}")
        with self._listener() as allowed:
            self._sbx("policy", "allow", "network", "--sandbox", handle, f"localhost:{allowed.port}",
                      timeout=RULE_SECONDS)
            try:
                done = self._sbx("exec", "-i", handle, "bash", "-s", "--", str(port), ",".join(public),
                                 ",".join(gateway), str(allowed.port), input=probe_script(), check=False,
                                 timeout=timeout)
            except CommandFailed as e:  # the timeout
                raise RunshedError(f"sandbox {handle}: the checks ran over {timeout / 60:g} minutes") from e
            self._sleep(READ_SECONDS)   # for a connection still being read
            sent = allowed.sent()
        found = checks(done)
        found.append(self._sites_check(handle))
        if sent:
            found.append((False, f"an allowed name led to this computer: localhost, allowed on port {allowed.port} "
                                 f"for this check, got a request from {', '.join(sorted(set(sent)))}"))
        else:
            found.append((True, f"an allowed name that leads to this computer gets nothing through (localhost, "
                                f"allowed on port {allowed.port} for this check only)"))
        return found

    def _sites_check(self, handle: str) -> Check:
        """Whether sbx's policy lets the sandbox reach each of its languages' sites, as sbx itself answers on this
        computer: the jobs' downloads are the compatibility workflow's to try."""
        sites = self._linux.sites
        if not sites:
            return True, "no languages' sites to allow ([service] languages = [])"
        refused: list[str] = []
        for site in sites:
            target = f"a{site[1:]}" if site.startswith("*.") else site   # a name the wildcard covers
            done = self._sbx("policy", "check", "network", "--sandbox", handle, "--json", target, check=False,
                             timeout=RULE_SECONDS)
            answer = _json(done, "sbx policy check") if done.stdout.strip() else None
            if not (isinstance(answer, dict) and answer.get("allowed") is True):
                refused.append(site)
        if refused:
            return False, f"sbx's policy doesn't allow these languages' sites in the sandbox: {', '.join(refused)}"
        return True, f"its languages' {len(sites)} sites are allowed ([service] languages)"

    def destroy(self, handle: str) -> None:
        """Deletes the sandbox, then ends its runner's sbx exec, also when sbx rm timed out: sbx should end it, but
        doesn't always (0.55.0), and run would then wait for the job's timeout, keeping the runner registered and the
        VM's place taken."""
        try:
            done = self._sbx("rm", "-f", handle, check=False, timeout=300)
        finally:
            self._denied.pop(handle, None)
            ended = self._attached.get(handle)
            if ended is not None:
                ended.set()
        if not done.ok and handle in self._sandboxes():   # not there: already gone
            raise CommandFailed(done.args, done.returncode, done.stderr or done.stdout)

    def _sandboxes(self) -> set[str]:
        """The names of sbx's sandboxes, all of them. Raises RunshedError when sbx doesn't say."""
        listed = _json(self._sbx("ls", "--json", timeout=60), "sbx ls")
        if not isinstance(listed, list):
            raise RunshedError("sbx ls gave no list")
        return {str(s.get("name")) for s in listed if isinstance(s, dict)}


def host_setup(host: LinuxHost, report: Report, *, elevate: bool = False) -> bool:
    """A Linux computer made ready for sbx and the service: x64 with KVM, you in the kvm group, and lingering on.
    elevate: run what needs sudo (which asks for your password) instead of saying what to run. Returns True when you
    were added to the kvm group: a reboot gives your sessions and services the group. In a container (no systemd)
    it only checks: the container's settings give it /dev/kvm, and there is no lingering."""
    report.section("This Linux computer")
    if host.machine.lower() not in X64:
        raise RunshedError(f"runshed serves Linux jobs on x64 computers only, and this one is {host.machine}")
    if not host.kvm.exists():
        raise RunshedError(host.problem() or "there is no KVM (/dev/kvm)")
    report.good("x64, with KVM")
    if not host.systemd:
        if (why := host.problem()) is not None:
            raise RunshedError(why)
        report.good("this container can open /dev/kvm")
        report.good("no systemd here (a container): runshed serve runs as the container's command")
        return False
    commands: list[tuple[list[str], str]] = []
    joined = host.in_kvm_group()
    if not joined:
        commands.append((["sudo", "usermod", "-aG", "kvm", host.user], "added you to the kvm group, which sbx needs"))
    lingering = host.lingers()
    if not lingering:
        commands.append((["sudo", "loginctl", "enable-linger", host.user],
                         "lingering on: the service runs from boot, without anyone signed in"))
    if commands and not elevate:
        raise RunshedError(f"run {' && '.join(' '.join(c) for c, _ in commands)}, then "
                           f"{'reboot and ' if not joined else ''}run runshed setup again")
    if commands:
        report.say("sudo asks for your password")
    for command, said in commands:
        if host.runner.interactive(command) != 0:
            raise RunshedError(f"{' '.join(command[:3])} ... failed")
        report.good(said)
    if joined and host.can_open(host.kvm):
        report.good("you're in the kvm group")
    if lingering:
        report.good("lingering is on: the service runs from boot, without anyone signed in")
    if not host.can_open(host.kvm):
        report.warn("you're in the kvm group, but this session started before: reboot (signing out isn't enough "
                    "while lingering keeps your services running), then run this again")
        return True
    return False


def setup(linux: SbxLinux, report: Report, *, elevate: bool = False) -> bool:
    """On a Linux computer, its checks first (host_setup), and on a Mac its CPU; then the template built for the
    current pins. Returns True when a reboot is needed before the rest."""
    if isinstance(linux.host, LinuxHost) and host_setup(linux.host, report, elevate=elevate):
        return True
    report.section("Linux template (sbx)")
    if isinstance(linux.host, MacHost) and (why := linux.host.problem()) is not None:
        raise RunshedError(why)
    if (why := linux.sbx_problem()) is not None and (linux.host is not None or why in (NO_POLICY, NOT_SIGNED_IN)):
        raise RunshedError(why)
    try:
        linux.build(report)
    except NotRunning:
        raise RunshedError("sbx isn't installed: install Docker Sandboxes and run sbx login, or serve Windows "
                             "only ([service] systems = [\"windows\"] in your config.toml)") from None
    return False

