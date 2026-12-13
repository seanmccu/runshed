from __future__ import annotations

import json

import pytest
from conftest import make_settings
from fakes import FakeRunner, done, missing

from runshed._errors import CommandFailed, RunshedError
from runshed._linux import REGISTRY, SbxLinux, build_script, probe_script, template_tag
from runshed._report import Report

LINUX = make_settings(RUNSHED_SERVICE_SYSTEMS="windows linux").linux
TAG = template_tag(LINUX)


def templates(*tags: str) -> str:
    return json.dumps([{"repository": REGISTRY + t.split(":")[0], "tag": t.split(":")[1]} for t in tags])


def no_secrets() -> str:
    return json.dumps({"secrets": [], "custom_secrets": []})


def runner(*tags: str, secrets: str | None = None) -> FakeRunner:
    return (FakeRunner().on(["sbx", "version"], done("sbx version v0.55.0 abc"))
            .on(["sbx", "template", "ls"], done(templates(*tags)))
            .on(["sbx", "secret", "ls"], done(secrets or no_secrets())))


def texts(report: Report) -> list[str]:
    return [line.text for line in report.lines]


def test_the_template_tag_follows_the_pins_and_the_script() -> None:
    assert TAG.startswith("runshed-linux:") and len(TAG.split(":")[1]) == 12
    other = make_settings(RUNSHED_SERVICE_SYSTEMS="linux", RUNSHED_LINUX_SHELLCHECK_VERSION="0.12.0").linux
    assert template_tag(other) != TAG
    assert "\r" not in build_script() and build_script().startswith("#!/usr/bin/env bash\n")


def test_ready() -> None:
    assert SbxLinux(runner(TAG), LINUX).ready() is None
    assert "isn't built" in str(SbxLinux(runner("runshed-linux:old"), LINUX).ready())
    assert "isn't installed" in str(SbxLinux(FakeRunner().on(["sbx"], missing("sbx")), LINUX).ready())
    assert "sbx login" in str(SbxLinux(FakeRunner().on(["sbx", "ls"], done("not signed in", 1)), LINUX).ready())


def test_a_secret_for_every_sandbox_stops_linux_jobs() -> None:
    secrets = json.dumps({"secrets": [{"scope": "(global)", "name": "github"}],
                          "custom_secrets": [{"scope": "(global)", "env": "API_KEY"}]})
    why = str(SbxLinux(runner(TAG, secrets=secrets), LINUX).ready())
    assert "github, API_KEY" in why and "--sandbox" in why
    with pytest.raises(RunshedError, match="CI jobs would get"):
        SbxLinux(runner(secrets=secrets), LINUX).build(Report())


def test_odd_output_from_sbx_is_an_error() -> None:
    with pytest.raises(RunshedError, match="didn't give JSON"):
        SbxLinux(FakeRunner().on(["sbx", "template", "ls"], done("REPOSITORY TAG")), LINUX).templates()


def test_build_makes_the_template_in_a_throwaway_sandbox_and_removes_old_ones() -> None:
    made: list[str] = []
    fake = (runner("runshed-linux:old", "other:1")
            .on(["sbx", "exec"], done("... template ready\n"))
            .on(["sbx", "--no-input", "template", "save"], lambda args: made.append(args[-1]) or done())
            .on(["sbx", "template", "ls"], lambda _: done(templates("runshed-linux:old", "other:1",
                                                                     *(t.removeprefix(REGISTRY) for t in made)))))
    report = Report()
    SbxLinux(fake, LINUX).build(report)
    build = f"runshed-build-{TAG.split(':')[1]}"
    creates = [c for c in fake.calls if c[:2] == ("sbx", "create")]
    assert creates == [("sbx", "create", "--name", build, "--no-progress", "-t", LINUX.base_image, "shell")]
    script = next(c for c in fake.calls if c[:2] == ("sbx", "exec"))
    assert script[:8] == ("sbx", "exec", "-i", build, "sudo", "bash", "-s", "--")
    assert script[8:] == (LINUX.runner.version, LINUX.runner.sha256, LINUX.shellcheck.version, LINUX.shellcheck.sha256)
    assert made == [REGISTRY + TAG]
    assert ("sbx", "rm", "-f", build) == [c for c in fake.calls if c[:2] == ("sbx", "rm")][-1]
    assert ("sbx", "template", "rm", "--force", REGISTRY + "runshed-linux:old") in fake.calls
    assert not any(c[:3] == ("sbx", "template", "rm") and "other:1" in c[-1] for c in fake.calls)
    assert texts(report) == [f"template {TAG} built from docker.io/sbx/shell-docker-image",
                             "removed the old template runshed-linux:old"]


def test_build_skips_a_template_that_is_there_and_warns_about_another_sbx() -> None:
    fake = runner(TAG).on(["sbx", "version"], done("sbx version v0.60.1"))
    report = Report()
    SbxLinux(fake, LINUX).build(report)
    assert not any(c[:2] == ("sbx", "create") for c in fake.calls)
    assert texts(report) == [f"sbx 0.60.1 is installed; runshed is tested with {LINUX.sbx_version}",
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


def test_each_job_gets_a_sandbox_from_the_template_and_the_runner_runs_attached() -> None:
    fake = FakeRunner().on(["sbx", "exec"], done("", 0))
    linux = SbxLinux(fake, LINUX)
    assert linux.boot("runshed-pc-linux-abc") == "runshed-pc-linux-abc"
    assert fake.calls[-1] == ("sbx", "create", "--name", "runshed-pc-linux-abc", "--no-progress", "-t",
                              REGISTRY + TAG, "--cpus", "4", "--memory", "8192m", "shell")
    assert linux.run("runshed-pc-linux-abc", "abc+/=", 600) == 0
    assert fake.calls[-1] == ("sbx", "exec", "runshed-pc-linux-abc", "/home/agent/actions-runner/run.sh",
                              "--jitconfig", "abc+/=")
    linux.destroy("runshed-pc-linux-abc")
    assert fake.calls[-1] == ("sbx", "rm", "-f", "runshed-pc-linux-abc")


def test_run_refuses_an_odd_jit_config_and_reports_a_timeout() -> None:
    with pytest.raises(RunshedError, match="characters"):
        SbxLinux(FakeRunner(), LINUX).run("x", "abc; rm -rf /", 600)
    fake = FakeRunner().on(["sbx", "exec"], CommandFailed(["sbx"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        SbxLinux(fake, LINUX).run("x", "abc", 600)
    assert SbxLinux(FakeRunner().on(["sbx", "exec"], done("", 3)), LINUX).run("x", "abc", 600) == 3


def test_probe_pipes_the_checks_into_the_sandbox() -> None:
    fake = FakeRunner().on(["sbx", "exec"], done("ok: no host folders\nfail: reached http://10.0.0.1/ (direct)\n", 1))
    found = SbxLinux(fake, LINUX).probe("runshed-pc-test-abc", 600)
    assert fake.calls[-1] == ("sbx", "exec", "-i", "runshed-pc-test-abc", "bash", "-s")
    assert found == [(True, "no host folders"), (False, "reached http://10.0.0.1/ (direct)")]
    assert "\r" not in probe_script() and "fail=0" in probe_script()
    timed_out = FakeRunner().on(["sbx", "exec"], CommandFailed(["sbx"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        SbxLinux(timed_out, LINUX).probe("x", 600)
