"""The tools a Windows Sandbox gets, read-only, from a folder on the host: the Actions runner, Git for Windows (with Git
Bash), PowerShell 7, Node.js, uv, the NuGet provider and rustup-init, each downloaded once at its pinned version and
checked against its sha256, plus the bootstrap script. Git is kept as one tar, which the bootstrap unpacks onto the
sandbox's own disk: from the mapped folder each git command is slow to start, and so is copying its thousands of
files one by one.

The folder's name is a hash of the pins and the script, so a new pin or script gets a new folder and an old one is
never half-updated. setup makes it; the service only reads it.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import tarfile
import zipfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from ._errors import NotRunning, RunshedError
from ._http import Http
from ._report import Report
from ._settings import Tool, WindowsSettings

BOOTSTRAP = "bootstrap.ps1"
PROBE = "probe.ps1"   # runshed test's checks, which bootstrap.ps1 -Probe runs
SCRIPTS = (BOOTSTRAP, PROBE)
NUGET_PROVIDER = "Microsoft.PackageManagement.NuGetProvider.dll"
RUSTUP_INIT = "rustup-init.exe"
TAR = ".tar.bz2"
PACKED = "files.tar"  # a .tar.bz2's files, for the bootstrap to unpack in the sandbox
DONE = ".complete"


@dataclass(frozen=True)
class Download:
    tool: Tool
    url: str
    file: str | None = None  # a single file kept under this name, not a zip to unpack

    @property
    def folder(self) -> str:
        return self.tool.name

    @property
    def kept(self) -> str:
        """Its name in the downloads folder."""
        if self.file:
            return f"{self.tool.sha256}{Path(self.file).suffix}"
        return f"{self.tool.sha256}{TAR if self.url.endswith(TAR) else '.zip'}"


def git_asset_version(tag_version: str) -> str:
    """Git for Windows' file names drop '.windows.1' from the tag and keep later builds' numbers: 2.56.1.windows.2 is
    Git-2.56.1.2-64-bit.tar.bz2."""
    base, _, build = tag_version.partition(".windows.")
    return base if build in ("", "1") else f"{base}.{build}"


def downloads(w: WindowsSettings) -> list[Download]:
    gh = "https://github.com"
    r, g, p, u, n, j, rs = w.runner, w.git, w.pwsh, w.uv, w.nuget, w.node, w.rustup
    return [
        Download(r, f"{gh}/actions/runner/releases/download/v{r.version}/actions-runner-win-x64-{r.version}.zip"),
        Download(g, f"{gh}/git-for-windows/git/releases/download/v{g.version}/"
                    f"Git-{git_asset_version(g.version)}-64-bit.tar.bz2"),
        Download(p, f"{gh}/PowerShell/PowerShell/releases/download/v{p.version}/PowerShell-{p.version}-win-x64.zip"),
        Download(u, f"{gh}/astral-sh/uv/releases/download/{u.version}/uv-x86_64-pc-windows-msvc.zip"),
        Download(n, f"https://cdn.oneget.org/providers/Microsoft.PackageManagement.NuGetProvider-{n.version}.dll",
                 file=NUGET_PROVIDER),
        Download(j, f"https://nodejs.org/dist/v{j.version}/node-v{j.version}-win-x64.zip"),
        Download(rs, f"https://static.rust-lang.org/rustup/archive/{rs.version}/x86_64-pc-windows-msvc/{RUSTUP_INIT}",
                 file=RUSTUP_INIT),
    ]


def script(name: str = BOOTSTRAP) -> bytes:
    """A script of payload/windows, with CRLF whatever the checkout or wheel it came from has: the tools folder's
    name hashes it."""
    data = resources.files("runshed").joinpath("payload", "windows", name).read_bytes()
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def tools_dir(data_dir: Path, w: WindowsSettings) -> Path:
    digest = hashlib.sha256()
    for tool in w.tools:
        digest.update(f"{tool.name}={tool.version}:{tool.sha256}\n".encode())
    for name in SCRIPTS:
        digest.update(script(name))
    return data_dir / "windows-tools" / digest.hexdigest()[:12]


def ready(data_dir: Path, w: WindowsSettings) -> Path | None:
    """The tools folder, when setup has made it for the current pins and script."""
    folder = tools_dir(data_dir, w)
    return folder if (folder / DONE).is_file() else None


def _pack(data: bytes, into: Path) -> None:
    """A .tar.bz2 as one plain tar, which the bootstrap unpacks in each sandbox. Each file is checked by tarfile's
    data filter: none may be outside the folder, nor a link out of it or a device. Git for Windows' symbolic links
    are its Unix layer's (dev/fd to /proc/self/fd), which Git Bash provides itself: they're left out. Hard links
    (git's built-in commands) stay."""
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:bz2") as tar, tarfile.open(into, "w") as packed:
            for member in tar:
                if member.issym():
                    continue
                tarfile.data_filter(member, str(into.parent))
                packed.addfile(member, tar.extractfile(member) if member.isreg() else None)
    except tarfile.FilterError as e:
        raise RunshedError(f"the archive has a file outside its folder: {e}") from e


def _extract(data: bytes, into: Path) -> None:
    if data[:3] == b"BZh":  # a .tar.bz2, Git for Windows'
        into.mkdir(parents=True)
        _pack(data, into / PACKED)
        return
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.namelist():
            target = (into / member).resolve()
            if not target.is_relative_to(into.resolve()):
                raise RunshedError(f"the archive has a file outside its folder: {member}")
        archive.extractall(into)


def _download(http: Http, cache: Path, item: Download) -> bytes:
    """The tool's file, checked against its pin: from the downloads folder when it's there (a new bootstrap script
    needs no new download), else from its release."""
    kept = cache / item.kept
    if kept.is_file():
        data = kept.read_bytes()
        if hashlib.sha256(data).hexdigest() == item.tool.sha256:
            return data
    answer = http.request("GET", item.url, timeout=900, headers={"Accept": "application/octet-stream"})
    if not answer.ok:
        raise NotRunning(f"downloading {item.url}: HTTP {answer.status}")
    got = hashlib.sha256(answer.body).hexdigest()
    if got != item.tool.sha256:
        raise RunshedError(f"{item.url} has sha256 {got}, not the pinned {item.tool.sha256}: nothing was unpacked")
    kept.write_bytes(answer.body)
    return answer.body


def prepare(http: Http, data_dir: Path, w: WindowsSettings, report: Report) -> Path:
    """Downloads, checks and unpacks each tool into the tools folder (once), then removes older folders."""
    folder = tools_dir(data_dir, w)
    if (folder / DONE).is_file():
        report.good(f"Windows tools ready ({folder})")
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    cache = data_dir / "downloads"
    cache.mkdir(exist_ok=True)
    for item in downloads(w):
        target = folder / item.folder
        if target.is_dir():
            shutil.rmtree(target)
        data = _download(http, cache, item)
        if item.file is None:
            _extract(data, target)
        else:
            target.mkdir(parents=True)
            (target / item.file).write_bytes(data)
        report.good(f"{item.tool.name} {item.tool.version}: checked and {'unpacked' if item.file is None else 'kept'}")
    for name in SCRIPTS:
        (folder / name).write_bytes(script(name))
    (folder / DONE).write_text("ok\n", encoding="utf-8")
    for old in folder.parent.iterdir():
        if old != folder and old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    pinned = {item.kept for item in downloads(w)}
    for old in cache.iterdir():  # downloads of older pins
        if old.name not in pinned:
            old.unlink(missing_ok=True)
    report.good(f"Windows tools ready ({folder})")
    return folder
