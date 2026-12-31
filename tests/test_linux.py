from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import make_settings
from fakes import FakeRunner, Script, done, missing

from runshed._errors import CommandFailed, RunshedError
from runshed._linux import (
    NO_POLICY,
    NOT_SIGNED_IN,
    PRIVATE,
    REGISTRY,
    LinuxHost,
    MacHost,
    SbxLinux,
    build_script,
    host_setup,
    probe_script,
    setup,
    template_tag,
)
from runshed._listener import HostListener
from runshed._report import Report
from runshed._runner import Completed
from runshed._settings import Names, System

LINUX = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux").linux
TAG = template_tag(LINUX)


def templates(*tags: str) -> str:
    return json.dumps([{"repository": REGISTRY + t.split(":")[0], "tag": t.split(":")[1]} for t in tags])


def no_secrets() -> str:
    """What sbx 0.56.0 really answers when it has none."""
    return json.dumps({"secrets": [], "custom_secrets": [], "shadowed_services": [], "env_only_count": 0})


def runner(*tags: str, secrets: str | None = None) -> FakeRunner:
    return (FakeRunner().on(["sbx", "version"], done(f"sbx version v{LINUX.sbx.version} abc"))
            .on(["sbx", "template", "ls"], done(templates(*tags)))
            .on(["sbx", "secret", "ls"], done(secrets or no_secrets())))


def texts(report: Report) -> list[str]:
    return [line.text for line in report.lines]


def test_the_template_tag_follows_the_pins_and_the_script() -> None:
    assert TAG.startswith("runshed-linux:") and len(TAG.split(":")[1]) == 12
    newer = LINUX.shellcheck.version + ".1"
    other = make_settings(RUNSHED_SERVICE_SYSTEMS="linux", RUNSHED_LINUX_SHELLCHECK_VERSION=newer).linux
    assert template_tag(other) != TAG
    rustup = make_settings(RUNSHED_SERVICE_SYSTEMS="linux", RUNSHED_LINUX_RUSTUP_SHA256="0" * 64).linux
    assert template_tag(rustup) != TAG
    # arm64 sandboxes have a template of their own, which follows the arm64 sha256s
    arm64 = replace(LINUX, arm64=True)
    assert template_tag(arm64) != TAG
    changed = replace(LINUX.rustup, arm64_sha256="0" * 64)
    assert template_tag(replace(arm64, rustup=changed)) != template_tag(arm64)
    assert template_tag(replace(LINUX, rustup=changed)) == TAG
    assert "\r" not in build_script() and build_script().startswith("#!/usr/bin/env bash\n")


def test_ready() -> None:
    assert SbxLinux(runner(TAG), LINUX).ready() is None
    assert "isn't built" in str(SbxLinux(runner("runshed-linux:old"), LINUX).ready())
    assert "isn't installed" in str(SbxLinux(FakeRunner().on(["sbx"], missing("sbx")), LINUX).ready())
    assert "sbx login" in str(SbxLinux(FakeRunner().on(["sbx", "ls"], done("not signed in", 1)), LINUX).ready())


SIGNED_OUT = done("", 1, "error: not signed in to Docker\n  try: sbx login\n   or: sbx daemon restart")


def test_an_ended_docker_sign_in_is_named_with_its_fix(tmp_path: Path) -> None:
    """What sbx 0.55.0 printed once Docker refused its sign-in (#84): one line, not sbx's three."""
    assert SbxLinux(runner(TAG).on(["sbx", "ls"], SIGNED_OUT), LINUX).ready() == NOT_SIGNED_IN
    other = str(SbxLinux(runner(TAG).on(["sbx", "ls"], done("", 1, "daemon not running")), LINUX).ready())
    assert other.startswith("sbx ls failed") and "daemon not running" in other
    for on_linux in (host(tmp_path), None):   # on Windows too: setup stops before building
        with pytest.raises(RunshedError, match="isn't signed in to Docker: run sbx login"):
            setup(SbxLinux(runner(TAG).on(["sbx", "ls"], SIGNED_OUT), LINUX, on_linux), Report())


