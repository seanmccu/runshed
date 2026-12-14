"""Linux jobs in sbx (Docker Sandboxes): each job gets a new microVM made from a template, deleted when it ends.

setup builds the template once per set of pins: a throwaway sandbox from the pinned base image (sbx's shell image,
with Docker inside), where payload/linux/build.sh adds the runner and what GitHub's Ubuntu runners have that the
image lacks; sbx template save keeps it. Each job's sandbox is made from it in about 5 seconds, with no host folder.

Its network is sbx's policy, enforced outside the VM: what sbx's global rules allow (GitHub, package registries),
nothing else, so never the PC, the home network or the tailnet. That's why the job may run as a user with sudo, as on
GitHub's runners. runshed adds no rule of its own. A secret set for every sandbox would reach jobs, so Linux jobs
don't run while one exists.

sbx stops a sandbox once nothing is attached to it, so the runner runs attached (sbx exec) until its job is done.
"""

from __future__ import annotations

import hashlib
import json
import re
from importlib.resources import files
from typing import Any

from ._errors import CommandFailed, NotRunning, RunshedError
from ._report import Report
from ._runner import Check, Completed, Runner, checks
from ._settings import LinuxSettings, System

TEMPLATE_REPO = "runshed-linux"
REGISTRY = "docker.io/library/"  # where sbx keeps saved templates
RUNNER = "/home/agent/actions-runner/run.sh"
BUILD_SECONDS = 1800
_JIT = re.compile(r"[A-Za-z0-9+/=]+")


