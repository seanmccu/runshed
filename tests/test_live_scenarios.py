"""The live test's scenarios' own parts that need no VM or GitHub (tests/live runs the rest)."""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "live"))

import install  # noqa: E402 (tests/live's modules import each other by name)
from machines import ROOT, THIS_CHECKOUT, Runshed  # noqa: E402
from scenarios import (  # noqa: E402
    PICK,
    PICK_CALLER_TEXT,
    Scenario,
    debug_log,
    every,
    example_workflow,
    one_system,
    pick_workflow,
    picked_job,
    sleep,
)
from scenarios.overflow import number  # noqa: E402

from runshed._fleet import WAKE_SECONDS  # noqa: E402
from runshed._settings import Names, System  # noqa: E402


def test_the_example_workflows_ask_only_for_the_tests_runners() -> None:
    live = Names("live")
    probe = example_workflow("runshed-probe.yml")
    labels = set(re.findall(r"runshed-[a-z0-9-]+\]", probe))
    assert labels == {live.label(s) + "]" for s in System}
    languages = example_workflow("runshed-languages.yml")
    assert '"runshed-live-{0}"' in languages and '"runshed-{0}"' not in languages
    for system in System:
        assert f"runshed-{system.value}]" not in probe + languages


def test_the_pick_workflow_reads_the_tests_variables_and_answers_with_its_labels() -> None:
    live = Names("live")
    pick = pick_workflow()
    wanted = {name(system) for system in System
              for name in (live.seen, live.fallback, live.stale, live.waiting, live.overflow_after)}
    # Every variable it reads is one a test machine writes: a new one in pick.yml has to get the test's name too
    assert set(re.findall(r"fromJSON\(inputs\.vars\)\.(\w+)", pick)) == wanted
    assert not re.search(r"RUNSHED_(LINUX|WINDOWS|MACOS)_", pick)   # none of the installed service's
    assert pick.count('\\"runshed-live-$system\\"') >= 2 and "runshed-$system" not in pick
    assert "on:\n  workflow_call:" in pick   # still the workflow a repo calls


def test_the_calling_workflow_calls_the_repos_own_pick_workflow_and_falls_back_to_the_cheapest_runner() -> None:
    assert f"uses: ./.github/workflows/{PICK}" in PICK_CALLER_TEXT and "\t" not in PICK_CALLER_TEXT
    assert "vars: ${{ toJSON(vars) }}" in PICK_CALLER_TEXT
    assert "runs-on: ${{ fromJSON(needs.pick.outputs[inputs.system]) }}" in PICK_CALLER_TEXT
    pick = pick_workflow()
    for system in System:   # each is an input and an output the pick workflow has
        assert f"      {system.value}-hosted: ubuntu-slim\n" in PICK_CALLER_TEXT
        assert f"      {system.value}-hosted:\n" in pick and f"      {system.value}:\n" in pick


def test_the_picked_job_is_githubs_when_its_runner_has_no_self_hosted_label() -> None:
    pick = {"name": "pick / Pick runners", "runner_name": "GitHub Actions 3", "labels": ["ubuntu-slim"]}
    hosted = {"name": "job", "runner_name": "GitHub Actions 7", "labels": ["ubuntu-slim"]}
    assert picked_job([pick, hosted]) == ("GitHub Actions 7", True)
    local = {"name": "job", "runner_name": "runshed-pc-a1b2c3-linux-1", "labels": ["self-hosted", "runshed-live-linux"]}
    assert picked_job([pick, local]) == ("runshed-pc-a1b2c3-linux-1", False)
    queued = {"name": "job", "runner_name": None, "labels": ["ubuntu-slim"]}
    assert picked_job([pick, queued]) == ("", False) and picked_job([pick]) == ("", False)


def test_overflow_is_a_paid_scenario_that_reads_a_count_only_as_a_number() -> None:
    overflow = {each.name: each.scenario for each in every()}["overflow"]
    assert overflow.paid and "--paid" in (overflow.why_not(THIS_CHECKOUT, paid=False) or "")
    assert overflow.why_not(THIS_CHECKOUT, paid=True) is None
    assert (number("3"), number("0"), number(None), number(""), number("many")) == (3, 0, -1, -1, -1)


def test_a_paid_scenario_runs_only_with_paid() -> None:
    def nothing(*_: object) -> None:
        pass

    free, paid = Scenario(nothing), Scenario(nothing, paid=True)
    assert free.why_not(THIS_CHECKOUT, paid=False) is None
    assert "--paid" in (paid.why_not(THIS_CHECKOUT, paid=False) or "")
    assert paid.why_not(THIS_CHECKOUT, paid=True) is None
    # Too old a runshed says so first, whether or not it's paid
    old = Runshed("python", "0.4.0", (0, 4, 0))
    assert "needs runshed after 0.4.0" in (paid.why_not(old, paid=True) or "")
    # And a scenario's own reason, asked before the run makes anything
    mine = Scenario(nothing, skip=lambda runshed: "not here" if runshed is old else None)
    assert mine.why_not(THIS_CHECKOUT, paid=False) is None
    assert mine.why_not(Runshed("python", "0.5.0", (0, 5, 0)), paid=False) is None


