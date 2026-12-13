"""Files only you can read, in this tool's home folder: the GitHub App's key."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def private_dir(path: Path) -> Path:
    """Makes a folder only you can read (mode 700 outside Windows; on Windows the home folder is under your
    profile, which only you, administrators and SYSTEM can read)."""
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """Writes a file only you can read, replacing it in one step."""
    private_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)
