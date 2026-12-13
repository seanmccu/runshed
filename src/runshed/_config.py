"""Reading the settings, in layers from lowest to highest:

1. the package's defaults, defaults/config.toml: what works for anyone, and the pins (the only layer that sets them);
2. the owner's config.toml: the file --config or <TOOL>_CONFIG names, else config.toml in the tool's home folder
   (~/.<tool>, or the folder <TOOL>_HOME names) when there is one;
3. environment variables, one per setting: <TOOL>_<SECTION>_<KEY>, like RUNSHED_LINUX_MAX for [linux] max. A
   variable's value reads like the text of a setting: a list is space-separated;
4. the few command-line switches that set one.

Settings are TOML tables, merged one key at a time: a key the owner's file sets replaces the default's, a list
included. A setting is named by its path, ("linux", "max") or "linux.max".
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._errors import SettingsError

CONFIG_NAME = "config.toml"
# Pins stay in the package's defaults, where Renovate and CI check them: the owner's file and environment variables
# can't change a setting whose last name is one of these
PINNED = re.compile(r"image|tag|image_tag|version|commit|\w*sha256")
_BARE = re.compile(r"[A-Za-z0-9_-]+")

Key = tuple[str, ...]


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()


def key_of(path: str | Key) -> Key:
    """("linux", "max") from "linux.max"; a tuple is taken as it is (for a name with a dot)."""
    return tuple(path.split(".")) if isinstance(path, str) else path


def dotted(key: Key) -> str:
    """The name as TOML writes it: linux.max, or a quoted part for a name that needs it: a."b/c".d"""
    return ".".join(k if _BARE.fullmatch(k) else json.dumps(k) for k in key)


def env_name(prefix: str, key: Key) -> str:
    """The environment variable for a setting: <prefix>_LINUX_MAX for ("linux", "max")."""
    return "_".join([prefix, *(re.sub(r"[^A-Za-z0-9]+", "_", k).upper() for k in key)])


def is_pin(key: Key) -> bool:
    return bool(key) and bool(PINNED.fullmatch(key[-1]))


def flatten(table: Mapping[str, Any], parent: Key = ()) -> dict[Key, Any]:
    """{("linux", "max"): 2, ...}: every value that isn't a table, by its path."""
    found: dict[Key, Any] = {}
    for name, value in table.items():
        if isinstance(value, dict):
            found.update(flatten(value, (*parent, name)))
        else:
            found[(*parent, name)] = value
    return found


def read(path: Path) -> dict[Key, Any]:
    try:
        return flatten(tomllib.loads(path.read_text(encoding="utf-8")))
    except OSError as e:
        raise SettingsError([f"can't read {path}: {e.strerror or e}"]) from e
    except tomllib.TOMLDecodeError as e:
        raise SettingsError([f"{path} is not TOML: {e}"]) from e


def find_config(explicit: Path | None, env_var: str, home: Path,
                environ: Mapping[str, str] = os.environ) -> Path | None:
    """The owner's config.toml: the file given (--config), else the one env_var names, else config.toml in the home
    folder when there is one, else None (the defaults alone). A file that's named must be there, so a typo doesn't
    quietly leave every setting at its default."""
    if explicit is not None:
        if not explicit.is_file():
            raise SettingsError([f"{explicit} does not exist"])
        return explicit.resolve()
    named = environ.get(env_var)
    if named:
        path = Path(named)
        if not path.is_file():
            raise SettingsError([f"{env_var} names {path}, which does not exist"])
        return path.resolve()
    path = home / CONFIG_NAME
    return path.resolve() if path.is_file() else None


def pin_target(defaults: Path, command: str) -> Path:
    """The defaults file pin writes: the package's own, only in a checkout of the project, where git tracks it: an
    installed tool's copy would be lost on update."""
    if len(defaults.parents) < 4 or not (defaults.parents[3] / "pyproject.toml").is_file():
        raise SettingsError([f"{command} pin writes the defaults in a checkout of the project, and this {command} is "
                             f"installed ({defaults}). Run it in a checkout: uv run {command} pin"])
    return defaults


