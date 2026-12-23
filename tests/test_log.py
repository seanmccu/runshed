"""The log of a run: its file, the trace, and what never gets into either."""

from __future__ import annotations

import io
import logging
import os
import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import FakeRunner, github_http

from runshed import _log, cli
from runshed._app import Runshed
from runshed._errors import NotRunning, RunshedError
from runshed._http import UrllibHttp
from runshed._runner import SubprocessRunner
from runshed._settings import DEBUG_ENV_VAR, Settings

SECRET = "made-up-5ecret"


def run(home: Path, *argv: str) -> tuple[int, str, str]:
    """A command with fakes: its exit code, and what it printed on standard output and standard error."""
    out, err = io.StringIO(), io.StringIO()

    def factory(settings: Settings, home: Path) -> Runshed:
        return Runshed(settings, FakeRunner(), github_http(), home, platform="win32", sleep=lambda _: None)

    code = cli.main(["--home", str(home), *argv], factory, out, err)
    return code, out.getvalue(), err.getvalue()


def logs(home: Path, command: str = "*") -> list[Path]:
    return sorted(_log.folder(home).glob(f"[0-9]*-{command}-*.log"))


def doing(monkeypatch: pytest.MonkeyPatch, work: Callable[[], object]) -> None:
    """runshed stop does work instead."""
    monkeypatch.setattr(Runshed, "stop", lambda self, report: work())


def test_a_run_that_passes_leaves_a_log_of_what_it_did(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doing(monkeypatch, lambda: SubprocessRunner().run(["git", "--version"]))
    code, out, err = run(tmp_path, "stop")
    assert code == 0 and out == "" and "the log is" not in err   # only a run that failed names it
    (path,) = logs(tmp_path, "stop")
    first, settings, program, last = path.read_text(encoding="utf-8").splitlines()
    assert f" INFO runshed {cli._version()}, Python 3." in first and first.endswith(" stop")
    assert " INFO runshed: settings: " in settings   # each printed line too
    assert " DEBUG ran git --version: exit 0 after " in program and last.endswith(" INFO exit 0")
    assert logging.getLogger("runshed").handlers == []   # closed


def test_a_run_that_fails_says_where_its_log_is(tmp_path: Path) -> None:
    code, _, err = run(tmp_path, "start")
    (path,) = logs(tmp_path)
    assert code == 1 and err.splitlines()[-1] == f"runshed: the log is {path}"
    assert "INFO runshed: error: no GitHub App" in path.read_text(encoding="utf-8")
    # A report with a FAIL line fails the command too
    code, out, err = run(tmp_path, "--quiet", "repo", "check", "me/one", "--path", str(tmp_path))
    assert code == 1 and err.splitlines()[-1] == f"runshed: the log is {logs(tmp_path, 'repo')[0]}"


def test_an_error_nobody_expected_leaves_its_traceback_in_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                                  ) -> None:
    doing(monkeypatch, lambda: {}["gone"])
    code, _, err = run(tmp_path, "stop")
    text = logs(tmp_path)[0].read_text(encoding="utf-8")
    assert code == 1 and "runshed: error: KeyError: 'gone'\n" in err and "Traceback" not in err
    assert "Traceback (most recent call last)" in text and "KeyError: 'gone'" in text


def test_a_command_works_without_a_log_when_it_cant_be_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                               ) -> None:
    _log.folder(tmp_path).write_text("a file, not a folder", encoding="utf-8")
    code, out, err = run(tmp_path, "stop")
    assert code == 0 and "ok not running" in out and err.startswith("runshed: warning: can't write a log to ")
    doing(monkeypatch, lambda: {}["gone"])
    code, _, err = run(tmp_path, "stop")   # nowhere else for the traceback
    assert code == 1 and "Traceback (most recent call last)" in err and "the log is" not in err


def test_only_the_newest_logs_of_each_command_are_kept(tmp_path: Path) -> None:
    folder = _log.folder(tmp_path)
    folder.mkdir()
    others = [folder / name for name in ("serve.log", "serve.log.1", "launchd.log", "20260101-000000-setup-1.log")]
    old = [folder / f"20260101-0000{i:02}-status-{i}.log" for i in range(15)]
    for age, path in enumerate(reversed(others + old)):
        path.write_text("x", encoding="utf-8")
        os.utime(path, (1_000_000 - age, 1_000_000 - age))
    run(tmp_path, "status")
    kept = logs(tmp_path, "status")
    assert len(kept) == _log.KEEP and kept[:-1] == old[-(_log.KEEP - 1):]
    assert all(path.exists() for path in others)


