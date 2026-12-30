# Configuration

runshed works without any settings of yours. To change something, put it in your own `config.toml`.

## The home folder

`~/.runshed` (`%USERPROFILE%\.runshed` on Windows), or the folder `RUNSHED_HOME` names. It holds your `config.toml`,
the App's key (a file only you can read, not in a keychain), this computer's ID, the tools, the VMs, the service's
state, and the logs.

`RUNSHED_DEBUG=1` is `--verbose` for where no switch can be passed: a command prints its log's lines on standard error
as they happen, and with `runshed start` or `restart`, the service's log has each program and request, until it's
started without ([cli.md](cli.md#logs)).

## config.toml

Your settings go in `config.toml` in the home folder, read on top of the defaults a key at a time, so it needs only what
you change. Keep it where you like (a settings repo, say) and copy it in. Run `runshed restart` after a change;
`[service] systems`, `[macos] dns` and `[macos] image` need `runshed setup` first. In a container, run
`docker compose restart` instead ([setup.md](setup.md#in-a-container)).

```toml
[linux]
max = 3
```

- `--config FILE` or `RUNSHED_CONFIG` reads another file instead.
- One setting can also come from a variable, `RUNSHED_<TABLE>_<KEY>` (`RUNSHED_LINUX_MAX=4`; a list's items separated
  by spaces), for that command only.
- A key nothing reads, a string where the defaults have a list, or an unknown `RUNSHED_*` variable is an error, so a
  typing mistake can't go unnoticed. `runshed config` shows the settings it ends up with, and which files it read.
- **Pins can't be changed there:** each `version`, `image` and `sha256` stays in the defaults. They change with a new
  version of runshed. The one exception is `[macos] image`, which your `config.toml` can set, but no variable.

**The defaults** are [config.toml](../src/runshed/defaults/config.toml) in the package, with a comment for each
setting that says what it does and what to run after a change.

## Settings

| Setting | Default | What |
|---|---|---|
| `[github] repos` | empty: all | narrows the private repos the App is installed on to these, for a computer that should serve only some |
| `[github] probe_repo` | empty | where the probe workflow and the languages workflow are, for `test --workflow` |
| `[github] app_name` | runshed | the name `app` offers for a new App |
| `[service] systems` | empty: all it can, except `linux-arm64` | the systems this computer serves (`windows`, `linux` on Windows; `macos`, `linux-arm64` on a Mac; `linux` on Linux); [arm64 Linux jobs](#arm64-linux-jobs-on-a-mac) run only where it's named. Apply with `runshed setup`, then `runshed restart` |
| `[service] poll_seconds` | 15 | how often it looks for queued jobs |
| `[service] heartbeat_seconds` | 60 | how often it writes the heartbeat ([below](#the-heartbeats-pace)) |
| `[service] job_timeout_minutes` | 120 | a longer job's VM is deleted |
| `[service] queue_timeout_minutes` | 1440 | a job that has waited longer for a runner has its run cancelled, where the fallback is off; 1440 is GitHub's own limit, so it changes nothing until lowered ([workflows.md](workflows.md#when-your-machine-is-off)) |
| `[service] idle_minutes` | 10 | a runner without a job for this long is deleted |
| `[service] languages` | python, node, go, java, dotnet, rust | the languages jobs set up; Linux jobs get their sites allowed ([languages.md](languages.md)) |
| `[service] cancel_obsolete_runs` | true | a queued run is cancelled when a newer run of the same workflow is queued for the same pull request or branch; never on the default branch, and never a scheduled, manually started or re-run run ([workflows.md](workflows.md#runs-cancelled-before-they-start)) |
| `[service] cancel_conflicted_runs` | true | a queued run of a pull request with a merge conflict is cancelled, but never a re-run one; needs the App's Pull requests: Read-only permission, and is skipped without it ([workflows.md](workflows.md#runs-cancelled-before-they-start)) |
| `[languages.<name>] sites` | each language's (the defaults) | where a language's setup action and packages come from |
| `[windows]`, `[linux]`, `[macos] fallback` | false | while this computer is off, the system's jobs wait for it; `true`: they go to GitHub's runners, through the pick job ([workflows.md](workflows.md#the-fallback-to-githubs-runners)) |
| `[windows]`, `[linux]`, `[macos] overflow_after` | none | only with the system's `fallback` on: once more than this many of its jobs wait for a free VM on this computer, new ones go to GitHub's runners, until no more than this many wait. Left out, they wait however many are queued. About four times the system's VMs is a place to start: 8 for Linux with `max = 2`, 4 for a system with one VM ([workflows.md](workflows.md#when-your-machine-is-too-far-behind)) |
| `[windows] warm` | 0 | 1 keeps the sandbox started before a job comes (a few seconds faster; holds its memory) |
| `[windows] memory_mb` | 4096 | memory per sandbox |
| `[windows] dns` | 1.1.1.1, 8.8.8.8 | the DNS servers jobs use |
| `[linux] max` | 2 | Linux sandboxes at once |
| `[linux] warm` | 0 | Linux sandboxes kept started before a job comes (a new one takes about 5 s) |
| `[linux] memory_mb`, `cpus` | 8192, 4 | the most memory a Linux sandbox may use, and its CPUs |
| `[macos] max` | 1 | macOS VMs at once (Apple allows 2) |
| `[macos] warm` | 0 | macOS VMs kept started before a job comes (about 30 s faster; holds their memory) |
| `[macos] memory_mb`, `cpus` | 8192, 4 | memory and CPUs per macOS VM |
| `[macos] dns` | 1.1.1.1, 8.8.8.8 | the DNS servers jobs use. Apply with `runshed setup`, then `runshed restart` |
| `[macos] image` | Cirrus Labs' macOS 26, without Xcode | the Tart image macOS jobs' VMs are built from, by digest: another one for jobs that need Xcode ([setup.md](setup.md#a-macos-image-with-xcode)). Apply with `runshed setup`, then `runshed restart` |

### Limits

A value outside these is an error. Numbers are whole numbers.

| Setting | Takes |
|---|---|
| `[service] poll_seconds` | 5 to 300 |
| `[service] heartbeat_seconds` | 30 to 600 |
| `[service] job_timeout_minutes` | 5 to 360 (6 hours) |
| `[service] queue_timeout_minutes` | 1 to 1440 (24 hours) |
| `[service] idle_minutes` | 2 to 120 |
| `[windows]`, `[linux]`, `[macos] overflow_after` | 1 or more |
| `[linux] max`, `[macos] max` | 1 to 16, 1 or 2 |
| `[windows]`, `[linux]`, `[macos] warm` | 0 or 1, 0 to 16, 0 to 2; not more than the system's `max` |
| `[windows]`, `[linux]`, `[macos] memory_mb` | at least 2048, 1024, 4096 |
| `[linux] cpus`, `[macos] cpus` | 1 to 64, 2 to 64 |
| `[windows] dns`, `[macos] dns` | one or more public IP addresses |

## arm64 Linux jobs on a Mac

A Mac serves macOS jobs only, unless your `config.toml` names `linux-arm64` too:

```toml
[service]
systems = ["macos", "linux-arm64"]
```

It is a system of its own: its jobs ask for `runs-on: [self-hosted, runshed-linux-arm64]`, and its repo variables are
`RUNSHED_LINUX_ARM64_...`. So a job for `runshed-linux`, which expects x64, never runs on a Mac, and an arm64 job never
on an x64 computer. It has no table of its own: the `[linux]` settings hold for it, as a computer serves one kind of
Linux. How to install sbx there, and the sizes that fit a Mac's memory: [setup.md](setup.md#arm64-linux-jobs-on-a-mac).

## The heartbeat's pace

Each heartbeat is a call per repo and system, and the App's limit of 5,000 calls an hour (each App's, for an
organization's repos) is shared by all your machines: at 60 seconds, 4 repos and 2 systems take about 480 an hour; 20
repos, 2,400. A system with `overflow_after` set and its fallback on takes one more call per repo each heartbeat, for
its count of waiting jobs. The pick job reads it: a heartbeat 3 times as old counts as off, so after a crash or a lost
network, the jobs of a system whose fallback is on go to GitHub's runners within 3 heartbeats. A slower heartbeat makes
fewer calls and notices a crash later: at 60 seconds, the limit fits about 40 repos with two systems, or 25 with three;
at 120, twice as many.

Your workflows don't change: when `heartbeat_seconds` isn't 60, the service writes the stale limit to each repo as
`RUNSHED_<SYSTEM>_STALE_SECONDS` (`<SYSTEM>` is `WINDOWS`, `LINUX`, `LINUX_ARM64` or `MACOS`).
`runshed test` says how many calls the heartbeat takes, and warns past half the limit.