def build_script() -> str:
    """payload/linux/build.sh, with LF line endings whatever the checkout did: bash in the sandbox needs them."""
    return files("runshed").joinpath("payload/linux/build.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def probe_script() -> str:
    """payload/linux/probe.sh, runshed test's checks, with LF line endings."""
    return files("runshed").joinpath("payload/linux/probe.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def template_tag(linux: LinuxSettings) -> str:
    """The template for these pins and this build script: a new pin or script means a new template."""
    digest = hashlib.sha256()
    for part in (linux.base_image, linux.runner.version, linux.runner.sha256, linux.shellcheck.version,
                 linux.shellcheck.sha256, build_script()):
        digest.update(part.encode("utf-8") + b"\0")
    return f"{TEMPLATE_REPO}:{digest.hexdigest()[:12]}"


def _json(done: Completed, what: str) -> Any:
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise RunshedError(f"{what} didn't give JSON: {done.stdout.strip()[:200]}") from None


class SbxLinux:
    system = System.LINUX

    def __init__(self, runner: Runner, linux: LinuxSettings) -> None:
        self._runner = runner
        self._linux = linux

    def _sbx(self, *args: str, timeout: float = 120, check: bool = True, input: str | None = None) -> Completed:
        return self._runner.run(["sbx", *args], timeout=timeout, check=check, input=input)

    @property
    def template(self) -> str:
        return template_tag(self._linux)

    # ---- what's there ----

    def version(self) -> str | None:
        found = re.search(r"v?(\d+\.\d+\.\d+)", self._sbx("version", check=False, timeout=60).stdout)
        return found.group(1) if found else None

    def templates(self) -> set[str]:
        """Saved templates as repo:tag, without the registry."""
        data = _json(self._sbx("template", "ls", "--json", timeout=60), "sbx template ls")
        return {f"{str(t.get('repository', '')).removeprefix(REGISTRY)}:{t.get('tag', '')}"
                for t in data if isinstance(t, dict)} if isinstance(data, list) else set()

    def global_secrets(self) -> list[str]:
        """Secrets sbx hands to every sandbox: they would reach CI jobs."""
        data = _json(self._sbx("secret", "ls", "--global", "--json", timeout=60), "sbx secret ls")
        found: list[str] = []
        if isinstance(data, dict):
            for key in ("secrets", "custom_secrets"):
                for s in data.get(key) or []:
                    if isinstance(s, dict):
                        found.append(str(s.get("name") or s.get("env") or "?"))
        return found

    def ready(self) -> str | None:
        try:
            self._sbx("ls", timeout=60)
        except NotRunning:
            return "sbx isn't installed (install Docker Sandboxes, then run sbx login)"
        except CommandFailed as e:
            return f"sbx ls failed (run sbx login?): {e.output.strip()[:200]}"
        secrets = self.global_secrets()
        if secrets:
            return (f"sbx has secrets for every sandbox ({', '.join(secrets)}), which jobs would get: scope them to "
                    "their sandbox (sbx secret set --sandbox <name>) or remove them")
        if self.template not in self.templates():
            return "its template isn't built for the current pins (run runshed setup)"
        return None

    # ---- the template ----

    def build(self, report: Report) -> None:
        """Builds the template for the current pins, unless it's there; removes older ones."""
        version = self.version()
        if version != self._linux.sbx_version:
            report.warn(f"sbx {version or '(unknown version)'} is installed; runshed is tested with "
                        f"{self._linux.sbx_version}")
        secrets = self.global_secrets()
        if secrets:
            raise RunshedError(f"sbx has secrets for every sandbox ({', '.join(secrets)}), which CI jobs would get. "
                                 "Scope them to their sandbox (sbx secret set --sandbox <name>) or remove them, then "
                                 "run runshed setup again")
        tag = self.template
        if tag not in self.templates():
            self._build(tag)
            report.good(f"template {tag} built from {self._linux.base_image.split('@')[0]}")
        else:
            report.good(f"template {tag} ready")
        for old in sorted(t for t in self.templates() if t.startswith(f"{TEMPLATE_REPO}:") and t != tag):
            done = self._sbx("template", "rm", "--force", REGISTRY + old, check=False, timeout=300)
            if done.ok:
                report.good(f"removed the old template {old}")
            else:
                report.warn(f"couldn't remove the old template {old}: {(done.stderr or done.stdout).strip()[:200]}")

    def _build(self, tag: str) -> None:
        name = f"runshed-build-{tag.rsplit(':', 1)[1]}"
        self._sbx("rm", "-f", name, check=False)  # one a failed build left
        self._sbx("create", "--name", name, "--no-progress", "-t", self._linux.base_image, "shell",
                  timeout=BUILD_SECONDS)
        try:
            r, s = self._linux.runner, self._linux.shellcheck
            done = self._sbx("exec", "-i", name, "sudo", "bash", "-s", "--", r.version, r.sha256, s.version, s.sha256,
                             input=build_script(), check=False, timeout=BUILD_SECONDS)
            if not done.ok or "template ready" not in done.stdout:
                tail = (done.stderr.strip() or done.stdout.strip())[-600:]
                raise RunshedError(f"building the Linux template failed ({done.returncode}): {tail}")
            self._sbx("stop", name, timeout=300)
            self._sbx("--no-input", "template", "save", name, REGISTRY + tag, timeout=BUILD_SECONDS)
        finally:
            self._sbx("rm", "-f", name, check=False, timeout=300)

    # ---- each job ----

    def boot(self, name: str) -> str:
        self._sbx("create", "--name", name, "--no-progress", "-t", REGISTRY + self.template,
                  "--cpus", str(self._linux.cpus), "--memory", f"{self._linux.memory_mb}m", "shell", timeout=300)
        return name

    def run(self, handle: str, jit_config: str, timeout: float) -> int:
        if not _JIT.fullmatch(jit_config):
            raise RunshedError("the runner's JIT config has characters it shouldn't")
        try:
            done = self._sbx("exec", handle, RUNNER, "--jitconfig", jit_config, check=False, timeout=timeout)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"sandbox {handle}: the job ran over {timeout / 60:g} minutes") from e
        return done.returncode

    def probe(self, handle: str, timeout: float) -> list[Check]:
        """runshed test's checks in the sandbox, as the user a job runs as."""
        try:
            done = self._sbx("exec", "-i", handle, "bash", "-s", input=probe_script(), check=False, timeout=timeout)
        except CommandFailed as e:  # the timeout
            raise RunshedError(f"sandbox {handle}: the checks ran over {timeout / 60:g} minutes") from e
        return checks(done)

    def destroy(self, handle: str) -> None:
        self._sbx("rm", "-f", handle, check=False, timeout=300)


def setup(linux: SbxLinux, report: Report) -> bool:
    """The template built for the current pins. Returns False: no reboot is needed."""
    report.section("Linux template (sbx)")
    try:
        linux.build(report)
    except NotRunning:
        raise RunshedError("sbx isn't installed: install Docker Sandboxes and run sbx login, or serve Windows "
                             "only ([service] systems = [\"windows\"] in your config.toml)") from None
    return False

