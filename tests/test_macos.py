from __future__ import annotations

import hashlib
import io
import os
import tarfile
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import make_settings
from fakes import FakeHttp, FakeRunner, done, reply

from runshed import _macos
from runshed._errors import CommandFailed, RunshedError
from runshed._macos import BASE_PREFIX, BLOCKED, BUILD_PREFIX, SHUTDOWN, TartMacos, base_name, build_script
from runshed._report import Report
from runshed._runner import Completed
from runshed._settings import MacosSettings, Tool

MACOS = make_settings(platform="darwin").macos
PUBLIC = ("93.184.215.14",)
BASE = base_name(MACOS)


def texts(report: Report) -> list[str]:
    return [line.text for line in report.lines]


def tarred(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def pinned(data: bytes) -> MacosSettings:
    sha = hashlib.sha256(data).hexdigest()
    return replace(MACOS, tart=Tool("tart", MACOS.tart.version, sha),
                   softnet=Tool("softnet", MACOS.softnet.version, sha))


def installed(tmp_path: Path, *, setuid: bool = True, monkeypatch: pytest.MonkeyPatch | None = None) -> None:
    """Tart and softnet in place, as setup leaves them; softnet counted as setuid root when asked."""
    for path in (_macos.tart_path(tmp_path, MACOS.tart), _macos.softnet_path(tmp_path, MACOS.softnet)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
    if monkeypatch is not None:
        monkeypatch.setattr(_macos, "setuid_root", lambda path: setuid)


def tart(tmp_path: Path) -> str:
    return str(_macos.tart_path(tmp_path, MACOS.tart))


class Vms:
    """A fake tart: keeps a list of local VMs and OCI images that clone, rename and delete change."""

    def __init__(self, tmp_path: Path, local: Sequence[str] = (), oci: Sequence[str] = ()) -> None:
        self.local = list(local)
        self.oci = list(oci)
        self.tart = tart(tmp_path)
        self.runner = FakeRunner()
        self.on("list", self._list)
        self.on("clone", lambda a: self.local.append(a[3]) or done())
        self.on("rename", lambda a: self.local.__setitem__(self.local.index(a[2]), a[3]) or done())
        self.on("delete", self._delete)
        self.on("run", done(""))
        self.on("stop", self._stop)
        self.threads: list[Callable[[], None]] = []

    def spawn(self, work: Callable[[], None]) -> None:
        """Holds tart run's thread, as if the VM kept running until tart stop."""
        self.threads.append(work)

    def _stop(self, args: Sequence[str]) -> Completed:
        while self.threads:
            self.threads.pop()()
        return done()

    def shut_down(self, args: Sequence[str]) -> Completed:
        """tart exec ... shutdown: the VM stops, as if from inside."""
        return self._stop(args)

    def on(self, word: str, script: Completed | Callable[[Sequence[str]], Completed] | Exception,
           *more: str) -> Vms:
        self.runner.on([self.tart, word, *more], script)
        return self

    def _list(self, args: Sequence[str]) -> Completed:
        return done("\n".join(self.oci if "oci" in args else self.local) + "\n")

    def _delete(self, args: Sequence[str]) -> Completed:
        for vms in (self.local, self.oci):
            if args[2] in vms:
                vms.remove(args[2])
        return done()

    def calls(self, word: str) -> list[tuple[str, ...]]:
        return [c[1:] for c in self.runner.calls if c[:2] == (self.tart, word)]


def test_the_base_vm_follows_the_pins_and_the_script() -> None:
    assert BASE.startswith(BASE_PREFIX) and len(BASE) == len(BASE_PREFIX) + 12
    assert base_name(replace(MACOS, dns=("9.9.9.9",))) != BASE
    assert "\r" not in build_script() and build_script().startswith("#!/usr/bin/env bash\n")


def test_softnet_blocks_every_private_shared_and_link_local_range() -> None:
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "127.0.0.0/8"):
        assert cidr in BLOCKED


def test_setuid_commands_quote_the_path() -> None:
    path = Path("/Users/me/Library/Application Support/runshed/macos/softnet-1/softnet")
    assert _macos.setuid_commands(path) == [f"sudo chown root:wheel '{path}'", f"sudo chmod u+s '{path}'"]
    assert not _macos.setuid_root(path)


def test_prepare_checks_and_unpacks_tart_and_softnet_once(tmp_path: Path) -> None:
    data = tarred({"tart.app/Contents/MacOS/tart": "#!/bin/sh\n", "softnet": "#!/bin/sh\n", "LICENSE": "FSL"})
    macos = pinned(data)
    http = FakeHttp().on("GET", r"github\.com/openai/(tart|softnet)/releases/download/", reply(200, data))
    stale = _macos.tools_dir(tmp_path) / "tart-1.0.0"
    stale.mkdir(parents=True)
    report = Report()
    _macos.prepare(http, tmp_path, macos, report)
    assert _macos.tart_path(tmp_path, macos.tart).is_file() and _macos.softnet_path(tmp_path, macos.softnet).is_file()
    assert os.access(_macos.tart_path(tmp_path, macos.tart), os.X_OK)
    assert not stale.exists()
    assert [u for _, u, _, _ in http.requests] == [
        f"https://github.com/openai/tart/releases/download/{MACOS.tart.version}/tart.tar.gz",
        f"https://github.com/openai/softnet/releases/download/{MACOS.softnet.version}/softnet.tar.gz"]
    _macos.prepare(http, tmp_path, macos, report)
    assert len(http.requests) == 2
    assert texts(report)[-2:] == [f"tart {MACOS.tart.version}", f"softnet {MACOS.softnet.version}"]


def test_prepare_refuses_a_download_with_another_sha256(tmp_path: Path) -> None:
    http = FakeHttp().on("GET", r"github\.com", reply(200, b"not it"))
    with pytest.raises(RunshedError, match="not the pinned"):
        _macos.prepare(http, tmp_path, MACOS, Report())
    http = FakeHttp()
    with pytest.raises(RunshedError, match="HTTP 404"):
        _macos.prepare(http, tmp_path, MACOS, Report())


def test_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "aren't downloaded" in str(TartMacos(FakeRunner(), tmp_path, MACOS).ready())
    installed(tmp_path, setuid=False, monkeypatch=monkeypatch)
    why = str(TartMacos(FakeRunner(), tmp_path, MACOS).ready())
    assert "setuid" in why and "sudo chmod u+s" in why
    installed(tmp_path, monkeypatch=monkeypatch)
    assert "isn't built" in str(TartMacos(Vms(tmp_path).runner, tmp_path, MACOS).ready())
    assert TartMacos(Vms(tmp_path, [BASE]).runner, tmp_path, MACOS).ready() is None
    failing = Vms(tmp_path).on("list", done("", 1, "broken"))
    assert "tart list failed" in str(TartMacos(failing.runner, tmp_path, MACOS).ready())


def test_tart_gets_its_own_folder_and_finds_softnet_on_path(tmp_path: Path) -> None:
    seen: list[dict[str, str]] = []

    class Recording(FakeRunner):
        def run(self, args: Sequence[str], **kwargs: object) -> Completed:  # type: ignore[override]
            seen.append(dict(kwargs.get("env") or {}))  # type: ignore[call-overload]
            return super().run(args)

    TartMacos(Recording(), tmp_path, MACOS, path="/usr/bin:/bin").vms()
    assert seen == [{"TART_HOME": str(tmp_path / "tart"),
                     "PATH": f"{_macos.softnet_path(tmp_path, MACOS.softnet).parent}:/usr/bin:/bin"}]


def test_build_needs_softnet_setuid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, setuid=False, monkeypatch=monkeypatch)
    with pytest.raises(RunshedError, match="sudo chown root:wheel"):
        TartMacos(Vms(tmp_path).runner, tmp_path, MACOS).build(Report())


