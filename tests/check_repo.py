#!/usr/bin/env python3
"""Repo rules from AGENTS.md that a script can check. Run from anywhere: python tests/check_repo.py

- the defaults (config.toml) pin every tool by exact version and sha256, and every image by digest
- git's index stores text files with the line endings .gitattributes gives them
- what runs in Windows PowerShell 5.1 (the payload's .ps1) is ASCII
- no key files are tracked
- the paths the docs (README.md, CONTRIBUTING.md, AGENTS.md, SECURITY.md, docs/ and the agent skills) name exist,
  and their links work: to a file that exists, and to a heading it has
- the README, which PyPI shows too, links to this repo's files by their full address; it or CONTRIBUTING.md links to
  every page in docs/
- each '# renovate:' comment is matched by one of renovate.json's custom managers, so no pin goes unwatched
- the example container (examples/container/Dockerfile) pins each image by tag and digest, takes Ubuntu's packages
  from the base image's date
- uv is one version in CI, publish.yml, the build backend (uv_build in pyproject.toml) and the example container
- every agent skill (.agents/skills/<name>/SKILL.md) has its pointer for Claude Code (.claude/skills/<name>/SKILL.md),
  with the same name and description and the fixed text. --fix writes the pointers
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "src" / "runshed" / "defaults" / "config.toml"
RENOVATE = ROOT / "renovate.json"
DOCKERFILE = ROOT / "examples" / "container" / "Dockerfile"
# Where uv's version is pinned. The Windows jobs' uv, in the defaults, is a pin of its own
UV_PINS = {
    ".github/workflows/ci.yml": r"^\s*UV_VERSION: (\S+)$",
    ".github/workflows/publish.yml": r"^\s*UV_VERSION: (\S+)$",
    "pyproject.toml": r'"uv_build==([^"]+)"',
    "examples/container/Dockerfile": r"^COPY --from=ghcr\.io/astral-sh/uv:(\S+)@",
}
RENOVATE_COMMENT = re.compile(r"^[ \t]*# renovate:", re.MULTILINE)
DOC_PATH = re.compile(r"`((?:src|tests|examples|\.github)/[A-Za-z0-9_./-]+)`")
# A Markdown link to a file here, a heading, or both
LINK = re.compile(r"\]\((?!https?:|mailto:)([^)#\s]*)(?:#([^)\s]+))?\)")
# The same by its address on GitHub, as the README links, since PyPI shows it too
GITHUB = "https://github.com/seanmccu/runshed/blob/main/"
GITHUB_LINK = re.compile(r"\]\(" + re.escape(GITHUB) + r"([^)#\s]+)(?:#([^)\s]+))?\)")
SKILLS = ".agents/skills"      # the real skills, which most coding agents read
POINTERS = ".claude/skills"    # Claude Code reads only this folder
POINTER_TEXT = """Read `{skill}` from the top of the repo and follow it.
Links in that file are relative to its own folder.
"""
FIX = "run: uv run python tests/check_repo.py --fix"
failures: list[str] = []


def fail(text: str) -> None:
    failures.append(text)


def tracked() -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()


def _flatten(table: dict[str, object], parent: str = "") -> dict[str, object]:
    found: dict[str, object] = {}
    for name, value in table.items():
        key = f"{parent}.{name}" if parent else name
        found.update(_flatten(value, key) if isinstance(value, dict) else {key: value})
    return found


def check_pins() -> None:
    for key, value in _flatten(tomllib.loads(CONFIG.read_text(encoding="utf-8"))).items():
        name = key.rsplit(".", 1)[-1]
        if name == "version" and not re.fullmatch(r"\d+(\.\d+)+(\.windows\.\d+)?", str(value)):
            fail(f"{CONFIG.name}: {key} is not an exact version: {value!r}")
        if name.endswith("sha256") and not re.fullmatch(r"[0-9a-f]{64}", str(value)):
            fail(f"{CONFIG.name}: {key} is not a sha256: {value!r}")
        if name == "image" and not re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", str(value)):
            fail(f"{CONFIG.name}: {key} is not pinned by digest: {value!r}")


def check_line_endings() -> None:
    out = subprocess.run(["git", "ls-files", "--eol"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for row in out.splitlines():
        index, _, _, path = row.split(None, 3)
        if index.startswith("i/") and "crlf" in index and not path.endswith(".ps1"):
            fail(f"{path}: stored with CRLF (git add --renormalize)")


def check_ascii_powershell(files: list[str]) -> None:
    for path in (f for f in files if f.endswith(".ps1")):
        try:
            (ROOT / path).read_bytes().decode("ascii")
        except UnicodeDecodeError:
            fail(f"{path}: not ASCII (Windows PowerShell 5.1 reads files without a BOM as ANSI)")


def check_no_keys(files: list[str]) -> None:
    for path in files:
        if path.endswith((".pem", ".key")):
            fail(f"{path}: a key file is tracked")


def docs(root: Path) -> list[str]:
    """The Markdown files people and agents read: the top folder's, docs/ and the agent skills."""
    skills = [f"{SKILLS}/{name}/SKILL.md" for name in skill_names(root, SKILLS)]
    pages = sorted(f"docs/{path.name}" for path in (root / "docs").glob("*.md"))
    return [doc for doc in ("README.md", "CONTRIBUTING.md", "AGENTS.md", "SECURITY.md", *pages, *skills)
            if (root / doc).is_file()]


