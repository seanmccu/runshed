"""runshed pin: each tool's newest release that is at least 14 days old, with its file's sha256 as GitHub publishes it
(rustup's: by its git tag's date, with the sha256 its project publishes; Node.js's: the newest of the pinned major
version, from nodejs.org), the Linux base image's newest daily build at least 14 days old, and the macOS base image's
latest build once it is 14 days old, by digest, written to the package's defaults/config.toml (in a checkout). Also
when the pinned Actions runner stops getting jobs, which test and the service check."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import _config
from ._config import Key, dotted
from ._errors import GitHubError, SettingsError
from ._http import Http
from ._report import Report
from ._settings import MACOS_IMAGE_KEY, Settings
from ._tools import git_asset_version

MIN_AGE = timedelta(days=14)
RUNNER_LIFE = timedelta(days=63)   # GitHub stops sending jobs to a runner this long after a newer release
RUNNER_STOP = timedelta(days=61)   # the service stops taking jobs this long after, two days before GitHub stops
API = "https://api.github.com"
HUB = "https://hub.docker.com/v2"
NODE_DIST = "https://nodejs.org/dist"
BASE_IMAGE_KEY: Key = ("linux", "image")
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
UPLOADED = "org.cirruslabs.tart.upload-time"   # when Cirrus Labs pushed a Tart image
_DAILY = re.compile(r"\d{8}-[0-9a-f]{40}")   # sbx's daily builds: <yyyymmdd>-<commit>
_TAG_COMMENT = re.compile(r"(# renovate: datasource=docker tag=)\d{8}-[0-9a-f]{40}")   # the Linux image's


@dataclass(frozen=True)
class PinnedTool:
    repo: str
    version_key: Key
    sha_key: Key
    version: Callable[[str], str]        # release tag -> the version the defaults keep
    asset: Callable[[str], str]          # that version -> the file's name


TOOLS = (
    PinnedTool("actions/runner", ("runner", "version"), ("runner", "win_x64_sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"actions-runner-win-x64-{v}.zip"),
    PinnedTool("git-for-windows/git", ("windows", "git", "version"), ("windows", "git", "sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"Git-{git_asset_version(v)}-64-bit.tar.bz2"),
    PinnedTool("PowerShell/PowerShell", ("windows", "pwsh", "version"), ("windows", "pwsh", "sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"PowerShell-{v}-win-x64.zip"),
    PinnedTool("actions/runner", ("runner", "version"), ("runner", "linux_x64_sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"actions-runner-linux-x64-{v}.tar.gz"),
    PinnedTool("actions/runner", ("runner", "version"), ("runner", "linux_arm64_sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"actions-runner-linux-arm64-{v}.tar.gz"),
    PinnedTool("koalaman/shellcheck", ("linux", "shellcheck", "version"),
               ("linux", "shellcheck", "sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"shellcheck-v{v}.linux.x86_64.tar.xz"),
    PinnedTool("koalaman/shellcheck", ("linux", "shellcheck", "version"),
               ("linux", "shellcheck", "arm64_sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"shellcheck-v{v}.linux.aarch64.tar.xz"),
    PinnedTool("docker/sbx-releases", ("linux", "sbx", "version"), ("linux", "sbx", "deb_sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: "DockerSandboxes-linux-amd64-ubuntu2404.deb"),
    PinnedTool("astral-sh/uv", ("windows", "uv", "version"), ("windows", "uv", "sha256"),
               lambda tag: tag, lambda v: "uv-x86_64-pc-windows-msvc.zip"),
    PinnedTool("actions/runner", ("runner", "version"), ("runner", "osx_arm64_sha256"),
               lambda tag: tag.removeprefix("v"), lambda v: f"actions-runner-osx-arm64-{v}.tar.gz"),
    PinnedTool("openai/tart", ("macos", "tart", "version"), ("macos", "tart", "sha256"),
               lambda tag: tag, lambda v: "tart.tar.gz"),
    PinnedTool("openai/softnet", ("macos", "softnet", "version"), ("macos", "softnet", "sha256"),
               lambda tag: tag, lambda v: "softnet.tar.gz"),
)


@dataclass(frozen=True)
class TaggedTool:
    """A tool released by a git tag (X.Y.Z), with no GitHub release: its date is the tag's, and its sha256 comes from
    the file its project publishes next to the download."""

    repo: str
    version_key: Key
    sha_key: Key
    sha256_url: Callable[[str], str]   # a version -> its sha256 file


RUSTUP = TaggedTool("rust-lang/rustup", ("linux", "rustup", "version"), ("linux", "rustup", "sha256"),
                    lambda v: f"https://static.rust-lang.org/rustup/archive/{v}/x86_64-unknown-linux-gnu/"
                              "rustup-init.sha256")
ARM64_RUSTUP = TaggedTool("rust-lang/rustup", ("linux", "rustup", "version"), ("linux", "rustup", "arm64_sha256"),
                          lambda v: f"https://static.rust-lang.org/rustup/archive/{v}/aarch64-unknown-linux-gnu/"
                                    "rustup-init.sha256")
WINDOWS_RUSTUP = TaggedTool("rust-lang/rustup", ("windows", "rustup", "version"), ("windows", "rustup", "sha256"),
                            lambda v: f"https://static.rust-lang.org/rustup/archive/{v}/x86_64-pc-windows-msvc/"
                                      "rustup-init.exe.sha256")
TAGGED = (RUSTUP, ARM64_RUSTUP, WINDOWS_RUSTUP)


@dataclass(frozen=True)
class NodeTool:
    """Node.js: nodejs.org lists its releases and their dates, and publishes the sha256s of each one's files."""

    repo: str
    version_key: Key
    sha_key: Key
    asset: Callable[[str], str]   # a version -> the file's name