def test_a_secret_for_every_sandbox_stops_linux_jobs() -> None:
    secrets = json.dumps({"secrets": [{"scope": "(global)", "name": "github"}],
                          "custom_secrets": [{"scope": "(global)", "env": "API_KEY"}]})
    why = str(SbxLinux(runner(TAG, secrets=secrets), LINUX).ready())
    assert "github, API_KEY" in why and "--sandbox" in why
    with pytest.raises(RunshedError, match="CI jobs would get"):
        SbxLinux(runner(secrets=secrets), LINUX).build(Report())


@pytest.mark.parametrize("answer", [no_secrets(), '{"secrets": [], "custom_secrets": []}', '{"secrets": []}',
                                    '{"secrets": null, "custom_secrets": null}',
                                    '{"secrets": [], "env_only_count": 1}'])   # a variable sbx hasn't imported
def test_an_empty_list_of_secrets_lets_linux_jobs_run(answer: str) -> None:
    assert SbxLinux(runner(TAG, secrets=answer), LINUX).ready() is None


@pytest.mark.parametrize("answer", [
    '[{"scope": "(global)", "name": "marker"}]', '{"secrets": ["marker"]}', '{"global": [{"name": "marker"}]}',
    '{"secrets": [], "global": [{"name": "marker"}]}', '{"secrets": {"name": "marker"}}',
    '{"secrets": [{"id": "marker"}]}', '{"secrets": [{"name": {"value": "marker"}}]}', '{"custom_secrets": []}',
    '{"secrets": [], "shadowed_services": ["marker"]}', '{"secrets": [], "env_only_count": ["marker"]}',
    '{}', '[]', 'null', 'SCOPE NAME marker'])
def test_linux_jobs_dont_run_when_sbxs_list_of_secrets_cant_be_read(answer: str) -> None:
    linux = SbxLinux(runner(TAG, secrets=answer), LINUX)
    why = str(linux.ready())
    assert "can't read sbx's list of secrets" in why and "marker" not in why
    with pytest.raises(RunshedError, match="can't read sbx's list of secrets") as raised:   # setup stops too
        linux.build(Report())
    assert "marker" not in str(raised.value)


def test_a_failed_list_of_secrets_is_an_error_without_its_text() -> None:
    fake = runner(TAG).on(["sbx", "secret", "ls"], done('{"secrets": [{"name": "marker"}]}', 1, "marker"))
    why = str(SbxLinux(fake, LINUX).ready())
    assert "sbx secret ls failed (exit 1)" in why and "marker" not in why


def test_odd_output_from_sbx_is_an_error() -> None:
    with pytest.raises(RunshedError, match="didn't give JSON"):
        SbxLinux(FakeRunner().on(["sbx", "template", "ls"], done("REPOSITORY TAG")), LINUX).templates()


def test_build_makes_the_template_in_a_throwaway_sandbox_and_removes_old_ones() -> None:
    made: list[str] = []
    build = f"runshed-build-{TAG.split(':')[1]}"
    fake = (runner("runshed-linux:old", "other:1")
            .on(["sbx", "exec"], done("... template ready\n"))
            .on(["sbx", "exec", build, "printenv", "PATH"], done("/home/agent/.local/bin:/usr/bin:/bin\n"))
            .on(["sbx", "--no-input", "template", "save"], lambda args: made.append(args[-1]) or done())
            .on(["sbx", "template", "ls"], lambda _: done(templates("runshed-linux:old", "other:1",
                                                                     *(t.removeprefix(REGISTRY) for t in made)))))
    report = Report()
    SbxLinux(fake, LINUX).build(report)
    creates = [c for c in fake.calls if c[:2] == ("sbx", "create")]
    assert creates == [("sbx", "create", "--name", build, "--no-progress", "-t", LINUX.base_image, "shell")]
    script = next(c for c in fake.calls if c[:3] == ("sbx", "exec", "-i"))
    assert script[:8] == ("sbx", "exec", "-i", build, "sudo", "bash", "-s", "--")
    # the pins, and the PATH sbx exec gives (the runner starts with it): build.sh puts rustup's folder first
    assert script[8:] == (LINUX.runner.version, LINUX.runner.sha256, LINUX.shellcheck.version, LINUX.shellcheck.sha256,
                          LINUX.rustup.version, LINUX.rustup.sha256, "/home/agent/.local/bin:/usr/bin:/bin")
    assert made == [REGISTRY + TAG]
    assert ("sbx", "rm", "-f", build) == [c for c in fake.calls if c[:2] == ("sbx", "rm")][-1]
    assert ("sbx", "template", "rm", "--force", REGISTRY + "runshed-linux:old") in fake.calls
    assert not any(c[:3] == ("sbx", "template", "rm") and "other:1" in c[-1] for c in fake.calls)
    assert texts(report) == [f"template {TAG} built from docker.io/sbx/shell-docker-image",
                             "removed the old template runshed-linux:old"]


