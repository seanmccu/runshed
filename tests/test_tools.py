from __future__ import annotations

import hashlib
import io
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import make_settings
from fakes import FakeHttp, reply

from runshed import _tools
from runshed._errors import NotRunning, RunshedError
from runshed._report import Report
from runshed._settings import Tool, WindowsSettings


def zipped(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def pinned(data: bytes) -> WindowsSettings:
    """The default Windows settings with every tool pinned to data's sha256."""
    w = make_settings().windows
    sha = hashlib.sha256(data).hexdigest()
    return replace(w, **{t.name: Tool(t.name, t.version, sha) for t in w.tools})  # type: ignore[arg-type]


def test_git_file_names() -> None:
    assert _tools.git_asset_version("2.56.1.windows.1") == "2.56.1"
    assert _tools.git_asset_version("2.56.1.windows.2") == "2.56.1.2"
    assert _tools.git_asset_version("2.56.1") == "2.56.1"


def test_download_urls() -> None:
    # Versions of its own, not the defaults': an update to a pin must not need a change here
    versions = {"runner": "2.338.2", "git": "2.56.1.windows.2", "pwsh": "7.7.0", "uv": "0.13.10", "nuget": "2.8.5.208",
                "node": "22.23.5", "rustup": "1.29.3"}
    tools = {name: Tool(name, version, "0" * 64) for name, version in versions.items()}
    w = replace(make_settings().windows, **tools)  # type: ignore[arg-type]
    assert [d.url for d in _tools.downloads(w)] == [
        "https://github.com/actions/runner/releases/download/v2.338.2/actions-runner-win-x64-2.338.2.zip",
        "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/Git-2.56.1.2-64-bit.tar.bz2",
        "https://github.com/PowerShell/PowerShell/releases/download/v7.7.0/PowerShell-7.7.0-win-x64.zip",
        "https://github.com/astral-sh/uv/releases/download/0.13.10/uv-x86_64-pc-windows-msvc.zip",
        "https://cdn.oneget.org/providers/Microsoft.PackageManagement.NuGetProvider-2.8.5.208.dll",
        "https://nodejs.org/dist/v22.23.5/node-v22.23.5-win-x64.zip",
        "https://static.rust-lang.org/rustup/archive/1.29.3/x86_64-pc-windows-msvc/rustup-init.exe",
    ]


def test_prepare_checks_and_unpacks_each_tool_once(tmp_path: Path) -> None:
    data = zipped({"run.cmd": "@echo off"})
    w = pinned(data)
    http = FakeHttp().on("GET", r"github\.com|cdn\.oneget\.org|static\.rust-lang\.org", reply(200, data))
    folder = _tools.prepare(http, tmp_path, w, Report())
    assert (folder / "runner" / "run.cmd").is_file() and (folder / "uv" / "run.cmd").is_file()
    assert (folder / "nuget" / _tools.NUGET_PROVIDER).read_bytes() == data  # a file, not unpacked
    assert (folder / "rustup" / _tools.RUSTUP_INIT).read_bytes() == data
    assert (folder / _tools.BOOTSTRAP).read_bytes() == _tools.script()
    assert _tools.ready(tmp_path, w) == folder
    _tools.prepare(http, tmp_path, w, Report())
    assert len(http.requests) == 4  # the tools here share one file: kept once as each kind (zip, tar.bz2, dll, exe)


def test_a_new_pin_gets_a_new_folder_and_the_old_one_goes(tmp_path: Path) -> None:
    data = zipped({"a": "1"})
    http = FakeHttp().on("GET", r"github\.com|cdn\.oneget\.org|static\.rust-lang\.org", reply(200, data))
    old = _tools.prepare(http, tmp_path, pinned(data), Report())
    newer = replace(pinned(data), runner=Tool("runner", "9.9.9", hashlib.sha256(data).hexdigest()))
    new = _tools.prepare(http, tmp_path, newer, Report())
    assert new != old and not old.exists()
    assert len(http.requests) == 4  # same files: no new download


def test_a_kept_download_is_checked_again_and_old_ones_go(tmp_path: Path) -> None:
    data = zipped({"a": "1"})
    http = FakeHttp().on("GET", r"github\.com|cdn\.oneget\.org|static\.rust-lang\.org", reply(200, data))
    sha = hashlib.sha256(data).hexdigest()
    (tmp_path / "downloads").mkdir()
    (tmp_path / "downloads" / f"{sha}.zip").write_bytes(b"tampered")
    (tmp_path / "downloads" / f"{'0' * 64}.zip").write_bytes(b"an old pin")
    _tools.prepare(http, tmp_path, pinned(data), Report())
    assert len(http.requests) == 4  # the tampered zip again, the tar.bz2, the provider and rustup-init
    assert sorted(p.name for p in (tmp_path / "downloads").iterdir()) == [f"{sha}.dll", f"{sha}.exe", f"{sha}.tar.bz2",
                                                                          f"{sha}.zip"]
    assert (tmp_path / "downloads" / f"{sha}.zip").read_bytes() == data


def test_a_wrong_checksum_unpacks_nothing(tmp_path: Path) -> None:
    http = FakeHttp().on("GET", r"github\.com", reply(200, zipped({"a": "1"})))
    with pytest.raises(RunshedError, match="not the pinned"):
        _tools.prepare(http, tmp_path, make_settings().windows, Report())
    assert _tools.ready(tmp_path, make_settings().windows) is None


def test_a_failed_download_and_a_bad_archive(tmp_path: Path) -> None:
    with pytest.raises(NotRunning, match="HTTP 404"):
        _tools.prepare(FakeHttp(), tmp_path, make_settings().windows, Report())
    evil = zipped({"../evil.txt": "x"})
    http = FakeHttp().on("GET", r"github\.com", reply(200, evil))
    with pytest.raises(RunshedError, match="outside its folder"):
        _tools.prepare(http, tmp_path, pinned(evil), Report())


def test_the_scripts_are_ascii_for_windows_powershell() -> None:
    for name in _tools.SCRIPTS:
        _tools.script(name).decode("ascii")


def test_the_folder_name_doesnt_depend_on_the_scripts_line_endings(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    w = make_settings().windows
    names = set()
    for text in (b"a\r\nb\r\n", b"a\nb\n"):
        monkeypatch.setattr(_tools.resources, "files", lambda _, t=text: _Files(t))
        assert _tools.script() == b"a\r\nb\r\n"
        names.add(_tools.tools_dir(tmp_path, w))
    assert len(names) == 1


class _Files:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def joinpath(self, *_: str) -> _Files:
        return self

    def read_bytes(self) -> bytes:
        return self.data


def tarred(files: dict[str, str], link: tuple[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
        if link:
            info = tarfile.TarInfo(link[0])
            info.type, info.linkname = tarfile.SYMTYPE, link[1]
            archive.addfile(info)
    return buffer.getvalue()


def packed(folder: Path) -> list[str]:
    with tarfile.open(folder / _tools.PACKED) as archive:
        return archive.getnames()


def test_git_for_windows_comes_as_a_tar_bz2_and_is_kept_as_one_checked_tar(tmp_path: Path) -> None:
    _tools._extract(tarred({"bin/bash.exe": "x", "cmd/git.exe": "y"}), tmp_path / "git")
    assert [p.name for p in (tmp_path / "git").iterdir()] == [_tools.PACKED]
    with tarfile.open(tmp_path / "git" / _tools.PACKED) as archive:
        file = archive.extractfile("bin/bash.exe")
        assert archive.getnames() == ["bin/bash.exe", "cmd/git.exe"] and file is not None and file.read() == b"x"
    with pytest.raises(RunshedError, match="outside its folder"):
        _tools._extract(tarred({"../evil.txt": "x"}), tmp_path / "evil")
    _tools._extract(tarred({"a": "1"}, link=("dev/fd", "/proc/self/fd")), tmp_path / "link")
    assert packed(tmp_path / "link") == ["a"]  # the symbolic link is left out


def test_a_hard_link_inside_is_kept_and_one_outside_refused(tmp_path: Path) -> None:
    def with_hardlink(target: str) -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:bz2") as archive:
            info = tarfile.TarInfo("bin/git.exe")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"g"))
            link = tarfile.TarInfo("libexec/git-add.exe")
            link.type, link.linkname = tarfile.LNKTYPE, target
            archive.addfile(link)
        return buffer.getvalue()
    _tools._extract(with_hardlink("bin/git.exe"), tmp_path / "ok")
    with tarfile.open(tmp_path / "ok" / _tools.PACKED) as archive:
        link = archive.getmember("libexec/git-add.exe")
        assert link.islnk() and link.linkname == "bin/git.exe"
    with pytest.raises(RunshedError, match="outside its folder"):
        _tools._extract(with_hardlink("../../etc/passwd"), tmp_path / "bad")


def test_the_bootstrap_unpacks_what_setup_packs() -> None:
    assert f"git\\{_tools.PACKED}" in _tools.script().decode("ascii")
