# Commands

`runshed --help` lists the commands, and `runshed <command> --help` describes one with its switches. The commands are
the only public interface: the Python package behind them may change in any release.

## Setting up

```sh
runshed init                    # setup, app, start and test, asking for the rights it needs
runshed setup                   # what this computer needs for each system
runshed app                     # create runshed's GitHub App in your browser, store one you have, or remove one
```

- **`init`** runs `setup`, `app`, `start` and `test`. Run it again after the reboot it asks for, or to pick up where it
  stopped. `--join`: another computer, using the App one of yours made. `--port PORT`: the port of the page that
  creates the App, for an SSH tunnel ([setup.md](setup.md#with-an-ssh-tunnel)); default: any free one.
- **`setup`** gets what this computer needs: on Windows, the features its systems need first (Windows Sandbox, and
  the Hypervisor Platform for Linux jobs), then the tools; the Linux template (on a Linux computer, KVM, the `kvm`
  group and lingering first; in a container, it only checks that it can open `/dev/kvm`; on a Mac, only when it serves
  `linux-arm64`, after macOS); Tart and the macOS base
  VM. What it does on each system: [setup.md](setup.md#what-setup-does).
- **`app`** creates runshed's GitHub App in your browser. One App serves one account: yours, or an organization's
  ([setup.md](setup.md#repos-in-an-organization)). `--app-id ID --key PEM`: store an App you have, with this computer's
  key. `--name NAME`: the new App's name (default `[github] app_name`, with `-<organization>` after it for `--org`).
  `--org ORGANIZATION`: create the organization's App, for its repos. `--port PORT`: as for `init`. The App's
  permissions: Administration, Actions and Variables (Read and write), Metadata and Pull requests (Read-only). What its
  key can do with them: [isolation.md](isolation.md#the-github-app). `--remove ID`: delete a stored App's key from this
  computer, and say what is left to do on GitHub. Stop the service first: it refuses while runshed runs. An ID that
  isn't stored lists the Apps that are. With the last App, the service is removed too; `runshed app`, then
  `runshed start`, sets both up again.

## The service

```sh
runshed start                   # start the service, and at every sign-in or boot
runshed stop                    # stop it: heartbeat off, its VMs deleted
runshed restart                 # stop, then start, after changing a setting
runshed status                  # the service, its heartbeat, the repos it serves and its VMs
runshed serve                   # the service itself, in the foreground
```

- **`start`** starts the service now and at every sign-in (a scheduled task on Windows, a LaunchAgent on a Mac) or boot
  (a systemd user service on Linux). On Linux without systemd, as in a container, it fails: run `serve` instead.
- **`stop`** stops it, or a `serve` that runs in the foreground. The heartbeat goes off, so new jobs wait, or go to
  GitHub's runners with the fallback on, and its VMs are deleted: a job running in one fails.
- **`restart`** is `stop`, then `start`. A service that couldn't start again keeps running.
- **`serve`** is what `start` runs in the background, and a container's command. It logs to standard output as well as
  its file. It stops on SIGTERM, Ctrl+C or `runshed stop`, after it clears its heartbeat and deletes its VMs, which can
  take a few minutes: give it time (`docker stop -t 180`).

## Checking

```sh
runshed test                    # the settings, each App, the repos and this computer, then a fresh VM on each system
runshed repo check OWNER/NAME   # what's missing for a repo; changes nothing
runshed repo add OWNER/NAME     # repo check, then the changes to paste into each workflow; edits nothing
runshed config                  # the settings it reads, checked, as config.toml names them
```

- **`test`** checks a fresh VM on each system against [isolation.md](isolation.md). `--no-probe` skips the VMs.
  An App without a permission fails it, except Pull requests, which only gets a warning
  ([setup.md](setup.md#a-permission-a-newer-runshed-asks-for)).
  `--workflow` also runs the probe workflow and the languages workflow in `[github] probe_repo`, in a real job.
  On a Mac it fails with the default languages, as the macOS VM has no Rust ([languages.md](languages.md#checking-them)).
- **`repo check`** checks the repo is private and served here, that its organization lets it have its own runners,
  and that its jobs run here: for a system whose `fallback` is off, a plain `runs-on: [self-hosted, runshed-<system>]`;
  for one whose `fallback` is on, the pick job's answer. Where the pick job is used or needed, it also checks the repo
  can call the pick workflow (its Actions policy too). `--path CLONE`: the repo's clone (default: this folder).
  `<system>` is `windows`, `linux` (x64), `linux-arm64` or `macos`. A job on an arm64 Linux runner of GitHub's
  (`ubuntu-24.04-arm`) counts as `linux-arm64`, whose `fallback` is `[linux]`'s.
- **`repo add`** prints those `runs-on` lines, and the pick job only for a system whose `fallback` is on. A job for a
  system this computer doesn't serve, with its `fallback` off, is left for the computer that serves it: run
  `repo add` there. A job that needs another CPU than runshed's VMs have (`windows-11-arm`, `macos-15-intel`) is left on
  GitHub's runners. It takes `--path` too. More: [workflows.md](workflows.md).
- **`config`** has `--json`: the same, with `files` (the defaults and your `config.toml`). A setting with no default
  (`overflow_after`) is listed only when it's set.

## For scripts

Every command takes these, before its name (`runshed --quiet test`):

- `--config FILE` reads FILE instead of your `config.toml`: [configuration.md](configuration.md).
- `--quiet` prints only problems: the `!!` (warning) and `FAIL` lines, and errors.
- `--verbose` also prints the log's lines on standard error as they happen ([below](#logs)): each program that is run
  and each web request. `RUNSHED_DEBUG=1` does the same.

`runshed --version` prints the version.

What a command found or did, and what it was asked for, goes to standard output: `==>` headings with `ok`, `!!` and
`FAIL` lines, a table, or JSON. What there is to say about the run itself goes to standard error, as `runshed: ...`:
`runshed: settings: ...` names the files the settings come from, and `runshed: error: ...` is what ended the command. A command that failed says last where its log is.

| Exit code | Meaning |
|---|---|
| 0 | everything passed |
| 1 | something failed: a `FAIL` line, or `runshed: error: ...`, says what |
| 2 | a usage mistake |
| 130 | stopped with Ctrl+C |

`status` and `config` take `--json`, which prints one JSON object on standard output and nothing else there. Read
those in a script, not the text, which may change.

**`status --json`** has:

| Key | What |
|---|---|
| `running` | whether the service runs |
| `phase` | while running: `starting` until its first pass over the repos ends, then `serving`; else `null` |
| `task`, `service` | the state of the scheduled task, LaunchAgent or systemd service, and which of the three; both `null` where there is none, as in a container |
| `updated_seconds_ago` | how long ago the service last wrote its state, which the rest is read from; `null` when it never did |
| `heartbeat_seconds_ago` | how long ago it last sent heartbeats; `null` when it hasn't since it started or last woke. A system that couldn't run jobs then got none: see `ready` |
| `stale_seconds` | older than this, the heartbeat counts as off |
| `systems` | the systems it serves: `windows`, `linux`, `linux-arm64`, `macos` |
| `repos` | the repos it serves now |
| `repos_filter` | `[github] repos`; empty: all |
| `fallback` | each system's setting |
| `ready` | each system: `null`, or why it isn't |
| `slots` | each VM: `name`, `system`, `phase` ([below](#a-vms-phase)), `repo` (`null` while no job needs it), `created` (Unix time, in seconds), and `error` (`null`, or what went wrong) |
| `log` | where its log is |

### A VM's phase

| `phase` | The VM |
|---|---|
| `booting` | is starting |
| `warm` | is started, and no job needs it yet (`warm` in the system's table) |
| `waiting` | has its runner, which hasn't started a job yet |
| `busy` | runs a job |
| `done` | is finished with: its job ended, none came, or it failed (`error`). It's gone from the list at the next look for jobs |

`slots` and `ready` are what the service last wrote. When `running` is `false`, they are from before it stopped.

## Logs

**Every command** writes a log, in `logs/` in the home folder: `<date>-<time>-<command>-<process ID>.log`. It has the
command, runshed's version, each program that was run (its arguments, exit code and time), each web request (its
address, status and time), every line that was printed, and where in the code an error nobody expected came from. The
newest 10 of each command are kept.

**The service** writes to `logs/serve.log`, at most 4 files of 1 MB, without the programs and requests: it asks GitHub
every few seconds, so they would push out what it did within hours. To see them too, run `runshed restart` with
`RUNSHED_DEBUG=1` set, and without it afterwards. A `serve` that ends before it serves, as with a wrong setting, says
why in a log of its own, like every command. The service's state (what `status` reads) is in `state.json` in the home
folder.

`runshed serve` also writes its log to standard output (`docker logs` in a container), which the service drops. On a
Mac, what Python itself prints when it can't start goes to `launchd.log` there; on Linux, to systemd's journal
(`journalctl --user -u runshed`).

**No secret of runshed's is in a log:** not what a program gets on standard input or in its environment, a request's
query, headers or body, the App's key or a runner's single-use config (`***` stands in its place). A program's output
isn't either, except when it fails: its error has the last 10 lines it printed. A log does name your computer, your
repos and your public address. Read one before you post it.
