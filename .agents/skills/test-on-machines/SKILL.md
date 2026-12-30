---
name: test-on-machines
description: Test a change to runshed in real VMs, with the live test or runshed test, and put the result in the pull request. Use when a change touches how a VM is built, started or isolated, how jobs run, the service, or a pin the VMs get.
---

# Test on a real machine

CI never starts a VM, and the tests use fakes. So a change to what happens in or around a VM is tested on the
maintainer's machines. [Isolation](../../../docs/isolation.md) says what a VM must not reach. Run every command from the
top of the repo.

## 1. Which test, on which system

| The change | Where | Test |
|---|---|---|
| `_windows.py`, `_tools.py`, `payload/windows/`, a Windows tool's pin | Windows PC | the live test's `fresh-vm` and `probe`, and `runshed test` |
| `_linux.py`, `payload/linux/`, the Linux image, shellcheck, rustup or sbx | Windows PC, and a Linux computer when the change touches running on a Linux host (KVM, lingering, systemd). A Mac too, for arm64 Linux, when the change isn't the same for both CPUs (`payload/linux/build.sh`, an arm64 pin) or is about sbx on a Mac: the live test needs `--system linux-arm64` there | the live test's `fresh-vm` and `probe`, and `runshed test` |
| `_macos.py`, `payload/macos/`, the macOS image, Tart or softnet | Mac | the live test's `fresh-vm` and `probe`, and `runshed test` |
| The Actions runner's pin, `_runner.py`, `_public.py`, `_listener.py`, `_checks.py`, a VM setting in the defaults | Each system that uses it | the live test's `fresh-vm` and `probe`, and `runshed test` |
| What languages jobs can set up: `[service] languages`, a `[languages.<name>]` table's sites | Each system it affects | the live test's `languages` |
| How jobs run: `_fleet.py`, `_cancel.py`, `_github.py`, `_app.py`'s `serve`, or how a payload starts the runner | Each system it affects, or one when the code is the same for all | the live test's scenarios that cover it |
| The installed service itself: `_service.py`, `start`, `stop`, `restart`, `_power.py` | Each system it affects | As the installed service (below). For `_power.py`, and for the wait after a wake in `_fleet.py`, the live test's `sleep`, which the maintainer runs on the Mac |
| Docs, tests, CI, the pick workflow | None: CI is the test | |

When a change matches several rows, do each test they name. A new feature, or a change to how the service or a VM
behaves, also adds or changes a live test scenario: [live-test](../live-test/SKILL.md).

A check that changes in `payload/<system>/probe.*` changes in `examples/runshed-probe.yml` too. The live test puts this
checkout's copy into its own repo, so it tests the change as it is. `runshed test --workflow` runs the copy in the probe
repo (`[github] probe_repo`), which has to be updated first: ask the maintainer. The same goes for
`examples/runshed-languages.yml`.

You can test only on the computer you run on. For the other systems, say in the pull request that they aren't tested, and
which commands the maintainer has to run there.

Windows Sandbox runs one at a time. `runshed test` starts its own, so it fails while a Windows job runs, while the service
keeps one started (`[windows] warm = 1`), or while the maintainer has one open. Look at `runshed status` before each test.
The live test waits until none is open.

## 2. Which way

- **The live test** ([live-test](../live-test/SKILL.md)): this checkout's `serve`, in test homes beside the installed
  service, through real jobs. Its machines build their own tools and Linux template, so it never touches the installed
  service, also when `setup` has something to build. Use it for everything in its rows.
- **`uv run runshed test`, from the checkout:** the isolation checks from the host's side, in the installed service's
  home. It's enough when `runshed setup` would build nothing new. When it would, the live test's `probe` covers the
  same checks from inside a job, and `runshed test` waits for the installed service to get the change.
- **As the installed service** (below): only for the installed service itself, which the live test never starts.

Never run `setup` from a checkout while the service runs: it **deletes the tools, template or base VM the installed version
uses**.

## 3. Test it as the installed service

This replaces the maintainer's running service. Find out what `setup` will download and build: compare
`src/runshed/defaults` and `src/runshed/payload` with the installed version (`git diff <its tag or commit> -- <folder>`),
which may be older than `main`. Then ask once, saying:

- which commands you will run, what they download or build, and that putting the old version back may download it again;
- that a job running now would fail, and that new jobs go to GitHub's runners meanwhile, which costs paid minutes, or wait
  where a system's fallback is off. A job already queued for this computer waits until the service is back.

Commit and push first. Then:

1. Note what is installed: `uv tool list --show-version-specifiers`. It may be a commit and not a release.
2. `runshed status`: no VM may be running a job. Then `runshed stop`.
3. `uv tool install --force --refresh "git+https://github.com/seanmccu/runshed@<commit>"`, with the branch's full commit.
4. `runshed setup`, then `runshed start`. When setup stops because it needs `sudo` or administrator rights, it says what to
   run: the maintainer runs that.
5. `runshed test --workflow`, which does everything `runshed test` does and then runs a real job on each system. A warning
   that the probe ran on another computer means that this one wasn't tested: run it again.
6. Put back what step 1 showed: stop, install, setup, start, `runshed test`. Install a commit as in step 3. For a release,
   `uv tool install --force --refresh runshed` gives the newest one. If that isn't the one you noted, install
   `"runshed==<version>"` and tell the maintainer that the tool stays on that version until it's installed without `==`.
   Leave the branch's build installed only if the maintainer says so.

If a step fails, still do step 6, and say what failed.

## 4. What goes in the pull request

- The commit tested, the systems, and the way (the live test, `runshed test` from the checkout, or as the installed
  service). For the live test, its report: [live-test](../live-test/SKILL.md#report-it).
- The result of each system: its checks, and for `--workflow` that the probe passed.
- What wasn't tested, and why.
- What a user runs to apply the change.

Leave out computer names, the public address and the names of private repos. `runshed test` prints all three, and runner
names contain the computer's, so write a summary and don't paste the output.
