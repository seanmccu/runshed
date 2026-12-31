# runshed

**Run your private repos' GitHub Actions jobs on computers you already own, each in a fresh VM that is deleted
afterwards.**

GitHub charges for private repos' jobs by the minute once your plan's included amount is used up: $0.006 on Linux,
$0.010 on Windows and $0.062 on macOS (December 2026). Tests on all three systems, or coding agents that open pull
requests all day, use that up fast. Minutes on your own machines are free, but an ordinary self-hosted runner runs
every pull request's code right on your computer, beside your files and on your home network, and what one job leaves
behind is there for the next.

runshed gives you the free minutes and keeps the jobs off your computer itself:

- **A clean VM for every job.** Neither the VM nor its runner is ever reused, so no job can tamper with the next one.
- **Your computer and network stay out of reach.** A job can't open your files, or connect to your computer, your home
  network or your tailnet. `runshed test` starts a real VM and checks.
- **No Actions minutes at all.** A job waits for your computer while it's off or asleep, or for another computer
  serving the same system. Or turn on the fallback: new jobs then go to GitHub's runners meanwhile, through a small
  job on GitHub's cheapest runner (about $0.002 a run), and a comment on the pull request says so.
- **Windows, Linux and macOS.** One Windows PC serves both Windows and Linux jobs; add a Mac for macOS. A
  Mac can also serve arm64 Linux jobs.
- **Jobs run side by side.** One computer can run several Linux VMs at once (2 unless you change it), and a Mac up to 2
  macOS VMs (1 unless you change it). Windows Sandbox allows one at a time. For more, add computers: several can serve
  the same system, and their VMs add up.
- **Little to set up.** `runshed init` sets up the computer and the GitHub App. In a workflow, you change each
  `runs-on`.

| Jobs | Run on | Each job's VM |
|---|---|---|
| Windows | a Windows 11 Pro PC | Windows Sandbox |
| Linux | the same Windows PC, or an x64 Linux computer | a Docker Sandboxes (sbx) microVM |
| arm64 Linux | the same Mac as macOS jobs, once you turn it on | a Docker Sandboxes (sbx) microVM |
| macOS | a Mac with Apple silicon | a Tart clone of a base VM |

**What it's not for:** public repos, where GitHub's runners are free and anyone can open a pull request (runshed skips
them), and jobs that need secrets, which should stay on GitHub's runners ([Security](#security)).

