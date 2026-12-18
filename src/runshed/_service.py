"""The service: runshed serve, run in the background, plus its state file and log.

On Windows it is a scheduled task (runshed) that starts at your sign-in and runs serve with pythonw, so no window
shows. wsb needs a signed-in session, so jobs run while you are signed in. On a Mac it is a LaunchAgent (runshed,
in ~/Library/LaunchAgents) in your sign-in session, where Tart's VMs run. On Linux it is a systemd user service
(runshed.service, in ~/.config/systemd/user) that starts at boot, with lingering, so no one needs to be signed in.
On Linux without systemd, as in a container, there is none: serve runs in the foreground, as the container's command.
serve writes state.json in the home folder on every tick, which status reads; stop asks it to stop through a file,
so it can clear its heartbeat first. serve logs to its file and to standard output; the services drop the latter.
"""

from __future__ import annotations

import base64
import json
import logging
import logging.handlers
import os
import plistlib
import re
import sys
from pathlib import Path
from typing import IO, Any, Protocol, TextIO

from ._errors import CommandFailed, RunshedError
from ._runner import Runner

TASK = "runshed"
LABEL = "runshed"   # the LaunchAgent's
UNIT = "runshed.service"   # the systemd user service's
STATE = "state.json"
STOP = "stop-requested"
LOG = "serve.log"
SYSTEMD = Path("/run/systemd/system")   # there while systemd runs the computer (sd_booted); not in a container


def state_file(data_dir: Path) -> Path:
    return data_dir / STATE


def stop_file(data_dir: Path) -> Path:
    return data_dir / STOP


def log_file(data_dir: Path) -> Path:
    return data_dir / "logs" / LOG