def test_arm64_sandboxes_build_with_the_arm64_sha256s() -> None:
    arm64 = make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="macos linux-arm64").linux
    fake = runner().on(["sbx", "exec"], done("... template ready\n"))
    SbxLinux(fake, arm64).build(Report())
    script = next(c for c in fake.calls if c[:3] == ("sbx", "exec", "-i"))
    assert script[8:14] == (arm64.runner.version, arm64.runner.arm64_sha256, arm64.shellcheck.version,
                            arm64.shellcheck.arm64_sha256, arm64.rustup.version, arm64.rustup.arm64_sha256)


def test_a_service_with_a_test_name_builds_and_removes_only_its_own_templates() -> None:
    """sbx's templates are the computer's: the live test's setup never removes the installed service's template, nor
    its build sandbox, and the installed service's never removes the live test's."""
    live = replace(LINUX, names=Names("live"))
    tag = template_tag(live)
    assert tag.startswith("runshed-live-linux:") and tag.split(":")[1] == TAG.split(":")[1]
    made: list[str] = []
    listed = ("runshed-linux:old", "runshed-live-linux:old", TAG)
    fake = (runner(*listed)
            .on(["sbx", "exec"], done("... template ready\n"))
            .on(["sbx", "--no-input", "template", "save"], lambda args: made.append(args[-1]) or done())
            .on(["sbx", "template", "ls"],
                lambda _: done(templates(*listed, *(t.removeprefix(REGISTRY) for t in made)))))
    SbxLinux(fake, live).build(Report())
    build = f"runshed-live-build-{tag.split(':')[1]}"
    assert [c for c in fake.calls if c[:2] == ("sbx", "create")][0][3] == build
    assert {c[-1] for c in fake.calls if c[:2] == ("sbx", "rm")} == {build}
    assert [c[-1] for c in fake.calls if c[:3] == ("sbx", "template", "rm")] == [REGISTRY + "runshed-live-linux:old"]
    installed = runner(TAG, "runshed-live-linux:old")
    SbxLinux(installed, LINUX).build(Report())
    assert not [c for c in installed.calls if c[:3] == ("sbx", "template", "rm")]


def test_build_skips_a_template_that_is_there_and_warns_about_another_sbx() -> None:
    fake = runner(TAG).on(["sbx", "version"], done("sbx version v0.60.1"))
    report = Report()
    SbxLinux(fake, LINUX).build(report)
    assert not any(c[:2] == ("sbx", "create") for c in fake.calls)
    assert texts(report) == [f"sbx 0.60.1 is installed; runshed is tested with {LINUX.sbx.version}",
                             f"template {TAG} ready"]


def test_a_failed_build_deletes_its_sandbox_and_says_why() -> None:
    fake = runner().on(["sbx", "exec"], done("", 1, "sha256sum: WARNING: 1 computed checksum did NOT match"))
    with pytest.raises(RunshedError, match="did NOT match"):
        SbxLinux(fake, LINUX).build(Report())
    assert fake.calls[-1][:3] == ("sbx", "rm", "-f")
    assert not any(c[:4] == ("sbx", "--no-input", "template", "save") for c in fake.calls)


def test_a_template_that_cant_be_removed_is_a_warning() -> None:
    fake = runner(TAG, "runshed-linux:old").on(["sbx", "template", "rm"], done("", 1, "in use"))
    report = Report()
    SbxLinux(fake, LINUX).build(report)
    assert "couldn't remove the old template runshed-linux:old: in use" in texts(report)


def public() -> tuple[str, ...]:
    return ("93.184.215.14",)