def test_build_makes_the_base_vm_in_a_throwaway_clone_and_removes_old_ones(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    old_image = "ghcr.io/cirruslabs/macos-tahoe-base@sha256:" + "0" * 64
    build = BUILD_PREFIX + BASE.removeprefix(BASE_PREFIX)
    vms = Vms(tmp_path, [BASE_PREFIX + "old", "mine"], [old_image]).on("exec", done("... base ready\n"))
    vms.on("exec", vms.shut_down, build, "sudo", SHUTDOWN)
    report = Report()
    TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=lambda _: None).build(report)
    assert vms.calls("pull") == [("pull", MACOS.base_image, "--concurrency", "4")]
    assert vms.calls("clone") == [("clone", MACOS.base_image, build)]
    script = [c for c in vms.calls("exec") if "bash" in c]
    assert script == [("exec", "-i", build, "sudo", "bash", "-s", "--", MACOS.runner.version, MACOS.runner.sha256,
                       ",".join(MACOS.dns))]
    # shut down from inside before it's stopped and kept, so macOS has written build.sh's changes to the disk
    order = [c[1:3] for c in vms.runner.calls if c[0] == vms.tart and c[1] in ("exec", "stop", "rename")]
    assert order[-3:] == [("exec", build), ("stop", build), ("rename", build)]
    assert vms.calls("exec")[-1] == ("exec", build, "sudo", "/sbin/shutdown", "-h", "now")
    assert vms.calls("rename") == [("rename", build, BASE)]
    assert sorted(vms.local) == sorted([BASE, "mine"]) and vms.oci == []
    assert texts(report) == [f"base VM {BASE} built from ghcr.io/cirruslabs/macos-tahoe-base",
                             f"removed {BASE_PREFIX}old", f"removed {old_image}"]