def read_state(data_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(state_file(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(data_dir: Path, state: dict[str, Any]) -> None:
    path = state_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(STATE + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def logger(data_dir: Path, echo: TextIO | None = None) -> logging.Logger:
    """serve's log: logs/serve.log in the home folder, at most 4 files of 1 MB, and each line to echo too (standard
    output: docker logs, a terminal; None under pythonw, which has none)."""
    path = log_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("runshed")
    for old in list(log.handlers):  # an earlier serve's (tests)
        old.close()
        log.removeHandler(old)
    form = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")]
    if echo is not None:
        handlers.append(logging.StreamHandler(echo))
    for handler in handlers:
        handler.setFormatter(form)
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    return log


def systemd_running() -> bool:
    """Whether systemd runs this Linux computer, as its own sd_booted() checks: not in a container."""
    return SYSTEMD.is_dir()


class SingleInstance:
    """A lock on the home folder's serve.lock, held while serve runs; the system drops it when the process ends."""

    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._file: IO[bytes] = open(data_dir / "serve.lock", "a+b")  # noqa: SIM115 (held until release)
        try:
            if sys.platform == "win32":
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise RunshedError("runshed serve is already running on this computer") from None

    def release(self) -> None:
        self._file.close()


def serve_command(config: Path | None, home: Path, python: str = sys.executable) -> list[str]:
    """How the task starts serve: this Python's pythonw (no window), with the config.toml and home folder in use now
    (a scheduled task or a LaunchAgent doesn't get a terminal's environment, so not RUNSHED_CONFIG or _HOME)."""
    exe = Path(python)
    windowless = exe.with_name("pythonw.exe")
    args = [str(windowless if windowless.is_file() else exe), "-m", "runshed", "--home", str(home)]
    if config is not None:
        args += ["--config", str(config)]
    return args + ["serve"]


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _windows_args(args: list[str]) -> str:
    """Arguments as one Windows command line (each quoted when it has spaces)."""
    return " ".join(f'"{a}"' if " " in a or not a else a for a in args)


class Service(Protocol):
    """What runs serve in the background: at your sign-in, or on Linux at boot."""

    kind: str
    when: str   # when it starts, in words

    def install(self, command: list[str]) -> None:
        """Creates or updates it, without stopping a serve that runs."""
        ...

    def state(self) -> str | None:
        """Its state as the system says it, or None when there is none."""
        ...

    def start(self) -> None:
        ...

    def end(self) -> None:
        """Stops serve by force (serve stops itself when asked through the stop file)."""
        ...

    def remove(self) -> None:
        ...


def service_for(platform: str, runner: Runner, data_dir: Path, home: Path | None = None,
                uid: int | None = None, path: str | None = None, systemd: bool | None = None) -> Service | None:
    """The kind of service this system has: None where runshed has no service, as on Linux without systemd (a
    container), where serve runs in the foreground. path: the PATH the systemd service gets (the one runshed runs
    with now, so it finds sbx where you do). systemd: whether systemd runs this computer (default: systemd_running)."""
    if platform == "win32":
        return WindowsTask(runner)
    if platform == "darwin":
        if uid is None and sys.platform != "win32":  # os.getuid isn't there on Windows (tests run there too)
            uid = os.getuid()
        return LaunchAgent(runner, data_dir, home or Path.home(), uid or 0)
    if platform.startswith("linux"):
        if not (systemd_running() if systemd is None else systemd):
            return None
        return SystemdUser(runner, home or Path.home(), os.environ.get("PATH", "") if path is None else path)
    return None


class WindowsTask:
    """The scheduled task that runs serve at your sign-in."""

    kind = "scheduled task"
    when = "at your sign-in"

    def __init__(self, runner: Runner) -> None:
        self._runner = runner

    def _ps(self, script: str, check: bool = True) -> str:
        encoded = base64.b64encode(script.encode("utf-16-le")).decode()
        return self._runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                check=check, timeout=120).stdout.strip()

    def install(self, command: list[str]) -> None:
        """Creates or updates the task: at your sign-in, no time limit, restarted if it fails, one at a time."""
        exe, args = command[0], _windows_args(command[1:])
        self._ps(
            f"$action = New-ScheduledTaskAction -Execute {_quote(exe)} -Argument {_quote(args)}\n"
            "$trigger = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\\$env:USERNAME\"\n"
            "$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries "
            "-DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -RestartCount 3 "
            "-RestartInterval (New-TimeSpan -Minutes 1)\n"
            f"Register-ScheduledTask -TaskName {_quote(TASK)} -Action $action -Trigger $trigger -Settings $settings "
            "-Description 'runshed serve: single-use GitHub Actions runners (github.com/seanmccu/runshed)' "
            "-Force | Out-Null")

    def state(self) -> str | None:
        """Ready, Running, Disabled, ..., or None when there is no task."""
        try:
            return self._ps(f"(Get-ScheduledTask -TaskName {_quote(TASK)} -ErrorAction Stop).State.ToString()") or None
        except CommandFailed:
            return None

    def start(self) -> None:
        self._ps(f"Start-ScheduledTask -TaskName {_quote(TASK)}")

    def end(self) -> None:
        self._ps(f"Stop-ScheduledTask -TaskName {_quote(TASK)}", check=False)

    def remove(self) -> None:
        self._ps(f"Unregister-ScheduledTask -TaskName {_quote(TASK)} -Confirm:$false", check=False)


class LaunchAgent:
    """The LaunchAgent that runs serve in your sign-in session (Tart's VMs need one), from sign-in on. launchd starts
    it again after a crash (not after a clean stop), at most once a minute."""

    kind = "LaunchAgent"
    when = "at your sign-in"

    def __init__(self, runner: Runner, data_dir: Path, home: Path, uid: int) -> None:
        self._runner = runner
        self.plist = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self._output = log_file(data_dir).with_name("launchd.log")   # serve's errors, if it crashes
        self._domain = f"gui/{uid}"

    @property
    def _target(self) -> str:
        return f"{self._domain}/{LABEL}"

    def _launchctl(self, *args: str, check: bool = True) -> str:
        return self._runner.run(["launchctl", *args], check=check, timeout=180).stdout

    def install(self, command: list[str]) -> None:
        """Writes the agent's plist. A loaded agent picks it up at its next start (start, restart)."""
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        self._output.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "Label": LABEL,
            "ProgramArguments": command,
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},   # again after a crash, not after a clean stop
            "ThrottleInterval": 60,
            "ExitTimeOut": 180,                       # time to clear the heartbeat and delete the VMs
            "LimitLoadToSessionType": "Aqua",         # your sign-in session, where Tart's VMs run
            "StandardOutPath": "/dev/null",           # the log, which serve writes to its file too
            "StandardErrorPath": str(self._output),
        }
        tmp = self.plist.with_name(self.plist.name + ".tmp")
        tmp.write_bytes(plistlib.dumps(data))
        os.replace(tmp, self.plist)

    def state(self) -> str | None:
        """running, not running, ..., or None when the agent isn't loaded."""
        done = self._runner.run(["launchctl", "print", self._target], check=False, timeout=60)
        if not done.ok:
            return None
        found = re.search(r"^\s*state = (.+)$", done.stdout, re.MULTILINE)
        return found.group(1).strip() if found else "loaded"

    def start(self) -> None:
        """Loads the agent from its plist (which starts serve), or starts a loaded one that isn't running. A loaded
        agent that isn't running is loaded again, so a new plist takes effect."""
        state = self.state()
        if state == "running":
            return
        if state is not None:
            self._launchctl("bootout", self._target, check=False)
        self._launchctl("bootstrap", self._domain, str(self.plist))

    def end(self) -> None:
        """Unloads the agent: launchd stops serve (it clears its heartbeat and deletes its VMs first). It loads again
        at your next sign-in."""
        self._launchctl("bootout", self._target, check=False)

    def remove(self) -> None:
        self.end()
        self.plist.unlink(missing_ok=True)


def _systemd_word(text: str) -> str:
    """One word of a unit file's ExecStart=, quoted: no specifier (%) or variable ($) expands in it."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


class SystemdUser:
    """The systemd user service that runs serve from boot: with lingering on (setup turns it on), systemd starts your
    services at boot, without anyone signed in. systemd starts it again after a crash (not after a clean stop), at
    most once a minute."""

    kind = "systemd user service"
    when = "at boot"

    def __init__(self, runner: Runner, home: Path, path: str) -> None:
        self._runner = runner
        self.unit = home / ".config" / "systemd" / "user" / UNIT
        self._path = path

    def _systemctl(self, *args: str, check: bool = True) -> str:
        return self._runner.run(["systemctl", "--user", *args], check=check, timeout=240).stdout

    def install(self, command: list[str]) -> None:
        """Writes the unit and enables it, so it starts at boot. A running one picks it up at its next start."""
        path = self._path.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
        text = "\n".join([
            "[Unit]",
            "Description=runshed serve: single-use GitHub Actions runners (github.com/seanmccu/runshed)",
            "",
            "[Service]",
            "ExecStart=" + " ".join(_systemd_word(word) for word in command),
            f'Environment="PATH={path}"',
            "Restart=on-failure",        # again after a crash, not after a clean stop
            "RestartSec=60",
            "TimeoutStopSec=180",        # time to clear the heartbeat and delete the VMs
            # stop signals serve alone, which deletes its sandboxes itself. Not the rest of its processes: sbx's daemon,
            # when serve's first sbx command started it, runs here too, and your own sandboxes need it
            "KillMode=process",
            "StandardOutput=null",       # the log, which serve writes to its file too (errors still go to the journal)
            "",
            "[Install]",
            "WantedBy=default.target",   # your services, which lingering starts at boot
            ""])
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.unit.with_name(UNIT + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.unit)
        self._systemctl("daemon-reload")
        self._systemctl("enable", UNIT)

    def state(self) -> str | None:
        """active, inactive, failed, ..., or None when there is no such service."""
        done = self._runner.run(["systemctl", "--user", "show", UNIT, "--property=LoadState,ActiveState"],
                                check=False, timeout=60)
        found = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
        if not done.ok or found.get("LoadState") != "loaded":
            return None
        return found.get("ActiveState") or "loaded"

    def start(self) -> None:
        self._systemctl("start", UNIT)

    def end(self) -> None:
        """Stops serve (systemd sends it SIGTERM: it clears its heartbeat and deletes its VMs first). It starts
        again at the next boot."""
        self._systemctl("stop", UNIT, check=False)

    def remove(self) -> None:
        self._systemctl("disable", "--now", UNIT, check=False)
        self.unit.unlink(missing_ok=True)
        self._systemctl("daemon-reload", check=False)
