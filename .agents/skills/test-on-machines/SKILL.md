---
name: test-on-machines
description: Test a change to runshed in real VMs with runshed test or runshed test --workflow, and put the result in the pull request. Use when a change touches how a VM is built, started or isolated, how jobs run, the service, or a pin the VMs get.
---

# Test on a real machine

CI never starts a VM, and the tests use fakes. So a change to what happens in or around a VM is tested on the
maintainer's machines. [Security](../../../README.md#security) says what a VM must not reach, which is what `runshed test`
checks. Run every command from the top of the repo.

## 1. Which test, on which system

| The change | Where | Test |
|---|---|---|
| `_windows.py`, `_tools.py`, `payload/windows/`, a Windows tool's pin | Windows PC | `runshed test` |
| `_linux.py`, `payload/linux/`, the Linux image, shellcheck or sbx | Windows PC, and a Linux computer when the change touches running on a Linux host (KVM, lingering, systemd) | `runshed test` |
| `_macos.py`, `_power.py`, `payload/macos/`, the macOS image, Tart or softnet | Mac | `runshed test` |
| The Actions runner's pin, `_public.py`, `_listener.py` | Each system that uses it | `runshed test` |
| How jobs run: `_fleet.py`, `_github.py`, `_service.py`, the service's part of `_app.py`, or how a payload starts the runner | Each system it affects, or one when the code is the same for all | `runshed test --workflow` |
| Docs, tests, CI, the pick workflow | None: CI is the test | |

A check that changes in `payload/<system>/probe.*` changes in `examples/runshed-probe.yml` too. `--workflow` runs the copy
in the probe repo (`[github] probe_repo`), so that copy has to be updated first: ask the maintainer.

You can test only on the computer you run on. For the other systems, say in the pull request that they aren't tested, and
which commands the maintainer has to run there.

## 2. Which way

- **Without touching the service:** `uv run runshed test` runs this checkout's code. It's enough when the change needs no
  new tools, template or base VM. Windows Sandbox runs one at a time, so a Windows job running now gets in its way: look
  at `runshed status` first.
- **As the installed service:** needed for `--workflow`, which tests the service that is running and not your checkout, and
  when a payload or a pin changed. `runshed setup` then builds new tools, a template or a base VM and **deletes the ones
  the installed version uses**, so never run it from a checkout while the service runs.

## 3. Test it as the installed service

This replaces the maintainer's running service, and a job that runs meanwhile fails. Ask once before you start: say
which commands you will run, what they download or build, and that jobs go to GitHub's runners meanwhile, which costs paid
minutes, or wait where a system's fallback is off. Commit and push first.

1. Note what is installed: `uv tool list --show-version-specifiers`. It may be a commit and not a release.
2. `runshed status`: no VM may be running a job. Then `runshed stop`.
3. `uv tool install --force --refresh "git+https://github.com/seanmccu/runshed@<commit>"`, with the branch's full commit.
4. `runshed setup`, then `runshed start`. If setup asks for `sudo` or administrator rights, the maintainer runs it.
5. `runshed test --workflow`, which does everything `runshed test` does and then runs a real job on each system. A warning
   that the probe ran on another computer means that this one wasn't tested: run it again.
6. Put back what step 1 showed, in the same way: stop, install, setup, start, `runshed test`. For a release that is
   `uv tool install --force --refresh runshed`. Leave the branch's build installed only if the maintainer says so.

If a step fails, still do step 6, and say what failed.

## 4. What goes in the pull request

- The commit tested, the systems, and the way (from the checkout, or as the installed service).
- The result of each system: its checks, and for `--workflow` that the probe passed.
- What wasn't tested, and why.
- What a user runs to apply the change.

Leave out computer names, the public address and the names of private repos. `runshed test` prints all three, and runner
names contain the computer's, so write a summary and don't paste the output.
