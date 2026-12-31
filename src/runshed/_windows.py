"""Windows jobs in Windows Sandbox: a throwaway VM that is gone, with everything in it, when it stops.

Each job gets a new sandbox (wsb start) with networking on, the tools folder mapped read-only, and clipboard,
printers, audio, video and the GPU off. The bootstrap script then runs in it as SYSTEM (wsb exec), cuts it off from
private networks and this computer's public address (_public: a router's NAT loopback leads home from it), and
runs the runner as a standard user until its one job is done; wsb stop deletes it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from xml.sax.saxutils import escape

from . import _public, _tools
from ._errors import CommandFailed, NotRunning, RunshedError
from ._http import Http
from ._report import Report
from ._runner import Check, Runner
from ._settings import System, WindowsSettings

log = logging.getLogger(__name__)

SANDBOX_TOOLS = r"C:\ci-tools"
# The Windows Sandbox that comes with Windows; the version with the wsb command replaces it from the Microsoft Store
CLASSIC_SANDBOX = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsSandbox.exe"
_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_JIT = re.compile(r"[A-Za-z0-9+/=]+")
BOOT_SECONDS = 300
# payload/windows/probe.ps1's checks: wsb exec returns no output, so it exits 64 + a bit for each check that failed
PROBE_BASE = 64
PROBE_CHECKS = ((1, "a standard user, not an administrator"), (2, "the internet answers (api.github.com)"),
                (4, "no private address: not the host, the home network (nor its public address), the tailnet or "
                    "169.254.169.254"),
                (8, "no host folders but the read-only tools"), (16, "the tools are on the PATH (git, pwsh, uv, "
                                                                     "node, bash, rustup)"))
UNTESTED = 32   # none of the host's ports the checks try answered before the bootstrap set the network rules


def config_xml(tools: Path, memory_mb: int) -> str:
    """The sandbox's configuration: the tools read-only, networking on, everything else that reaches the host off."""
    return (
        "<Configuration>"
        "<Networking>Enable</Networking>"
        "<vGPU>Disable</vGPU>"
        "<AudioInput>Disable</AudioInput>"
        "<VideoInput>Disable</VideoInput>"
        "<PrinterRedirection>Disable</PrinterRedirection>"
        "<ClipboardRedirection>Disable</ClipboardRedirection>"
        "<ProtectedClient>Enable</ProtectedClient>"
        f"<MemoryInMB>{memory_mb}</MemoryInMB>"
        "<MappedFolders><MappedFolder>"
        f"<HostFolder>{escape(str(tools))}</HostFolder>"
        f"<SandboxFolder>{SANDBOX_TOOLS}</SandboxFolder>"
        "<ReadOnly>true</ReadOnly>"
        "</MappedFolder></MappedFolders>"
        "</Configuration>"
    )