def test_a_scenario_that_puts_the_computer_to_sleep_runs_only_with_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    mac_sleeps = {each.name: each.scenario for each in every()}["sleep"]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "--sleep" in (mac_sleeps.why_not(THIS_CHECKOUT, paid=True) or "")
    assert mac_sleeps.why_not(THIS_CHECKOUT, paid=False, sleep=True) is None
    monkeypatch.setattr(sys, "platform", "win32")   # and nowhere but on a Mac, whatever the switches
    assert "only a Mac" in (mac_sleeps.why_not(THIS_CHECKOUT, paid=False, sleep=True) or "")


def test_the_sleep_scenario_reads_the_macs_last_wake_and_the_services_log() -> None:
    assert sleep.seconds_in("kern.waketime: { sec = 1797478146, usec = 314835 } Wed Dec 16 21:29:06 2026") == 1797478146
    assert sleep.seconds_in("") == 0
    log = f"INFO {sleep.OFF}\nERROR me/x: heartbeat: HTTP 500\nINFO {sleep.ON}\nINFO more\n"
    assert "heartbeat: HTTP 500" in (sleep.between(log, sleep.OFF, sleep.ON) or "")
    assert sleep.between(f"INFO {sleep.OFF}\n", sleep.OFF, sleep.ON) is None   # it never heard the Mac wake
    assert sleep.between(f"INFO {sleep.ON}\n", sleep.OFF, sleep.ON) is None
    source = (ROOT / "src" / "runshed" / "_fleet.py").read_text(encoding="utf-8")
    assert f'log.info("{sleep.OFF}")' in source and f'log.info("{sleep.ON}")' in source


def test_the_sleep_scenario_sees_a_job_handled_while_the_mac_slept() -> None:
    cancelled = ('2026-12-22 14:58:43,894 WARNING me/x: run 7: job "job (1)" waited 2 minutes for a runshed-live-macos '
                 "runner, and no runner took it: cancelled (queue_timeout_minutes is 2)")   # a real one, in a dark wake
    started = "2026-12-22 14:58:43,894 INFO me/x: macos runner runshed-mac-ab12-macos-cd34 for a queued job"
    log = (f"INFO me/x: macos runner before for a queued job\nINFO {sleep.OFF}\n{cancelled}\n{started}\n"
           f"ERROR me/x: heartbeat: HTTP 500\nINFO {sleep.ON}\nINFO me/x: macos runner after for a queued job\n")
    assert sleep.handled(sleep.between(log, sleep.OFF, sleep.ON) or "") == [cancelled, started]
    assert sleep.handled("") == []


def test_the_sleep_scenario_knows_when_each_systems_vm_started_after_the_wake() -> None:
    log = (f"2026-12-29 21:00:00,100 INFO {sleep.OFF}\n2026-12-29 21:09:00,200 INFO {sleep.ON}\n"
           "2026-12-29 21:09:00,201 INFO linux-arm64: no new VM for 240 s after this computer woke\n"
           "2026-12-29 21:09:09,000 INFO me/x: macos runner runshed-mac-ab12-macos-cd34 for a queued job\n"
           "2026-12-29 21:13:21,000 INFO me/x: linux-arm64 runner runshed-mac-ab12-linux-arm64-ef56 for a queued job\n")
    assert sleep.start_delay(log, "macos") == 9 and sleep.start_delay(log, "linux-arm64") == 261
    assert sleep.start_delay(log, "linux") is None   # another system than linux-arm64
    assert sleep.start_delay(log.replace(sleep.ON, "still asleep"), "macos") is None
    before = "2026-12-29 20:59:00,000 INFO me/x: macos runner before for a queued job\n"
    assert sleep.start_delay(before + log, "macos") == 9


def test_with_arm64_linux_a_job_may_wait_longer_than_the_services_wait_after_a_wake() -> None:
    assert WAKE_SECONDS == {System.LINUX_ARM64: sleep.WAIT}
    assert sleep.limit(["macos"]) == sleep.LIMIT
    # The wait, a look for jobs, and a minute for the sandbox to start and take its job
    assert sleep.limit(["macos", "linux-arm64"]) * 60 >= sleep.WAIT + sleep.POLL + 60
    assert sleep.WAIT > 3 * sleep.POLL   # the heartbeat is read twice that after the wake


