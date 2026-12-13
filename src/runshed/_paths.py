"""Where runshed keeps its own files on this computer: its home folder, ~/.runshed. It holds the owner's
config.toml (when it's there rather than elsewhere) and everything runshed makes: the App's key, the tools, the VMs,
the service's state and its log."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def home_dir(app: str, env_var: str, environ: Mapping[str, str] = os.environ) -> Path:
    """The tool's home folder: the one env_var (<TOOL>_HOME) names, else ~/.<app> (%USERPROFILE%\\.<app> on Windows,
    which the Claude desktop app shares with a real terminal, unlike %LOCALAPPDATA%)."""
    named = environ.get(env_var)
    return Path(named) if named else Path.home() / f".{app}"

