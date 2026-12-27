from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).parent))

from runshed import _config, _github, _service, _windows  # noqa: E402
from runshed._settings import DEFAULTS, PREFIX, Settings, settings_from_values  # noqa: E402

_DEFAULTS = _config.read(DEFAULTS)
_BY_ENV = {_config.env_name(PREFIX, key): key for key in _DEFAULTS}


def make_settings(platform: str = "win32", **values: str) -> Settings:
    """The defaults with two repos, serving Windows only unless values say otherwise (Linux has its own tests).
    values: settings by their environment variable's name, like RUNSHED_LINUX_MAX="3", pins included (written
    into the defaults, as pin would); a list's items separated by spaces."""
    base: dict[_config.Key, Any] = dict(_DEFAULTS)
    given = {"RUNSHED_GITHUB_REPOS": "me/one me/two",
             "RUNSHED_SERVICE_SYSTEMS": "windows" if platform == "win32" else "", **values}
    environ: dict[str, str] = {}
    for name, value in given.items():
        key = _BY_ENV.get(name)
        if key is None:
            environ[name] = value   # not a setting: its problem is reported, as for a stray variable
        else:
            base[key] = value.split() if isinstance(_DEFAULTS[key], list) else value
    return settings_from_values(base, platform=platform, environ=environ)


@pytest.fixture(autouse=True)
def no_runshed_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts without this computer's RUNSHED_ variables: its config.toml, home folder, settings and trace.
    A command a test runs reads the real environment."""
    for name in [name for name in os.environ if name.startswith(f"{PREFIX}_")]:
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def own_log() -> Iterator[None]:
    """Each test starts without the handlers another test gave runshed's logger, whose files are closed."""
    yield
    logger = logging.getLogger("runshed")
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    logger.setLevel(logging.NOTSET)


@pytest.fixture(autouse=True)
def systemd_marker(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """systemd runs the computer, whatever the tests run on: the marker _service.systemd_running looks for is
    there. A test of a container removes it (rmdir)."""
    marker = tmp_path_factory.mktemp("run") / "systemd-system"
    marker.mkdir()
    monkeypatch.setattr(_service, "SYSTEMD", marker)
    return marker


@pytest.fixture(autouse=True)
def no_classic_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """This computer has no Windows Sandbox of the old kind, whatever the tests run on."""
    monkeypatch.setattr(_windows, "CLASSIC_SANDBOX", tmp_path / "no-such" / "WindowsSandbox.exe")


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture(scope="session")
def pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


@pytest.fixture
def app(tmp_path: Path, pem: str) -> _github.StoredApp:
    return _github.store(tmp_path, 42, pem)
