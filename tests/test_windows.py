from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import FakeRunner, Script, done, missing

from runshed._errors import CommandFailed, RunshedError
from runshed._public import missing as no_lookup
from runshed._windows import WindowsSandbox, config_xml

ID = "0b7f6c2e-1111-2222-3333-444455556666"
PUBLIC = ("93.184.215.14", "93.184.215.15")


def sandbox(runner: FakeRunner, tools: Path | None = Path(r"C:\data\tools"), clock: list[float] | None = None,
            public: Callable[[], tuple[str, ...]] = lambda: PUBLIC) -> WindowsSandbox:
    t = clock or [0.0]

    def sleep(seconds: float) -> None:
        t[0] += seconds

    return WindowsSandbox(runner, lambda: tools, 4096, ("1.1.1.1", "8.8.8.8"), public=public, sleep=sleep,
                          clock=lambda: t[0])


def test_the_config_maps_only_the_tools_read_only_and_turns_off_the_rest() -> None:
    xml = config_xml(Path(r"C:\a&b\tools"), 4096)
    assert r"<HostFolder>C:\a&amp;b\tools</HostFolder>" in xml and "<ReadOnly>true</ReadOnly>" in xml
    assert xml.count("<MappedFolder>") == 1
    for off in ("vGPU", "AudioInput", "VideoInput", "PrinterRedirection", "ClipboardRedirection"):
        assert f"<{off}>Disable</{off}>" in xml
    assert "<MemoryInMB>4096</MemoryInMB>" in xml and "<Networking>Enable</Networking>" in xml


def test_ready() -> None:
    assert sandbox(FakeRunner()).ready() is None
    assert "isn't turned on" in str(sandbox(FakeRunner().on(["wsb"], missing("wsb"))).ready())
    assert "wsb list failed" in str(sandbox(FakeRunner().on(["wsb", "list"], done("boom", 1))).ready())
    assert "aren't downloaded" in str(sandbox(FakeRunner(), tools=None).ready())


def test_boot_waits_until_the_sandbox_answers() -> None:
    answers = [done("", 1), done('{"ExitCode": 1}'), done('{"ExitCode": 0}')]
    runner = FakeRunner().on(["wsb", "start"], done(f'{{"Id":"{ID}"}}')).on(["wsb", "exec"], lambda _: answers.pop(0))
    assert sandbox(runner).boot("x") == ID
    starts = [c for c in runner.calls if c[:2] == ("wsb", "start")]
    assert "--raw" in starts[0] and "<ReadOnly>true</ReadOnly>" in starts[0][3]
    assert len([c for c in runner.calls if c[:2] == ("wsb", "exec")]) == 3


def test_boot_gives_up_and_deletes_a_sandbox_that_never_answers() -> None:
    runner = FakeRunner().on(["wsb", "start"], done(ID)).on(["wsb", "exec"], done("", 1))
    with pytest.raises(RunshedError, match="didn't answer"):
        sandbox(runner).boot("x")
    assert ("wsb", "stop", "--id", ID) in runner.calls


@pytest.mark.parametrize(("answer", "error"), [
    (CommandFailed(["wsb", "exec"], -1, "timed out after 60 s"), "timed out"), (done("odd"), "no exit code")])
@pytest.mark.parametrize("stop", [done(), CommandFailed(["wsb", "stop"], -1, "stop timed out")])
def test_boot_deletes_the_sandbox_when_waiting_for_it_fails(answer: Script, error: str, stop: Script,
                                                            caplog: pytest.LogCaptureFixture) -> None:
    runner = FakeRunner().on(["wsb", "start"], done(ID)).on(["wsb", "exec"], answer).on(["wsb", "stop"], stop)
    with pytest.raises(RunshedError, match=error):
        sandbox(runner).boot("x")
    assert runner.calls[-1] == ("wsb", "stop", "--id", ID)
    assert ("stop timed out" in caplog.text) is isinstance(stop, Exception)   # logged, and the first error stays


def test_boot_needs_an_id_and_the_tools() -> None:
    with pytest.raises(RunshedError, match="didn't say"):
        sandbox(FakeRunner().on(["wsb", "start"], done("started"))).boot("x")
    with pytest.raises(RunshedError, match="aren't downloaded"):
        sandbox(FakeRunner(), tools=None).boot("x")