def headings(content: str) -> set[str]:
    """A Markdown file's headings as GitHub names them in links: "What `setup` does" is #what-setup-does."""
    prose = re.sub(r"(?ms)^```.*?^```", "", content)
    return {re.sub(r"[^\w\- ]", "", found.lower()).strip().replace(" ", "-")
            for found in re.findall(r"(?m)^#+ (.+?)\s*$", prose)}


def link_problems(root: Path, name: str, content: str) -> list[str]:
    """Links between the docs: the file is there, and the heading is in it. The README's go by their full address."""
    problems = []
    for number, line in enumerate(content.splitlines(), 1):
        for found in (*LINK.finditer(line), *GITHUB_LINK.finditer(line)):
            if found.re is GITHUB_LINK:
                path = root / found.group(1)
            else:
                path = (root / name).parent / found.group(1) if found.group(1) else root / name
                if name == "README.md" and found.group(1):
                    problems.append(f"{name}:{number}: links to {found.group(1)}, which is broken on PyPI: use "
                                    f"{GITHUB}{found.group(1)}")
            if not path.exists():
                problems.append(f"{name}:{number}: links to {found.group(1)}, which doesn't exist")
            elif (found.group(2) and path.suffix == ".md"
                  and found.group(2) not in headings(path.read_text(encoding="utf-8"))):
                problems.append(f"{name}:{number}: links to #{found.group(2)}, which {path.name} has no heading for")
    return problems


def unlinked_pages(root: Path) -> list[str]:
    """Pages in docs/ that neither the README nor CONTRIBUTING.md links to: nobody would find them."""
    texts = [(root / name).read_text(encoding="utf-8") for name in ("README.md", "CONTRIBUTING.md")
             if (root / name).is_file()]
    linked = {found.group(1) for content in texts for pattern in (LINK, GITHUB_LINK)
              for found in pattern.finditer(content)}
    return [f"docs/{path.name}: neither README.md nor CONTRIBUTING.md links to it"
            for path in sorted((root / "docs").glob("*.md")) if f"docs/{path.name}" not in linked]


def doc_problems(root: Path) -> list[str]:
    problems: list[str] = []
    for doc in docs(root):
        content = (root / doc).read_text(encoding="utf-8")
        problems += [f"{doc} names {found}, which doesn't exist"
                     for found in DOC_PATH.findall(content) if not (root / found.rstrip("/")).exists()]
        problems += link_problems(root, doc, content)
    return problems + unlinked_pages(root)


def _python_regex(pattern: str) -> re.Pattern[str]:
    """A Renovate (JavaScript) regex in Python: named groups are (?<name>...) there, (?P<name>...) here."""
    return re.compile(re.sub(r"\(\?<(?=[A-Za-z])", "(?P<", pattern.removeprefix("/").removesuffix("/")))


