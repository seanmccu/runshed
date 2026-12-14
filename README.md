# runshed

Runs the GitHub Actions jobs of your private repos on your own machines instead of GitHub's paid runners, each job in
a fresh VM that is deleted afterwards. When a machine is off or asleep, jobs fall back to GitHub's runners.

| System | Where | Isolated by |
|---|---|---|
| Windows | a Windows 11 Pro PC | Windows Sandbox: a throwaway VM per job |
| Linux | the same Windows PC, or an x64 Linux computer | Docker Sandboxes (sbx): a microVM per job |
| macOS | a Mac with Apple silicon | Tart: a clone of a base VM per job |

runshed is not released yet: the first release will be 0.1.0.

Why it works this way, and the decisions behind it, are in [docs/design.md](docs/design.md).

## How it works

1. **The service** (`runshed serve`, started at your sign-in) looks for queued jobs every 15 seconds in the repos it
   serves: the private repos the App is installed on, listed again every 5 minutes. Every minute it writes each
   served repo a heartbeat, one variable per system it serves, which the pick job reads. That's a write a minute
   per repo, per system, per machine: past about 25 repos it nears the App's limit of 5,000 calls an hour, and
   jobs fall back to GitHub's runners when it's reached. `[github] repos` narrows the list, and
   `[service] heartbeat_seconds` slows the heartbeat (Settings); `runshed test` warns past half the limit.
2. **A single-use runner per job:** for each job whose `runs-on` is `[self-hosted, runshed-<system>]`, it:
   - asks GitHub for a just-in-time runner config, good for one runner and one job;
   - starts a fresh VM;
   - runs the runner in it until the job is done;
   - deletes the VM and the runner.
3. **The heartbeat:** every minute (`[service] heartbeat_seconds`) it sets a variable in each repo it serves,
   `RUNSHED_<SYSTEM>_SEEN`, to the time.
   If VMs keep failing, the service waits before the next one (1 minute, doubling up to 10), and the heartbeat
   stops meanwhile, so new jobs go to GitHub's runners.
   The heartbeat also stops when the pinned Actions runner is too old: GitHub stops sending jobs to a runner 63 days
   after a newer release, so the service stops taking them after 61 (it checks every 6 hours; `status` says so).
   Update runshed before then (Install, Updating): each release has the newest runner.
4. **The pick job** decides where each job runs. Each workflow starts with this small job on GitHub's `ubuntu-slim`
   runner (`.github/workflows/pick.yml`). It reads the heartbeats:
   - **under 3 minutes old** (3 heartbeats): the job goes to your machine;
   - **older:** it goes to GitHub's runner, unless you turned the fallback off for that system (Settings): then it
     goes to your machine anyway, and waits for it.

   A job can't be moved once it's queued, so this choice is made first. It costs about one `ubuntu-slim` minute
   ($0.002) per workflow run.
5. **When a machine goes quiet:**
   - **A Mac going to sleep** sets its heartbeat to 0 first, so new jobs go to GitHub's runners at once. While one
     of its VMs has a job, it keeps the Mac from idling to sleep (closing the lid still sleeps it).
   - **A job left waiting** 5 minutes for a machine whose heartbeat is as old (off, asleep, crashed, offline) is
     moved by any other machine's service: it cancels the job's run and re-runs all of it, and the pick job then
     sends the job to GitHub's runner. The jobs that had already passed run again too. With no other machine
     running, the job waits until its own comes back.

## Security

CI runs code from pull requests, some written by agents. So:

- **One job per VM.** A VM and its runner are never reused.
- **Windows jobs:**
  - run as a standard user, not an administrator;
  - can't reach private addresses (`10/8`, `172.16/12`, `192.168/16`, `169.254/16`, `100.64/10`, `fc00::/7`,
    `fe80::/10`), so neither the host, nor your home network, nor a tailnet. The rules are in the sandbox's
    firewall, and a standard user can't change them;
  - use public DNS servers (`RUNSHED_WINDOWS_DNS`);
  - have no clipboard, printers, audio, video or GPU from the host;
  - get nothing from the host but the tools, read-only.
