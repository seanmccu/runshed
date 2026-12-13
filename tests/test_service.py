from __future__ import annotations

import base64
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
    assert _service.service_for("linux", FakeRunner(), Path("d")) is None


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