def set_value(text: str, key: Key, value: str) -> str:
    """The defaults file's text with one string setting changed in place, keeping its comments (what pin writes).
    The setting must be there, as key = "value" in its table."""
    *tables, name = key
    lines = text.split("\n")
    table: tuple[str, ...] = ()
    for i, line in enumerate(lines):
        header = re.fullmatch(r"\s*\[([^\[\]]+)\]\s*(#.*)?", line)
        if header:
            table = key_of(header.group(1).strip().replace('"', ""))
            continue
        match = re.fullmatch(r'(\s*' + re.escape(name) + r'\s*=\s*)"[^"]*"(.*)', line)
        if match and table == tuple(tables):
            lines[i] = f'{match.group(1)}{json.dumps(value)}{match.group(2)}'
            return "\n".join(lines)
    raise SettingsError([f"the defaults have no {dotted(key)} to change"])


@dataclass(frozen=True)
class Loaded:
    defaults: Path                   # the package's defaults
    config: Path | None              # the owner's config.toml read on top, if any
    values: dict[Key, Any]           # both, the owner's winning
    personal: frozenset[Key]         # the settings the owner's file sets


def load(defaults: Path, config: Path | None) -> Loaded:
    """The defaults with the owner's config.toml on top. A pin there is refused."""
    values = read(defaults)
    personal = read(config) if config else {}
    pins = sorted(k for k in personal if is_pin(k))
    if pins:
        raise SettingsError([f"{config} sets {dotted(k)}: pins stay in {defaults}" for k in pins])
    return Loaded(defaults, config, {**values, **personal}, frozenset(personal))