NODE = NodeTool("nodejs/node", ("windows", "node", "version"), ("windows", "node", "sha256"),
                lambda v: f"node-v{v}-win-x64.zip")
_RELEASE_TAG = re.compile(r"\d+\.\d+\.\d+")


@dataclass(frozen=True)
class Pin:
    tool: PinnedTool | TaggedTool | NodeTool
    version: str
    sha256: str
    published: datetime


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def releases(http: Http, repo: str) -> list[dict[str, object]]:
    answer = http.request("GET", f"{API}/repos/{repo}/releases?per_page=50", timeout=30,
                          headers={"Accept": "application/vnd.github+json"})
    if not answer.ok:
        raise GitHubError(f"GitHub, releases of {repo}: HTTP {answer.status}")
    data = answer.json()
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def newest(http: Http, tool: PinnedTool, now: datetime) -> Pin:
    """The tool's newest release (not a draft or pre-release) at least MIN_AGE old, with its file's digest."""
    for release in releases(http, tool.repo):
        if release.get("draft") or release.get("prerelease") or not isinstance(release.get("published_at"), str):
            continue
        published = _when(str(release["published_at"]))
        if now - published < MIN_AGE:
            continue
        return _pin_of(tool, release, tool.version(str(release.get("tag_name", ""))), published)
    raise GitHubError(f"{tool.repo} has no release at least {MIN_AGE.days} days old")


def release_of(http: Http, tool: PinnedTool, version: str) -> Pin:
    """The tool's release of the given version, with its file's digest: pin --checksums, after Renovate changed the
    version and not its sha256."""
    for release in releases(http, tool.repo):
        if release.get("draft") or tool.version(str(release.get("tag_name", ""))) != version:
            continue
        published = release.get("published_at")
        return _pin_of(tool, release, version, _when(published) if isinstance(published, str) else now())
    raise GitHubError(f"{tool.repo} has no release {version} among its last 50")


def _pin_of(tool: PinnedTool, release: dict[str, object], version: str, published: datetime) -> Pin:
    name = tool.asset(version)
    assets = release.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        digest = asset.get("digest") if isinstance(asset, dict) else None
        if isinstance(asset, dict) and asset.get("name") == name and isinstance(digest, str):
            if digest.startswith("sha256:"):
                return Pin(tool, version, digest.removeprefix("sha256:"), published)
    raise GitHubError(f"{tool.repo} {version} has no {name} with a sha256 digest")


def _github(http: Http, path: str) -> Any:
    answer = http.request("GET", f"{API}/{path}", timeout=30, headers={"Accept": "application/vnd.github+json"})
    if not answer.ok:
        raise GitHubError(f"GitHub, {path}: HTTP {answer.status}")
    return answer.json()


