"""tests/check_repo.py's checks of the agent skills and their pointers (each way they can fail, and --fix), of
the example container's pins, of uv's version, and of the links between the docs."""

from __future__ import annotations

import re
from pathlib import Path

import check_repo as check
import pytest

SKILL = "---\nname: {name}\ndescription: Do it. Use when asked.\n---\n\n# Steps\n\n1. Do it.\n"


def test_the_example_containers_pins_pass_as_they_are() -> None:
    assert check.container_problems(check.DOCKERFILE.read_text(encoding="utf-8")) == []


def test_the_example_container_needs_digests_and_the_base_images_date() -> None:
    dockerfile = check.DOCKERFILE.read_text(encoding="utf-8")
    base = dockerfile.split("FROM ubuntu:", 1)[1].split("@", 1)[0]
    # What Renovate's pull request for a newer base image changes: the tag (and its digest), not SNAPSHOT
    newer = dockerfile.replace(f"FROM ubuntu:{base}@", "FROM ubuntu:noble-20991231@")
    assert check.container_problems(newer) == [
        f"examples/container/Dockerfile: SNAPSHOT is {base[6:14]}, but the base image is from 20991231: set "
        "SNAPSHOT=20991231T000000Z"]
    unpinned = dockerfile.replace(f"FROM ubuntu:{base}@sha256:", "FROM ubuntu@nope:")
    assert any("is not pinned by tag and digest" in p for p in check.container_problems(unpinned))


@pytest.mark.parametrize("changed", check.UV_PINS)
def test_uv_is_one_version_wherever_it_is_pinned(tmp_path: Path, changed: str) -> None:
    for name in check.UV_PINS:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((check.ROOT / name).read_text(encoding="utf-8"), encoding="utf-8")
    assert check.uv_problems(tmp_path) == []
    text = (tmp_path / changed).read_text(encoding="utf-8")
    pin = re.search(check.UV_PINS[changed], text, re.MULTILINE)
    assert pin is not None
    (tmp_path / changed).write_text(text[:pin.start(1)] + "9." + text[pin.start(1):], encoding="utf-8")
    found = check.uv_problems(tmp_path)
    assert len(found) == 1 and f"9.{pin.group(1)} in {changed}" in found[0]
    (tmp_path / changed).write_text("", encoding="utf-8")
    assert f"(none) in {changed}" in check.uv_problems(tmp_path)[0]


def _skill(root: Path, name: str = "do-it", content: str = SKILL) -> Path:
    """A skill with its pointer, as --fix writes it. Returns the pointer."""
    path = root / ".agents" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(content.format(name=name), encoding="utf-8")
    check.fix_pointers(root)
    return root / ".claude" / "skills" / name / "SKILL.md"


def test_fix_writes_a_pointer_that_passes(tmp_path: Path) -> None:
    assert check.skill_problems(tmp_path) == [] and check.fix_pointers(tmp_path) == []
    pointer = _skill(tmp_path)
    assert pointer.read_bytes().decode() == (
        "---\nname: do-it\ndescription: Do it. Use when asked.\n---\n\n"
        "Read `.agents/skills/do-it/SKILL.md` from the top of the repo and follow it.\n"
        "Links in that file are relative to its own folder.\n")
    assert check.skill_problems(tmp_path) == []
    assert check.fix_pointers(tmp_path) == []


def test_a_pointer_checked_out_with_crlf_passes(tmp_path: Path) -> None:
    pointer = _skill(tmp_path)
    pointer.write_bytes(pointer.read_bytes().replace(b"\n", b"\r\n"))
    assert check.skill_problems(tmp_path) == [] and check.fix_pointers(tmp_path) == []


def test_a_skill_needs_a_pointer_and_a_pointer_a_skill(tmp_path: Path) -> None:
    pointer = _skill(tmp_path)
    pointer.unlink()
    found = check.skill_problems(tmp_path)
    assert len(found) == 1 and "the pointer to .agents/skills/do-it is missing" in found[0]
    assert check.fix_pointers(tmp_path) == [".claude/skills/do-it/SKILL.md"]
    (tmp_path / ".agents" / "skills" / "do-it" / "SKILL.md").unlink()
    (tmp_path / ".agents" / "skills" / "do-it").rmdir()
    found = check.skill_problems(tmp_path)
    assert len(found) == 1 and "there is no skill .agents/skills/do-it" in found[0]
    assert check.fix_pointers(tmp_path) == [] and pointer.exists()