def test_a_scenario_on_one_system_takes_linux_where_the_run_has_it() -> None:
    assert one_system(["windows", "linux"]) == "linux" and one_system(["macos", "linux-arm64"]) == "linux-arm64"
    assert one_system(["windows"]) == "windows" and one_system(["macos"]) == "macos"


def test_the_sleep_scenario_counts_the_dark_wakes_of_its_own_sleep() -> None:
    log = """2026-12-22 14:58:21 -0600 DarkWake            \tDarkWake from Deep Idle [CDNP] : due to enet lan0/ 25 secs
2026-12-22 15:51:33 -0600 Wake                \tDarkWake to FullWake from Deep Idle [CDNVA] : due to HID Activity
2026-12-22 16:05:58 -0600 Sleep               \tEntering Sleep state due to 'Software Sleep pid=1808' 15 secs
2026-12-22 16:06:13 -0600 DarkWake            \tDarkWake from Deep Idle [CDNP] : due to ARPT/ 25 secs
2026-12-22 16:09:53 -0600 Wake                \tWake from Deep Idle [CDNVA] : due to rtc/HID Activity
"""
    assert sleep.dark_wakes(log, datetime(2026, 12, 22, 16, 5, 51)) == 1
    assert sleep.dark_wakes(log, datetime(2026, 12, 22, 14, 56, 20)) == 2 and sleep.dark_wakes("", datetime.min) == 0


def test_the_sleep_scenario_names_what_keeps_a_mac_from_sleeping() -> None:
    listed = """Assertion status system-wide:
   PreventUserIdleSystemSleep     1
Listed by owning process:
   pid 717(WindowServer): [0x000751fb000980eb] 00:00:22 UserIsActive named: "com.apple.iohideventsystem"
   pid 677(RemoteApp): [0x000142410001915f] 110:29:49 PreventUserIdleSystemSleep named: "serving remote sessions"
   pid 677(RemoteApp): [0x000753e400058291] 00:00:56 PreventUserIdleDisplaySleep named: "a client connected"
   pid 659(powerd): [0x0007531600018264] 00:04:22 PreventUserIdleSystemSleep named: "while display is on"
   pid 85(Some App): [0x0000000100008ea0] 00:01:15 NoIdleSleepAssertion named: "Electron"
"""
    assert sleep.holders(listed) == [] and sleep.holders("") == []   # these only stop the sleep of an idle Mac
    listed += ('   pid 659(powerd): [0x00079a2b0011890f] 00:25:03 NetworkClientActive named: '
               '"com.apple.powermanagement.ttyassertion"  \n'
               '   pid 96(caffeinate): [0x00079a2b00118910] 00:00:03 PreventSystemSleep named: "caffeinate"\n')
    assert sleep.holders(listed) == ["an open SSH session", "caffeinate"]


def test_the_last_release_is_pypis_newest(tmp_path: Path) -> None:
    answer = tmp_path / "runshed.json"
    answer.write_text('{"info": {"version": "0.5.0"}}', encoding="utf-8")
    assert install.last_release(answer.as_uri()) == "0.5.0"
    answer.write_text('{"info": {"version": "<html>"}}', encoding="utf-8")
    with pytest.raises(SystemExit, match="isn't a release"):
        install.last_release(answer.as_uri())


def test_the_debug_log_scenario_knows_the_runners_lines_and_what_a_secret_looks_like() -> None:
    lines = {"windows": "ran wsb exec --id 1 --command 'powershell.exe -JitConfig ***' --run-as System --raw: exit 0",
             "linux": "ran sbx exec runshed-pc-1 /home/agent/run.sh --jitconfig '***': exit 0 after 9.1 s",
             "macos": "ran /Users/me/macos/tart exec vm /bin/zsh -lc run.sh --jitconfig '***': exit 0 after 9.1 s"}
    assert set(debug_log.RUNNERS) == {system.value for system in System}
    assert debug_log.RUNNERS["linux-arm64"] == debug_log.RUNNERS["linux"]
    for system, line in lines.items():
        assert re.search(debug_log.RUNNERS[system], f"DEBUG {line}")
        assert not re.search(debug_log.RUNNERS[system], f"DEBUG {line.replace('***', 'eyIuc')}")
    request = "DEBUG GET https://api.github.com/repos/me/x/actions/runs: HTTP 200 after 0.2 s"
    assert re.search(debug_log.REQUEST, request) and debug_log.leaks("\n".join([*lines.values(), request])) == []
    assert debug_log.leaks("--jitconfig " + "eyIucnVubmVy" * 40) == ["a runner's config"]
    assert debug_log.leaks("Authorization: Bearer ghs_abcdefghijkl") == ["a GitHub token", "an Authorization header"]
    assert debug_log.leaks("-----BEGIN PRIVATE KEY-----") == ["a private key"]