def tag_date(http: Http, repo: str, name: str) -> datetime:
    """When the tag was made: an annotated tag's own date, else its commit's."""
    ref = _github(http, f"repos/{repo}/git/ref/tags/{name}")
    target = ref.get("object") if isinstance(ref, dict) else None
    if not isinstance(target, dict) or not isinstance(target.get("sha"), str):
        raise GitHubError(f"GitHub, {repo} tag {name}: no object")
    annotated = target.get("type") == "tag"
    data = _github(http, f"repos/{repo}/git/{'tags' if annotated else 'commits'}/{target['sha']}")
    who = data.get("tagger" if annotated else "committer") if isinstance(data, dict) else None
    if not isinstance(who, dict) or not isinstance(who.get("date"), str):
        raise GitHubError(f"GitHub, {repo} tag {name}: no date")
    return _when(who["date"])


def tagged_sha256(http: Http, tool: TaggedTool, version: str) -> str:
    """The sha256 the tool's project publishes for version: the file's first word."""
    url = tool.sha256_url(version)
    answer = http.request("GET", url, timeout=30)
    words = answer.text.split() if answer.ok else []
    if not words or not re.fullmatch(r"[0-9a-f]{64}", words[0]):
        raise GitHubError(f"{url} gave no sha256 (HTTP {answer.status})")
    return words[0]


def newest_tagged(http: Http, tool: TaggedTool, now: datetime) -> Pin:
    """The tool's newest X.Y.Z tag at least MIN_AGE old, with its sha256."""
    tags = _github(http, f"repos/{tool.repo}/tags?per_page=50")
    names = {str(t.get("name")) for t in tags if isinstance(t, dict)} if isinstance(tags, list) else set()
    for name in sorted((n for n in names if _RELEASE_TAG.fullmatch(n)), key=_version_order, reverse=True):
        published = tag_date(http, tool.repo, name)
        if now - published >= MIN_AGE:
            return Pin(tool, name, tagged_sha256(http, tool, name), published)
    raise GitHubError(f"{tool.repo} has no tag at least {MIN_AGE.days} days old")


def tagged_of(http: Http, tool: TaggedTool, version: str) -> Pin:
    """The pinned version's sha256: pin --checksums, after Renovate changed the version."""
    return Pin(tool, version, tagged_sha256(http, tool, version), tag_date(http, tool.repo, version))


def node_releases(http: Http) -> dict[str, datetime]:
    """Node.js's releases (X.Y.Z, so no pre-release), each with its date."""
    answer = http.request("GET", f"{NODE_DIST}/index.json", timeout=30)
    data = answer.json() if answer.ok else None
    if not isinstance(data, list):
        raise GitHubError(f"nodejs.org, Node.js's releases: HTTP {answer.status}")
    found = {str(r.get("version", "")).removeprefix("v"): r.get("date") for r in data if isinstance(r, dict)}
    return {version: _when(date).replace(tzinfo=UTC) for version, date in found.items()
            if _RELEASE_TAG.fullmatch(version) and isinstance(date, str)}


def node_sha256(http: Http, version: str) -> str:
    """The sha256 of the version's file, from the release's SHASUMS256.txt: '<sha256>  <file>' lines."""
    url, name = f"{NODE_DIST}/v{version}/SHASUMS256.txt", NODE.asset(version)
    answer = http.request("GET", url, timeout=30)
    for line in answer.text.splitlines() if answer.ok else []:
        words = line.split()
        if len(words) == 2 and words[1] == name and re.fullmatch(r"[0-9a-f]{64}", words[0]):
            return words[0]
    raise GitHubError(f"{url} gave no sha256 of {name} (HTTP {answer.status})")


def newest_node(http: Http, pinned: str, now: datetime) -> Pin:
    """Node.js's newest release at least MIN_AGE old with the pinned version's major: another major is chosen by
    hand."""
    major = _version_order(pinned)[0]
    old_enough = {version: date for version, date in node_releases(http).items()
                  if _version_order(version)[0] == major and now - date >= MIN_AGE}
    if not old_enough:
        raise GitHubError(f"{NODE.repo} has no {major}.x release at least {MIN_AGE.days} days old")
    version = max(old_enough, key=_version_order)
    return Pin(NODE, version, node_sha256(http, version), old_enough[version])


def node_of(http: Http, version: str) -> Pin:
    """The pinned version's sha256: pin --checksums, after Renovate changed the version."""
    published = node_releases(http).get(version)
    if published is None:
        raise GitHubError(f"{NODE.repo} has no release {version}")
    return Pin(NODE, version, node_sha256(http, version), published)