def test_the_trace_is_the_logs_lines_on_standard_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doing(monkeypatch, lambda: SubprocessRunner().run(["git", "--version"]))
    by_switch = run(tmp_path, "--verbose", "stop")
    monkeypatch.setenv(DEBUG_ENV_VAR, "1")
    by_variable = run(tmp_path, "stop")
    for code, out, err in (by_switch, by_variable):
        assert code == 0 and out == "" and " DEBUG ran git --version: exit 0 after " in err
        assert err.count("settings: ") == 1   # printed, so not in the trace again
    monkeypatch.setenv(DEBUG_ENV_VAR, "0")
    assert " DEBUG " not in run(tmp_path, "stop")[2]
    code, out, err = run(tmp_path, "--verbose", "status", "--json")
    assert code == 0 and out.startswith("{") and out.endswith("}\n") and " INFO exit 0" in err


def test_the_service_goes_on_in_a_file_of_its_own(tmp_path: Path) -> None:
    out, trace = io.StringIO(), io.StringIO()
    log = logging.getLogger("runshed._fleet")
    run_log = _log.RunLog(tmp_path, "serve")
    log.debug("before")
    run_log.to_service(out)
    log.info("serving")
    log.debug("a request")
    print("runshed: error: broken", file=_log.Printed(trace))   # type: ignore[call-overload]
    run_log.close()
    service = _log.service_file(tmp_path).read_text(encoding="utf-8")
    assert run_log.path == _log.service_file(tmp_path) and out.getvalue().endswith(" INFO serving\n")
    assert "before" not in service and "a request" not in service and " INFO serving\n" in service
    assert "runshed: error: broken" in service and trace.getvalue() == "runshed: error: broken\n"
    text = logs(tmp_path, "serve")[0].read_text(encoding="utf-8")
    assert " DEBUG before\n" in text and text.endswith(f"the log goes on in {run_log.path}\n")


def test_the_services_file_has_the_debug_lines_when_they_are_asked_for(tmp_path: Path) -> None:
    out, trace = io.StringIO(), io.StringIO()
    run_log = _log.RunLog(tmp_path, "serve", debug=True, trace=trace)
    run_log.to_service(out)
    logging.getLogger("runshed._http").debug("a request")
    run_log.close()
    assert " DEBUG a request\n" in _log.service_file(tmp_path).read_text(encoding="utf-8")
    assert " DEBUG a request\n" in out.getvalue() and "a request" not in trace.getvalue()   # once on a terminal


def test_a_service_without_a_console_leaves_what_it_prints_in_the_log(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    # pythonw has no standard output or error: before, a service whose settings were wrong ended without a trace
    monkeypatch.setattr("sys.stdout", None)
    monkeypatch.setattr("sys.stderr", None)
    (tmp_path / "config.toml").write_text("[linux]\nmxa = 1\n", encoding="utf-8")
    assert cli.main(["--home", str(tmp_path), "--verbose", "serve"]) == 1
    text = logs(tmp_path, "serve")[0].read_text(encoding="utf-8")
    assert "runshed: error: " in text and "sets linux.mxa" in text


def test_no_secret_reaches_the_log_or_the_trace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A made-up secret through every way runshed hands one on: a program's input, environment and arguments, a
    request's URL, headers and body, and a secrets file. With all of them failing, for their errors too."""
    def work() -> None:
        runner, http = SubprocessRunner(), UrllibHttp()
        runner.run(["git", "--version", f"--key={SECRET}"], input=SECRET, env={"RUNSHED_X": SECRET}, check=False,
                   secret=SECRET)
        with socket.socket() as s:   # a port nothing listens on
            s.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{s.getsockname()[1]}/{SECRET}?key={SECRET}"
            try:
                http.request("POST", url, json={"key": SECRET}, headers={"Authorization": SECRET}, timeout=5,
                             secret=SECRET)
            except NotRunning as e:
                raise ValueError("nobody expected this") from e
    doing(monkeypatch, work)
    code, out, err = run(tmp_path, "--verbose", "stop")
    text = logs(tmp_path, "stop")[0].read_text(encoding="utf-8")
    assert code == 1 and "ran git --version '--key=***'" in text and "/***: no answer" in text and "Traceback" in text
    assert SECRET not in text + out + err
    key = tmp_path / "key.pem"
    begin, end = (f"-----{edge} PRIVATE KEY-----" for edge in ("BEGIN", "END"))   # in pieces, for the secret scan
    key.write_text(f"{begin}\n{SECRET}\n{end}\n", encoding="utf-8")
    code, out, err = run(tmp_path, "--verbose", "app", "--app-id", "5", "--key", str(key))
    assert code == 1 and SECRET not in logs(tmp_path, "app")[0].read_text(encoding="utf-8") + out + err


def test_an_error_on_purpose_leaves_no_traceback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise RunshedError("do this instead")
    doing(monkeypatch, refuse)
    assert run(tmp_path, "stop")[0] == 1
    assert "Traceback" not in logs(tmp_path)[0].read_text(encoding="utf-8")
