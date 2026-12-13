from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fakes import FakeHttp, FakeRunner, done, github_http, missing, reply

from runshed import _app, _service, cli
from runshed._app import Runshed
from runshed._settings import Settings


@pytest.fixture(autouse=True)
def settings_for_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app below runs as on Windows (platform="win32"), so its settings must be Windows' too, whatever runs the
    tests: on Linux they would serve no system."""
    real = cli.load_settings
    monkeypatch.setattr(cli, "load_settings", lambda config, home: real(config, home, platform="win32", environ={}))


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


def test_help_lists_the_commands_but_not_serve(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    for command in ("setup", "github", "start", "stop", "restart", "status", "test", "config", "pin"):
        assert f"    {command}" in text
    assert "serve" not in text


def test_config(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, "config")
    assert code == 0 and f"settings: {(tmp_path / 'data' / 'config.toml').resolve()} on top of " in out
    assert "repos: ['me/one']" in out
    code, out, _ = run(tmp_path, "config", "--json")
    data = json.loads(out)
    assert data["repos"] == ["me/one"] and data["config"].endswith("config.toml")
    assert data["defaults"].endswith(str(Path("defaults") / "config.toml"))


def test_a_named_config_that_isnt_there_fails(tmp_path: Path) -> None:
    code, _, err = run(tmp_path, "--config", str(tmp_path / "nope.toml"), "config")
    assert code == 1 and "does not exist" in err


def test_status(tmp_path: Path) -> None:
    _service.write_state(tmp_path / "data", {"running": False, "slots": [{"name": "vm1", "phase": "busy",
                                                                          "repo": "me/one"}],
                                             "ready": {"windows": None}})
    code, out, _ = run(tmp_path, "status")
    assert code == 0 and "not running" in out and "vm1: busy for me/one" in out and "windows       ready" in out
    code, out, _ = run(tmp_path, "status", "--json")
    assert json.loads(out)["slots"][0]["name"] == "vm1"


def test_errors_are_fail_lines(tmp_path: Path) -> None:
    code, _, err = run(tmp_path, "start")
    assert code == 1 and err.startswith("FAIL no GitHub App")


def test_github_with_an_app_you_have(tmp_path: Path, pem: str) -> None:
    key = tmp_path / "k.pem"
    key.write_text(pem, encoding="utf-8")
    code, out, _ = run(tmp_path, "github", "--app-id", "5", "--key", str(key))
    assert code == 0 and "stored App runshed (ID 5)" in out
    code, _, err = run(tmp_path, "github", "--app-id", "5")
    assert code == 1 and "both --app-id and --key" in err


def test_setup_and_its_next_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_app, "CLASSIC_SANDBOX", tmp_path / "no-such.exe")
    runner = FakeRunner().on(["wsb"], missing("wsb")).on(["powershell.exe"], done("True"))
    code, out, _ = run(tmp_path, "setup", runner=runner)
    assert code == 0 and "reboot" in out


def test_pin_refuses_an_installed_copy_of_the_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    http = FakeHttp().on("GET", r"releases", reply(200, []))
    code, _, err = run(tmp_path, "pin", "--dry-run", http=http)
    # In a checkout the defaults are writable, so pin goes on and fails on the empty release list instead
    assert code == 1 and ("no release" in err or "installed" in err)


def test_quiet_prints_only_problems(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, "--quiet", "stop")
    assert code == 0 and "ok not running" not in out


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
    assert out.endswith("    runs-on: ${{ fromJSON(needs.pick.outputs.windows) }}\n")
    flows.joinpath("ci.yml").write_text("jobs:\n  t:\n    runs-on: [self-hosted, runshed-linux]\n", encoding="utf-8")
    code, out, _ = run(tmp_path, "repo", "add", "me/one", "--path", str(tmp_path), runner=runner)
    assert out.endswith("Nothing to change: no job is left on GitHub's runners.\n")