def test_build_skips_a_base_vm_that_is_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    vms = Vms(tmp_path, [BASE], [MACOS.base_image])
    report = Report()
    TartMacos(vms.runner, tmp_path, MACOS).build(report)
    assert vms.calls("pull") == [] and vms.calls("clone") == [] and vms.oci == [MACOS.base_image]
    assert texts(report) == [f"base VM {BASE} ready"]


def test_a_build_vm_that_doesnt_shut_down_is_deleted_not_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    vms = Vms(tmp_path).on("exec", done("... base ready\n"))
    clock = iter(range(0, 10_000, 10))
    with pytest.raises(RunshedError, match="didn't shut down within"):
        TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=lambda _: None,
                  clock=lambda: float(next(clock))).build(Report())
    assert vms.local == [] and vms.calls("rename") == []


def test_a_build_vm_keeps_going_when_tart_exec_loses_the_guest_it_shut_down(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """As on a Mac: the guest agent goes down with the VM, so tart exec ... shutdown fails, and so would any other."""
    installed(tmp_path, monkeypatch=monkeypatch)
    build = BUILD_PREFIX + BASE.removeprefix(BASE_PREFIX)
    vms = Vms(tmp_path).on("exec", done("... base ready\n"))
    vms.on("exec", lambda a: done("", 0 if vms.threads else 1, "Transport became inactive"), build, "true")

    def shut_down(args: Sequence[str]) -> Completed:
        vms.shut_down(args)
        return done("Shutdown NOW!", 1, "Error: unavailable (14): Transport became inactive")

    vms.on("exec", shut_down, build, "sudo", SHUTDOWN)
    TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=lambda _: None).build(Report())
    assert vms.local == [BASE]


def test_a_shutdown_that_fails_in_the_guest_stops_the_build_at_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    build = BUILD_PREFIX + BASE.removeprefix(BASE_PREFIX)
    vms = Vms(tmp_path).on("exec", done("... base ready\n"))
    vms.on("exec", done("", 1, f"sudo: {SHUTDOWN}: command not found"), build, "sudo", SHUTDOWN)
    slept: list[float] = []
    with pytest.raises(RunshedError, match="didn't shut down: sudo: /sbin/shutdown: command not found"):
        TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=slept.append).build(Report())
    assert slept == []   # it didn't wait for a shutdown that never started
    assert vms.local == [] and vms.calls("rename") == []


def test_a_failed_build_deletes_its_vm_and_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    vms = Vms(tmp_path).on("exec", done("", 1, "shasum: WARNING: 1 computed checksum did NOT match"), "-i")
    with pytest.raises(RunshedError, match="did NOT match"):
        TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=lambda _: None).build(Report())
    assert vms.local == [] and vms.calls("rename") == []


def test_an_image_whose_guest_agent_isnt_admin_with_sudo_is_refused(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    build = BUILD_PREFIX + BASE.removeprefix(BASE_PREFIX)
    vms = Vms(tmp_path).on("exec", done("", 1), build, "sh", "-c", _macos.USER_CHECK)
    with pytest.raises(RunshedError, match=f"{MACOS.base_image} can't run jobs: .* user admin, with passwordless sudo"):
        TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=lambda _: None).build(Report())
    assert vms.local == [] and vms.calls("rename") == []
    assert not [c for c in vms.calls("exec") if "bash" in c]   # build.sh never ran


