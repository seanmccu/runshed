from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakes import FakeHttp, reply

from runshed import _config, _pin
from runshed._errors import GitHubError, SettingsError
from runshed._http import WithGitHubToken
from runshed._settings import DEFAULTS

NOW = datetime(2026, 12, 12, tzinfo=UTC)
RUNNER = _pin.TOOLS[0]


def release(tag: str, when: str, asset: str, digest: str | None = "sha256:" + "a" * 64, **extra: object) -> dict:
    return {"tag_name": tag, "published_at": when, "assets": [{"name": asset, "digest": digest}], **extra}


def test_the_newest_release_at_least_14_days_old() -> None:
    http = FakeHttp().on("GET", r"actions/runner/releases", reply(200, [
        release("v2.339.0", "2026-12-10T00:00:00Z", "actions-runner-win-x64-2.339.0.zip"),
        release("v2.338.9", "2026-11-01T00:00:00Z", "x.zip", prerelease=True),
        release("v2.338.2", "2026-10-26T00:00:00Z", "actions-runner-win-x64-2.338.2.zip"),
    ]))
    pin = _pin.newest(http, RUNNER, NOW)
    assert (pin.version, pin.sha256) == ("2.338.2", "a" * 64)


def test_the_first_runner_release_after_the_pinned_one_starts_githubs_clock() -> None:
    http = FakeHttp().on("GET", r"actions/runner/releases", reply(200, [
        release("v2.341.0", "2026-12-10T00:00:00Z", "x"),
        release("v2.340.0", "2026-11-20T00:00:00Z", "x", prerelease=True),
        release("v2.339.1", "2026-11-01T00:00:00Z", "x"),
        release("v2.339.0", "2026-10-30T00:00:00Z", "x", draft=True),
        release("v2.338.2", "2026-10-26T00:00:00Z", "x"),
        release("v2.338.10", "2026-10-28T00:00:00Z", "x"),   # a number, not text: newer than 2.338.2
    ]))
    newer = _pin.newer_runner(http, "2.338.2")
    assert newer is not None and (newer.version, newer.published) == ("2.338.10", datetime(2026, 10, 28, tzinfo=UTC))
    assert newer.refused == datetime(2026, 12, 30, tzinfo=UTC) and newer.stops == datetime(2026, 12, 28, tzinfo=UTC)
    assert _pin.newer_runner(http, "2.341.0") is None


def test_no_digest_or_no_old_release_fails() -> None:
    http = FakeHttp().on("GET", r"releases", reply(200, [release("v1.0.0", "2026-01-01T00:00:00Z", "other.zip")]))
    with pytest.raises(GitHubError, match="no actions-runner-win-x64-1.0.0.zip"):
        _pin.newest(http, RUNNER, NOW)
    http = FakeHttp().on("GET", r"releases", reply(200, [release("v1.0.0", "2026-12-11T00:00:00Z", "x")]))
    with pytest.raises(GitHubError, match="at least 14 days"):
        _pin.newest(http, RUNNER, NOW)
    with pytest.raises(GitHubError, match="HTTP 404"):
        _pin.newest(FakeHttp(), RUNNER, NOW)


def test_each_tool_names_its_file() -> None:
    tags = ("v1.2.3", "v2.5.0.windows.2", "v7.7.0", "v1.2.3", "v1.2.3", "v0.11.0", "v0.11.0", "v0.55.0",
            "0.13.10", "v1.2.3", "2.42.0", "0.26.0")
    assert [t.asset(t.version(tag)) for t, tag in zip(_pin.TOOLS, tags, strict=True)] == [
        "actions-runner-win-x64-1.2.3.zip", "Git-2.5.0.2-64-bit.tar.bz2", "PowerShell-7.7.0-win-x64.zip",
        "actions-runner-linux-x64-1.2.3.tar.gz", "actions-runner-linux-arm64-1.2.3.tar.gz",
        "shellcheck-v0.11.0.linux.x86_64.tar.xz", "shellcheck-v0.11.0.linux.aarch64.tar.xz",
        "DockerSandboxes-linux-amd64-ubuntu2404.deb", "uv-x86_64-pc-windows-msvc.zip",
        "actions-runner-osx-arm64-1.2.3.tar.gz", "tart.tar.gz", "softnet.tar.gz"]
    assert [t.version(tag) for t, tag in zip(_pin.TOOLS[-2:], tags[-2:], strict=True)] == ["2.42.0", "0.26.0"]