class WindowsSandbox:
    system = System.WINDOWS
    named = False   # wsb start gives the sandbox's ID

    def __init__(self, runner: Runner, tools: Callable[[], Path | None], memory_mb: int, dns: tuple[str, ...], *,
                 public: _public.Lookup = _public.missing, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._runner = runner
        self._public = public
        self._tools = tools
        self._memory_mb = memory_mb
        self._dns = dns
        self._sleep = sleep
        self._clock = clock

    def _wsb(self, *args: str, timeout: float = 120, check: bool = True) -> str:
        return self._runner.run(["wsb", *args], timeout=timeout, check=check).stdout

    def ready(self) -> str | None:
        try:
            self._wsb("list", timeout=60)
        except NotRunning:
            return "Windows Sandbox isn't turned on (run runshed setup, elevated, then reboot)"
        except CommandFailed as e:
            return f"wsb list failed: {e.output.strip()[:200]}"
        if self._tools() is None:
            return "the tools for its sandboxes aren't downloaded for the current pins (run runshed setup)"
        return None

    def _exec(self, handle: str, command: str, timeout: float, secret: str | None = None) -> int | None:
        """The command's exit code, or None when the sandbox couldn't start it. wsb exits 0 either way once the
        process ran: the process's own code is in its --raw output."""
        done = self._runner.run(["wsb", "exec", "--id", handle, "--command", command, "--run-as", "System", "--raw"],
                                check=False, timeout=timeout, secret=secret)
        if not done.ok:
            return None
        try:
            code = json.loads(done.stdout)["ExitCode"]
        except (ValueError, KeyError, TypeError):
            raise RunshedError(f"wsb exec gave no exit code: {done.stdout.strip()[:200]}") from None
        if not isinstance(code, int):
            raise RunshedError(f"wsb exec gave no exit code: {done.stdout.strip()[:200]}")
        return code

    def boot(self, name: str) -> str:
        tools = self._tools()
        if tools is None:
            raise RunshedError("the Windows tools aren't downloaded (run runshed setup)")
        out = self._wsb("start", "--config", config_xml(tools, self._memory_mb), "--raw", timeout=BOOT_SECONDS)
        found = _ID.search(out)
        if not found:
            raise RunshedError(f"wsb start didn't say which sandbox it started: {out.strip()[:200]}")
        handle = found.group(0)
        try:
            deadline = self._clock() + BOOT_SECONDS
            while self._exec(handle, "cmd.exe /c exit 0", 60) != 0:  # it works once the sandbox has signed in
                if self._clock() > deadline:
                    raise RunshedError(f"sandbox {handle} for {name} didn't answer within {BOOT_SECONDS} s")
                self._sleep(3)
        except BaseException:   # only boot knows the sandbox's ID, so nothing else could delete it
            try:
                self.destroy(handle)
            except RunshedError as e:
                log.error(f"{name}: its start failed; deleting its sandbox {handle}: {e}")
            raise
        return handle

    def _bootstrap(self) -> str:
        """The bootstrap's command, up to what's for a job or the checks. The public address is looked up now, as the
        bootstrap sets the network rules; when it can't be, no job runs (RunshedError)."""
        return (f"powershell.exe -NoProfile -ExecutionPolicy Bypass -File {SANDBOX_TOOLS}\\bootstrap.ps1 "
                f"-Dns {','.join(self._dns)} -Block {','.join(self._public())}")

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        if not _JIT.fullmatch(jit_config):
            raise RunshedError("the runner's JIT config has characters it shouldn't")
        command = f"{self._bootstrap()} -JitConfig {jit_config}"
        try:
            code = self._exec(handle, command, timeout, secret=jit_config)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"sandbox {handle}: the job ran over {timeout / 60:g} minutes") from e
        if code is None:
            raise RunshedError(f"sandbox {handle}: the bootstrap didn't start")
        return code

    def probe(self, handle: str, timeout: float, port: int, public: Sequence[str] = (),
              gateway: Sequence[str] = ()) -> list[Check]:
        """runshed test's checks in the sandbox, as a job's user behind a job's network rules (bootstrap.ps1
        -Probe). Not port: runshed's listener is on localhost only on Windows (_listener). Instead the bootstrap
        notes which of the host's ports answer before it sets the rules, and the checks try them after. public: the
        public address's ports that answered from this computer (address:port), which the checks try too. Not
        gateway: the sandbox's gateway is this computer, whose ports the checks try, and its rules block every
        private address beyond it."""
        try:
            command = f"{self._bootstrap()} -Probe"
        except RunshedError as e:
            return [(False, str(e))]
        if any(not _public.TARGET.fullmatch(target) for target in public):
            raise RunshedError(f"not address:port: {', '.join(public)}")
        if public:
            command += f" -PublicPorts {','.join(public)}"
        try:
            code = self._exec(handle, command, timeout)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"sandbox {handle}: the checks ran over {timeout / 60:g} minutes") from e
        if code is None or not PROBE_BASE <= code < 2 * PROBE_BASE:
            return [(False, f"the checks didn't run (bootstrap.ps1 -Probe exited {code})")]
        failed = code - PROBE_BASE
        found = [(not failed & bit, text) for bit, text in PROBE_CHECKS]
        if failed & UNTESTED:
            found.append((True, "the host answered on none of the ports tried, even before the network rules, so "
                                "the check of the host proves less"))
        return found

    def destroy(self, handle: str) -> None:
        self._runner.run(["wsb", "stop", "--id", handle], check=False, timeout=120)


# ---- setup ----