def test_each_job_gets_a_sandbox_from_the_template_and_the_runner_runs_attached() -> None:
    fake = FakeRunner().on(["sbx", "exec"], done("", 0))
    linux = SbxLinux(fake, LINUX, public=public)
    assert linux.boot("runshed-pc-linux-abc") == "runshed-pc-linux-abc" and linux.named
    assert fake.calls[-3] == ("sbx", "create", "--name", "runshed-pc-linux-abc", "--no-progress", "-t",
                              REGISTRY + TAG, "--cpus", "4", "--memory", "8192m", "shell")
    # sbx's proxy connects an allowed name wherever it resolves: the sandbox is denied the private ranges and the
    # public address, whatever name leads there
    assert fake.calls[-2] == ("sbx", "policy", "deny", "network", "--sandbox", "runshed-pc-linux-abc",
                              ",".join((*PRIVATE, "93.184.215.14/32")))
    # and allowed its languages' sites, in this sandbox only
    assert fake.calls[-1] == ("sbx", "policy", "allow", "network", "--sandbox", "runshed-pc-linux-abc",
                              ",".join(LINUX.sites))
    assert "api.nuget.org" in LINUX.sites
    assert linux.run("runshed-pc-linux-abc", "abc+/=", 600) == 0
    assert fake.calls[-1] == ("sbx", "exec", "runshed-pc-linux-abc", "/home/agent/actions-runner/run.sh",
                              "--jitconfig", "abc+/=")
    assert fake.secrets[-1] == "abc+/="   # which the log and an error then leave out
    linux.destroy("runshed-pc-linux-abc")
    assert fake.calls[-1] == ("sbx", "rm", "-f", "runshed-pc-linux-abc")


def test_the_private_ranges_cover_loopback_and_the_home_network_but_not_mapped_ipv4() -> None:
    for cidr in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16",
                 "::1/128", "fc00::/7", "fe80::/10"):
        assert cidr in PRIVATE
    assert "::ffff:0:0/96" not in PRIVATE   # sbx would then refuse every connection


def test_no_public_address_no_sandbox() -> None:
    def none() -> tuple[str, ...]:
        raise RunshedError("can't find this computer's public address")
    fake = FakeRunner()
    with pytest.raises(RunshedError, match="public address"):
        SbxLinux(fake, LINUX, public=none).boot("runshed-pc-linux-abc")
    assert fake.calls == []
    with pytest.raises(RunshedError, match="public address"):
        SbxLinux(fake, LINUX).boot("runshed-pc-linux-abc")   # made without a lookup: no job either


def test_no_languages_no_allow_rule() -> None:
    fake = FakeRunner()
    bare = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_SERVICE_LANGUAGES="").linux
    SbxLinux(fake, bare, public=public).boot("runshed-pc-linux-abc")
    assert fake.calls[-1][:3] == ("sbx", "policy", "deny")


def test_a_sandbox_the_allow_rule_failed_for_is_deleted() -> None:
    fake = FakeRunner().on(["sbx", "policy", "allow"], done("", 1, "error: bad resource"))
    with pytest.raises(RunshedError, match="allowing it its languages' sites failed.*bad resource"):
        SbxLinux(fake, LINUX, public=public).boot("runshed-pc-linux-abc")
    assert fake.calls[-1] == ("sbx", "rm", "-f", "runshed-pc-linux-abc")


def test_the_probe_asks_sbx_whether_each_site_is_allowed_in_the_sandbox() -> None:
    def check(args: Sequence[str]) -> Completed:
        return done(json.dumps({"allowed": args[-1] != "api.nuget.org", "target": f"{args[-1]}:443"}))
    fake = (FakeRunner().on(["sbx", "exec"], done("ok: no host folders\n"))
            .on(["sbx", "policy", "check"], check))
    found = SbxLinux(fake, LINUX, listener=listener, sleep=lambda s: None).probe("x", 600, 50123)
    checked = [c for c in fake.calls if c[:3] == ("sbx", "policy", "check")]
    assert [c[-1] for c in checked] == list(LINUX.sites) and all(c[4:6] == ("--sandbox", "x") for c in checked)
    assert (False, "sbx's policy doesn't allow these languages' sites in the sandbox: api.nuget.org") in found
    allowed = FakeRunner().on(["sbx", "policy", "check"], done(json.dumps({"allowed": True})))
    found = SbxLinux(allowed, LINUX, listener=listener, sleep=lambda s: None).probe("x", 600, 50123)
    assert (True, f"its languages' {len(LINUX.sites)} sites are allowed ([service] languages)") in found


