from __future__ import annotations

import io
import json
import os
import time
import tomllib
from pathlib import Path

import pytest
from fakes import FakeHttp, FakeRunner, done, github_http, missing, reply

from runshed import _config, _service, _windows, cli
from runshed._app import Runshed
from runshed._errors import RunshedError, SettingsError
from runshed._report import Level, Report
from runshed._settings import DEFAULTS, Settings


@pytest.fixture(autouse=True)
def settings_for_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app below runs as on Windows (platform="win32"), so its settings must be Windows' too, whatever runs the
    tests: on Linux they would serve no system."""
    real = cli.load_settings
    monkeypatch.setattr(cli, "load_settings", lambda config, home: real(config, home, platform="win32"))


def run(tmp_path: Path, *argv: str, runner: FakeRunner | None = None, http: FakeHttp | None = None
        ) -> tuple[int, str, str]:
    home = tmp_path / "data"
    home.mkdir(exist_ok=True)
    (home / "config.toml").write_text('[github]\nrepos = ["me/one"]\n', encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()

    def factory(settings: Settings, home: Path) -> Runshed:
        return Runshed(settings, runner or FakeRunner(), http or github_http(), home,
                         platform="win32", sleep=lambda _: None)

    code = cli.main(["--home", str(home), *argv], factory, out, err)
    return code, out.getvalue(), err.getvalue()


def test_help_lists_the_commands_but_not_pin(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    for command in ("init", "setup", "app", "start", "stop", "restart", "status", "test", "repo", "config", "serve"):
        assert f"    {command}" in text
    assert "    pin" not in text


def test_config(tmp_path: Path) -> None:
    code, out, err = run(tmp_path, "config")
    assert code == 0 and err.startswith(
        f"runshed: settings: {(tmp_path / 'data' / 'config.toml').resolve()} on top of ") and "settings:" not in out
    assert '[github]\nrepos = ["me/one"]' in out and "[windows.git]\nversion = " in out
    code, out, err = run(tmp_path, "config", "--json")
    data = json.loads(out)   # one object, and nothing else
    assert err == "" and data["github"]["repos"] == ["me/one"] and data["files"]["config"].endswith("config.toml")
    assert data["files"]["defaults"].endswith(str(Path("defaults") / "config.toml"))
    # The same names as config.toml: each key the defaults set is there, and nothing else
    defaults = _config.flatten(tomllib.loads(DEFAULTS.read_text(encoding="utf-8")))
    shown = _config.flatten({k: v for k, v in data.items() if k != "files"})
    assert set(shown) == set(defaults)
    # A setting with no default is there once it's set
    other = tmp_path / "other.toml"
    other.write_text("[linux]\noverflow_after = 8\n", encoding="utf-8")
    assert "[linux]\nmax = 2\nfallback = false\noverflow_after = 8\n" in run(tmp_path, "--config", str(other),
                                                                             "config")[1]
    assert json.loads(run(tmp_path, "--config", str(other), "config", "--json")[1])["linux"]["overflow_after"] == 8


def test_a_named_config_that_isnt_there_fails(tmp_path: Path) -> None:
    code, _, err = run(tmp_path, "--config", str(tmp_path / "nope.toml"), "config")
    assert code == 1 and "does not exist" in err


def test_status(tmp_path: Path) -> None:
    _service.write_state(tmp_path / "data", {"running": False, "slots": [{"name": "vm1", "phase": "busy",
                                                                          "repo": "me/one"}],
                                             "ready": {"windows": None}})
    code, out, _ = run(tmp_path, "status")
    assert code == 0 and "not running" in out and "vm1: busy for me/one" in out and "windows       ready" in out
    assert "fallback      while this computer is off, windows, linux jobs wait for it (fallback = false)" in out
    assert "jobs of the private repos the App is installed on, narrowed to me/one ([github] repos)" in out
    code, out, err = run(tmp_path, "status", "--json")
    data = json.loads(out)   # one object, and nothing else
    assert err == ""
    assert data["slots"][0]["name"] == "vm1"
    # Data, not sentences: the text output says these in words
    assert data["fallback"] == {"windows": False, "linux": False} and data["repos_filter"] == ["me/one"]
    assert data["systems"] == ["windows", "linux"] and data["stale_seconds"] == 180 and data["phase"] is None
    _service.write_state(tmp_path / "data", {"running": True, "phase": "starting", "updated": time.time()})
    code, out, _ = run(tmp_path, "status")
    assert "service       running, starting: its first pass over the repos (" in out


def test_status_in_a_container_says_there_is_no_service() -> None:
    out = io.StringIO()
    cli._print_status({"running": True, "phase": "serving", "service": None, "task": None,
                       "heartbeat_seconds_ago": 5, "stale_seconds": 180, "systems": ["linux"], "repos_filter": [],
                       "repos": ["me/one"], "fallback": {"linux": True}, "ready": {"linux": None}, "slots": [],
                       "log": "/home/runner/.runshed/logs/serve.log"}, out)
    assert out.getvalue().startswith("service       running (no service here: runshed serve in the foreground)\n")


def test_the_error_that_ends_a_run_goes_to_standard_error_in_one_form(tmp_path: Path) -> None:
    code, out, err = run(tmp_path, "--quiet", "start")
    assert code == 1 and out == "" and err.startswith("runshed: error: no GitHub App")
    # Several problems: each has the form
    wrong = tmp_path / "wrong.toml"
    wrong.write_text("[linux]\nmxa = 1\nmin = 2\n", encoding="utf-8")
    code, out, err = run(tmp_path, "--config", str(wrong), "config")
    *problems, where = err.splitlines()
    assert code == 1 and out == "" and len(problems) == 2 and where.startswith("runshed: the log is ")
    assert all(line.startswith("runshed: error: ") for line in problems)


def test_ctrl_c_is_a_note_and_exits_with_130(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(self: Runshed) -> None:
        raise KeyboardInterrupt
    monkeypatch.setattr(Runshed, "status", interrupted)
    code, out, err = run(tmp_path, "status")
    assert code == 130 and out == "" and err.endswith("\nrunshed: stopped\n")


def test_github_with_an_app_you_have(tmp_path: Path, pem: str) -> None:
    key = tmp_path / "k.pem"
    key.write_text(pem, encoding="utf-8")
    code, out, _ = run(tmp_path, "app", "--app-id", "5", "--key", str(key))
    assert code == 0 and "stored App runshed of me (ID 5)" in out
    code, _, err = run(tmp_path, "app", "--app-id", "5")
    assert code == 1 and "both --app-id and --key" in err
    code, _, err = run(tmp_path, "app", "--app-id", "5", "--key", str(key), "--org", "acme")
    assert code == 1 and "--org is for creating an App" in err
    code, _, err = run(tmp_path, "app", "--org", "not an org")
    assert code == 1 and "not an organization's name" in err


def test_app_remove(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    app = _github.store(tmp_path / "data", 5, pem)
    code, _, err = run(tmp_path, "app", "--remove", "6")
    assert code == 1 and "runshed: error: App runshed of me (ID 5)\n" in err
    for extra in (["--key", "k.pem"], ["--name", "x"], ["--org", "acme"]):
        code, _, err = run(tmp_path, "app", "--remove", "5", *extra)
        assert code == 1 and "--remove takes only the App's ID" in err
    assert _github.stored(tmp_path / "data") == [app]
    code, out, _ = run(tmp_path, "app", "--remove", "5")
    assert code == 0 and "    ok removed App runshed of me (ID 5) and its key" in out
    assert _github.stored(tmp_path / "data") == []


def test_a_key_github_refuses_is_not_stored(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    key = tmp_path / "k.pem"
    key.write_text(pem, encoding="utf-8")
    refused = github_http().on("GET", r"/app$", reply(401, {"message": "A JSON web token could not be decoded"}))
    code, _, err = run(tmp_path, "app", "--app-id", "5", "--key", str(key), http=refused)
    assert code == 1 and "HTTP 401" in err
    assert "runshed: error: The key was not stored: check that 5 is the App's ID" in err
    assert _github.stored(tmp_path / "data") == []
    # Nor does it replace the key that works
    working = _github.store(tmp_path / "data", 5, pem)
    other = pem.replace("\n", "\n\n", 1)   # the same key, written differently: told apart below
    key.write_text(other, encoding="utf-8")
    assert run(tmp_path, "app", "--app-id", "5", "--key", str(key), http=refused)[0] == 1
    assert working.key_file.read_text(encoding="utf-8") == pem
    code, _, err = run(tmp_path, "app", "--app-id", "5", "--key", str(tmp_path / "nope.pem"))
    assert code == 1 and "runshed: error: the key" in err and "can't be read" in err


@pytest.mark.parametrize(("argv", "problem"), [
    (["init", "--join", "--port", "8765"], "not allowed with argument --join"),
    (["app", "--app-id", "5", "--key", "k.pem", "--port", "8765"], "not allowed with argument --app-id"),
    (["app", "--remove", "5", "--app-id", "5"], "not allowed with argument --remove"),
    (["app", "--port", "0"], "'0' is not a port"),
    (["init", "--port", "65536"], "'65536' is not a port"),
    (["init", "--port", "web"], "'web' is not a port")])
def test_switches_that_dont_go_together(argv: list[str], problem: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2 and problem in capsys.readouterr().err


@pytest.mark.parametrize(("environ", "platform", "expected"), [
    ({}, "win32", True), ({}, "darwin", True), ({}, "linux", False),
    ({"DISPLAY": ":0"}, "linux", True), ({"WAYLAND_DISPLAY": "wayland-0"}, "linux", True),
    ({"DISPLAY": "localhost:10.0", "SSH_CONNECTION": "a 1 b 22"}, "linux", False),
    ({"SSH_CONNECTION": "a 1 b 22"}, "win32", False), ({"SSH_TTY": "/dev/ttys001"}, "darwin", False)])
def test_whether_there_is_a_browser(environ: dict[str, str], platform: str, expected: bool) -> None:
    assert cli._has_browser(environ, platform) is expected


def test_setup_and_its_next_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_windows, "CLASSIC_SANDBOX", tmp_path / "no-such.exe")
    runner = FakeRunner().on(["wsb"], missing("wsb")).on(["powershell.exe"], done("True"))
    code, out, _ = run(tmp_path, "setup", runner=runner)
    assert code == 0 and "reboot" in out
    monkeypatch.setattr(Runshed, "setup", lambda self, report: False)   # nothing left that needs a reboot
    code, out, _ = run(tmp_path, "setup")
    assert code == 0 and out == "    Next: runshed app (once), then runshed start and runshed test\n"


def test_pin_refuses_an_installed_copy_of_the_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    http = FakeHttp().on("GET", r"releases", reply(200, []))
    code, _, err = run(tmp_path, "pin", "--dry-run", http=http)
    assert code == 1 and "has no release at least 14 days old" in err   # in this checkout it goes on, to GitHub
    http.requests.clear()
    monkeypatch.setattr(cli, "DEFAULTS", tmp_path / "site-packages" / "runshed" / "defaults" / "config.toml")
    code, _, err = run(tmp_path, "pin", "--dry-run", http=http)
    assert code == 1 and "Run it in a checkout: uv run runshed pin" in err and http.requests == []


def test_pin_target_is_the_defaults_of_a_checkout(tmp_path: Path) -> None:
    defaults = tmp_path / "src" / "runshed" / "defaults" / "config.toml"
    for installed in (defaults, Path("config.toml")):   # no pyproject.toml above it, and no folder to look in
        with pytest.raises(SettingsError, match="this runshed is installed"):
            _config.pin_target(installed, "runshed")
    (tmp_path / "pyproject.toml").touch()
    assert _config.pin_target(defaults, "runshed") == defaults


def test_quiet_prints_only_problems(tmp_path: Path) -> None:
    code, out, err = run(tmp_path, "stop")
    assert code == 0 and out == "==> Service\n    ok not running\n" and err.startswith("runshed: settings: ")
    assert run(tmp_path, "--quiet", "stop") == (0, "", "")


def test_a_report_knows_its_warnings_and_failures() -> None:
    report = Report()
    report.good("fine")
    report.warn("worth knowing")
    assert report.ok and [line.text for line in report.warnings] == ["worth knowing"]
    report.bad("broken")
    assert not report.ok and [line.text for line in report.failures] == ["broken"]


def test_repo_check_takes_owner_name_and_a_clone(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    _github.store(tmp_path / "data", 5, pem)
    runner = FakeRunner().on(["git"], done("origin\thttps://github.com/me/one.git (fetch)\n"))
    code, out, _ = run(tmp_path, "repo", "check", "me/one", "--path", str(tmp_path), runner=runner)
    assert code == 1 and "no workflow jobs in" in out   # a clone, but no workflows in it
    assert "ok me/one: private, and served here" in out


def test_repo_check_refuses_a_name_that_isnt_owner_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(tmp_path, "repo", "check", "not-a-repo")
    assert stopped.value.code == 2 and "'not-a-repo' is not owner/name" in capsys.readouterr().err


def test_repo_add_prints_the_changes_after_the_check(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    _github.store(tmp_path / "data", 5, pem)
    flows = tmp_path / ".github" / "workflows"
    flows.mkdir(parents=True)
    (flows / "ci.yml").write_text("jobs:\n  test:\n    runs-on: windows-latest\n", encoding="utf-8")
    runner = FakeRunner().on(["git", "-C"], done("origin\thttps://github.com/me/one.git (fetch)\n"))
    runner.on(["git", "ls-remote"], done("abc\trefs/heads/main\n"))
    code, out, _ = run(tmp_path, "repo", "add", "me/one", "--path", str(tmp_path), runner=runner)
    assert code == 0 and out.index("==> Workflows") < out.index("Leave alone any job")
    assert out.endswith("    runs-on: [self-hosted, runshed-windows]\n")   # the fallback is off by default
    flows.joinpath("ci.yml").write_text("jobs:\n  t:\n    runs-on: [self-hosted, runshed-linux]\n", encoding="utf-8")
    code, out, _ = run(tmp_path, "repo", "add", "me/one", "--path", str(tmp_path), runner=runner)
    assert out.endswith("Nothing to change: no job is left on GitHub's runners.\n")


class InitApp:
    """Records the steps init takes."""

    def __init__(self, tmp_path: Path, *, reboot: bool = False, running: bool = False,
                 has_service: bool = True) -> None:
        self.data_dir = tmp_path
        self.steps: list[str] = []
        self._reboot = reboot
        self._running = running
        self.has_service = has_service

    def setup(self, report: Report, *, elevate: bool = False, keep_going: bool = False) -> bool:
        self.steps.append(f"setup elevate={elevate} keep_going={keep_going}")
        return self._reboot

    def github(self) -> object:
        from runshed._github import AppInfo
        apps = [AppInfo(5, "runshed", "me", False, {})]
        return type("G", (), {"apps": lambda self: apps})()

    def running(self) -> bool:
        return self._running

    def start(self, report: Report, *, debug: bool = False) -> None:
        self.steps.append("start")

    def test(self, report: Report) -> None:
        self.steps.append("test")
        report.good("all good")


def test_init_stops_for_the_reboot_and_says_to_run_it_again(tmp_path: Path) -> None:
    app = InitApp(tmp_path, reboot=True)
    report = Report()
    assert cli._init(app, io.StringIO(), report) == 0   # type: ignore[arg-type]
    assert app.steps == ["setup elevate=True keep_going=True"]
    assert [line.text for line in report.lines] == ["Reboot, then run runshed init again: it picks up from here."]


def test_init_makes_the_app_starts_and_tests_then_says_what_next(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    app = InitApp(tmp_path)
    made: list[int | None] = []
    monkeypatch.setattr(cli, "_create_app", lambda a, args, out, report: made.append(args.port) or 0)
    out = io.StringIO()
    assert cli._init(app, out, Report(), port=8765) == 0   # type: ignore[arg-type]
    assert made == [8765] and app.steps == ["setup elevate=True keep_going=True", "start", "test"]
    assert "1. Install its owner's App on it:\n     me's: https://github.com/apps/runshed/installations/new" in (
        out.getvalue())
    assert "runshed app --org <organization>" in out.getvalue()
    assert "runshed repo add <owner/name>" in out.getvalue()


def test_init_run_again_skips_what_is_done(tmp_path: Path, pem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from runshed import _github
    _github.store(tmp_path, 5, pem)
    app = InitApp(tmp_path, running=True)
    monkeypatch.setattr(cli, "_create_app", lambda *_: pytest.fail("the App is there"))
    report = Report()
    assert cli._init(app, io.StringIO(), report) == 0   # type: ignore[arg-type]
    assert app.steps == ["setup elevate=True keep_going=True", "test"]
    assert "running (runshed restart after changing a setting)" in [line.text for line in report.lines]


def test_init_in_a_container_says_to_run_serve_instead_of_starting(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    _github.store(tmp_path, 5, pem)
    app = InitApp(tmp_path, has_service=False)
    report = Report()
    assert cli._init(app, io.StringIO(), report) == 0   # type: ignore[arg-type]
    assert app.steps == ["setup elevate=True keep_going=True", "test"]
    assert [line.text for line in report.lines if line.level is Level.WARN] == [
        "not running, and systemd doesn't run this computer (as in a container): start runshed serve, as the "
        "container's command"]


def join_app(tmp_path: Path, http: FakeHttp | None = None) -> Runshed:
    from conftest import make_settings
    return Runshed(make_settings(), FakeRunner(), http or github_http(), tmp_path / "home", platform="win32",
                   sleep=lambda _: None)


class Waiting:
    """A clock and a sleep for _join: the key lands in downloads on the first sleep."""

    def __init__(self, downloads: Path, pem: str | None) -> None:
        self.now = 1_000.0
        self.downloads = downloads
        self.pem = pem
        self.opened: list[str] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.pem is not None:
            key = self.downloads / "runshed.2026-12-13.private-key.pem"
            key.write_text(self.pem, encoding="utf-8")
            os.utime(key, (self.now, self.now))
            self.pem = None


def run_join(app: Runshed, downloads: Path, waiting: Waiting, answer: str) -> str:
    out = io.StringIO()
    cli._join(app, out, Report(cli.Printer(out, quiet=False)), ask=lambda _: answer, downloads=downloads,
              open_url=waiting.opened.append, clock=waiting.clock, sleep=waiting.sleep)
    return out.getvalue()


def test_join_stores_the_downloaded_key_checks_it_and_deletes_the_download(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    old = downloads / "old.private-key.pem"   # from before: not this one
    old.write_text(pem, encoding="utf-8")
    os.utime(old, (1.0, 1.0))
    waiting = Waiting(downloads, pem)
    app = join_app(tmp_path)
    out = run_join(app, downloads, waiting, " 5 ")
    assert waiting.opened == ["https://github.com/settings/apps"]
    assert [a.app_id for a in _github.stored(app.data_dir)] == [5]
    assert "ok stored this computer's key of App runshed of me (ID 5)" in out
    assert [p.name for p in downloads.iterdir()] == ["old.private-key.pem"]


def test_join_never_stores_a_key_that_isnt_the_apps(tmp_path: Path, pem: str) -> None:
    from runshed import _github
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    http = github_http().on("GET", r"/app$", reply(401, {"message": "A JSON web token could not be decoded"}))
    app = join_app(tmp_path, http)
    with pytest.raises(RunshedError, match="401"):
        run_join(app, downloads, Waiting(downloads, pem), "5")
    assert _github.stored(app.data_dir) == []
    assert len(list(downloads.glob("*.pem"))) == 1   # kept, to try again


def test_join_waits_for_the_key_then_says_what_else_to_do(tmp_path: Path) -> None:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    with pytest.raises(RunshedError, match="no .pem came to .* within 30 minutes: run runshed app --app-id"):
        run_join(join_app(tmp_path), downloads, Waiting(downloads, None), "5")


def test_join_wants_a_number_for_the_app_id(tmp_path: Path, pem: str) -> None:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    with pytest.raises(SettingsError, match="'runshed' isn't an App ID"):
        run_join(join_app(tmp_path), downloads, Waiting(downloads, pem), "runshed")


def test_init_join_joins_instead_of_making_an_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = InitApp(tmp_path)
    used: list[str] = []
    monkeypatch.setattr(cli, "_join", lambda a, out, report: used.append("join"))
    monkeypatch.setattr(cli, "_create_app", lambda *_: pytest.fail("joining makes no App"))
    out = io.StringIO()
    assert cli._init(app, out, Report(), join=True) == 0   # type: ignore[arg-type]
    assert used == ["join"] and "On another computer of yours: runshed init --join." in out.getvalue()


@pytest.mark.parametrize("switch", [False, True], ids=["RUNSHED_HOME", "--home"])
@pytest.mark.parametrize(("named", "expected"), [
    ("my-runshed", "here/my-runshed"), ("~/my-runshed", "user/my-runshed")])
def test_a_home_folder_reaches_the_service_as_a_full_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          named: str, expected: str, switch: bool) -> None:
    """The folder isn't there yet: the first command makes it."""
    (tmp_path / "here").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "user"))
    monkeypatch.delenv("RUNSHED_HOME", raising=False)
    if not switch:
        monkeypatch.setenv("RUNSHED_HOME", named)
    homes: list[Path] = []

    def factory(settings: Settings, home: Path) -> Runshed:
        homes.append(home)
        raise RunshedError("enough")
    cli.main([*(["--home", named] if switch else []), "start"], factory, io.StringIO(), io.StringIO())
    command = _service.serve_command(None, homes[0], "python")
    service = Path(command[command.index("--home") + 1])
    assert service.is_absolute() and service.resolve() == (tmp_path / expected).resolve()
    assert list((tmp_path / expected).rglob("*.log"))   # and the command's own log is in the same folder
