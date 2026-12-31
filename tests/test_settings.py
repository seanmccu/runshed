from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import make_settings

from runshed._errors import SettingsError
from runshed._settings import DEFAULTS, Names, System, can_serve, load_settings, serves_by_default, tables


def test_the_defaults_load_and_serve_windows_and_linux_on_windows() -> None:
    s = make_settings(RUNSHED_SERVICE_SYSTEMS="")
    assert s.repos == ("me/one", "me/two")
    assert s.serve == (System.WINDOWS, System.LINUX)
    assert s.windows.dns == ("1.1.1.1", "8.8.8.8")
    assert s.max(System.WINDOWS) == 1 and s.max(System.LINUX) == 2
    assert s.warm(System.WINDOWS) == 0 and s.warm(System.LINUX) == 0
    assert s.linux.base_image.startswith("docker.io/sbx/shell-docker-image@sha256:")
    assert (s.linux.memory_mb, s.linux.cpus) == (8192, 4)
    assert s.linux.runner.version == s.windows.runner.version and s.linux.runner.sha256 != s.windows.runner.sha256
    assert [t.name for t in s.windows.tools] == ["runner", "git", "pwsh", "uv", "nuget", "node", "rustup"]
    assert s.defaults == DEFAULTS and s.config is None


def test_a_mac_serves_macos_linux_serves_linux_and_elsewhere_nothing() -> None:
    assert can_serve("linux") == (System.LINUX,)
    assert make_settings(platform="linux").serve == (System.LINUX,)
    assert can_serve("freebsd14") == ()
    s = make_settings(platform="darwin")
    assert s.serve == (System.MACOS,)
    assert s.max(System.MACOS) == 1 and s.warm(System.MACOS) == 0
    assert (s.macos.memory_mb, s.macos.cpus, s.macos.dns) == (8192, 4, ("1.1.1.1", "8.8.8.8"))
    assert s.macos.base_image.startswith("ghcr.io/cirruslabs/macos-tahoe-base@sha256:")
    assert s.macos.runner.version == s.windows.runner.version and s.macos.runner.sha256 != s.windows.runner.sha256
    assert (s.macos.tart.name, s.macos.softnet.name) == ("tart", "softnet")


def test_a_mac_serves_arm64_linux_only_when_the_setting_names_it(tmp_path: Path) -> None:
    assert can_serve("darwin") == (System.MACOS, System.LINUX_ARM64)
    for text in ("", "[service]\nsystems = []\n", '[service]\nsystems = ["macos"]\n'):
        assert load_settings(config(tmp_path, text), tmp_path, platform="darwin", environ={}).serve == (System.MACOS,)
    both = load_settings(config(tmp_path, '[service]\nsystems = ["macos", "linux-arm64"]\n'), tmp_path,
                         platform="darwin", environ={})
    assert both.serve == (System.MACOS, System.LINUX_ARM64)
    assert make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="linux-arm64").serve == (System.LINUX_ARM64,)
    with pytest.raises(SettingsError, match="this computer can't run linux jobs"):
        make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="linux")


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_only_a_mac_can_serve_arm64_linux(platform: str) -> None:
    assert System.LINUX_ARM64 not in can_serve(platform)
    assert serves_by_default(platform) == can_serve(platform)
    with pytest.raises(SettingsError, match="this computer can't run linux-arm64 jobs"):
        make_settings(platform=platform, RUNSHED_SERVICE_SYSTEMS="linux-arm64")


def test_arm64_linux_has_its_own_label_and_variables() -> None:
    names, arm = Names(), System.LINUX_ARM64
    assert names.label(arm) == "runshed-linux-arm64" and Names("live").label(arm) == "runshed-live-linux-arm64"
    assert [f(arm) for f in (names.seen, names.stale, names.fallback, names.overflow_after, names.waiting)] == [
        "RUNSHED_LINUX_ARM64_SEEN", "RUNSHED_LINUX_ARM64_STALE_SECONDS", "RUNSHED_LINUX_ARM64_FALLBACK",
        "RUNSHED_LINUX_ARM64_OVERFLOW_AFTER", "RUNSHED_LINUX_ARM64_WAITING"]
    assert Names("live").seen(arm) == "RUNSHED_LIVE_LINUX_ARM64_SEEN"
    # GitHub takes only letters, digits and _ in a variable's name
    assert all(re.fullmatch(r"[A-Z0-9_]+", f(s)) for s in System for f in (names.seen, Names("live").waiting))