def test_run_starts_the_bootstrap_as_system_and_returns_its_exit_code() -> None:
    # The real wsb exits 0 once the process ran; the process's code is in the --raw output
    runner = FakeRunner().on(["wsb", "exec"], done('{\n  "ExitCode": 7\n}'))
    assert sandbox(runner).run(ID, "abc+/=", 600) == 7
    call = runner.calls[0]
    assert call[:4] == ("wsb", "exec", "--id", ID) and call[-3:] == ("--run-as", "System", "--raw")
    assert (r"-File C:\ci-tools\bootstrap.ps1 -Dns 1.1.1.1,8.8.8.8 -Block 93.184.215.14,93.184.215.15 "
            "-JitConfig abc+/=") in call[5]
    assert runner.secrets == ["abc+/="]   # which the log and an error then leave out


def test_no_job_runs_without_the_public_address() -> None:
    runner = FakeRunner()
    with pytest.raises(RunshedError, match="public address"):
        sandbox(runner, public=no_lookup).run(ID, "abc", 600)
    assert runner.calls == []
    found = sandbox(runner, public=no_lookup).probe(ID, 600, 50123)
    assert len(found) == 1 and not found[0][0] and "public address" in found[0][1] and runner.calls == []


def test_run_reports_a_bootstrap_that_didnt_start_or_an_odd_answer() -> None:
    failed = FakeRunner().on(["wsb", "exec"], done("", 2147942402))
    with pytest.raises(RunshedError, match="didn't start"):
        sandbox(failed).run(ID, "abc", 600)
    for odd in ("Process exited with code: 0", '{"ExitCode": "0"}'):
        with pytest.raises(RunshedError, match="no exit code"):
            sandbox(FakeRunner().on(["wsb", "exec"], done(odd))).run(ID, "abc", 600)


def test_run_refuses_an_odd_jit_config_and_reports_a_timeout() -> None:
    with pytest.raises(RunshedError, match="characters"):
        sandbox(FakeRunner()).run(ID, "abc; calc", 600)
    runner = FakeRunner().on(["wsb", "exec"], CommandFailed(["wsb"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        sandbox(runner).run(ID, "abc", 600)


def test_destroy_stops_it() -> None:
    runner = FakeRunner().on(["wsb", "stop"], done("not found", 1))
    sandbox(runner).destroy(ID)
    assert runner.calls == [("wsb", "stop", "--id", ID)]


def test_probe_runs_the_checks_through_the_bootstrap_and_reads_their_bits() -> None:
    from runshed._windows import PROBE_CHECKS
    fake = FakeRunner().on(["wsb", "exec"], done('{"ExitCode": 69}'))   # 64 + 1 + 4
    found = sandbox(fake).probe(ID, 600, 50123, ["93.184.215.14:443", "93.184.215.14:22"])
    assert fake.calls[-1] == ("wsb", "exec", "--id", ID, "--command",
                              r"powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\ci-tools\bootstrap.ps1 "
                              "-Dns 1.1.1.1,8.8.8.8 -Block 93.184.215.14,93.184.215.15 -Probe "
                              "-PublicPorts 93.184.215.14:443,93.184.215.14:22", "--run-as", "System", "--raw")
    with pytest.raises(RunshedError, match="not address:port"):
        sandbox(fake).probe(ID, 600, 50123, ["1.2.3.4:443; calc"])
    assert [ok for ok, _ in found] == [False, True, False, True, True]
    assert [text for _, text in found] == [text for _, text in PROBE_CHECKS]
    found = sandbox(FakeRunner().on(["wsb", "exec"], done('{"ExitCode": 96}'))).probe(ID, 600, 50123)   # 64 + 32
    assert all(ok for ok, _ in found) and found[-1][1].startswith("the host answered on none of the ports tried")


@pytest.mark.parametrize("answer", [done('{"ExitCode": 1}'), done('{"ExitCode": 128}'), done("", 1)])
def test_probe_that_didnt_run_says_so(answer: object) -> None:
    found = sandbox(FakeRunner().on(["wsb", "exec"], answer)).probe(ID, 600, 50123)   # type: ignore[arg-type]
    assert len(found) == 1 and not found[0][0] and "the checks didn't run" in found[0][1]


def test_probe_over_time_is_an_error() -> None:
    fake = FakeRunner().on(["wsb", "exec"], CommandFailed(["wsb"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        sandbox(fake).probe(ID, 600, 50123)