def _version_order(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


@dataclass(frozen=True)
class NewerRunner:
    """The first Actions runner release after the pinned one: GitHub stops sending jobs to the pinned runner
    RUNNER_LIFE after it came out."""

    pinned: str
    version: str
    published: datetime

    @property
    def refused(self) -> datetime:
        """When GitHub stops sending jobs to the pinned runner."""
        return self.published + RUNNER_LIFE

    @property
    def stops(self) -> datetime:
        """When the service stops taking jobs, so none is queued for a runner GitHub won't use."""
        return self.published + RUNNER_STOP


def newer_runner(http: Http, pinned: str) -> NewerRunner | None:
    """The runner's first release (not a draft or pre-release, any age) after the pinned version, or None while the
    pinned one is the newest. The first, not the newest: GitHub's clock starts when the pinned one stops being the
    newest."""
    found: NewerRunner | None = None
    for release in releases(http, "actions/runner"):
        if release.get("draft") or release.get("prerelease") or not isinstance(release.get("published_at"), str):
            continue
        version = str(release.get("tag_name", "")).removeprefix("v")
        if _version_order(version) <= _version_order(pinned):
            continue
        published = _when(str(release["published_at"]))
        if found is None or published < found.published:
            found = NewerRunner(pinned, version, published)
    return found


def read(config: Path) -> dict[Key, object]:
    """The defaults' settings, by key."""
    try:
        return dict(_config.flatten(tomllib.loads(config.read_text(encoding="utf-8"))))
    except tomllib.TOMLDecodeError as e:
        raise SettingsError([f"{config} is not TOML: {e}"]) from e


def _set(config: Path, text: str, key: Key, value: str, changed: list[str]) -> str:
    """text with key set to value, noting the change; the key must be in the defaults already."""
    try:
        current = _config.flatten(tomllib.loads(text)).get(key)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError([f"{config} is not TOML: {e}"]) from e
    if current == value:
        return text
    changed.append(f"{_config.dotted(key)} = {value}")
    return _config.set_value(text, key, value)


def _save(config: Path, text: str) -> None:
    with open(config, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write(config: Path, pins: list[Pin]) -> list[str]:
    """Writes the pins into the defaults, keeping their comments; returns what changed."""
    text = config.read_text(encoding="utf-8")
    changed: list[str] = []
    for pin in pins:
        for key, value in ((pin.tool.version_key, pin.version), (pin.tool.sha_key, pin.sha256)):
            text = _set(config, text, key, value, changed)
    _save(config, text)
    return changed


@dataclass(frozen=True)
class ImagePin:
    image: str           # repo@sha256:...
    tag: str
    published: datetime


def newest_image(http: Http, image: str, now: datetime) -> ImagePin:
    """The image's newest daily build at least MIN_AGE old, from Docker Hub's tag list. image: the pinned one."""
    repo = image.split("@", 1)[0]
    namespace, _, name = repo.removeprefix("docker.io/").partition("/")
    answer = http.request("GET", f"{HUB}/namespaces/{namespace}/repositories/{name}/tags?page_size=100"
                          "&ordering=last_updated", timeout=30)
    data = answer.json() if answer.ok else None
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise GitHubError(f"Docker Hub, tags of {repo}: HTTP {answer.status}")
    for tag in results:
        if not isinstance(tag, dict) or not _DAILY.fullmatch(str(tag.get("name", ""))):
            continue
        pushed, digest = tag.get("tag_last_pushed"), tag.get("digest")
        if not isinstance(pushed, str) or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}",
                                                                                            digest):
            continue
        when = _when(pushed)
        if now - when >= MIN_AGE:
            return ImagePin(f"{repo}@{digest}", str(tag["name"]), when)
    raise GitHubError(f"{repo} has no daily build at least {MIN_AGE.days} days old among its last 100 tags")