def check_renovate(files: list[str]) -> None:
    managers = json.loads(RENOVATE.read_text(encoding="utf-8")).get("customManagers", [])
    for path in files:
        try:
            text = (ROOT / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        comments = len(RENOVATE_COMMENT.findall(text))
        if not comments:
            continue
        found = sum(len(_python_regex(match).findall(text))
                    for manager in managers
                    if any(_python_regex(f).search(path) for f in manager.get("managerFilePatterns", []))
                    for match in manager.get("matchStrings", []))
        if found != comments:
            fail(f"{path}: {comments} '# renovate:' comments, but renovate.json's managers match {found}")


def container_problems(dockerfile: str) -> list[str]:
    """The example container's pins: each image by tag and digest (Renovate updates both), and Ubuntu's packages from
    the snapshot of the base image's date (Renovate changes the tag only: the date follows by hand)."""
    name = "examples/container/Dockerfile"
    problems = [f"{name}: {image} is not pinned by tag and digest"
                for image in re.findall(r"^(?:FROM\s+|COPY --from=)(\S+)", dockerfile, re.MULTILINE)
                if not re.fullmatch(r"[^@\s]+:[^@\s]+@sha256:[0-9a-f]{64}", image)]
    base = re.search(r"^FROM ubuntu:noble-(\d{8})(?:\.\d+)?@", dockerfile, re.MULTILINE)
    snapshot = re.search(r"^ARG SNAPSHOT=(\d{8})T000000Z$", dockerfile, re.MULTILINE)
    if base is None or snapshot is None:
        problems.append(f"{name}: no FROM ubuntu:noble-<yyyymmdd>@sha256:... and ARG SNAPSHOT=<yyyymmdd>T000000Z")
    elif base.group(1) != snapshot.group(1):
        problems.append(f"{name}: SNAPSHOT is {snapshot.group(1)}, but the base image is from {base.group(1)}: set "
                        f"SNAPSHOT={base.group(1)}T000000Z")
    return problems


def uv_problems(root: Path) -> list[str]:
    """uv is one version wherever UV_PINS has it (Renovate's uv group changes them together)."""
    pins = {name: re.search(pattern, (root / name).read_text(encoding="utf-8"), re.MULTILINE)
            for name, pattern in UV_PINS.items()}
    versions = {name: found.group(1) if found else "(none)" for name, found in pins.items()}
    if len(set(versions.values())) == 1 and "(none)" not in versions.values():
        return []
    return ["uv isn't one version: " + ", ".join(f"{version} in {name}" for name, version in versions.items())]


def skill_names(root: Path, folder: str) -> list[str]:
    return sorted(path.name for path in (root / folder).glob("*") if path.is_dir())


def read_skill(path: Path) -> tuple[dict[str, str], str] | None:
    """A SKILL.md's settings and the text below them, or None when it has no settings. Each setting is kept as it is
    written, with the lines that continue it, so two files can be compared without reading YAML."""
    if not path.is_file():
        return None
    found = re.match(r"---\n(.*?\n)---\n(.*)", path.read_text(encoding="utf-8"), re.DOTALL)
    if found is None:
        return None
    settings: dict[str, str] = {}
    key = ""
    for line in found.group(1).splitlines():
        if start := re.match(r"([\w-]+):", line):
            key = start.group(1)
            settings[key] = line
        elif key:
            settings[key] += "\n" + line
    return settings, found.group(2).strip("\n") + "\n"


def own_problems(name: str, settings: dict[str, str]) -> list[str]:
    """What is wrong with a real skill's own settings: without them there is nothing to write its pointer from."""
    path = f"{SKILLS}/{name}/SKILL.md"
    found = [f"{path}: has no {key}" for key in ("name", "description")
             if not settings.get(key, "").partition(":")[2].strip()]
    if not found and settings["name"].partition(":")[2].strip().strip("\"'") != name:
        found.append(f"{path}: its name has to be its folder's, {name}")
    return found


def skill_problems(root: Path) -> list[str]:
    """Each skill and its pointer match. A pointer may have settings of its own, which only Claude Code has."""
    problems: list[str] = []
    skills = skill_names(root, SKILLS)
    for name in skills:
        real = f"{SKILLS}/{name}/SKILL.md"
        skill = read_skill(root / real)
        if skill is None:
            problems.append(f"{real}: missing, or doesn't start with its settings between two --- lines")
            continue
        problems += own_problems(name, skill[0])
        path = f"{POINTERS}/{name}/SKILL.md"
        pointer = read_skill(root / path)
        if pointer is None:
            problems.append(f"{path}: the pointer to {SKILLS}/{name} is missing, or has no settings ({FIX})")
            continue
        problems += [f"{path}: its {key} isn't the one in {real} ({FIX})"
                     for key in ("name", "description") if pointer[0].get(key) != skill[0].get(key)]
        if pointer[1] != POINTER_TEXT.format(skill=real):
            problems.append(f"{path}: its text isn't the fixed one ({FIX})")
    problems += [f"{POINTERS}/{name}: there is no skill {SKILLS}/{name} for it. Put the skill there, or delete this"
                 for name in skill_names(root, POINTERS) if name not in skills]
    return problems


def fix_pointers(root: Path) -> list[str]:
    """Writes each skill's pointer, keeps the settings only the pointer has, and returns the ones that changed. It
    skips a skill that is wrong itself, and deletes nothing."""
    written: list[str] = []
    for name in skill_names(root, SKILLS):
        skill = read_skill(root / SKILLS / name / "SKILL.md")
        if skill is None or own_problems(name, skill[0]):
            continue
        path = root / POINTERS / name / "SKILL.md"
        own = (read_skill(path) or ({}, ""))[0]
        settings = {**{key: skill[0][key] for key in ("name", "description")},
                    **{key: value for key, value in own.items() if key not in ("name", "description")}}
        content = "\n".join(["---", *settings.values(), "---", "",
                             POINTER_TEXT.format(skill=f"{SKILLS}/{name}/SKILL.md")])
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
            written.append(f"{POINTERS}/{name}/SKILL.md")
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="Checks the repo rules from AGENTS.md that a script can check.")
    parser.add_argument("--fix", action="store_true",
                        help=f"first write the pointers in {POINTERS} to the skills in {SKILLS}")
    if parser.parse_args().fix:
        for path in fix_pointers(ROOT):
            print(f"wrote {path}")
    files = tracked()
    check_pins()
    check_line_endings()
    check_ascii_powershell(files)
    check_no_keys(files)
    failures.extend(doc_problems(ROOT))
    check_renovate(files)
    failures.extend(container_problems(DOCKERFILE.read_text(encoding="utf-8")))
    failures.extend(uv_problems(ROOT))
    failures.extend(skill_problems(ROOT))
    for text in failures:
        print(f"FAIL {text}")
    print("repo rules: all passed" if not failures else f"repo rules: {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