- **Linux jobs:**
  - reach only what sbx's network policy allows (GitHub, package and container registries, OS packages): never
    the host, your home network, a tailnet or any other site. The policy is enforced outside the VM, by sbx's
    proxy, so the job may have `sudo`, as on GitHub's runners;
  - get nothing from the host but its DNS settings: no folder;
  - get no sbx secret: the service runs no Linux job while sbx has a secret for every sandbox (one scoped to a
    sandbox, like an agent's GitHub token, stays there).
- **macOS jobs:**
  - run as the image's `admin` user, with `sudo`, as on GitHub's macOS runners, rather than as a
    standard user ([docs/design.md](docs/design.md)): jobs that install with `sudo` or Homebrew work as they do on
    GitHub. It gives nothing outside the VM, because what keeps a job in is outside it: Tart and softnet run on the
    Mac, and the job can change anything in its own VM, which is deleted afterwards;
  - can't reach private addresses: softnet, a program on the Mac that carries the VM's network, drops anything to
    `10/8`, `172.16/12`, `192.168/16`, `100.64/10`, `169.254/16`, `127/8`, `0/8`, `192.0.0/24`, `198.18/15` and
    multicast. So not the Mac (the VM's gateway), your home network, the tailnet or a metadata address. softnet
    filters IPv4 only; the VM gets no IPv6 address beyond its link, and the probe checks that;
  - use public DNS servers (`RUNSHED_MACOS_DNS`): the Mac's own DNS is blocked too;
  - get nothing from the host: no shared folder, clipboard, audio or screen. The base VM has SSH and screen
    sharing off, and each VM gets a random MAC address and serial number;
  - runshed reaches into the VM through Tart's guest agent, to start the runner; nothing in the VM can use it
    to reach the Mac.
- **A service on the host** that listens on localhost only is out of every VM's reach.
- **Never a public repo.** The service skips one, and `test` fails on it.
- **No secrets** but the job's `GITHUB_TOKEN`. Don't install the App on a repo whose workflows use secrets (Actions,
  environment or Dependabot secrets): its jobs would bring them onto your machine. runshed doesn't check this. The
  probe workflow checks that its own job sees none.
- **Limits.**
  - Windows Sandbox has no network allowlist, only on or off: a Windows job reaches the whole internet. So does a
    macOS job: softnet filters by address, not by site name.
  - Linux jobs share sbx's global rules with every other sandbox on the computer (an agent's too): a global allow
    you add for one reaches CI jobs as well.
  - A job's writes outside the VM are what its `GITHUB_TOKEN` allows.
- **The GitHub App** has Administration, Actions and Variables (write), and is installed only on the repos you pick.
  Its key stays in the home folder (`~/.runshed`), one per machine, never in a VM or a repo.
- **Runner names** carry the computer's name (`runshed-<computer>-<system>-<id>`), which the served repos' job logs
  and runner lists show.

## Install

1. **Install it:** `uv tool install runshed`. Until its first release on PyPI:
   `uv tool install git+https://github.com/seanmccu/runshed`. Use a real terminal, not one inside an app that keeps
   its own copy of your profile.
2. **`runshed init`.** It sets this computer up, makes runshed's GitHub App in your browser, starts the service and
   checks a fresh VM on each system. On Windows it asks for permission to turn on Windows Sandbox, then for a
   reboot: run it again after, and it picks up where it stopped.
3. **Install the App on your private repos**, from its install page (`init` prints the link). Not on a repo whose
   workflows use secrets: see [Security](#security).
4. **In a clone of each repo, `runshed repo add <owner/name>`**, and paste in the changes it prints.
5. **On another computer of yours** (a Mac, for macOS jobs, or a Linux computer, for Linux jobs): `runshed init
   --join`. It uses the same App, with a key of that computer's own: GitHub makes the key in your browser, and
   `init` picks up the download.

What it needs: Windows 11 Pro for Windows and Linux jobs, with sbx (Docker Sandboxes, signed in) for Linux jobs; a
Mac with Apple silicon, at least as new as the image's macOS 26 (tested on macOS 27), with about 80 GB free, for macOS
jobs; or for Linux jobs, an x64 Linux computer with KVM and sbx (below). The rest of this section is what each step does, and how to run them one at a time.

**The home folder** is `~/.runshed` (`%USERPROFILE%\.runshed` on Windows), or the folder `RUNSHED_HOME`
names. It holds your `config.toml`, the App's key, the tools, the Linux template's files, the macOS VMs, and the
service's state and log. Secrets are files only you can read there, not in a keychain.

**On Windows,** `init` runs these, which you can also run one at a time:

```powershell
runshed setup      # elevated the first time: turns on Windows Sandbox; then reboot and run it again
runshed app        # once: creates the App in your browser; install it on the private repos to serve
runshed start      # the scheduled task "runshed", at your sign-in, started now
runshed test       # settings, App, repos, this computer, and a fresh VM on each system, checked
```

A system it can't set up yet (sbx not installed or not signed in, say) is reported, and the others are set up and
served all the same: its jobs go to GitHub's runners until you fix it and run `init` again.

The second `setup` downloads the tools for the sandboxes, each checked against its pinned sha256: the Actions runner,
Git for Windows (with Git Bash, for `shell: bash`), PowerShell 7, uv, Node.js 22, and the NuGet provider that `Install-Module` in
Windows PowerShell needs. If it says Windows Sandbox isn't the version with the `wsb` command, open Windows
Sandbox once from the Start menu: it updates itself from the Microsoft Store in a minute or two.

For Linux jobs, `setup` also builds the template their sandboxes are made from (a minute or two): a throwaway sbx
sandbox from the pinned base image (sbx's shell image, with Docker inside), where `payload/linux/build.sh` adds the
Actions runner and shellcheck, each checked against its sha256. It needs sbx (Docker Sandboxes) installed and signed
in (`sbx login`), with its network policy set up (`sbx policy init balanced`). Without sbx, serve Windows only: `systems = ["windows"]` under `[service]` in your
`config.toml`.

**One sandbox at a time:** Windows Sandbox runs one sandbox on a computer, so Windows jobs run one after another,
and while one runs (or `[windows] warm = 1` keeps one started) you can't open Windows Sandbox yourself. Run
`runshed stop` first when you want it. Linux jobs run side by side, up to `[linux] max`.

**A Mac.** `init --join` runs these, which you can also run one at a time:

```sh
runshed setup      # Tart, softnet, and the base VM (downloads a 27 GB macOS image the first time)
runshed app --app-id <id> --key <file>         # the App made on your other computer, with this Mac's own key
runshed start      # the LaunchAgent "runshed", at your sign-in, started now
runshed test
```

`setup` downloads Tart (the VMs) and softnet (their network filter), each checked against its sha256. softnet can
only filter as root, so it must be owned by root with the setuid bit: `init` runs the two `sudo` commands for that
(`sudo` asks for your password), and `setup` on its own stops and prints them for you to run, then `setup` again. It then pulls the pinned macOS image (Cirrus Labs' macOS 26 image, with
Homebrew and git) and builds the base VM from it: `payload/macos/build.sh` sets public DNS, adds the Actions runner
(checked against its sha256) and turns off SSH and screen sharing. Each job's VM is a clone of the base VM, which
takes no extra space until the job writes.

macOS may say "Background Items Added" for runshed after `start`: that's the LaunchAgent. Apple lets a Mac run
two macOS VMs at once, so `[macos] max` is 1 or 2.

Tart is under the Functional Source License (FSL-1.1-ALv2): any use but offering it as a competing product is
allowed, and each release becomes Apache 2.0 two years on. softnet is under the same license.

**A Linux computer** serves Linux jobs, in sbx as Windows does. sbx supports Ubuntu 24.04 or later, on a computer
with virtualization (Intel VT-x or AMD-V) turned on in its firmware, or nested virtualization in a VM. runshed is
tested on Ubuntu 24.04 in WSL 2; a separate Linux computer isn't tested yet. runshed needs
x64: the runner it pins is the x64 build. Install sbx (Docker's install page for Ubuntu), sign in, and set up its
network policy: `balanced`, sbx's recommended one, lets sandboxes reach GitHub, package registries and AI services
and nothing else (Security). runshed never sets sbx's rules itself.

```sh
curl -fsSL https://get.docker.com | sudo REPO_ONLY=1 sh
sudo apt install docker-sbx
sbx login
sbx policy init balanced
```

Then `runshed init --join` runs these, which you can also run one at a time:

```sh
runshed setup      # KVM, the kvm group and lingering (sudo asks for your password); then the sbx template
runshed app --app-id <id> --key <file>         # the App made on your other computer, with this one's own key
runshed start      # the systemd user service "runshed", from boot, started now
runshed test
```

`setup` checks that the CPU is x64 and that `/dev/kvm` is there, then runs `sudo usermod -aG kvm <you>` (sbx needs
the group) and `sudo loginctl enable-linger <you>` (systemd then starts your services at boot, so the service runs
without anyone signed in), when they're needed. A new group reaches your sessions and services only after a reboot:
signing out isn't enough while lingering keeps your services running, nor is it for sbx's daemon, once started. So after adding you to the group, `init` asks
for a reboot and picks up from there when run again. `setup` on its own stops and prints the two `sudo` commands
for you to run. It then builds the template, as on Windows. The computer is taken to be always on: runshed doesn't
watch for sleep on Linux, so a Linux laptop going to sleep leaves its heartbeat fresh for up to 3 heartbeats.

**One computer per system.** Two computers serving the same system would each start a runner for every job, so
while both a Windows computer and a Linux computer can serve Linux jobs, leave `linux` out of one's `[service]
systems`. For example, on the Windows computer:

```toml
[service]
systems = ["windows"]
```

Then `runshed restart` there. Its Windows jobs stay there, and the Linux computer takes the Linux jobs. Set it
back to `[]` (all it can) to have Windows serve both again.

**Your settings** go in `config.toml` in the home folder, on top of the defaults a key at a time. Keep the file
where you like (in a settings repo of yours, say) and copy it in. For example:

```toml
[linux]
max = 3
```

Which repos it serves is where the App is installed, not a setting: each private repo it's installed on. `[github]
repos` narrows that, for a computer that should serve only some of them.

`--config <file>` or `RUNSHED_CONFIG` reads another file instead, which must exist; `start` hands it to the service
on its command line, since the service gets no terminal's environment. One setting can also come from a variable,
`RUNSHED_<TABLE>_<KEY>` (`RUNSHED_LINUX_MAX=4`; a list's items separated by spaces), which wins over the
file for that command only. A key nothing reads, a string where the defaults have a list, a pin, or an unknown
`RUNSHED_*` variable is an error.

**Another computer** uses the same App with a key of its own: `runshed init --join` opens GitHub's list of your
Apps, where you open runshed's App and click Generate a private key under Private keys; it picks the `.pem` up from
your Downloads folder, asks for the App's ID (on the same page), checks the key and deletes the download. By hand:
generate the key there, then `runshed app --app-id <id> --key <file>`.

**Updating:** stop the service first: its program is in the folder the install replaces (on Windows, a running
program can't even be deleted). `stop` deletes the VMs, so a job running in one fails: check `runshed status` first. Then
`setup` downloads the new tools and builds a new template, when the pins changed.

```powershell
runshed stop
uv tool upgrade runshed      # until the first release: uv tool install --force git+https://github.com/seanmccu/runshed
runshed setup
runshed start
```

If an install already failed with "Access is denied" (the `runshed` command is gone, the service still runs), stop
the service by hand, `New-Item "$HOME\.runshed\stop-requested" -ItemType File`, wait 15 seconds, then
install and start again.

## Using it in a repo

1. Install the App on the repo, from its install page (`runshed test` prints the link). The service serves it within
   5 minutes, with no restart.
2. Allow other private repos of yours to call runshed's workflows: on `seanmccu/runshed`, Settings, Actions,
   General, Access, "Accessible from repositories owned by the user". Only while runshed is private: then only its
   owner's repos can use it.
3. In the repo's workflows, add the pick job and take each job's `runs-on` from it. In a clone of the repo,
   `runshed repo add <owner/name>` checks the steps above and prints these changes for its workflows, pinned to a
   commit; it edits nothing. For example:

```yaml
jobs:
  pick:
    uses: seanmccu/runshed/.github/workflows/pick.yml@<commit>
    permissions:
      pull-requests: write    # for the fallback comment (below); leave it out for none
    with:
      vars: ${{ toJSON(vars) }}
  test:
    needs: pick
    runs-on: ${{ fromJSON(needs.pick.outputs.windows) }}
```

`examples/using-pick.yml` has a matrix too. The pick workflow's inputs `linux-hosted`, `windows-hosted` and
`macos-hosted` name GitHub's runner to fall back to (default `ubuntu-latest`, `windows-latest`, `macos-latest`).
Its `vars` input is the repo's variables, where runshed keeps its heartbeat, fallback and stale limit.

**When jobs fall back** to GitHub's runners (paid minutes), the pick job says so:
- **On a pull request** it adds one comment: which systems ran on GitHub runners instead of local runners, and why
  (the local runner's heartbeat is too old, or it was stopped), with a pointer to `runshed status`. Later runs
  edit that comment, including when the jobs are back on local runners. It needs the `pull-requests: write` above;
  without it, the pick job only adds a notice.
- **On a push** it writes the same table to the run's job summary.
- **Only for the systems the repo is set up for**: a system with no heartbeat variable in the repo (no machine has
  served it) gets neither.

**`runshed test` checks a fresh VM** on each system this computer serves: it boots one, runs in it the checks a
job would (on Windows, as the job's standard user behind the job's network rules), and deletes it. No repo, no
runner, no workflow; it takes about a minute. It fails when a job there:
- on Windows, is an administrator;
- can reach a private address (on Linux also a site outside the allowlist, through sbx's proxy or around it);
- sees a host folder (on Windows, other than the read-only tools, or the tools folder is writable);
- on Linux gets a GitHub credential from sbx;
- on macOS, isn't in a VM, has an IPv6 address beyond its link, or has SSH or screen sharing on;
- doesn't reach the internet, or misses the tools (git, and the others each system has).

The same checks run in a real job with `runshed test --workflow`: copy the probe workflow
(`examples/runshed-probe.yml`) to a private repo, set `[github] probe_repo` to it, and start the service. That also
checks a job sees no secret. Windows Sandbox gives back only an exit code, so on Windows `runshed test` says which
check failed but not what it saw; the workflow's log has that.

**Check a repo** with `runshed repo check <owner/name>`, in a clone of it: it says what's missing of the steps above.
Jobs that always run on GitHub's runners (a gate job, a release) are listed, not failed. It reads the workflow
files from the clone, so the App needs no access to your code.

## Commands

```powershell
runshed init               # setup, app, start and test in order, asking for the rights it needs; again
                              # after the reboot, or to pick up where it stopped (--join: another computer,
                              # with the App one of yours made)
runshed setup              # what this computer needs (Windows: elevated once to turn on Windows Sandbox;
                              # Linux jobs: builds the sbx template, after KVM, the kvm group and lingering
                              # on a Linux computer; macOS: Tart, softnet and the base VM)
runshed app                # create the App in your browser (--app-id and --key: one you have)
runshed start              # start the service, and at every sign-in (a scheduled task on Windows, a
                              # LaunchAgent on a Mac), or at boot (a systemd user service on Linux)
runshed stop               # stop it: heartbeat off (jobs go to GitHub's runners), its VMs deleted
runshed restart            # after changing a setting (a service that couldn't start again keeps running)
runshed status             # the service, its heartbeat and its VMs (--json for scripts: below)
runshed test               # everything, then a fresh VM on each system, checked (--no-probe to skip the
                              # VMs; --workflow to also run the probe workflow through GitHub)
runshed repo check <owner/name>  # one repo: private, served here, can call the pick workflow, and (in a
                              # clone of it, or --path) each job's runs-on from the pick job; changes nothing
runshed repo add <owner/name>    # repo check, then the pick job and runs-on changes to paste into each
                              # workflow; edits nothing
runshed config             # the settings it reads, checked, as config.toml names them (--json: the same,
                              # with "files": the defaults and your config.toml)
runshed --quiet test       # any command: print only the !! and FAIL lines
runshed --config F test    # any command: read F instead of ~/.runshed/config.toml
```

**Exit codes:** 0 when everything passed, 1 when something failed (a FAIL line says what), 2 for a usage mistake,
130 when stopped with Ctrl+C.

**`status --json`** has `running`, `phase` (while running: `starting` until its first pass over the repos ends,
which takes several GitHub calls a repo, then `serving`; else `null`), `task` (the state of the scheduled task,
LaunchAgent or systemd service) and `service` (which of the three), `heartbeat_seconds_ago`, `stale_seconds` (older
than this, jobs go to GitHub's runners), `systems`, `repos` (served now), `repos_filter` (`[github] repos`; empty:
all), `fallback` (each system's setting), `ready` (each system: `null`, or why it isn't), `slots` (each VM: `name`,
`phase`, `repo`) and `log`.

**Logs:** the service writes to `logs/serve.log` in the home folder, and its state (what `status` reads) to
`state.json` beside it.
On a Mac, what launchd itself sees (a crash) goes to `launchd.log` there. On Linux, what systemd sees is in its
journal: `journalctl --user -u runshed`.

## Settings

Each setting's comment in `src/runshed/defaults/config.toml` says what it does and what to run after changing it.
The main ones:

| Setting | Default | What |
|---|---|---|
| `[github] repos` | empty: all | narrows the private repos the App is installed on to these |
| `[github] probe_repo` | empty | where the probe workflow is, for `test --workflow` |
| `[github] app_name` | runshed | the App's name, for `github` |
| `[service] systems` | empty: all it can | the systems this computer serves (`windows`, `linux` on Windows, `macos` on a Mac, `linux` on Linux) |
| `[service] heartbeat_seconds` | 60 | how often the heartbeat is written (below) |
| `[service] job_timeout_minutes` | 120 | a longer job's VM is deleted |
| `[service] idle_minutes` | 10 | a runner without a job for this long is deleted |
| `[linux] max` | 2 | Linux sandboxes at once |
| `[linux] memory_mb`, `cpus` | 8192, 4 | the most memory a Linux sandbox may use, and its CPUs |
| `[windows] warm` | 0 | 1 keeps the sandbox started before a job comes (a few seconds faster; holds its memory) |
| `[windows] memory_mb` | 4096 | memory per sandbox |
| `[macos] max` | 1 | macOS VMs at once (Apple allows 2) |
| `[macos] memory_mb`, `cpus` | 8192, 4 | memory and CPUs per macOS VM |
| `[macos] warm` | 0 | macOS VMs kept started before a job comes (about 30 s faster; holds their memory) |
| `[windows]`, `[linux]`, `[macos] fallback` | true | while this computer is off, the system's jobs go to GitHub's runners; `false`: they wait for it (below) |

**The heartbeat's pace.** Every `heartbeat_seconds` the service writes a heartbeat to each repo it serves, for each
system: a call the App's limit of 5,000 an hour counts, shared by all your machines. At 60 seconds, 4 repos and the
PC's 2 systems take about 480 an hour; 20 repos, 2,400. A heartbeat 3 times as old counts as off, so after a crash,
a power cut or a lost network jobs go to GitHub's runners within 3 heartbeats (3 minutes at 60); `runshed stop` and
a Mac going to sleep say so at once, whatever the pace. A slower heartbeat means fewer calls and a slower reaction:
at 120 seconds, the limit fits about 50 repos and a crash takes up to 6 minutes to notice. When it isn't 60,
the service writes the stale limit to each repo it serves as `RUNSHED_<SYSTEM>_STALE_SECONDS`, which the pick job
reads, so your workflows don't change. `runshed test` says how many calls an hour the heartbeat takes, and warns
past half the limit.

**Turning the fallback off.** By default, while a machine is off, asleep or stopped, its systems' jobs go to
GitHub's runners, which costs paid minutes. `fallback = false` under a system's table makes them wait for the
machine instead, so CI waits too. The service writes it to every repo it serves as `RUNSHED_<SYSTEM>_FALLBACK`
(a repo added later gets it within 5 minutes), and the pick job reads it there: your workflows don't change. An
organization can set the variable once for all its repos instead. A waiting job runs when the machine comes back;
GitHub cancels one that has waited 24 hours. A repo that has never had a heartbeat for a system still goes to
GitHub's runners, so a repo no machine serves never waits forever. `runshed status` and `test` say which systems
wait. To stop using runshed on a machine for good, set `fallback = true` and `runshed restart` first, or delete
the variables, or that system's jobs keep waiting for it.

The pins (each `version`, `image` and `*sha256`) stay in the defaults: your `config.toml` and the variables can't
change them.

## Not captured here (by design)

- **The GitHub App** lives on GitHub, made by `runshed app`; its key is in each machine's home folder.
- **The repo setting** that lets your other private repos call the pick workflow (Using it in a repo, step 2).
- **Renovate's GitHub App,** installed on this repo; `renovate.json` holds its settings.
- **PyPI's trusted publisher** for `runshed`: this repo, `publish.yml`, environment `pypi`. No token exists.
- **Your `config.toml`**, copied into each machine's home folder.
- **softnet's setuid bit**, set by you with `sudo` (Install, a Mac).
- **On a Linux computer:** you in the `kvm` group and lingering on, set with `sudo` (Install, a Linux computer).
- **sbx** (Docker Sandboxes): installed and signed in by you, with its global network policy, which Linux jobs share
  with every sandbox on the computer.

## Working on it

```powershell
uv sync
uv run pytest
uv run ruff check
uv run mypy
uv run python tests/check_repo.py
```

AGENTS.md has the rules, and docs/design.md the decisions.

**Renovate** keeps the pins current (`renovate.json`): every day it looks for releases at least 14 days old and opens
pull requests. A `# renovate:` comment above a pin in the defaults says where it comes from. For the tools the VMs
get, it changes the versions only, in one PR labelled `needs-pin`: on that branch run `uv run runshed pin
--checksums`, then commit and push the defaults (CI fails until the sha256s are the versions'). Each PR says how to
apply it. `runshed pin` still takes everything at once, for an update outside Renovate (`--dry-run` prints the
pins without writing them). It's for maintainers, so `--help` doesn't list it.

## Layout

```
src/runshed/             the package: cli.py (the commands), _app.py (what they do), _fleet.py (the service's
                            core), _windows.py (Windows Sandbox: setup and each job's sandbox), _tools.py (the
                            Windows sandboxes' tools), _linux.py (sbx: the template and each job's sandbox),
                            _macos.py (Tart: setup, the base VM and each job's VM), _repos.py (repo check and add),
                            _github.py (the App and GitHub's API), _service.py (the scheduled task or LaunchAgent,
                            state and log), _power.py (a Mac's sleep), _pin.py (runshed pin), _config.py (reads the
                            TOML layers), _settings.py (checks them), _paths.py (the home folder)
src/runshed/defaults/    config.toml: the defaults and pins
src/runshed/payload/     what runs inside a VM: windows/bootstrap.ps1, linux/build.sh (builds the Linux template),
                            macos/build.sh (builds the macOS base VM)
.github/workflows/          ci.yml (this repo's CI, on GitHub's runners) and pick.yml (the pick job other repos call)
.github/CODEOWNERS          the maintainer owns every file, so main's ruleset counts only their approval
renovate.json               Renovate's settings: which pins it updates, and how each PR says to apply it
docs/                       design.md: why it works this way, and the decisions behind it
examples/                   using-pick.yml and the probe workflow
tests/                      pytest, with fakes for programs and HTTP; check_repo.py (the rules a script can check)
```