def newest_tart_image(http: Http, image: str, now: datetime) -> ImagePin | None:
    """The macOS image's latest build, when it is at least MIN_AGE old; None while it is newer (Cirrus Labs keeps
    only the latest tag, so an older build can't be found by date: run pin again later). image: the pinned one,
    <registry>/<name>@sha256:..., on ghcr.io."""
    repo = image.split("@", 1)[0]
    registry, _, name = repo.partition("/")
    token = http.request("GET", f"https://{registry}/token?scope=repository:{name}:pull", timeout=30)
    data = token.json() if token.ok else None
    if not isinstance(data, dict) or not isinstance(data.get("token"), str):
        raise GitHubError(f"{registry}, a token to read {name}: HTTP {token.status}")
    answer = http.request("GET", f"https://{registry}/v2/{name}/manifests/latest", timeout=60,
                          headers={"Authorization": f"Bearer {data['token']}", "Accept": OCI_MANIFEST})
    manifest = answer.json() if answer.ok else None
    digest = {k.lower(): v for k, v in answer.headers.items()}.get("docker-content-digest", "")
    annotations = manifest.get("annotations") if isinstance(manifest, dict) else None
    uploaded = annotations.get(UPLOADED) if isinstance(annotations, dict) else None
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or not isinstance(uploaded, str):
        raise GitHubError(f"{repo}:latest: HTTP {answer.status}, without a digest or {UPLOADED}")
    when = _when(uploaded)
    return ImagePin(f"{repo}@{digest}", "latest", when) if now - when >= MIN_AGE else None


def write_image(config: Path, pin: ImagePin, key: Key = BASE_IMAGE_KEY) -> list[str]:
    """Writes the image pin into the defaults, and the Linux image's build tag into the Renovate comment above it, so
    Renovate looks for builds after it; returns what changed."""
    text = config.read_text(encoding="utf-8")
    changed: list[str] = []
    text = _set(config, text, key, pin.image, changed)
    if not changed:
        return []
    if key == BASE_IMAGE_KEY:
        text = _TAG_COMMENT.sub(rf"\g<1>{pin.tag}", text)
    _save(config, text)
    return changed


def now() -> datetime:
    return datetime.now(UTC)


# ---- runshed pin ----

def pin(http: Http, settings: Settings, config: Path, *, dry_run: bool, report: Report) -> None:
    """Writes the newest pins into config (runshed pin): each tool's newest release and each base image's newest
    build, each at least MIN_AGE old."""
    report.section("Pins")
    pins = ([newest(http, tool, now()) for tool in TOOLS] + [newest_tagged(http, tool, now()) for tool in TAGGED]
            + [newest_node(http, settings.windows.node.version, now())])
    for p in pins:
        report.say(f"{dotted(p.tool.version_key)} = {p.version} ({p.published:%Y-%m-%d})")
    image = newest_image(http, settings.linux.base_image, now())
    report.say(f"{dotted(BASE_IMAGE_KEY)} = {image.image} ({image.tag}, {image.published:%Y-%m-%d})")
    # The defaults' own image, never settings': a user's config.toml may set another, which must not end up here
    macos = newest_tart_image(http, str(read(config).get(MACOS_IMAGE_KEY, "")), now())
    if macos is None:
        report.say(f"{dotted(MACOS_IMAGE_KEY)}: kept; its latest build is under {MIN_AGE.days} "
                   "days old")
    else:
        report.say(f"{dotted(MACOS_IMAGE_KEY)} = {macos.image} ({macos.published:%Y-%m-%d})")
    if dry_run:
        return
    changed = write(config, pins) + write_image(config, image)
    if macos is not None:
        changed += write_image(config, macos, MACOS_IMAGE_KEY)
    report.good(f"wrote {len(changed)} changes to {config}" if changed else "already current")
    for change in changed:
        report.say(f"changed {change}")



def checksums(http: Http, config: Path, *, dry_run: bool, report: Report) -> None:
    """Renovate changes a tool's version and not its sha256: this writes the sha256 published for the
    version pinned. A dry run fails on each one that isn't its version's (CI's check)."""
    report.section("Checksums")
    pinned = read(config)
    pins = ([release_of(http, tool, str(pinned.get(tool.version_key, ""))) for tool in TOOLS]
            + [tagged_of(http, tool, str(pinned.get(tool.version_key, ""))) for tool in TAGGED]
            + [node_of(http, str(pinned.get(NODE.version_key, "")))])
    wrong = [p for p in pins if pinned.get(p.tool.sha_key) != p.sha256]
    if dry_run:
        for p in wrong:
            report.bad(f"{dotted(p.tool.sha_key)} isn't {p.tool.repo} {p.version}'s: run runshed pin "
                       "--checksums and commit the defaults")
        if not wrong:
            report.good(f"each of the {len(pins)} sha256s is its version's")
        return
    changed = write(config, pins)
    report.good(f"wrote {len(changed)} sha256s to {config}" if changed else "each sha256 is its version's")
    for change in changed:
        report.say(f"changed {change}")