class Values:
    """Typed reads of the settings, collecting every problem so they can all be reported at once. An environment
    variable (prefix_SECTION_KEY) wins over the files, except for a pin."""

    def __init__(self, values: Mapping[Key, Any], source: Path | str = CONFIG_NAME, prefix: str = "",
                 environ: Mapping[str, str] | None = None) -> None:
        self.values = dict(values)
        self.source = str(source)
        self.prefix = prefix
        env = environ if environ is not None else {}
        self.environ = {k: v for k, v in env.items() if prefix and k.startswith(prefix + "_")}
        self.problems: list[str] = []
        self.used: set[Key] = set()           # the settings read so far
        self.env_used: set[str] = set()       # the environment variables read so far

    def problem(self, text: str) -> None:
        self.problems.append(text)

    def check(self) -> None:
        """Raises SettingsError with every problem found so far."""
        if self.problems:
            raise SettingsError(self.problems)

    def _get(self, path: str | Key) -> tuple[Any, str]:
        """The value and the name to show for it: the environment variable's when one sets it."""
        key = key_of(path)
        self.used.add(key)
        if self.prefix:
            env = env_name(self.prefix, key)
            if env in self.environ:
                self.env_used.add(env)
                if is_pin(key):
                    self.problem(f"{env} would change {dotted(key)}, a pin: pins stay in {self.source}")
                else:
                    return self.environ[env], env
        return self.values.get(key, MISSING), dotted(key)

    def name(self, path: str | Key) -> str:
        """How to name a setting in a message: its environment variable when one sets it."""
        key = key_of(path)
        env = env_name(self.prefix, key) if self.prefix else ""
        return env if env in self.environ and not is_pin(key) else dotted(key)

    def children(self, path: str | Key) -> tuple[str, ...]:
        """The names in a table: from the files, in order."""
        key = key_of(path)
        names: dict[str, None] = {}
        for k in self.values:
            if len(k) > len(key) and k[:len(key)] == key:
                names[k[len(key)]] = None
        return tuple(names)

    def unused(self, keys: frozenset[Key], where: Path | str) -> None:
        """A problem for each of keys nothing has read: a misspelt name in the owner's file would otherwise leave the
        setting at its default without a word."""
        for key in sorted(keys - self.used):
            self.problem(f"{where} sets {dotted(key)}, which isn't one of these settings (or isn't used with them)")

    def unused_env(self, reserved: frozenset[str] = frozenset()) -> None:
        """A problem for each prefix_ environment variable that names no setting (reserved: the tool's others)."""
        for env in sorted(set(self.environ) - self.env_used - reserved):
            self.problem(f"the environment variable {env} isn't one of these settings")

    def has(self, path: str | Key) -> bool:
        value, _ = self._get(path)
        if value is MISSING:
            return False
        return bool(value.strip()) if isinstance(value, str) else bool(value) or value == 0

    def text(self, path: str | Key, *, required: bool = True, default: str = "") -> str:
        value, name = self._get(path)
        if value is MISSING:
            if required:
                self.problem(f"{self.source} has no {name}")
            return default
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        if not isinstance(value, str):
            self.problem(f"{name} must be text, in quotes")
            return default
        if required and not value.strip():
            self.problem(f"{name} is empty")
        return value or default

    def words(self, path: str | Key, *, required: bool = False) -> tuple[str, ...]:
        """A list: a TOML array of text, or (in an environment variable) words separated by spaces."""
        value, name = self._get(path)
        if value is MISSING:
            if required:
                self.problem(f"{self.source} has no {name}")
            return ()
        if isinstance(value, str) and name != dotted(key_of(path)):   # from an environment variable
            found = tuple(value.split())
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            found = tuple(item.strip() for item in value if item.strip())
        else:
            self.problem(f'{name} must be a list of text, like ["a", "b"]')
            return ()
        if required and not found:
            self.problem(f"{name} is empty")
        return found

    def match(self, path: str | Key, pattern: str, what: str, *, required: bool = True) -> str:
        value = self.text(path, required=required)
        if value and not re.fullmatch(pattern, value):
            self.problem(f"{self.name(path)}: '{value}' is not {what}")
        return value

    def optional_integer(self, path: str | Key, *, minimum: int = 1, maximum: int | None = None) -> int | None:
        """None when the setting is missing or "" (empty)."""
        value, name = self._get(path)
        return self._integer(value, name, minimum, maximum)

    def _integer(self, value: Any, name: str, minimum: int, maximum: int | None) -> int | None:
        if value is MISSING or value == "":
            return None
        if isinstance(value, str) and re.fullmatch(r"\s*\d+\s*", value):
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum or (
                maximum is not None and value > maximum):
            upper = f" and at most {maximum}" if maximum is not None else ""
            self.problem(f"{name} must be a whole number of at least {minimum}{upper}, not '{value}'")
            return None
        return value

    def integer(self, path: str | Key, *, minimum: int = 1, maximum: int | None = None) -> int:
        """A required whole number (0 when it is missing or wrong: check() then fails)."""
        value, name = self._get(path)
        if value is MISSING:
            self.problem(f"{self.source} has no {name}")
            return 0
        if value == "":
            self.problem(f"{name} is empty")
            return 0
        return self._integer(value, name, minimum, maximum) or 0

    def port(self, path: str | Key) -> int:
        return self.integer(path, minimum=1, maximum=65535)

    def optional_port(self, path: str | Key) -> int | None:
        return self.optional_integer(path, minimum=1, maximum=65535)

    def number(self, path: str | Key) -> float:
        """A required number above 0, like 2 or 0.5 (0 when it is missing or wrong: check() then fails)."""
        value, name = self._get(path)
        if value is MISSING:
            self.problem(f"{self.source} has no {name}")
            return 0.0
        if isinstance(value, str) and re.fullmatch(r"\s*\d+(\.\d+)?\s*", value):
            value = float(value)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            self.problem(f"{name} must be a number above 0, not '{value}'")
            return 0.0
        return float(value)

    def boolean(self, path: str | Key) -> bool:
        """A required true or false: a TOML boolean, or (in an environment variable) true or false."""
        value, name = self._get(path)
        if value is MISSING:
            self.problem(f"{self.source} has no {name}")
            return False
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            value = value.strip().lower() == "true"
        if not isinstance(value, bool):
            self.problem(f"{name} must be true or false, not '{value}'")
            return False
        return value

    def choice(self, path: str | Key, options: tuple[str, ...], *, required: bool = True, default: str = "") -> str:
        value = self.text(path, required=required, default=default)
        if value and value not in options:
            self.problem(f"{self.name(path)} must be one of {', '.join(options)}, not '{value}'")
        return value