[Getting started](#getting-started) · [How it works](#how-it-works) · [Commands](#commands) · [Settings](#settings) ·
[Security](#security) · [All the docs](#docs) · [What changed](https://github.com/seanmccu/runshed/blob/main/CHANGELOG.md)

## Getting started

Set the computer up, then your repos. Use a real terminal (not one inside an app that keeps its own copy of your
profile).

### On Windows

A PC with Windows 11 Pro serves Windows and Linux jobs. Linux jobs run in Docker Sandboxes (sbx), which needs a Docker
account.

1. **Turn on Windows Sandbox and the Windows Hypervisor Platform,** in PowerShell opened with Run as administrator.
   Then restart. (If you skip this, `runshed init` turns on what's off, and asks you to restart.)

   ```powershell
   Enable-WindowsOptionalFeature -Online -All -FeatureName Containers-DisposableClientVM, HypervisorPlatform
   ```
2. **Install [uv](https://docs.astral.sh/uv/),** in a normal terminal:

   ```powershell
   winget install -e --id astral-sh.uv
   ```
3. **Install runshed and sbx,** in a new terminal, so that it finds `uv`:

   ```powershell
   uv tool install runshed
   uv tool update-shell
   winget install -h Docker.sbx
   ```
4. **Set sbx up,** in a new terminal again, so that it finds `sbx` and `runshed`:

   ```powershell
   sbx login
   sbx policy init balanced
   ```
5. **Run `runshed init`.** It runs `runshed setup`, `app`, `start` and `test`: it downloads the jobs' tools, makes
   runshed's GitHub App in your browser, starts the service, and checks a fresh VM on each system. If it stops, run it
   again: it picks up where it stopped. A warning that runshed is tested with another version of sbx is expected, since
   `winget` installs the newest.

More, and Windows jobs without sbx: [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#windows).

### On Linux

An x64 computer with virtualization on (KVM), on Ubuntu 24.04 or later, serves Linux jobs. So does a
[VM](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#in-a-vm) like that, or a [container](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#in-a-container) on either.

1. **Install sbx,** sign in to Docker and set its network policy: the commands are in
   [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#a-linux-computer).
2. **Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then runshed:** `uv tool install runshed`, then
   `uv tool update-shell`, and open a new terminal.
3. **Run `runshed init`.** On a server you reach over SSH, see
   [A headless machine](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#a-headless-machine) first.

### On a Mac

A Mac with Apple silicon, on macOS 26 or newer, with about 80 GB free, serves macOS jobs. Jobs that need Xcode need
another image, and about 120 GB: [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#a-macos-image-with-xcode).

1. **Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then runshed:** `uv tool install runshed`, then
   `uv tool update-shell`, and open a new terminal.
2. **Run `runshed init`.** What it downloads and asks for: [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#macos).

A Mac can serve arm64 Linux jobs too, in sbx, as a system of its own (`runshed-linux-arm64`): programs and images for x64
don't run there. How to turn it on: [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#arm64-linux-jobs-on-a-mac).

**On each computer after the first,** run `runshed init --join` instead. It uses the same App with a key of that
computer's own: GitHub makes the key in your browser, and `init` picks up the download and asks for the App's ID.

### Your repos

1. **Install the App on your private repos,** from the link `init` prints. Not on a repo whose jobs would bring
   secrets onto your machine ([Secrets](https://github.com/seanmccu/runshed/blob/main/docs/workflows.md#secrets)). The service picks a repo up within 5 minutes.
   An organization's repos need an App of the organization's: [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#repos-in-an-organization).
2. **Point each job at your machines** with runshed's label for its system. In a clone of the repo, run
   `runshed repo add <owner/name>`. It checks the repo and prints the changes to paste into each workflow; it edits
   nothing. For example:

   ```yaml
   jobs:
     test:
       runs-on: [self-hosted, runshed-windows]
   ```

   With a system's fallback on, it prints the pick job instead: [workflows.md](https://github.com/seanmccu/runshed/blob/main/docs/workflows.md#the-pick-job).

**Check it's working:** `runshed status` shows the service, its heartbeat and the repos it serves, and the next run
of a workflow you changed shows a `runshed-<computer>-...` runner in its jobs' logs. `runshed repo check
<owner/name>` says what's missing for a repo.

What `init` does on each system, and how to run runshed in a VM or a container:
[setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md). To update: [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#updating). Something doesn't work:
[troubleshooting.md](https://github.com/seanmccu/runshed/blob/main/docs/troubleshooting.md).

## How it works

1. **A job asks for runshed's label.** Its `runs-on` is `[self-hosted, runshed-<system>]`, so it waits in GitHub's
   queue until one of your machines serving that system takes it. While they're all off, it waits; GitHub cancels a
   job that has waited 24 hours.
2. **The service runs each job in a fresh VM.** `runshed serve`, started at your sign-in, looks for queued jobs every
   15 seconds. For each job whose `runs-on` is `[self-hosted, runshed-<system>]`, it gets a runner from GitHub that
   is good for that one job, starts a fresh VM, runs the runner in it until the job is done, then deletes both.
3. **It writes the heartbeat.** Every minute the service sets `RUNSHED_<SYSTEM>_SEEN` in each repo it serves: the
   private repos the App is installed on, listed again every 5 minutes. The pick job below reads it. The heartbeat
   stops when:
   - **a system can't run jobs,** as while sbx is signed out of Docker: for that system only;
   - **VMs keep failing:** the service waits before the next one (1 minute, doubling up to 10);
   - **the Actions runner is too old:** GitHub stops sending jobs to a runner 63 days after a newer release, so the
     service stops taking them after 61 ([updating](https://github.com/seanmccu/runshed/blob/main/docs/setup.md#updating) gets the newest);
   - **the machine stops:** `runshed stop`, or a Mac going to sleep, sets it to 0 at once. While a job runs, a Mac
     doesn't idle to sleep (closing the lid still sleeps it). A Linux computer is taken to be always on: runshed
     doesn't watch for sleep there.
4. **The fallback, if you turn it on.** With `fallback = true` for a system, each workflow starts with a pick job on
   GitHub's `ubuntu-slim` runner (`.github/workflows/pick.yml`, about $0.002 a run). A job can't move once it's queued,
   so it decides first: while the heartbeat is under 3 minutes old, the system's jobs go to your machine; older, to
   GitHub's runner. With `overflow_after` set too, they also go there while more than that many jobs wait for a free VM
   on your machine. A job left waiting 5 minutes for a machine that went quiet is moved by any service that runs and
   serves the repo: it cancels the run and runs all of it again, and the pick job sends the job to GitHub's runner. On a
   pull request, the pick job keeps one comment saying which systems ran on GitHub's runners (paid minutes), and edits
   it when they're back.
5. **It cancels queued runs nobody waits for.** A queued run that a newer push to the same pull request or branch
   replaced, or whose pull request has a merge conflict, is cancelled before it takes a VM. Never on the default
   branch: [workflows.md](https://github.com/seanmccu/runshed/blob/main/docs/workflows.md#runs-cancelled-before-they-start) says which runs, and how to turn it off.

Why it's built this way: [design.md](https://github.com/seanmccu/runshed/blob/main/docs/design.md).

## Commands

```sh
runshed init                    # set this computer up, start to end
runshed status                  # the service, its heartbeat, the repos it serves and its VMs
runshed stop                    # stop it: its VMs are deleted, and jobs wait (or fall back)
runshed start                   # start it again, and at every sign-in or boot
runshed restart                 # after changing a setting
runshed test                    # check a fresh VM on each system
runshed repo add OWNER/NAME     # what to change in a repo's workflows
```

A command that fails says where its log is, for a bug report, and `runshed --verbose <command>` shows it as it happens.
Every command and switch, exit codes, `--json` and the logs: [cli.md](https://github.com/seanmccu/runshed/blob/main/docs/cli.md).

## Settings

It works without any. Yours go in `config.toml` in the home folder, `~/.runshed`, read on top of the defaults, so it
needs only what you change. Run `runshed restart` after a change; a few settings need `runshed setup` first, and say so.

```toml
[linux]
max = 3
```

Every setting, and the heartbeat's pace: [configuration.md](https://github.com/seanmccu/runshed/blob/main/docs/configuration.md). Which languages jobs can set
up, and what works where: [languages.md](https://github.com/seanmccu/runshed/blob/main/docs/languages.md).

## Security

CI runs whatever code a push or pull request brings, some of it written by agents. So:

- **One job per VM.** A VM and its runner are never reused.
- **A job can't reach your computer or your network:** not the host, your home network, a tailnet, or your public
  address, which a router's NAT loopback would lead home from. Linux jobs reach only the sites sbx's policy and their
  languages allow; Windows and macOS jobs reach the rest of the internet.
- **Nothing from the host** but read-only tools: no folder of yours, no clipboard, no Docker socket.
- **Never a public repo.** The service skips one. `test` fails on one that `[github] repos` names. While
  that setting is empty, it warns about each one the App reaches.
- **No secrets in a job here** but its `GITHUB_TOKEN`. runshed doesn't check this, so it's up to the repos you
  serve: [workflows.md](https://github.com/seanmccu/runshed/blob/main/docs/workflows.md#secrets).

`runshed test` checks a fresh VM on each system against this. What each system isolates, its limits, and how the test
checks: [isolation.md](https://github.com/seanmccu/runshed/blob/main/docs/isolation.md). To report a vulnerability: [SECURITY.md](https://github.com/seanmccu/runshed/blob/main/SECURITY.md).

## Docs

| Page | What's in it |
|---|---|
| [setup.md](https://github.com/seanmccu/runshed/blob/main/docs/setup.md) | what `setup` does on each system, an organization's repos, a headless machine, a VM, a container, several computers, updating |
| [workflows.md](https://github.com/seanmccu/runshed/blob/main/docs/workflows.md) | pointing a repo's jobs at your machines, what happens while they're off, the fallback and its pick job, and which secrets a served repo may have |
| [languages.md](https://github.com/seanmccu/runshed/blob/main/docs/languages.md) | the languages jobs set up, the sites Linux jobs reach for them, and what works where |
| [configuration.md](https://github.com/seanmccu/runshed/blob/main/docs/configuration.md) | your `config.toml`, every setting, and the heartbeat's pace |
| [cli.md](https://github.com/seanmccu/runshed/blob/main/docs/cli.md) | every command and switch, exit codes, `--json`, the logs |
| [troubleshooting.md](https://github.com/seanmccu/runshed/blob/main/docs/troubleshooting.md) | what a `FAIL` or `!!` line means, and what to do |
| [isolation.md](https://github.com/seanmccu/runshed/blob/main/docs/isolation.md) | what a job can and can't reach on each system, and how `runshed test` checks it |
| [design.md](https://github.com/seanmccu/runshed/blob/main/docs/design.md) | why it works this way, and the decisions behind it |
| [CONTRIBUTING.md](https://github.com/seanmccu/runshed/blob/main/CONTRIBUTING.md) | work on runshed |

runshed is under the [MIT license](https://github.com/seanmccu/runshed/blob/main/LICENSE). Tart and softnet, which macOS jobs use, have their own.