@pytest.mark.parametrize(("old", "new", "problem"), [
    ("name: do-it", "name: other", "its name isn't the one in"),
    ("description: Do it.", "description: Do that.", "its description isn't the one in"),
    ("Use when asked.", "Use when asked.\n  Or not.", "its description isn't the one in"),
    ("and follow it.", "and follow it. Or don't.", "its text isn't the fixed one"),
    ("---\nname", "name", "has no settings"),
])
def test_a_pointer_that_differs_fails_until_fix_writes_it(tmp_path: Path, old: str, new: str, problem: str) -> None:
    pointer = _skill(tmp_path)
    good = pointer.read_text(encoding="utf-8")
    pointer.write_text(good.replace(old, new), encoding="utf-8")
    found = check.skill_problems(tmp_path)
    assert len(found) == 1 and problem in found[0]
    assert check.fix_pointers(tmp_path) == [".claude/skills/do-it/SKILL.md"]
    assert pointer.read_text(encoding="utf-8") == good


@pytest.mark.parametrize(("content", "problem"), [
    (SKILL.replace("{name}", "other"), "its name has to be its folder's, do-it"),
    (SKILL.replace("name: {name}\n", ""), "has no name"),
    (SKILL.replace(" Do it. Use when asked.", ""), "has no description"),
    ("# Steps\n", "doesn't start with its settings"),
])
def test_a_skill_that_is_wrong_itself_fails_and_gets_no_pointer(tmp_path: Path, content: str, problem: str) -> None:
    pointer = _skill(tmp_path, content=content)
    assert problem in check.skill_problems(tmp_path)[0]
    assert not pointer.exists()


def test_a_pointers_own_settings_are_allowed_and_kept(tmp_path: Path) -> None:
    pointer = _skill(tmp_path)
    own = pointer.read_text(encoding="utf-8").replace("asked.\n---", "asked.\ndisable-model-invocation: true\n---")
    pointer.write_text(own, encoding="utf-8")
    assert check.skill_problems(tmp_path) == [] and check.fix_pointers(tmp_path) == []
    skill = tmp_path / ".agents" / "skills" / "do-it" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("Do it.", "Do it all."), encoding="utf-8")
    assert len(check.skill_problems(tmp_path)) == 1
    assert check.fix_pointers(tmp_path) == [".claude/skills/do-it/SKILL.md"]
    assert pointer.read_text(encoding="utf-8") == own.replace("Do it.", "Do it all.")


def test_the_docs_pass_as_they_are() -> None:
    assert check.doc_problems(check.ROOT) == []


def _docs(root: Path, readme: str, page: str = "# Setup\n\n## What `setup` does\n") -> None:
    (root / "docs").mkdir()
    (root / "docs" / "setup.md").write_text(page, encoding="utf-8")
    (root / "README.md").write_text(readme, encoding="utf-8")


def test_a_link_needs_its_file_and_heading(tmp_path: Path) -> None:
    _docs(tmp_path, f"[a]({check.GITHUB}docs/setup.md#what-setup-does)\n[b]({check.GITHUB}docs/setup.md#gone)\n"
                    f"[c]({check.GITHUB}docs/gone.md)\n")
    assert check.doc_problems(tmp_path) == [
        "README.md:2: links to #gone, which setup.md has no heading for",
        "README.md:3: links to docs/gone.md, which doesn't exist"]


def test_the_readme_links_by_full_address_and_the_pages_relatively(tmp_path: Path) -> None:
    _docs(tmp_path, "[a](docs/setup.md)\n", "# Setup\n\n[back](../README.md) [here](#setup)\n")
    assert check.doc_problems(tmp_path) == [
        f"README.md:1: links to docs/setup.md, which is broken on PyPI: use {check.GITHUB}docs/setup.md"]


def test_a_page_nothing_links_to_fails(tmp_path: Path) -> None:
    _docs(tmp_path, "# runshed\n")
    assert check.doc_problems(tmp_path) == ["docs/setup.md: neither README.md nor CONTRIBUTING.md links to it"]
