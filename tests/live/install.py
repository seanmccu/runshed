"""The runshed a run tests, when it isn't this checkout's: a release from PyPI, a branch, tag or commit of this repo, or
a wheel, installed in a venv of its own that the run deletes."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from machines import RELEASE, ROOT, Runshed, needed

# What git says of a name: the commit it is, or None when it's no branch, tag or commit of this repo
Resolve = Callable[[str], "str | None"]


@dataclass(frozen=True)
class Source:
    """What --runshed names, and how to install it."""

    kind: str                          # "release", "wheel" or "git"
    spec: str                          # runshed==<version>, the wheel's path, or the commit
    about: str                         # for the report
    release: tuple[int, ...] | None    # the release it is, if it is one


PYPI = "https://pypi.org/pypi/runshed/json"


def last_release(url: str = PYPI) -> str:
    """The newest release of runshed on PyPI."""
    with urllib.request.urlopen(url, timeout=30) as answer:
        version = str(json.load(answer)["info"]["version"])
    if not RELEASE.fullmatch(version):
        raise SystemExit(f"PyPI's newest runshed is {version!r}, which isn't a release")
    return version


def git_resolve(what: str) -> str | None:
    done = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{what}^{{commit}}"],
                          capture_output=True, encoding="utf-8", check=False)
    return done.stdout.strip() or None if done.returncode == 0 else None


def source(what: str, resolve: Resolve = git_resolve) -> Source:
    """What to install for --runshed what: a release, such as 0.4.0; a wheel, such as one uv build makes; or a
    branch, tag or commit of this repo (a v<release> tag counts as that release)."""
    if RELEASE.fullmatch(what):
        return Source("release", f"runshed=={what}", f"{what} from PyPI", needed(what)[0])
    if what.endswith(".whl"):
        wheel = Path(what).resolve()
        if not wheel.is_file():
            raise SystemExit(f"--runshed {what}: there is no such wheel")
        return Source("wheel", str(wheel), f"the wheel {wheel.name}", None)
    commit = resolve(what)
    if commit is None:
        raise SystemExit(f"--runshed {what} is no release, wheel, branch, tag or commit of this repo")
    tagged = what.startswith("v") and RELEASE.fullmatch(what[1:]) is not None
    return Source("git", commit, f"{what} at {commit[:12]}", needed(what[1:])[0] if tagged else None)


# How old a package from PyPI must be, as pyproject.toml's exclude-newer has it for this checkout's
OLD_ENOUGH = "14 days"


def pip_install(uv: str, python: Path, spec: str) -> list[str]:
    """The command that installs a runshed and what it needs: only packages that are OLD_ENOUGH, since they run beside
    the App's key, but any runshed, whose release may be a day old. Without the project's settings, which would leave
    that release out."""
    return [uv, "--no-config", "pip", "install", "--quiet", "--python", str(python), "--exclude-newer", OLD_ENOUGH,
            "--exclude-newer-package", "runshed=0 days", spec]


def install(what: str, folder: Path, resolve: Resolve = git_resolve) -> Runshed:
    """Installs what --runshed names in a venv in folder, and checks that the venv imports it."""
    found = source(what, resolve)
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv is None:
        raise SystemExit("there is no uv, which installs the runshed to test")
    spec = found.spec
    if found.kind == "git":
        archive = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", found.spec],
                                 capture_output=True, check=True)
        spec = tempfile.mkdtemp(prefix="source-", dir=folder)
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as files:
            files.extractall(spec, filter="data")
    venv = folder / "venv"
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    for command in ([uv, "--no-config", "venv", "--quiet", "--python", sys.executable, str(venv)],
                    pip_install(uv, python, spec)):
        done = subprocess.run(command, cwd=folder, capture_output=True, encoding="utf-8", check=False)
        if done.returncode:
            raise SystemExit(f"couldn't install runshed {what}:\n{done.stdout}{done.stderr}")
    # From a folder of its own, so that this checkout's can't be the one it imports
    imported = subprocess.run([str(python), "-I", "-c", "import runshed; print(runshed.__file__)"], cwd=folder,
                              capture_output=True, encoding="utf-8", check=False)
    where = imported.stdout.strip()
    if not where or not Path(where).resolve().is_relative_to(venv.resolve()):
        raise SystemExit(f"runshed {what} isn't the one its venv imports:\n{imported.stdout}{imported.stderr}")
    return Runshed(str(python), found.about, found.release)