def test_write_changes_only_the_pinned_lines(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(DEFAULTS.read_text(encoding="utf-8"), encoding="utf-8")
    pin = _pin.Pin(RUNNER, "2.400.0", "b" * 64, NOW)
    assert _pin.write(config, [pin]) == ["runner.version = 2.400.0", f"runner.win_x64_sha256 = {'b' * 64}"]
    assert _pin.write(config, [pin]) == []
    text = config.read_text(encoding="utf-8")
    assert 'depName=actions/runner\nversion = "2.400.0"\n' in text   # still under its Renovate comment
    assert "# GitHub stops sending jobs to one 63 days" in text
    config.write_text("[other]\nx = 1\n", encoding="utf-8")
    with pytest.raises(SettingsError, match="no runner.version to change"):
        _pin.write(config, [pin])


def hub(results: object, status: int = 200) -> FakeHttp:
    return FakeHttp().on("GET", r"hub\.docker\.com/v2/namespaces/sbx/repositories/shell-docker-image/tags",
                         reply(status, {"results": results}))


IMAGE = "docker.io/sbx/shell-docker-image@sha256:" + "0" * 64


def test_the_base_image_is_the_newest_daily_build_two_weeks_old() -> None:
    old, new = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    http = hub([{"name": "latest", "digest": new, "tag_last_pushed": "2026-12-12T05:00:00Z"},
                {"name": "20261211-" + "c" * 40, "digest": new, "tag_last_pushed": "2026-12-11T05:00:00Z"},
                {"name": "nightly", "digest": old, "tag_last_pushed": "2026-11-01T05:00:00Z"},
                {"name": "20261127-" + "c" * 40, "digest": "sha256:short", "tag_last_pushed": "2026-11-27T05:00:00Z"},
                {"name": "20261126-" + "c" * 40, "digest": old, "tag_last_pushed": "2026-11-26T05:00:00Z"}])
    pin = _pin.newest_image(http, IMAGE, NOW)
    assert pin.image == f"docker.io/sbx/shell-docker-image@{old}" and pin.tag.startswith("20261126-")


def test_the_base_image_pin_fails_clearly() -> None:
    with pytest.raises(GitHubError, match="HTTP 500"):
        _pin.newest_image(hub([], 500), IMAGE, NOW)
    with pytest.raises(GitHubError, match="no daily build at least 14 days old"):
        _pin.newest_image(hub([{"name": "20261211-" + "c" * 40, "digest": "sha256:" + "a" * 64,
                                "tag_last_pushed": "2026-12-11T05:00:00Z"}]), IMAGE, NOW)


def test_write_image_changes_the_pin_and_its_comment(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(DEFAULTS.read_text(encoding="utf-8"), encoding="utf-8")
    pin = _pin.ImagePin("docker.io/sbx/shell-docker-image@sha256:" + "f" * 64, "20251225-" + "c" * 40, NOW)
    assert _pin.write_image(config, pin) == [f"linux.image = {pin.image}"]
    text = config.read_text(encoding="utf-8")
    assert f'# renovate: datasource=docker tag={pin.tag}\nimage = "{pin.image}"\n' in text   # where Renovate reads it
    assert _pin.write_image(config, pin) == []
    config.write_text("[linux]\nmax = 1\n", encoding="utf-8")
    with pytest.raises(SettingsError, match="no linux.image to change"):
        _pin.write_image(config, pin)


MAC_IMAGE = "ghcr.io/cirruslabs/macos-tahoe-base@sha256:" + "0" * 64


def ghcr(uploaded: str, digest: str = "sha256:" + "d" * 64) -> FakeHttp:
    return (FakeHttp()
            .on("GET", r"ghcr\.io/token\?scope=repository:cirruslabs/macos-tahoe-base:pull$",
                reply(200, {"token": "t"}))
            .on("GET", r"ghcr\.io/v2/cirruslabs/macos-tahoe-base/manifests/latest$",
                reply(200, {"annotations": {_pin.UPLOADED: uploaded}}, {"Docker-Content-Digest": digest})))


def test_the_macos_image_is_its_latest_build_once_two_weeks_old() -> None:
    pin = _pin.newest_tart_image(ghcr("2026-11-07T11:55:49Z"), MAC_IMAGE, NOW)
    assert pin is not None and pin.image == "ghcr.io/cirruslabs/macos-tahoe-base@sha256:" + "d" * 64
    assert _pin.newest_tart_image(ghcr("2026-12-05T11:43:08Z"), MAC_IMAGE, NOW) is None
    with pytest.raises(GitHubError, match="without a digest"):
        _pin.newest_tart_image(ghcr("2026-11-07T11:55:49Z", digest=""), MAC_IMAGE, NOW)
    with pytest.raises(GitHubError, match="a token to read"):
        _pin.newest_tart_image(FakeHttp(), MAC_IMAGE, NOW)
    http = ghcr("2026-11-07T11:55:49Z")
    _pin.newest_tart_image(http, MAC_IMAGE, NOW)
    assert http.requests[-1][3] == {"Authorization": "Bearer t", "Accept": _pin.OCI_MANIFEST}


def test_write_image_changes_the_macos_pin(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(DEFAULTS.read_text(encoding="utf-8"), encoding="utf-8")
    pin = _pin.ImagePin("ghcr.io/cirruslabs/macos-tahoe-base@sha256:" + "e" * 64, "latest",
                        datetime(2026, 12, 5, tzinfo=UTC))
    assert _pin.write_image(config, pin, _pin.MACOS_IMAGE_KEY) == [f"macos.image = {pin.image}"]
    text = config.read_text(encoding="utf-8")
    assert f'# renovate: datasource=docker tag=latest\nimage = "{pin.image}"\n' in text


def test_the_token_goes_only_to_githubs_api_and_never_over_another() -> None:
    http = FakeHttp()
    with_token = WithGitHubToken(http, "tok")
    with_token.request("GET", "https://api.github.com/repos/a/b/releases")
    with_token.request("GET", "https://api.github.com/app", headers={"authorization": "Bearer app"})
    with_token.request("GET", "https://ghcr.io/token")
    assert [c[3] for c in http.requests] == [{"Authorization": "Bearer tok"}, {"authorization": "Bearer app"}, {}]


def test_the_release_of_a_pinned_version() -> None:
    http = FakeHttp().on("GET", r"actions/runner/releases", reply(200, [
        release("v2.339.0", "2026-12-10T00:00:00Z", "actions-runner-win-x64-2.339.0.zip", "sha256:" + "b" * 64),
        release("v2.338.2", "2026-10-26T00:00:00Z", "actions-runner-win-x64-2.338.2.zip"),
    ]))
    pin = _pin.release_of(http, RUNNER, "2.339.0")   # however new: Renovate already waited 14 days
    assert (pin.version, pin.sha256) == ("2.339.0", "b" * 64)
    with pytest.raises(GitHubError, match="has no release 2.337.0 among its last 50"):
        _pin.release_of(http, RUNNER, "2.337.0")


def rustup_http() -> FakeHttp:
    """rust-lang/rustup's tags: 1.29.4 a day old (annotated), 1.29.3 old enough (annotated), 1.29.2 a plain tag."""
    sha = "c" * 64
    return (FakeHttp()
            .on("GET", r"rust-lang/rustup/tags\?", reply(200, [{"name": "1.29.4"}, {"name": "1.29.3"},
                                                              {"name": "1.29.2"}, {"name": "nightly"}]))
            .on("GET", r"git/ref/tags/1\.29\.4$", reply(200, {"object": {"type": "tag", "sha": "t4"}}))
            .on("GET", r"git/tags/t4$", reply(200, {"tagger": {"date": "2026-12-11T00:00:00Z"}}))
            .on("GET", r"git/ref/tags/1\.29\.3$", reply(200, {"object": {"type": "tag", "sha": "t3"}}))
            .on("GET", r"git/tags/t3$", reply(200, {"tagger": {"date": "2026-11-03T16:29:35Z"}}))
            .on("GET", r"git/ref/tags/1\.29\.2$", reply(200, {"object": {"type": "commit", "sha": "c2"}}))
            .on("GET", r"git/commits/c2$", reply(200, {"committer": {"date": "2026-10-21T12:39:42Z"}}))
            .on("GET", r"static\.rust-lang\.org/rustup/archive/1\.29\.\d/x86_64-unknown-linux-gnu/rustup-init\.sha256$",
                reply(200, f"{sha} *./rustup-init\n".encode())))


def test_rustup_is_its_newest_tag_at_least_14_days_old_with_the_sha256_rust_publishes() -> None:
    pin = _pin.newest_tagged(rustup_http(), _pin.RUSTUP, NOW)
    assert (pin.version, pin.sha256, pin.published) == ("1.29.3", "c" * 64, datetime(2026, 11, 3, 16, 29, 35,
                                                                                      tzinfo=UTC))
    plain = _pin.tagged_of(rustup_http(), _pin.RUSTUP, "1.29.2")   # a plain tag: its commit's date
    assert plain.published == datetime(2026, 10, 21, 12, 39, 42, tzinfo=UTC)
    with pytest.raises(GitHubError, match="no tag at least 14 days old"):
        _pin.newest_tagged(rustup_http(), _pin.RUSTUP, datetime(2026, 10, 22, tzinfo=UTC))


def test_rustups_sha256_must_be_there() -> None:
    http = rustup_http().on("GET", r"static\.rust-lang\.org", reply(404))
    with pytest.raises(GitHubError, match="rustup-init.sha256 gave no sha256 .HTTP 404"):
        _pin.tagged_of(http, _pin.RUSTUP, "1.29.3")
    with pytest.raises(GitHubError, match="HTTP 404"):
        _pin.tagged_of(FakeHttp(), _pin.RUSTUP, "1.29.3")


def test_the_linux_templates_tools_have_one_version_and_a_sha256_for_each_cpu() -> None:
    linux = {"actions/runner", "koalaman/shellcheck", "rust-lang/rustup"}
    keys: dict[_config.Key, set[_config.Key]] = {}
    for tool in (*_pin.TOOLS, *_pin.TAGGED):
        if tool.repo in linux and tool.version_key[0] != "windows":
            keys.setdefault(tool.version_key, set()).add(tool.sha_key)
    assert keys[("runner", "version")] >= {("runner", "linux_x64_sha256"), ("runner", "linux_arm64_sha256")}
    for name in ("shellcheck", "rustup"):
        assert keys[("linux", name, "version")] == {("linux", name, "sha256"), ("linux", name, "arm64_sha256")}


def test_a_release_without_its_arm64_file_isnt_taken() -> None:
    arm64 = next(t for t in _pin.TOOLS if t.sha_key == ("linux", "shellcheck", "arm64_sha256"))
    http = FakeHttp().on("GET", r"koalaman/shellcheck/releases", reply(200, [
        release("v0.13.0", "2026-11-01T00:00:00Z", "shellcheck-v0.13.0.linux.x86_64.tar.xz")]))
    with pytest.raises(GitHubError, match="no shellcheck-v0.13.0.linux.aarch64.tar.xz"):
        _pin.newest(http, arm64, NOW)
    with pytest.raises(GitHubError, match="aarch64-unknown-linux-gnu/rustup-init.sha256 gave no sha256"):
        _pin.newest_tagged(rustup_http(), _pin.ARM64_RUSTUP, NOW)   # Rust publishes only the x64 one there


def test_rustup_is_pinned_in_the_defaults_where_its_tool_says() -> None:
    pinned = _pin.read(DEFAULTS)
    assert isinstance(pinned.get(_pin.RUSTUP.version_key), str) and isinstance(pinned.get(_pin.RUSTUP.sha_key), str)


def node_http() -> FakeHttp:
    """nodejs.org's releases: 22.24.0 five days old, 22.23.10 and 22.23.9 old enough, and another major version."""
    http = FakeHttp().on("GET", r"nodejs\.org/dist/index\.json$", reply(200, [
        {"version": "v27.0.0-alpha.0.4.0", "date": "2026-11-01"}, {"version": "v24.20.0", "date": "2026-11-01"},
        {"version": "v22.24.0", "date": "2026-12-07"}, {"version": "v22.23.9", "date": "2026-10-20"},
        {"version": "v22.23.10", "date": "2026-11-11"}]))   # a number, not text: newer than 22.23.9
    for version, digit in (("22.24.0", "a"), ("22.23.10", "b")):
        http.on("GET", rf"nodejs\.org/dist/v{version}/SHASUMS256\.txt$", reply(200, (
            f"{'0' * 64}  node-v{version}-win-arm64.zip\n{digit * 64}  node-v{version}-win-x64.zip\n"
            f"{'1' * 64}  win-x64/node.exe\n").encode()))
    return http


def test_node_is_the_newest_release_of_the_pinned_major_at_least_14_days_old() -> None:
    pin = _pin.newest_node(node_http(), "22.23.9", NOW)
    assert (pin.version, pin.sha256, pin.published) == ("22.23.10", "b" * 64, datetime(2026, 11, 11, tzinfo=UTC))
    with pytest.raises(GitHubError, match=r"no 20\.x release at least 14 days old"):
        _pin.newest_node(node_http(), "20.1.0", NOW)


def test_the_pinned_nodes_sha256_is_its_windows_zips() -> None:
    pin = _pin.node_of(node_http(), "22.24.0")   # however new: Renovate already waited 14 days
    assert (pin.version, pin.sha256) == ("22.24.0", "a" * 64)
    with pytest.raises(GitHubError, match=r"no release 22\.0\.0"):
        _pin.node_of(node_http(), "22.0.0")


def test_nodes_releases_and_sha256_must_be_there() -> None:
    with pytest.raises(GitHubError, match="releases: HTTP 404"):
        _pin.node_of(FakeHttp(), "22.24.0")
    http = node_http().on("GET", r"SHASUMS256", reply(404))
    with pytest.raises(GitHubError, match=r"no sha256 of node-v22\.24\.0-win-x64\.zip .HTTP 404"):
        _pin.node_of(http, "22.24.0")
    http = node_http().on("GET", r"SHASUMS256", reply(200, f"{'a' * 64}  node-v22.24.0-linux-x64.tar.gz\n".encode()))
    with pytest.raises(GitHubError, match=r"no sha256 of node-v22\.24\.0-win-x64\.zip"):
        _pin.node_of(http, "22.24.0")


def test_node_is_pinned_in_the_defaults_where_its_tool_says() -> None:
    pinned = _pin.read(DEFAULTS)
    assert isinstance(pinned.get(_pin.NODE.version_key), str) and isinstance(pinned.get(_pin.NODE.sha_key), str)
