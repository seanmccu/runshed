from __future__ import annotations

import base64
import io
from pathlib import Path

import pytest
from fakes import FakeRunner, done

from runshed import _service
from runshed._errors import CommandFailed, RunshedError


def script(call: tuple[str, ...]) -> str:
    return base64.b64decode(call[-1]).decode("utf-16-le")


def test_state_round_trip(tmp_path: Path) -> None:
    assert _service.read_state(tmp_path) is None
    _service.write_state(tmp_path, {"running": True})
    assert _service.read_state(tmp_path) == {"running": True}
    _service.state_file(tmp_path).write_text("[1]", encoding="utf-8")
    assert _service.read_state(tmp_path) is None


def test_only_one_serve_at_a_time(tmp_path: Path) -> None:
    first = _service.SingleInstance(tmp_path)
    with pytest.raises(RunshedError, match="already running"):
        _service.SingleInstance(tmp_path)
    first.release()
    _service.SingleInstance(tmp_path).release()


def test_the_log_goes_to_the_data_folder(tmp_path: Path) -> None:
    log = _service.logger(tmp_path)
    log.info("hello")
    for handler in log.handlers:
        handler.flush()
    assert "hello" in _service.log_file(tmp_path).read_text(encoding="utf-8")
    for handler in list(log.handlers):
        handler.close()
        log.removeHandler(handler)


def test_the_log_goes_to_standard_output_too_when_there_is_one(tmp_path: Path) -> None:
    out = io.StringIO()
    log = _service.logger(tmp_path, out)
    log.info("hello")
    assert out.getvalue().endswith(" INFO hello\n")
    log = _service.logger(tmp_path)   # a later serve under pythonw, with no standard output: the file only
    log.info("again")
    for handler in log.handlers:
        handler.flush()
    assert "again" not in out.getvalue()
    assert "hello" in (text := _service.log_file(tmp_path).read_text(encoding="utf-8")) and "again" in text
    for handler in list(log.handlers):
        handler.close()
        log.removeHandler(handler)


def test_serve_command_uses_pythonw_when_there_is_one(tmp_path: Path) -> None:
    python = tmp_path / "python.exe"
    home = Path("C:/Users/me/.runshed")
    assert _service.serve_command(None, home, str(python)) == [str(python), "-m", "runshed", "--home", str(home),
                                                                "serve"]
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    assert _service.serve_command(Path("C:/my config.toml"), home, str(python)) == [
        str(tmp_path / "pythonw.exe"), "-m", "runshed", "--home", str(home), "--config",
        str(Path("C:/my config.toml")), "serve"]


def test_the_task_runs_serve_at_sign_in() -> None:
    runner = FakeRunner()
    task = _service.WindowsTask(runner)
    task.install([r"C:\it's\pythonw.exe", "-m", "runshed", "--settings", r"C:\my settings", "serve"])
    text = script(runner.calls[0])
    assert r"-Execute 'C:\it''s\pythonw.exe'" in text
    assert r"""-Argument '-m runshed --settings "C:\my settings" serve'""" in text
    assert "-AtLogOn" in text and "-TaskName 'runshed'" in text and "ExecutionTimeLimit ([TimeSpan]::Zero)" in text


def test_task_state_start_end_remove() -> None:
    runner = FakeRunner().on(["powershell.exe"], done("Running\n"))
    task = _service.WindowsTask(runner)
    assert task.state() == "Running"
    task.start()
    task.end()
    task.remove()
    assert [script(c).split(" ")[0] for c in runner.calls[1:]] == ["Start-ScheduledTask", "Stop-ScheduledTask",
                                                                   "Unregister-ScheduledTask"]
    gone = FakeRunner().on(["powershell.exe"], CommandFailed(["powershell.exe"], 1, "not found"))
    assert _service.WindowsTask(gone).state() is None


def agent(tmp_path: Path, runner: FakeRunner) -> _service.LaunchAgent:
    service = _service.service_for("darwin", runner, tmp_path / "data", tmp_path, 501)
    assert isinstance(service, _service.LaunchAgent)
    return service


def test_which_service() -> None:
    assert isinstance(_service.service_for("win32", FakeRunner(), Path("d")), _service.WindowsTask)
    assert isinstance(_service.service_for("linux", FakeRunner(), Path("d"), Path("h"), path="/usr/bin"),
                      _service.SystemdUser)
    assert _service.service_for("freebsd14", FakeRunner(), Path("d")) is None


def test_linux_without_systemd_has_no_service(systemd_marker: Path) -> None:
    assert _service.systemd_running()
    assert _service.service_for("linux", FakeRunner(), Path("d"), Path("h"), path="/usr/bin", systemd=False) is None
    systemd_marker.rmdir()   # a container
    assert not _service.systemd_running()
    assert _service.service_for("linux", FakeRunner(), Path("d"), Path("h"), path="/usr/bin") is None