@pytest.mark.parametrize("own", [True, False])
def test_a_users_image_without_the_guest_agent_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                        own: bool) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    vms = Vms(tmp_path).on("exec", done("", 1))
    clock = iter(range(0, 10_000, 100))
    with pytest.raises(RunshedError, match="didn't answer within 300 s") as e:
        TartMacos(vms.runner, tmp_path, replace(MACOS, own_image=own), spawn=vms.spawn, sleep=lambda _: None,
                  clock=lambda: float(next(clock))).build(Report())
    assert (f"is Tart's guest agent in {MACOS.base_image}?" in str(e.value)) is own
    assert vms.local == []


def test_an_old_vm_that_cant_be_removed_is_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed(tmp_path, monkeypatch=monkeypatch)
    vms = Vms(tmp_path, [BASE, BASE_PREFIX + "old"]).on("delete", done("", 1, "in use"))
    report = Report()
    TartMacos(vms.runner, tmp_path, MACOS).build(report)
    assert f"couldn't remove {BASE_PREFIX}old: in use" in texts(report)


def test_each_job_gets_a_clone_of_the_base_vm_and_the_runner_runs_attached(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE])
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, spawn=vms.spawn, sleep=lambda _: None)
    name = "runshed-air-macos-abc"
    assert macos.boot(name) == name and macos.named   # so the service knows it before the VM is there
    assert vms.calls("clone") == [("clone", BASE, name)]
    assert vms.calls("set") == [("set", name, "--cpu", "4", "--memory", "8192", "--random-mac", "--random-serial")]
    assert vms.calls("exec") == [("exec", name, "true")]
    assert macos.run(name, "abc+/=", 600) == 0
    assert vms.calls("exec")[-1] == ("exec", name, *_macos.LOGIN_SHELL, _macos.RUNNER, "--jitconfig", "abc+/=")
    assert vms.runner.secrets[-1] == "abc+/="   # which the log and an error then leave out
    macos.destroy(name)
    assert vms.calls("stop")[-1] == ("stop", name, "--timeout", "30")
    assert vms.local == [BASE]


def test_the_vm_runs_without_graphics_audio_clipboard_or_private_networks(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE])
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, spawn=vms.spawn, sleep=lambda _: None)
    macos.boot("vm")
    macos.destroy("vm")
    assert vms.calls("run") == [("run", "vm", "--no-graphics", "--no-audio", "--no-clipboard",
                                 f"--net-softnet-block={','.join(BLOCKED)},93.184.215.14/32")]


def test_no_vm_starts_without_the_public_address(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE])
    with pytest.raises(RunshedError, match="public address"):
        TartMacos(vms.runner, tmp_path, MACOS, spawn=vms.spawn, sleep=lambda _: None).boot("vm")
    assert vms.calls("clone") == [] and vms.local == [BASE]


def test_a_warm_vm_is_replaced_when_the_public_address_changed(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE])
    public = [("93.184.215.14",)]
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: public[0], spawn=vms.spawn, sleep=lambda _: None)
    macos.boot("vm")
    assert macos.run("vm", "abc", 600) == 0
    assert len(vms.calls("clone")) == 1
    public[0] = ("93.184.215.99",)
    assert macos.run("vm", "abc", 600) == 0
    assert len(vms.calls("clone")) == 2 and ("delete", "vm") in vms.calls("delete")
    assert vms.calls("exec")[-1][-2:] == ("--jitconfig", "abc")
    macos.destroy("vm")   # tart run's thread runs now (Vms.spawn)
    assert [call[-1].rsplit(",", 1)[-1] for call in vms.calls("run")] == ["93.184.215.14/32", "93.184.215.99/32"]


def test_a_guest_agent_check_that_times_out_is_tried_again(tmp_path: Path) -> None:
    tries = iter([CommandFailed(["tart"], -1, "timed out after 30 s"), done("", 1)])

    def agent(args: Sequence[str]) -> Completed:
        answer = next(tries, done())
        if isinstance(answer, Exception):
            raise answer
        return answer

    vms = Vms(tmp_path, [BASE]).on("exec", agent)
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, spawn=vms.spawn, sleep=lambda _: None)
    assert macos.boot("vm") == "vm"
    assert vms.calls("exec") == [("exec", "vm", "true")] * 3


def test_a_vm_that_stops_while_starting_or_doesnt_answer_is_deleted(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE]).on("run", done("", 1, "softnet: not setuid")).on("exec", done("", 1))
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, sleep=lambda _: None,
                      spawn=lambda work: work())
    with pytest.raises(RunshedError, match="stopped while starting: softnet: not setuid"):
        macos.boot("vm")
    assert vms.local == [BASE]
    clock = iter(range(0, 10_000, 100))
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, sleep=lambda _: None, spawn=vms.spawn,
                      clock=lambda: float(next(clock)))
    with pytest.raises(RunshedError, match="didn't answer within 300 s"):
        macos.boot("vm")
    assert vms.local == [BASE]