# The Windows feature each system's jobs need: Windows Sandbox for Windows jobs, and for Linux jobs the Windows
# Hypervisor Platform, which sbx's VMs run on
FEATURES = {System.WINDOWS: ("Containers-DisposableClientVM", "Windows Sandbox"),
            System.LINUX: ("HypervisorPlatform", "the Windows Hypervisor Platform")}


def is_admin(runner: Runner) -> bool:
    """Whether this process runs elevated."""
    out = runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::"
                            "GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"],
                           check=False, timeout=60).stdout.strip()
    return out == "True"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _wsb_answers(runner: Runner) -> bool:
    try:
        runner.run(["wsb", "list"], timeout=60)
        return True
    except (NotRunning, RunshedError):
        return False


def _is_on(runner: Runner, system: System) -> bool:
    """Whether the feature system's jobs need is on. Windows Sandbox: wsb answers, or the classic version is there
    (it's on, and setup says to update it). The others: Win32_OptionalFeature, which needs no administrator
    rights, says it's enabled (InstallState 1)."""
    if system is System.WINDOWS:
        return _wsb_answers(runner) or CLASSIC_SANDBOX.is_file()
    out = runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                      f"(Get-CimInstance Win32_OptionalFeature -Filter \"Name='{FEATURES[system][0]}'\")"
                      ".InstallState"], check=False, timeout=60).stdout.strip()
    return out == "1"


def features_off(runner: Runner, systems: Sequence[System], report: Report,
                 failed: Callable[[Sequence[System], RunshedError], None]) -> list[System]:
    """The systems among these whose Windows feature is off. Each is checked before any is turned on, so that
    turn_on asks once and there is one reboot. A system whose check fails (Windows didn't answer in time) goes to
    failed, which raises or goes on with the others."""
    needed = [s for s in FEATURES if s in systems]
    if not needed:
        return []
    report.section("Windows features")
    off = []
    for system in needed:
        try:
            on = _is_on(runner, system)
        except RunshedError as e:
            failed([system], e)
            continue
        if on:
            report.good(f"{_capital(FEATURES[system][1])} is on")
        else:
            off.append(system)
    return off


def turn_on(runner: Runner, systems: Sequence[System], report: Report, *, elevate: bool = False) -> None:
    """The Windows features these systems need turned on in one command, elevated: one permission prompt and one
    reboot. elevate: ask Windows for permission instead of saying what to run."""
    joined = " and ".join(FEATURES[s][1] for s in systems)
    names = _capital(joined)
    enable = (f"Enable-WindowsOptionalFeature -Online -FeatureName {','.join(FEATURES[s][0] for s in systems)} "
              "-All -NoRestart | Out-Null")
    if is_admin(runner):
        runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", enable], timeout=900)
    elif elevate:
        report.say(f"turning on {joined}: Windows asks for your permission")
        done = runner.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "$p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
             f"-ArgumentList '-NoProfile','-NonInteractive','-Command','{enable}'; exit $p.ExitCode"],
            check=False, timeout=900)
        if not done.ok:
            wasnt = "wasn't" if len(systems) == 1 else "weren't"
            raise RunshedError(f"{names} {wasnt} turned on (was the prompt declined?): "
                               f"{(done.stderr or done.stdout).strip()[:300]}")
    else:
        one = len(systems) == 1
        raise RunshedError(f"{names} {'is' if one else 'are'} off. Turning {'it' if one else 'them'} on needs an "
                           "elevated terminal (Run as administrator): run runshed setup there, then reboot")
    report.warn(f"{names} turned on: reboot, then run this again (it needn't be elevated)")


def setup(runner: Runner, http: Http, data_dir: Path, windows: WindowsSettings, report: Report) -> bool:
    """The tools for the sandboxes downloaded, once Windows Sandbox is on (features_off and turn_on) and is the
    version with the wsb command. Returns False: no reboot is needed."""
    if not _wsb_answers(runner):
        if CLASSIC_SANDBOX.is_file():
            raise RunshedError("Windows Sandbox is on, but not the version with the wsb command. Open Windows "
                                 "Sandbox once from the Start menu: it updates itself from the Microsoft Store "
                                 "(a minute or two). Close it, then run runshed setup again")
        raise RunshedError("Windows Sandbox is off: run runshed setup, then reboot")
    report.section("Tools for the sandboxes")
    _tools.prepare(http, data_dir, windows, report)
    return False