def test_a_wildcard_site_is_checked_with_a_name_it_covers() -> None:
    linux = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux", RUNSHED_SERVICE_LANGUAGES="python",
                          RUNSHED_LANGUAGES_PYTHON_SITES="*.rubygems.org").linux
    fake = FakeRunner().on(["sbx", "policy", "check"], done(json.dumps({"allowed": True})))
    SbxLinux(fake, linux, listener=listener, sleep=lambda s: None).probe("x", 600, 50123)
    assert [c[-1] for c in fake.calls if c[:3] == ("sbx", "policy", "check")] == ["a.rubygems.org"]


def test_a_sandbox_the_deny_rule_failed_for_is_deleted() -> None:
    fake = FakeRunner().on(["sbx", "policy", "deny"], done("", 1, "error: sandbox not found"))
    with pytest.raises(RunshedError, match="denying it the private addresses failed.*sandbox not found"):
        SbxLinux(fake, LINUX, public=public).boot("runshed-pc-linux-abc")
    assert fake.calls[-1] == ("sbx", "rm", "-f", "runshed-pc-linux-abc")


@pytest.mark.parametrize("create", [done("", 1, "error: no space"), CommandFailed(["sbx"], -1, "timed out: no space")])
@pytest.mark.parametrize("rm", [done("", 1, "not found"), CommandFailed(["sbx", "rm"], -1, "rm timed out")])
def test_a_sandbox_whose_create_failed_is_deleted(create: Script, rm: Script,
                                                  caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeRunner().on(["sbx", "create"], create).on(["sbx", "rm"], rm).on(["sbx", "ls"], done("[]"))
    with pytest.raises(CommandFailed, match="no space"):
        SbxLinux(fake, LINUX, public=public).boot("runshed-pc-linux-abc")
    assert [c[1] for c in fake.calls][:2] == ["create", "rm"]
    assert fake.calls[1] == ("sbx", "rm", "-f", "runshed-pc-linux-abc")
    assert ("rm timed out" in caplog.text) is isinstance(rm, Exception)   # logged, and the first error stays


def test_a_warm_sandbox_is_replaced_when_the_public_address_changed() -> None:
    fake = FakeRunner()
    found = [("93.184.215.14", "93.184.215.15")]
    linux = SbxLinux(fake, LINUX, public=lambda: found[0])
    linux.boot("x")
    found[0] = ("93.184.215.14",)   # one of the two it was made with: it stays
    fake.calls.clear()
    assert linux.run("x", "abc", 600) == 0
    assert [c[1] for c in fake.calls] == ["exec"]
    found[0] = ("93.184.215.99",)
    fake.calls.clear()
    assert linux.run("x", "abc", 600) == 0
    assert [c[1] for c in fake.calls] == ["rm", "create", "policy", "policy", "exec"]
    assert fake.calls[0] == ("sbx", "rm", "-f", "x") and fake.calls[2][2] == "deny"
    assert fake.calls[2][-1].endswith(",93.184.215.99/32")
    linux.destroy("x")
    assert linux._denied == {}   # kept only as long as the sandbox


def test_no_job_runs_in_a_warm_sandbox_without_the_public_address() -> None:
    fake = FakeRunner()
    answers = iter([public()])

    def once() -> tuple[str, ...]:
        for answer in answers:
            return answer
        raise RunshedError("can't find this computer's public address")

    linux = SbxLinux(fake, LINUX, public=once)
    linux.boot("x")
    with pytest.raises(RunshedError, match="public address"):
        linux.run("x", "abc", 600)
    assert not [c for c in fake.calls if c[1] == "exec"]


def test_run_refuses_an_odd_jit_config_and_reports_a_timeout() -> None:
    with pytest.raises(RunshedError, match="characters"):
        SbxLinux(FakeRunner(), LINUX).run("x", "abc; rm -rf /", 600)
    fake = FakeRunner().on(["sbx", "exec"], CommandFailed(["sbx"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        SbxLinux(fake, LINUX, public=public).run("x", "abc", 600)
    failed = FakeRunner().on(["sbx", "exec"], done("", 3))
    assert SbxLinux(failed, LINUX, public=public).run("x", "abc", 600) == 3


@pytest.mark.parametrize("rm", [done(), CommandFailed(["sbx", "rm"], -1, "timed out after 300 s")])
def test_deleting_a_sandbox_ends_its_runner_when_sbx_doesnt(rm: Script) -> None:
    # sbx 0.55.0 doesn't always end an attached sbx exec when its sandbox is deleted: it then runs until it's ended
    attached = threading.Event()
    ended: list[bool] = []

    class Hangs(FakeRunner):
        def run(self, args: Sequence[str], *, input: str | None = None, check: bool = True,
                timeout: float | None = None, env: Mapping[str, str] | None = None, cwd: Path | None = None,
                stop: threading.Event | None = None, secret: str | None = None) -> Completed:
            if tuple(args[:2]) != ("sbx", "exec"):
                return super().run(args, input=input, check=check, timeout=timeout, env=env, cwd=cwd, stop=stop)
            self.calls.append(tuple(args))
            attached.set()
            ended.append(stop is not None and stop.wait(5))
            return done("", 1)

    fake = Hangs()
    linux = SbxLinux(fake, LINUX, public=public)
    linux.boot("runshed-pc-linux-abc")
    fake.on(["sbx", "rm"], rm)
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(linux.run("runshed-pc-linux-abc", "abc", 600)))
    thread.start()
    assert attached.wait(5)
    with pytest.raises(CommandFailed) if isinstance(rm, Exception) else nullcontext():
        linux.destroy("runshed-pc-linux-abc")
    thread.join(10)
    assert ended == [True] and codes == [1]
    assert fake.calls[-1] == ("sbx", "rm", "-f", "runshed-pc-linux-abc")
    fake.on(["sbx", "rm"], done())
    linux.destroy("runshed-pc-linux-abc")   # again, with nothing attached: only sbx rm


def test_a_sandbox_that_cant_be_deleted_is_an_error_and_one_that_is_gone_isnt() -> None:
    fake = FakeRunner().on(["sbx", "rm"], done("", 1, "error: in use")).on(["sbx", "ls"], done('[{"name": "x"}]'))
    linux = SbxLinux(fake, LINUX)
    with pytest.raises(CommandFailed, match="in use"):
        linux.destroy("x")
    linux.destroy("gone")
    fake.on(["sbx", "ls"], SIGNED_OUT)   # sbx can't say whether it's gone
    with pytest.raises(CommandFailed, match="not signed in"):
        linux.destroy("x")


def listener() -> HostListener:
    return HostListener(everywhere=False, read_seconds=0.5)


def test_probe_pipes_the_checks_into_the_sandbox() -> None:
    fake = FakeRunner().on(["sbx", "exec"], done("ok: no host folders\nfail: reached http://10.0.0.1/ (direct)\n", 1))
    linux = SbxLinux(fake, LINUX, listener=listener, sleep=lambda s: None)
    found = linux.probe("runshed-pc-test-abc", 600, 50123, ["93.184.215.14:443"], ["172.20.0.1:53", "172.20.0.1:445"])
    # localhost on a second port of runshed's, allowed in the test's sandbox only: the deny must still refuse it
    allow, run = (next(c for c in fake.calls if c[:3] == ("sbx", "policy", "allow")),
                  next(c for c in fake.calls if c[:2] == ("sbx", "exec")))
    assert allow[:6] == ("sbx", "policy", "allow", "network", "--sandbox", "runshed-pc-test-abc")
    second = allow[6].removeprefix("localhost:")
    assert second.isdigit() and second != "50123"
    assert run == ("sbx", "exec", "-i", "runshed-pc-test-abc", "bash", "-s", "--", "50123", "93.184.215.14:443",
                   "172.20.0.1:53,172.20.0.1:445", second)
    assert found[:2] == [(True, "no host folders"), (False, "reached http://10.0.0.1/ (direct)")]
    assert any(ok and "gets nothing through" in text for ok, text in found)
    assert "\r" not in probe_script() and "fail=0" in probe_script()
    timed_out = FakeRunner().on(["sbx", "exec"], CommandFailed(["sbx"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        SbxLinux(timed_out, LINUX, listener=listener).probe("x", 600, 50123)
    with pytest.raises(RunshedError, match="not address:port"):
        linux.probe("x", 600, 50123, gateway=["172.20.0.1:53; reboot"])


def test_probe_fails_when_a_request_gets_to_the_allowed_port() -> None:
    def through(args: Sequence[str]) -> Completed:   # what sbx would do without the deny rule
        with socket.create_connection(("127.0.0.1", int(args[-1])), timeout=5) as connection:
            connection.sendall(b"GET / HTTP/1.1\r\n\r\n")
        return done("ok: no host folders\n")
    fake = FakeRunner().on(["sbx", "exec"], through)
    found = SbxLinux(fake, LINUX, listener=listener, sleep=time.sleep).probe("x", 600, 50123)
    assert found[-1][0] is False and "an allowed name led to this computer" in found[-1][1]


def test_a_connection_that_sends_nothing_isnt_a_request() -> None:
    def connects(args: Sequence[str]) -> Completed:   # what sbx's proxy does before its deny rule refuses
        socket.create_connection(("127.0.0.1", int(args[-1])), timeout=5).close()
        return done("ok: no host folders\n")
    fake = FakeRunner().on(["sbx", "exec"], connects)
    found = SbxLinux(fake, LINUX, listener=listener, sleep=time.sleep).probe("x", 600, 50123)
    assert found[-1][0] is True


# ---- a Mac ----

def test_a_mac_needs_apple_silicon_whatever_python_runs_there() -> None:
    assert MacHost("Darwin Kernel Version 27.2.0: root:xnu-1/RELEASE_ARM64_T8132").problem() is None
    intel = MacHost("Darwin Kernel Version 25.6.0: root:xnu-1/RELEASE_X86_64")
    assert "Intel CPU" in str(intel.problem())
    arm64 = make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="linux-arm64").linux
    fake = runner(template_tag(arm64))
    assert "Intel CPU" in str(SbxLinux(fake, arm64, intel).ready())
    with pytest.raises(RunshedError, match="Apple silicon"):
        setup(SbxLinux(fake, arm64, intel), Report())
    assert fake.calls == []


def test_the_sandboxes_system_follows_the_settings() -> None:
    arm64 = make_settings(platform="darwin", RUNSHED_SERVICE_SYSTEMS="linux-arm64").linux
    assert SbxLinux(runner(), arm64).system is System.LINUX_ARM64 and SbxLinux(runner(), LINUX).system is System.LINUX


def test_an_sbx_that_doesnt_answer_is_a_reason_and_never_an_error() -> None:
    hangs = runner(TAG).on(["sbx", "secret", "ls"], CommandFailed(["sbx", "secret", "ls"], -1, "timed out"))
    assert "timed out" in str(SbxLinux(hangs, LINUX).ready())


# ---- a Linux computer ----

def host(tmp_path: Path, *, machine: str = "x86_64", kvm: bool = True, group: bool = True, opens: bool = True,
         linger: bool = True, runner: FakeRunner | None = None, systemd: bool = True) -> LinuxHost:
    device = tmp_path / "kvm" if kvm else tmp_path / "none" / "kvm"
    device.parent.mkdir(exist_ok=True)
    if kvm:
        device.write_text("", encoding="utf-8")
    r = (runner or FakeRunner()).on(["id", "-nG"], done("me adm sudo" + (" kvm" if group else "")))
    r.on(["loginctl", "show-user"], done("yes\n" if linger else "no\n"))
    return LinuxHost(r, user="me", machine=machine, kvm=device, can_open=lambda path: opens, systemd=systemd)


def test_a_linux_computer_needs_x64_and_kvm_it_can_open(tmp_path: Path) -> None:
    assert host(tmp_path).problem() is None
    assert "x64 computers only, and this one is aarch64" in str(host(tmp_path, machine="aarch64").problem())
    assert "no KVM" in str(host(tmp_path, kvm=False).problem())
    assert "can't open /dev/kvm" in str(host(tmp_path, opens=False).problem())
    # ready() asks the host first, then sbx
    assert "can't open" in str(SbxLinux(runner(TAG), LINUX, host(tmp_path, opens=False)).ready())
    assert SbxLinux(runner(TAG), LINUX, host(tmp_path)).ready() is None


def test_lingering_and_the_group_come_from_the_system(tmp_path: Path) -> None:
    assert host(tmp_path).in_kvm_group() and host(tmp_path).lingers()
    assert not host(tmp_path, group=False).in_kvm_group() and not host(tmp_path, linger=False).lingers()
    r = FakeRunner().on(["loginctl"], done("", 1, "Failed to connect to bus"))
    assert not LinuxHost(r, user="me").lingers()


def test_host_setup_refuses_another_cpu_or_no_kvm(tmp_path: Path) -> None:
    with pytest.raises(RunshedError, match="x64 computers only"):
        host_setup(host(tmp_path, machine="aarch64"), Report())
    with pytest.raises(RunshedError, match="no KVM"):
        host_setup(host(tmp_path, kvm=False), Report())


def test_host_setup_with_everything_there_needs_no_sudo(tmp_path: Path) -> None:
    h = host(tmp_path)
    report = Report()
    assert host_setup(h, report) is False
    assert "you're in the kvm group" in texts(report) and not [c for c in h.runner.calls if c[0] == "sudo"]


def test_host_setup_says_what_to_run_unless_it_may_ask_sudo(tmp_path: Path) -> None:
    with pytest.raises(RunshedError, match=r"run sudo usermod -aG kvm me && sudo loginctl enable-linger me, then "
                                           r"reboot and run runshed setup again"):
        host_setup(host(tmp_path, group=False, linger=False, opens=False), Report())
    with pytest.raises(RunshedError, match=r"run sudo loginctl enable-linger me, then run runshed setup again"):
        host_setup(host(tmp_path, linger=False), Report())


def test_host_setup_asks_sudo_and_a_new_group_needs_a_reboot(tmp_path: Path) -> None:
    h = host(tmp_path, group=False, linger=False, opens=False)
    report = Report()
    assert host_setup(h, report, elevate=True) is True
    assert [c for c in h.runner.calls if c[0] == "sudo"] == [("sudo", "usermod", "-aG", "kvm", "me"),
                                                             ("sudo", "loginctl", "enable-linger", "me")]
    assert any("reboot" in line for line in texts(report))
    # Lingering alone needs no reboot
    assert host_setup(host(tmp_path, linger=False), Report(), elevate=True) is False
    h = host(tmp_path, linger=False)
    h.runner.interactive = lambda args: 1  # type: ignore[method-assign]
    with pytest.raises(RunshedError, match="sudo loginctl enable-linger ... failed"):
        host_setup(h, Report(), elevate=True)


def test_in_a_container_host_setup_only_checks_kvm(tmp_path: Path) -> None:
    # The kvm group comes by its ID (--group-add), with no name in the container: opening /dev/kvm is what counts
    h = host(tmp_path, group=False, linger=False, systemd=False)
    report = Report()
    assert host_setup(h, report, elevate=True) is False
    assert "this container can open /dev/kvm" in texts(report)
    assert not [c for c in h.runner.calls if c[0] in ("sudo", "loginctl", "id")]
    with pytest.raises(RunshedError, match=r"can't open /dev/kvm: add the computer's kvm group to it \(--group-add"):
        host_setup(host(tmp_path, opens=False, systemd=False), Report(), elevate=True)
    with pytest.raises(RunshedError, match=r"no KVM \(/dev/kvm\) in this container: .*--device /dev/kvm"):
        host_setup(host(tmp_path, kvm=False, systemd=False), Report())
    assert setup(SbxLinux(runner(TAG), LINUX, host(tmp_path, group=False, linger=False, systemd=False)),
                 Report()) is False


def test_setup_on_a_linux_computer_checks_it_then_sbx_then_builds(tmp_path: Path) -> None:
    report = Report()
    assert setup(SbxLinux(runner(TAG), LINUX, host(tmp_path)), report) is False
    assert f"template {TAG} ready" in texts(report)
    assert setup(SbxLinux(runner(TAG), LINUX, host(tmp_path, opens=False)), Report()) is True
    with pytest.raises(RunshedError, match="sbx login"):
        setup(SbxLinux(runner(TAG).on(["sbx", "ls"], done("not signed in", 1)), LINUX, host(tmp_path)), Report())
    with pytest.raises(RunshedError, match="isn't installed"):
        setup(SbxLinux(FakeRunner().on(["sbx"], missing("sbx")), LINUX, host(tmp_path)), Report())


def test_sbx_without_a_network_policy_isnt_ready_and_setup_says_what_to_run(tmp_path: Path) -> None:
    unset = done("", 1, "error: global network policy has not been initialized\n  try: sbx policy init ...")
    assert SbxLinux(runner(TAG).on(["sbx", "policy", "ls"], unset), LINUX).ready() == NO_POLICY
    for h in (None, host(tmp_path)):
        with pytest.raises(RunshedError, match="sbx policy init balanced"):
            setup(SbxLinux(runner(TAG).on(["sbx", "policy", "ls"], unset), LINUX, h), Report())