def test_the_linux_settings_hold_for_arm64_linux() -> None:
    given = {"RUNSHED_LINUX_MAX": "3", "RUNSHED_LINUX_WARM": "1", "RUNSHED_LINUX_OVERFLOW_AFTER": "8"}
    on = make_settings(platform="darwin", RUNSHED_LINUX_FALLBACK="true", **given)
    off = make_settings(platform="darwin", **given)
    arm = System.LINUX_ARM64
    assert arm.table == "linux" and [s.table for s in System if s is not arm] == ["windows", "linux", "macos"]
    assert (on.max(arm), on.warm(arm), on.fallback(arm), on.overflow_after(arm), on.overflow_unused(arm)) == (
        3, 1, True, 8, None)
    assert (off.fallback(arm), off.overflow_after(arm), off.overflow_unused(arm)) == (False, None, 8)


def test_only_a_computer_that_serves_arm64_linux_builds_with_its_checksums() -> None:
    arm64 = make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="linux-arm64")
    others = [make_settings(platform="darwin"), make_settings(platform="linux"),
              make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux")]
    assert arm64.linux.arm64 and not any(s.linux.arm64 for s in others)
    pinned = tables(arm64)
    assert pinned["linux"] == tables(others[0])["linux"] and pinned["runner"] == tables(others[0])["runner"]
    runner, shellcheck, rustup = pinned["runner"], pinned["linux"]["shellcheck"], pinned["linux"]["rustup"]
    assert arm64.linux.template_pins == (
        runner["version"], runner["linux_arm64_sha256"], shellcheck["version"], shellcheck["arm64_sha256"],
        rustup["version"], rustup["arm64_sha256"])
    for s in others:
        assert s.linux.template_pins == (runner["version"], runner["linux_x64_sha256"], shellcheck["version"],
                                         shellcheck["sha256"], rustup["version"], rustup["sha256"])


def test_system_names() -> None:
    names = make_settings().names
    assert names == Names() and names.label(System.WINDOWS) == "runshed-windows"
    assert names.seen(System.MACOS) == "RUNSHED_MACOS_SEEN"
    assert (names.linux_template, names.linux_build) == ("runshed-linux", "runshed-build-")


def every_name(names: Names) -> set[str]:
    variables = (names.seen, names.stale, names.fallback, names.overflow_after, names.waiting)
    return {*(f(s) for s in System for f in (names.label, *variables)), names.linux_template + ":", names.linux_build}


def test_a_test_name_gives_a_service_names_no_other_service_has() -> None:
    live = Names("live")
    assert live.label(System.LINUX) == "runshed-live-linux"
    assert (live.seen(System.MACOS), live.stale(System.LINUX), live.fallback(System.WINDOWS)) == (
        "RUNSHED_LIVE_MACOS_SEEN", "RUNSHED_LIVE_LINUX_STALE_SECONDS", "RUNSHED_LIVE_WINDOWS_FALLBACK")
    assert (live.overflow_after(System.LINUX), live.waiting(System.LINUX)) == (
        "RUNSHED_LIVE_LINUX_OVERFLOW_AFTER", "RUNSHED_LIVE_LINUX_WAITING")
    assert (live.linux_template, live.linux_build) == ("runshed-live-linux", "runshed-live-build-")
    # none is another's, nor starts with another's (a template and a build sandbox are found by their start)
    for a, b in ((Names(), live), (live, Names()), (live, Names("live2")), (Names("live2"), live)):
        assert not [x for x in every_name(a) for y in every_name(b) if x.startswith(y)], (a, b)


def test_the_test_name_comes_only_from_a_config_file(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[github]\nrepos = ["me/one"]\n[test]\nname = "live"\n', encoding="utf-8")
    assert load_settings(config, tmp_path, environ={}).names == Names("live")
    config.write_text('[test]\nname = "Live-1"\n', encoding="utf-8")
    with pytest.raises(SettingsError, match="test.name: 'Live-1' is not a test's name"):
        load_settings(config, tmp_path, environ={})
    with pytest.raises(SettingsError, match="RUNSHED_TEST_NAME isn't one of these settings"):
        load_settings(None, tmp_path, environ={"RUNSHED_TEST_NAME": "live"})


@pytest.mark.parametrize(("values", "problem"), [
    ({"RUNSHED_GITHUB_REPOS": "nope"}, "is not owner/name"),
    ({"RUNSHED_GITHUB_REPOS": "me/a Me/A"}, "names a repo twice"),
    ({"RUNSHED_SERVICE_SYSTEMS": "bsd"}, "is not one of"),
    ({"RUNSHED_SERVICE_SYSTEMS": "macos"}, "can't run macos jobs"),
    ({"RUNSHED_MACOS_MAX": "3"}, "macos.max"),
    ({"RUNSHED_MACOS_WARM": "2", "RUNSHED_MACOS_MAX": "1"}, "is more than macos.max"),
    ({"RUNSHED_MACOS_DNS": "10.0.0.1"}, "macos.dns: 10.0.0.1 is a private address"),
    ({"RUNSHED_MACOS_IMAGE": "ghcr.io/cirruslabs/macos-tahoe-base:latest"}, "pinned by digest"),
    ({"RUNSHED_LINUX_WARM": "3"}, "is more than linux.max"),
    ({"RUNSHED_LINUX_IMAGE": "docker.io/sbx/shell-docker-image:latest"}, "pinned by digest"),
    ({"RUNSHED_GITHUB_PROBE_REPO": "x"}, "github.probe_repo"),
    ({"RUNSHED_WINDOWS_DNS": "192.168.1.1"}, "private address"),
    ({"RUNSHED_WINDOWS_DNS": "dns.example"}, "not an IP address"),
    ({"RUNSHED_WINDOWS_WARM": "2"}, "windows.warm"),
    ({"RUNSHED_SERVICE_POLL_SECONDS": "1"}, "at least 5"),
    ({"RUNSHED_RUNNER_WIN_X64_SHA256": "abc"}, "sha256"),
    ({"RUNSHED_TYPO": "1"}, "RUNSHED_TYPO isn't one of these settings"),
    ({"RUNSHED_SETTINGS": "/somewhere"}, "RUNSHED_SETTINGS isn't one of these settings"),
])
def test_wrong_values_are_reported(values: dict[str, str], problem: str) -> None:
    with pytest.raises(SettingsError) as e:
        make_settings(**values)
    assert problem in str(e.value)


XCODE = "ghcr.io/cirruslabs/macos-tahoe-xcode@sha256:" + "a" * 64


def config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_owners_file_is_read_on_top_a_key_at_a_time(tmp_path: Path) -> None:
    path = config(tmp_path, '[github]\nrepos = ["me/x"]\n\n[windows]\nwarm = 1\n')
    s = load_settings(path, tmp_path / "home", platform="win32", environ={})
    assert s.repos == ("me/x",) and s.windows.warm == 1 and s.windows.memory_mb == 4096
    assert s.config == path.resolve()


def test_the_home_folders_file_unless_another_is_named(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    config(home, '[github]\nrepos = ["me/home"]\n')
    assert load_settings(None, home, platform="win32", environ={}).repos == ("me/home",)
    other = config(tmp_path, '[github]\nrepos = ["me/other"]\n')
    named = load_settings(None, home, platform="win32", environ={"RUNSHED_CONFIG": str(other)})
    assert named.repos == ("me/other",)
    assert load_settings(None, tmp_path / "empty", platform="win32", environ={}).config is None
    with pytest.raises(SettingsError, match="RUNSHED_CONFIG names .* which does not exist"):
        load_settings(None, home, platform="win32", environ={"RUNSHED_CONFIG": str(tmp_path / "gone.toml")})


def test_an_environment_variable_wins_and_splits_a_list(tmp_path: Path) -> None:
    path = config(tmp_path, '[github]\nrepos = ["me/x"]\n')
    s = load_settings(path, tmp_path, platform="win32",
                      environ={"RUNSHED_GITHUB_REPOS": "me/a me/b", "RUNSHED_LINUX_MAX": "3",
                               "RUNSHED_HOME": str(tmp_path)})
    assert s.repos == ("me/a", "me/b") and s.linux.max == 3


@pytest.mark.parametrize(("text", "environ", "problem"), [
    ('[runner]\nversion = "1.0.0"\n', {}, "pins stay"),
    (f'[runner]\nlinux_arm64_sha256 = "{"0" * 64}"\n', {}, "pins stay"),
    (f'[linux.shellcheck]\narm64_sha256 = "{"0" * 64}"\n', {}, "pins stay"),
    (f'[linux]\nimage = "docker.io/sbx/shell-docker-image@sha256:{"0" * 64}"\n', {}, "sets linux.image: pins stay"),
    ('[macos.tart]\nversion = "2.0.0"\n', {}, "sets macos.tart.version: pins stay"),
    ('[macos]\nimage = "ghcr.io/cirruslabs/macos-tahoe-xcode:27.2"\n', {}, "macos.image: .* is not a Tart image"),
    ("", {"RUNSHED_MACOS_IMAGE": XCODE}, "RUNSHED_MACOS_IMAGE would change macos.image, a pin"),
    ("", {"RUNSHED_LINUX_RUSTUP_ARM64_SHA256": "0" * 64}, "would change linux.rustup.arm64_sha256, a pin"),
    ("", {"RUNSHED_RUNNER_VERSION": "1.0.0"}, "RUNSHED_RUNNER_VERSION would change runner.version, a pin"),
    ('[github]\nrepo = ["me/x"]\n', {}, "sets github.repo, which isn't one of these settings"),
    ('[github]\nrepos = "me/x"\n', {}, "github.repos must be a list of text"),
    ("[github\n", {}, "is not TOML"),
])
def test_the_owners_file_is_checked(tmp_path: Path, text: str, environ: dict[str, str], problem: str) -> None:
    with pytest.raises(SettingsError, match=problem):
        load_settings(config(tmp_path, text), tmp_path, platform="win32", environ=environ)


def test_the_macos_image_is_the_one_pin_a_users_file_may_set(tmp_path: Path) -> None:
    default = load_settings(None, tmp_path, platform="darwin", environ={})
    assert not default.macos.own_image
    s = load_settings(config(tmp_path, f'[macos]\nimage = "{XCODE}"\n'), tmp_path, platform="darwin", environ={})
    assert s.macos == replace(default.macos, base_image=XCODE, own_image=True)   # and every other pin stays
    assert tables(s)["macos"]["image"] == XCODE


def test_every_setting_has_a_comment_above_it_or_its_table() -> None:
    lines = DEFAULTS.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if "=" in line and not line.startswith("#"):
            above = lines[i - 1]
            assert above.startswith("#") or "=" in above or above.startswith("["), line
            if above.startswith("["):
                assert lines[i - 2].startswith("#") or lines[i - 2].startswith("# ----"), line


def test_fallback_is_off_by_default_and_can_be_turned_on_for_a_system() -> None:
    settings = make_settings(RUNSHED_LINUX_FALLBACK="true", RUNSHED_SERVICE_SYSTEMS="windows linux")
    assert not settings.fallback(System.WINDOWS) and not settings.fallback(System.MACOS)
    assert settings.fallback(System.LINUX)
    assert settings.names.fallback(System.LINUX) == "RUNSHED_LINUX_FALLBACK"
    with pytest.raises(SettingsError, match="macos.fallback must be true or false, not 'no'"):
        make_settings(RUNSHED_MACOS_FALLBACK="no")


def test_overflow_after_has_no_default_and_only_counts_with_the_fallback_on(tmp_path: Path) -> None:
    unset = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_LINUX_FALLBACK="true")
    assert all(unset.overflow_after(s) is None for s in System)
    assert "overflow_after" not in tables(unset)["linux"]   # as in the defaults: no line for it
    path = config(tmp_path, "[linux]\nfallback = true\noverflow_after = 8\n\n[windows]\noverflow_after = 4\n")
    s = load_settings(path, tmp_path, platform="win32", environ={})
    assert s.overflow_after(System.LINUX) == 8
    # Read and checked, but it does nothing while the system's fallback is off
    assert s.windows.overflow_after == 4 and s.overflow_after(System.WINDOWS) is None
    assert (tables(s)["linux"]["overflow_after"], tables(s)["windows"]["overflow_after"]) == (8, 4)
    assert make_settings(platform="darwin", RUNSHED_MACOS_FALLBACK="true",
                         RUNSHED_MACOS_OVERFLOW_AFTER="1").overflow_after(System.MACOS) == 1
    assert s.names.overflow_after(System.LINUX) == "RUNSHED_LINUX_OVERFLOW_AFTER"
    assert s.names.waiting(System.LINUX) == "RUNSHED_LINUX_WAITING"
    for wrong in ("0", "-1", "many", "1.5"):
        with pytest.raises(SettingsError, match="RUNSHED_LINUX_OVERFLOW_AFTER must be a whole number of at least 1"):
            make_settings(RUNSHED_LINUX_OVERFLOW_AFTER=wrong)
    with pytest.raises(SettingsError, match="windows.overflow_after must be a whole number of at least 1"):
        load_settings(config(tmp_path, "[windows]\noverflow_after = true\n"), tmp_path, platform="win32", environ={})
    empty = load_settings(config(tmp_path, '[linux]\nfallback = true\noverflow_after = ""\n'), tmp_path,
                          platform="win32", environ={})
    assert empty.overflow_after(System.LINUX) is None   # "" leaves an optional setting empty


def test_the_defaults_show_overflow_after_as_a_comment_below_each_systems_fallback() -> None:
    lines = DEFAULTS.read_text(encoding="utf-8").splitlines()
    examples = [i for i, line in enumerate(lines) if line.startswith("# overflow_after = ")]
    assert len(examples) == len({s.table for s in System})
    for i in examples:
        above = next(j for j in range(i, 0, -1) if not lines[j].startswith("#"))
        assert lines[above] == "fallback = false" and "only with fallback = true" in lines[above + 1]
        assert "Apply with" in " ".join(lines[above + 1:i])


def test_both_checks_that_cancel_pointless_runs_are_on_by_default_and_each_turns_off_alone() -> None:
    settings = make_settings()
    assert settings.cancel_obsolete_runs and settings.cancel_conflicted_runs
    assert tables(settings)["service"]["cancel_obsolete_runs"] is True
    one = make_settings(RUNSHED_SERVICE_CANCEL_CONFLICTED_RUNS="false")
    assert one.cancel_obsolete_runs and not one.cancel_conflicted_runs
    assert tables(one)["service"]["cancel_conflicted_runs"] is False
    other = make_settings(RUNSHED_SERVICE_CANCEL_OBSOLETE_RUNS="false")
    assert not other.cancel_obsolete_runs and other.cancel_conflicted_runs
    with pytest.raises(SettingsError, match="service.cancel_obsolete_runs must be true or false, not 'never'"):
        make_settings(RUNSHED_SERVICE_CANCEL_OBSOLETE_RUNS="never")


def test_heartbeat_seconds_is_between_30_and_600_and_sets_the_stale_limit() -> None:
    assert make_settings().heartbeat_seconds == 60 and make_settings().stale_seconds == 180
    assert make_settings(RUNSHED_SERVICE_HEARTBEAT_SECONDS="120").stale_seconds == 360
    assert make_settings().names.stale(System.MACOS) == "RUNSHED_MACOS_STALE_SECONDS"
    for wrong in ("29", "601"):
        with pytest.raises(SettingsError, match="service.heartbeat_seconds must be a whole number of at least 30"):
            make_settings(RUNSHED_SERVICE_HEARTBEAT_SECONDS=wrong)


def test_queue_timeout_minutes_is_githubs_24_hours_by_default_and_between_1_and_1440() -> None:
    assert make_settings().queue_timeout_minutes == 1440
    assert make_settings(RUNSHED_SERVICE_QUEUE_TIMEOUT_MINUTES="240").queue_timeout_minutes == 240
    assert tables(make_settings())["service"]["queue_timeout_minutes"] == 1440   # what config --json shows
    for wrong in ("0", "1441"):   # 0 could read as "at once" or "never", and GitHub cancels at 1440 anyway
        with pytest.raises(SettingsError, match="service.queue_timeout_minutes must be a whole number of at least 1"):
            make_settings(RUNSHED_SERVICE_QUEUE_TIMEOUT_MINUTES=wrong)


def test_six_languages_by_default_and_linux_jobs_get_their_sites_once() -> None:
    s = make_settings()
    assert s.languages == ("python", "node", "go", "java", "dotnet", "rust")
    assert {"pypi.org", "registry.npmjs.org", "proxy.golang.org", "api.adoptium.net", "builds.dotnet.microsoft.com",
            "api.nuget.org", "static.rust-lang.org"} <= set(s.linux.sites)
    assert list(s.linux.sites) == sorted(set(s.linux.sites))   # aka.ms is Java's and .NET's: once
    assert tables(s)["service"]["languages"] == list(s.languages)
    assert tables(s)["languages"]["dotnet"]["sites"] == list(s.known["dotnet"])


def test_a_user_picks_languages_and_adds_one_runshed_doesnt_know(tmp_path: Path) -> None:
    path = config(tmp_path, '[service]\nlanguages = ["python", "ruby"]\n\n'
                            '[languages.ruby]\nsites = ["rubygems.org", "*.rubygems.org", "INDEX.RUBYGEMS.ORG"]\n')
    s = load_settings(path, tmp_path, platform="win32", environ={})
    assert s.languages == ("python", "ruby")
    assert "rubygems.org" in s.linux.sites and "*.rubygems.org" in s.linux.sites
    assert "index.rubygems.org" in s.linux.sites and "api.nuget.org" not in s.linux.sites
    none = load_settings(config(tmp_path, "[service]\nlanguages = []\n"), tmp_path, platform="win32", environ={})
    assert none.languages == () and none.linux.sites == ()


def test_a_language_without_sites_is_refused_and_the_known_ones_named(tmp_path: Path) -> None:
    known = r"doesn't know which sites 'ruby' .*\[languages.ruby\].*knows dotnet, go, java"
    with pytest.raises(SettingsError, match=known):
        load_settings(config(tmp_path, '[service]\nlanguages = ["ruby"]\n'), tmp_path, platform="win32",
                      environ={})
    with pytest.raises(SettingsError, match="names a language twice"):
        make_settings(RUNSHED_SERVICE_LANGUAGES="go go")
    with pytest.raises(SettingsError, match="sets languages.ruby.site, which isn't one of these settings"):
        load_settings(config(tmp_path, '[languages.ruby]\nsite = ["rubygems.org"]\n'), tmp_path,
                      platform="win32", environ={})


@pytest.mark.parametrize(("site", "problem"), [
    ("192.168.1.1", "is not a host name"),
    ("10.0.0.1/8", "is not a host name"),
    ("example.com:443", "is not a host name"),
    ("**.example.com", "is not a host name"),
    ("*", "is not a host name"),
    ("localhost", "is not a host name"),
    ("*.com", "is not a host name"),
    ("nas.local", "leads to a local network"),
    ("router.lan", "leads to a local network"),
    ("my-pc.tailnet-1234.ts.net", "leads to a local network"),
    ("*.svc.internal", "leads to a local network"),
    ("ts.net", "leads to a local network"),
    ("*.ts.net", "leads to a local network"),
    ("*.home.arpa", "leads to a local network"),
])
def test_a_site_is_a_public_host_name(tmp_path: Path, site: str, problem: str) -> None:
    path = config(tmp_path, f'[languages.python]\nsites = ["{site}"]\n')
    with pytest.raises(SettingsError, match=f"languages.python.sites: '{re.escape(site)}' {problem}"):
        load_settings(path, tmp_path, platform="win32", environ={})


def test_a_public_name_that_only_ends_like_a_local_one_is_a_site(tmp_path: Path) -> None:
    path = config(tmp_path, '[languages.python]\nsites = ["bolts.net", "*.bolts.net", "local.example.com"]\n')
    assert load_settings(path, tmp_path, platform="win32", environ={}).known["python"] == (
        "bolts.net", "*.bolts.net", "local.example.com")


def test_the_variables_that_are_no_setting_are_known() -> None:
    make_settings(RUNSHED_CONFIG="x", RUNSHED_HOME="x", RUNSHED_DEBUG="1")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_a_config_file_with_a_byte_order_mark_is_read(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes("# la cl\u00e9\r\n[linux]\r\nmax = 3\r\n".encode(encoding))   # utf-16 writes its mark too
    assert load_settings(path, tmp_path, platform="linux", environ={}).linux.max == 3


@pytest.mark.parametrize("data", ["# la cl\u00e9\n[linux]\nmax = 3\n".encode("latin-1"), b"\xff\xfe[\x00g"],
                         ids=["latin-1", "utf-16-cut-off"])
def test_a_config_file_in_another_encoding_is_a_settings_problem(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(data)
    with pytest.raises(SettingsError, match=re.escape(f"{path} is not UTF-8 text: save it as UTF-8")):
        load_settings(path, tmp_path, platform="linux", environ={})