TIMED_OUT = CommandFailed(["tart"], -1, "timed out after 120 s")


def mac(vms: Vms, tmp_path: Path, spawn: Callable[[Callable[[], None]], None] | None = None) -> TartMacos:
    return TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, spawn=spawn or vms.spawn,
                     sleep=lambda _: None)


def test_a_vm_is_deleted_when_tart_stop_times_out(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE])
    macos = mac(vms, tmp_path)
    macos.boot("vm")
    vms.on("stop", TIMED_OUT)
    macos.destroy("vm")
    assert vms.calls("delete") == [("delete", "vm")] and vms.local == [BASE]


def test_a_vm_that_cant_be_deleted_is_an_error_and_one_that_is_gone_isnt(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE, "vm"]).on("delete", done("", 1, 'VM "vm" is running'))
    macos = mac(vms, tmp_path)
    with pytest.raises(CommandFailed, match="is running"):
        macos.destroy("vm")
    macos.destroy("gone")


def test_a_clone_that_timed_out_is_deleted(tmp_path: Path) -> None:
    vms = Vms(tmp_path, [BASE])

    def slow(args: Sequence[str]) -> Completed:
        vms.local.append(args[3])
        raise TIMED_OUT
    vms.on("clone", slow)
    with pytest.raises(CommandFailed, match="timed out"):
        mac(vms, tmp_path).boot("vm")
    assert vms.local == [BASE]


def test_boot_says_why_it_failed_when_the_vm_cant_be_deleted_either(tmp_path: Path,
                                                                    caplog: pytest.LogCaptureFixture) -> None:
    vms = Vms(tmp_path, [BASE]).on("run", done("", 1, "softnet: not setuid")).on("delete", TIMED_OUT)
    with pytest.raises(RunshedError, match="stopped while starting: softnet: not setuid"):
        mac(vms, tmp_path, spawn=lambda work: work()).boot("vm")
    assert "vm: its start failed; deleting its VM: " in caplog.text


def test_run_refuses_an_odd_jit_config_and_reports_a_timeout(tmp_path: Path) -> None:
    with pytest.raises(RunshedError, match="characters"):
        TartMacos(FakeRunner(), tmp_path, MACOS).run("x", "abc; rm -rf /", 600)
    vms = Vms(tmp_path, [BASE])
    macos = TartMacos(vms.runner, tmp_path, MACOS, public=lambda: PUBLIC, spawn=vms.spawn, sleep=lambda _: None)
    macos.boot("x")
    vms.on("exec", CommandFailed(["tart"], -1, "timed out"), "x", *_macos.LOGIN_SHELL)
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        macos.run("x", "abc", 600)
    vms.on("exec", done("", 3), "x", *_macos.LOGIN_SHELL)
    assert macos.run("x", "abc", 600) == 3


def test_probe_pipes_the_checks_into_the_vm_in_a_login_shell(tmp_path: Path) -> None:
    from runshed._macos import LOGIN_SHELL, probe_script
    mac = TartMacos(FakeRunner(), tmp_path, MACOS)
    fake = FakeRunner().on([str(mac.tart), "exec"], done("ok: a VM (macOS 15.5)\nok: no IPv6 beyond the link\n"))
    found = TartMacos(fake, tmp_path, MACOS).probe("runshed-mac-test-abc", 600, 50123, ["93.184.215.14:443"])
    assert fake.calls[-1] == (str(mac.tart), "exec", "-i", "runshed-mac-test-abc", *LOGIN_SHELL, "bash", "-s", "--",
                              "50123", "93.184.215.14:443")
    with pytest.raises(RunshedError, match="not address:port"):
        TartMacos(fake, tmp_path, MACOS).probe("x", 600, 50123, ["93.184.215.14:443 x"])
    assert found == [(True, "a VM (macOS 15.5)"), (True, "no IPv6 beyond the link")]
    assert "\r" not in probe_script() and "kern.hv_vmm_present" in probe_script()
    timed_out = FakeRunner().on([str(mac.tart), "exec"], CommandFailed(["tart"], -1, "timed out"))
    with pytest.raises(RunshedError, match="ran over 10 minutes"):
        TartMacos(timed_out, tmp_path, MACOS).probe("x", 600, 50123)