def test_the_launch_agent_runs_serve_in_the_sign_in_session(tmp_path: Path) -> None:
    import plistlib
    service = agent(tmp_path, FakeRunner())
    service.install(["/tools/python", "-m", "runshed", "--settings", "/my settings", "serve"])
    data = plistlib.loads(service.plist.read_bytes())
    assert service.plist == tmp_path / "Library" / "LaunchAgents" / "runshed.plist"
    assert data["Label"] == "runshed" and data["RunAtLoad"] is True
    assert data["ProgramArguments"] == ["/tools/python", "-m", "runshed", "--settings", "/my settings", "serve"]
    assert data["KeepAlive"] == {"SuccessfulExit": False} and data["LimitLoadToSessionType"] == "Aqua"
    assert data["StandardErrorPath"] == str(tmp_path / "data" / "logs" / "launchd.log")
    assert data["StandardOutPath"] == "/dev/null"   # the log: serve writes it to its file too
    assert service.kind == "LaunchAgent"


def test_the_launch_agent_starts_only_what_isnt_running(tmp_path: Path) -> None:
    gone = FakeRunner().on(["launchctl", "print"], done("", 113, "Could not find service"))
    service = agent(tmp_path, gone)
    assert service.state() is None
    service.start()
    assert gone.calls[-1] == ("launchctl", "bootstrap", "gui/501", str(service.plist))
    stopped = FakeRunner().on(["launchctl", "print"], done("gui/501/runshed = {\n\tstate = not running\n"))
    service = agent(tmp_path, stopped)
    assert service.state() == "not running"
    service.start()  # loaded again, so a new plist takes effect
    assert stopped.calls[-2:] == [("launchctl", "bootout", "gui/501/runshed"),
                                  ("launchctl", "bootstrap", "gui/501", str(service.plist))]
    running = FakeRunner().on(["launchctl", "print"], done("\tstate = running\n"))
    agent(tmp_path, running).start()
    assert running.calls == [("launchctl", "print", "gui/501/runshed")]


def test_the_launch_agent_ends_and_goes(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = agent(tmp_path, runner)
    service.install(["python"])
    service.remove()
    assert runner.calls == [("launchctl", "bootout", "gui/501/runshed")] and not service.plist.exists()


def systemd(tmp_path: Path, runner: FakeRunner) -> _service.SystemdUser:
    service = _service.service_for("linux", runner, tmp_path / "data", tmp_path, path="/home/me/.local/bin:/usr/bin")
    assert isinstance(service, _service.SystemdUser)
    return service


def test_the_systemd_service_runs_serve_from_boot(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = systemd(tmp_path, runner)
    service.install(["/home/me/.local/share/uv/tools/runshed/bin/python", "-m", "runshed", "--home",
                     "/home/me/my 100% runshed", "serve"])
    unit = (tmp_path / ".config" / "systemd" / "user" / "runshed.service").read_text(encoding="utf-8")
    assert ('ExecStart="/home/me/.local/share/uv/tools/runshed/bin/python" "-m" "runshed" "--home" '
            '"/home/me/my 100%% runshed" "serve"') in unit
    assert 'Environment="PATH=/home/me/.local/bin:/usr/bin"' in unit
    for line in ("Restart=on-failure", "TimeoutStopSec=180", "KillMode=process", "StandardOutput=null",
                 "WantedBy=default.target"):
        assert line in unit.splitlines()
    assert runner.calls == [("systemctl", "--user", "daemon-reload"),
                            ("systemctl", "--user", "enable", "runshed.service")]
    assert _service._systemd_word('a"b\\c$d') == '"a\\"b\\\\c$$d"'
    assert service.when == "at boot"


def test_the_systemd_service_state_start_end_remove(tmp_path: Path) -> None:
    runner = FakeRunner().on(["systemctl", "--user", "show"], done("LoadState=not-found\nActiveState=inactive\n"))
    service = systemd(tmp_path, runner)
    assert service.state() is None
    runner.on(["systemctl", "--user", "show"], done("LoadState=loaded\nActiveState=active\n"))
    assert service.state() == "active"
    runner.on(["systemctl", "--user", "show"], done("", 1, "Failed to connect to bus"))
    assert service.state() is None
    runner.calls.clear()
    service.unit.parent.mkdir(parents=True)
    service.unit.write_text("x", encoding="utf-8")
    service.start()
    service.end()
    service.remove()
    assert runner.calls == [("systemctl", "--user", "start", "runshed.service"),
                            ("systemctl", "--user", "stop", "runshed.service"),
                            ("systemctl", "--user", "disable", "--now", "runshed.service"),
                            ("systemctl", "--user", "daemon-reload")]
    assert not service.unit.exists()
