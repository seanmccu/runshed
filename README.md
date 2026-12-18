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
- **CI keeps going when your computer doesn't.** While it's off or asleep, new jobs go to GitHub's runners, and a
  comment on the pull request says so. Or set them to wait for your computer instead.
- **Windows, Linux and macOS.** One Windows PC serves both Windows and Linux jobs; add a Mac for macOS.
- **Jobs run side by side.** One computer can run several Linux VMs at once (2 unless you change it), and a Mac up to 2
  macOS VMs (1 unless you change it). Windows Sandbox allows one at a time. For more, add computers: several can serve
  the same system, and their VMs add up.
- **Little to set up.** `runshed init` sets up the computer and the GitHub App. In a workflow, you add one small job and
  change each `runs-on`. That small job runs on GitHub's cheapest runner, about $0.002 a run.

| Jobs | Run on | Each job's VM |
|---|---|---|
| Windows | a Windows 11 Pro PC | Windows Sandbox |
| Linux | the same Windows PC, or an x64 Linux computer | a Docker Sandboxes (sbx) microVM |
| macOS | a Mac with Apple silicon | a Tart clone of a base VM |

**What it's not for:** public repos, where GitHub's runners are free and anyone can open a pull request (runshed skips
them), and jobs that need secrets, which should stay on GitHub's runners ([Security](#security)).

[Getting started](#getting-started) · [How it works](#how-it-works) · [Commands](#commands) · [Settings](#settings) ·
[Security](#security) · [What changed](CHANGELOG.md) · [Why it works this way](docs/design.md)

## Getting started

**You need:**

- **For Windows jobs:** a PC with Windows 11 Pro.
- **For Linux jobs:** that PC, or an x64 Linux computer with virtualization on (KVM), on Ubuntu 24.04 or later, or a
  Linux VM like that ([In a VM](#in-a-vm)), or a container on either ([In a container](#in-a-container)). Either
  way, Docker Sandboxes (sbx), signed in to a Docker account
  (`sbx login`), with its network policy set up (`sbx policy init balanced`).
- **For macOS jobs:** a Mac with Apple silicon, on macOS 26 or newer, with about 80 GB free.
- [uv](https://docs.astral.sh/uv/), and a real terminal (not one inside an app that keeps its own copy of your
  profile).

**Then:**

1. **Install runshed:** `uv tool install runshed`.
2. **Run `runshed init`.** It sets this computer up, makes runshed's GitHub App in your browser, starts the service
   and checks a fresh VM on each system. On Windows it asks to turn on Windows Sandbox, then for a reboot: run
   `init` again after it, and it picks up where it stopped. On a server you reach over SSH, see
   [A headless machine](#a-headless-machine) first.
3. **Install the App on your private repos,** from the link `init` prints. Not on a repo whose jobs would bring
   secrets onto your machine ([Security](#security)). The service picks a repo up within 5 minutes.
4. **Point each repo's workflows at the pick job,** the small job that sends the others to your machine, or to GitHub's
   runners while it's off ([How it works](#how-it-works)). In a clone of the repo, run `runshed repo add
   <owner/name>`. It checks the repo and prints the changes to paste into each workflow, pinned to a commit; it edits
   nothing. For example:

   ```yaml
   jobs:
     pick:
       uses: seanmccu/runshed/.github/workflows/pick.yml@<commit>
       permissions:
         pull-requests: write    # for the comment when jobs fall back; leave it out for none
       with:
         vars: ${{ toJSON(vars) }}
     test:
       needs: pick
       runs-on: ${{ fromJSON(needs.pick.outputs.windows) }}
   ```

   `examples/using-pick.yml` has a matrix too. The pick job's outputs are `linux`, `windows` and `macos`; its inputs
   `linux-hosted`, `windows-hosted` and `macos-hosted` name GitHub's runner to fall back to (default
   `ubuntu-latest`, `windows-latest`, `macos-latest`).
5. **On another computer** (a Mac for macOS jobs, or a Linux computer for Linux jobs), run `runshed init --join`. It
   uses the same App with a key of that computer's own: GitHub makes the key in your browser, and `init` picks up
   the download and asks for the App's ID.

**Check it's working:** `runshed status` shows the service, its heartbeat and the repos it serves, and the next run
of a workflow you changed shows a `runshed-<computer>-...` runner in its jobs' logs. `runshed repo check
<owner/name>` says what's missing for a repo.

### Repos in an organization

One App serves one account: runshed's App is private, so GitHub lets only the account that owns it install it, and
runshed refuses an App installed on any other account. An organization's repos need an App the organization owns:

1. **`runshed app --org <organization>`**, as one of its owners. It makes the organization's App in your browser
   (named `[github] app_name` with `-<organization>` after it, unless you give `--name`), stores its key next to
   your own App's, and opens its install page: install it on the organization's private repos to serve.
2. **On each other computer that serves its jobs:** generate a key on the App's settings page (the organization's
   Settings, Developer settings, GitHub Apps), then `runshed app --app-id <ID> --key <file>`.
3. **`runshed repo check <organization>/<name>`** for each repo. Besides what it checks for any repo, it says
   whether the organization lets repos have their own self-hosted runners (Settings, Actions, Runners), which
   runshed's single-use runners are: GitHub tells the App only when the App can read that setting, so otherwise
   check it there. And it says whether the repo's Actions policy lets it call the pick workflow: one that allows
   only its own organization's actions, or only selected ones, needs
   `seanmccu/runshed/.github/workflows/pick.yml@*` allowed.

The service serves each account's repos through that account's App. Each App has its own limit of calls an hour, so
the heartbeat counts against each separately. An organization can set `RUNSHED_<SYSTEM>_FALLBACK` once as an
organization variable instead of each repo's.

### A headless machine

Creating runshed's GitHub App takes a browser, because GitHub asks you to confirm it there. On a headless machine,
such as a Linux server you reach over SSH, use the browser of another computer, in one of two ways. Once the App is
there, runshed needs no browser. It only makes outgoing connections to the internet: nothing has to be able to connect
to the computer, so there is no port to open or forward.

**With an SSH tunnel.** `init` creates the App through a page on the computer it runs on, which only that computer can
open. A tunnel brings the page to your browser:

1. On the computer with the browser, connect with a tunnel. Any free port will do, but it has to be the same number in
   all three places, since GitHub sends your browser back to it:

   ```sh
   ssh -L 8765:127.0.0.1:8765 <user>@<server>
   ```
2. In that session, run `runshed init --port 8765`.
3. When it says so, open `http://127.0.0.1:8765/` in your browser and create the App.

Without `--port`, runshed takes any free port, and prints the `ssh` command to run in a second terminal. If `init` asks
for a reboot first, connect and run the same two commands again after it. `runshed app` takes `--port` too, for an
organization's App.

**Without a tunnel.** Create the App by hand, and give the server a key of it:

1. Open GitHub's form for a new App, with runshed's settings filled in:
   [for your account](https://github.com/settings/apps/new?url=https://github.com/seanmccu/runshed&public=false&webhook_active=false&administration=write&actions=write&actions_variables=write&metadata=read),
   or for an organization, as one of its owners, with its name in place of `ORGANIZATION`:

   ```
   https://github.com/organizations/ORGANIZATION/settings/apps/new?url=https://github.com/seanmccu/runshed&public=false&webhook_active=false&administration=write&actions=write&actions_variables=write&metadata=read
   ```

   Give the App a name nobody has taken, and click **Create GitHub App**.
2. On the App's page, note the **App ID** (under About). Under Private keys, click **Generate a private key**: your
   browser downloads a `.pem` file.
3. Copy the file to the server: `scp <file>.pem <user>@<server>:`
4. On the server, run `runshed app --app-id <ID> --key <file>.pem`. It checks the key with GitHub, then keeps a copy
   that only you can read. Delete the file on both computers.
5. On the App's page, under **Install App**, install it on your private repos.
6. On the server, run `runshed init`. It finds the App and does the rest.

**When another computer already made the App,** don't use `init --join`, which waits for a browser's download. Do steps
2 to 4 with the App you have, so the server gets a key of its own, then run `runshed init`.

### In a VM

runshed can run in a Linux VM instead of straight on a computer, say on a home server whose services already run in
VMs. Nothing changes for the jobs: each one still gets its own sandbox, which sbx starts inside the VM. This works for
Linux jobs only. Windows Sandbox in a Windows VM isn't tested yet
([#97](https://github.com/seanmccu/runshed/issues/97)), and a macOS VM can't run VMs of its own.

The VM needs:

- **x64 Ubuntu 24.04 or later, with nested virtualization,** so that `/dev/kvm` is there inside it. `setup` checks.
  - **Hyper-V:** with the VM off, in an elevated PowerShell on the computer:
    `Set-VMProcessor -VMName <VM> -ExposeVirtualizationExtensions $true`.
  - **Other hypervisors** (KVM, Proxmox, VMware) aren't tested. The VM has to get the CPU's virtualization
    extensions, such as Proxmox's CPU type `host`.
- **Room for the sandboxes:** each Linux job may use up to `[linux] cpus` and `memory_mb` (4 and 8 GB), and
  `[linux] max` of them run at once (2). The tested VM had 4 CPUs and 12 GB.

Then set it up as a [headless machine](#a-headless-machine): sbx signed in with an access token, and the App created
through a tunnel or given to it by hand. The service starts when the VM boots, with nobody signed in.

`runshed test` checks that a job can't reach the VM's default gateway, which is the computer under it on a NAT
network, such as Hyper-V's Default Switch. On a bridged network the gateway is your router, and the computer under
the VM is one more address on your network: jobs can't reach it either, as with every private address, but the test
doesn't try it.

**Tested** on Ubuntu 24.04 in Hyper-V on Windows 11, on an AMD Ryzen 9 5900X: `runshed init` with no browser on the
VM, `runshed test --workflow`, and a reboot with nobody signed in. A job's sandbox started and computed as fast as
one on the computer itself; running many small programs (200 git commits) took 15 to 20% longer. sbx has a
[report of TLS failures](https://github.com/docker/sbx-releases/issues/991) in nested VMs on one AMD cloud server,
for connections that go around its proxy; on this computer, 20 downloads each way all worked.

### In a container

runshed can also run in a container on a Linux computer or VM, serving Linux jobs. Each job still gets its own
sandbox, which sbx starts from inside the container. `examples/container` has a Dockerfile and a Compose file that
build an image from your clone of runshed: Ubuntu 24.04, sbx and runshed, each at the version the clone pins. Windows
and macOS jobs can't run in a container, and neither can Docker Desktop's: on Windows and macOS its containers run in
a VM of its own, with no KVM.

The container gets `/dev/kvm` and the computer's `kvm` group, which is what sbx needs, and nothing else: no
`--privileged`, no capabilities, no folder or socket of the computer's. It runs as a normal user (uid 1000) with no
`sudo`, and Docker's own seccomp and AppArmor profiles stay on. Its home folder is a volume: runshed's settings and
the App's key, sbx's sign-in and the template stay there when the container is recreated.

The computer needs:

- **x64 Linux with `/dev/kvm`,** as for runshed itself: a computer, or a VM with nested virtualization
  ([In a VM](#in-a-vm)). Its user needs no `kvm` group or lingering: the container has them.
- **Docker Engine with Compose and buildx.** On Ubuntu, Docker's own packages
  (`curl -fsSL https://get.docker.com | sudo sh`), or Ubuntu's: `sudo apt install docker.io docker-compose-v2
  docker-buildx`.

Then, in a clone of runshed, checked out at the release you want (`git checkout v<version>`). Use `sudo docker`
if your user isn't in the `docker` group:

1. **Build the image:**

   ```sh
   cd examples/container
   echo "KVM_GID=$(getent group kvm | cut -d: -f3)" > .env
   docker compose build
   ```
2. **Sign sbx in, in a shell in the container:** `docker compose run --rm runshed bash`. There, sign in with an
   access token, as on a [headless machine](#a-headless-machine) (`read -rs DOCKER_PAT`, then `sbx login` and
   `unset DOCKER_PAT`), then run `sbx policy init balanced` and `exit`.
3. **Give it the GitHub App,** made by hand as on a [headless machine](#a-headless-machine) (Without a tunnel),
   or one you already have. With the key file in this folder:

   ```sh
   docker compose run --rm -T runshed sh -c 'cat > /tmp/app.pem && runshed app --app-id <ID> --key /tmp/app.pem' < <file>.pem
   ```

   It checks the key with GitHub and keeps a copy in the volume. Delete the file.
4. **Start it:** `docker compose up -d`. Each start runs `runshed setup` (it builds the template the first time, a
   minute or two), then `runshed serve`. The container starts again when the computer does.
5. **Check it:** `docker compose exec runshed runshed test`. Then install the App on your repos and point their
   workflows at the pick job, as in [Getting started](#getting-started) (steps 3 and 4).

`docker compose logs -f` shows the service's log, and `docker compose exec runshed runshed status` its state. Runner
names carry the container's host name, `runshed` unless `.env` sets `RUNSHED_HOSTNAME`. A setting goes in the
volume's `config.toml` (`docker compose exec runshed sh -c 'cat >> ~/.runshed/config.toml'`), or in the Compose
file as a `RUNSHED_<TABLE>_<KEY>` variable under `environment:`.

**Updating:** check out the new release, then `docker compose build` and `docker compose up -d`. The old container
gets three minutes to delete its VMs, and the new one builds a new template if the pins changed.

**Tested** on Ubuntu 24.04 in a Hyper-V VM, with Ubuntu's Docker 29: the steps above, `runshed test --workflow`, and
`docker compose up -d` again after a rebuild, which kept sbx's sign-in and the App.

### What `setup` does

`init` runs `setup`, `app`, `start` and `test`; you can run them one at a time instead (Commands). A system it can't
set up yet (sbx not signed in, say) is reported, and the others are served: its jobs go to GitHub's runners until
you fix it and run `init` again. Every download is checked against its pinned sha256.

- **Windows:** turns on Windows Sandbox (elevated, once; then a reboot), then downloads the jobs' tools: the
  Actions runner, Git for Windows (with Git Bash), PowerShell 7, uv, Node.js 22, the NuGet provider and rustup.
  Each sandbox installs rustup without a toolchain, with the GNU toolchain as its default: the MSVC one, which
  GitHub's Windows runners use, needs Visual Studio's linker, which a sandbox hasn't. If it says
  Windows Sandbox lacks the `wsb` command, open Windows Sandbox once from the Start menu to update it. Windows
  Sandbox runs one sandbox at a time, so Windows jobs run one after another, and you can't open it yourself while
  one runs: `runshed stop` first.
- **Linux jobs:** builds the template each job's sandbox is made from (a minute or two): sbx's shell image, with
  Docker inside, plus the Actions runner, shellcheck and rustup (without a toolchain, as on GitHub's runners: a
  job installs the one it needs). runshed never sets sbx's global network rules: `balanced`,
  sbx's recommended policy, lets sandboxes reach GitHub, package registries and AI services and nothing else. Its own
  rules apply to its jobs' sandboxes only (see [Security](#security)). Without
  sbx on Windows, serve Windows only: `[service] systems = ["windows"]`.

  sbx needs a Docker account. It keeps its sign-in fresh while it's used, but Docker can still end it. Linux jobs then
  stop on this computer: they go to GitHub's runners, or wait with `fallback = false`, until you run `sbx login`
  again. `runshed status` and the service's log say "sbx isn't signed in to Docker". Other systems' jobs go on.
- **A Linux computer:** first checks the CPU is x64 and `/dev/kvm` is there, then adds you to the `kvm` group (sbx
  needs it) and turns on lingering (so the service, a systemd user service, runs from boot without anyone signed
  in): `init` runs the two `sudo` commands, and `setup` alone prints them. A new group takes a reboot to reach
  your sessions, so `init` asks for one and picks up after it. runshed is tested on Ubuntu 24.04 in WSL 2 and in a
  Hyper-V VM ([In a VM](#in-a-vm)); a separate Linux computer isn't tested yet. To install sbx on Ubuntu:

  ```sh
  curl -fsSL https://get.docker.com | sudo REPO_ONLY=1 sh
  sudo apt install docker-sbx
  sbx login
  sbx policy init balanced
  ```

  `sbx login` signs in through a browser. On a headless machine, you can sign in with a Docker
  [personal access token](https://docs.docker.com/security/access-tokens/) instead, read without showing it or
  keeping it in your shell's history. Make the token in Docker's account settings, under Personal access tokens.
  Then run `read -rs DOCKER_PAT` alone: it waits on an empty line without showing what you type, so paste the token
  there and press Enter. Then:

  ```sh
  echo "$DOCKER_PAT" | sbx login --username <your Docker username> --password-stdin
  unset DOCKER_PAT
  ```
- **macOS:** downloads Tart (the VMs) and softnet (their network filter), and builds the base VM from Cirrus Labs'
  macOS 26 image (a 27 GB download), adding the Actions runner, public DNS, and SSH and screen sharing off. Each
  job's VM is a clone of it, which takes no space until the job writes. softnet must be owned by root with the
  setuid bit to filter: `init` runs the two `sudo` commands, and `setup` alone prints them. macOS may say
  "Background Items Added" after `start`: that's the LaunchAgent. Tart and softnet are under the Functional Source
  License (FSL-1.1-ALv2): any use but a competing product, and Apache 2.0 two years after each release.

**Several computers per system.** Two computers can serve the same system, say Linux jobs on both the Windows PC
and a Linux computer: their VMs add up, and while one is off the other serves. Each counts the other's idle runners
before starting one, so a job gets one VM; when both see a new job at the same moment it can get two, and the extra
one takes the next job or is deleted after `idle_minutes`. Give the computers serving a system the same `fallback`
and `heartbeat_seconds`: each writes them to the repos it serves, and `runshed test` warns when a repo's differ
from this computer's. Runner names carry the computer's host name and an ID made on its first start (the `id` file
in the home folder), so two computers with the same host name, like WSL and its Windows host, never take each
other's runners for their own. Don't copy a home folder from one computer to another.

### Updating

Stop the service first: its program is in the folder the install replaces. `stop` deletes the VMs, so a job running
in one fails: check `runshed status` first.

```sh
runshed stop
uv tool upgrade runshed
runshed setup      # downloads new tools, and builds a new template or base VM, when the pins changed
runshed start
```

If an install on Windows already failed with "Access is denied" (the `runshed` command is gone, the service still
runs), stop the service by hand with `New-Item "$HOME\.runshed\stop-requested" -ItemType File`, wait 15 seconds, then
install and start again.

## How it works

1. **A pick job goes first.** Each workflow starts with a small job on GitHub's `ubuntu-slim` runner
   (`.github/workflows/pick.yml`, about $0.002 a run). It reads each system's heartbeat from the repo's variables:
   - **under 3 minutes old:** the system's jobs go to your machine;
   - **older:** they go to GitHub's runner, or wait for your machine if you turned that system's fallback off.

   A job can't move once it's queued, so this is decided first. The other jobs take their `runs-on` from it.
2. **The service runs each job in a fresh VM.** `runshed serve`, started at your sign-in, looks for queued jobs every
   15 seconds. For each job whose `runs-on` is `[self-hosted, runshed-<system>]`, it gets a runner from GitHub that
   is good for that one job, starts a fresh VM, runs the runner in it until the job is done, then deletes both.
3. **It writes the heartbeat.** Every minute the service sets `RUNSHED_<SYSTEM>_SEEN` in each repo it serves: the
   private repos the App is installed on, listed again every 5 minutes. The heartbeat stops, and jobs go to GitHub's
   runners, when:
   - **VMs keep failing:** the service waits before the next one (1 minute, doubling up to 10);
   - **the Actions runner is too old:** GitHub stops sending jobs to a runner 63 days after a newer release, so the
     service stops taking them after 61 ([Updating](#updating) gets the newest);
   - **the machine stops:** `runshed stop`, or a Mac going to sleep, sets it to 0 at once. While a job runs, a Mac
     doesn't idle to sleep (closing the lid still sleeps it). A Linux computer is taken to be always on: runshed
     doesn't watch for sleep there.
4. **Stranded jobs move.** A job left waiting 5 minutes for a machine that went quiet (off, asleep, crashed) is moved
   by another machine's service: it cancels the run and runs all of it again (jobs that had passed run again too),
   and the pick job sends the job to GitHub's runner. With no other machine running, it waits for its own.
5. **It tells you when jobs fall back.** On a pull request, the pick job keeps one comment saying which systems ran
   on GitHub's runners (paid minutes) or waited, and why, and edits it when they're back. On a push, it writes the
   same to the run's summary. A system no machine has served in that repo gets neither.

## Commands

| Command | Flags | What it does |
|---|---|---|
| `runshed init` | `--join`: another computer, using the App one of yours made. `--port PORT`: the port of the page that creates the App, for an SSH tunnel ([A headless machine](#a-headless-machine)); default: any free one | `setup`, `app`, `start` and `test`, asking for the rights it needs. Run again after the reboot, or to pick up where it stopped |
| `runshed setup` | | What this computer needs: Windows Sandbox and the tools; the Linux template (on a Linux computer, KVM, the `kvm` group and lingering first; in a container, it only checks that it can open `/dev/kvm`); Tart and the macOS base VM |
| `runshed app` | `--app-id ID --key PEM`: store an App you have, with this computer's key. `--name NAME`: the new App's name (default `[github] app_name`). `--org ORGANIZATION`: create the organization's App, for its repos. `--port PORT`: as for `init` | Creates runshed's GitHub App in your browser. One App serves one account: yours, or an organization's ([Repos in an organization](#repos-in-an-organization)) |
| `runshed start` | | Starts the service, and at every sign-in (a scheduled task on Windows, a LaunchAgent on a Mac) or boot (a systemd user service on Linux). On Linux without systemd, as in a container, it fails: run `serve` instead |
| `runshed stop` | | Stops it, or a `serve` that runs in the foreground: heartbeat off (jobs go to GitHub's runners), its VMs deleted |
| `runshed restart` | | `stop`, then `start`, after changing a setting. A service that couldn't start again keeps running |
| `runshed status` | `--json`: for scripts (below) | The service, its heartbeat, the repos it serves and its VMs |
| `runshed serve` | | The service itself, in the foreground: what `start` runs in the background, and a container's command. Logs to standard output as well as its file. Stops on SIGTERM, Ctrl+C or `runshed stop`, after it clears its heartbeat and deletes its VMs, which can take a few minutes: give it time (`docker stop -t 180`) |
| `runshed test` | `--no-probe`: skip the VMs. `--workflow`: also run the probe workflow and the languages workflow in `[github] probe_repo` | Checks the settings, each App, the repos and this computer, then a fresh VM on each system |
| `runshed repo check OWNER/NAME` | `--path CLONE`: the repo's clone (default: this folder) | Checks the repo is private, served here and can call the pick workflow (its Actions policy too), that its organization lets it have its own runners, and that each job's `runs-on` comes from the pick job. Changes nothing |
| `runshed repo add OWNER/NAME` | `--path CLONE` | `repo check`, then prints the changes to paste into each workflow. Edits nothing |
| `runshed config` | `--json`: the same, with `files` (the defaults and your `config.toml`) | The settings it reads, checked, as `config.toml` names them |

Any command also takes `--config FILE` (read FILE instead of your `config.toml`) and `--quiet` (print only the `!!`
and `FAIL` lines); `runshed --version` prints the version.

**Exit codes:** 0 when everything passed, 1 when something failed (a `FAIL` line says what), 2 for a usage mistake,
130 when stopped with Ctrl+C.

**`status --json`** has `running`; `phase` (while running: `starting` until its first pass over the repos ends, then
`serving`; else `null`); `task` (the state of the scheduled task, LaunchAgent or systemd service) and `service`
(which of the three; both `null` where there is none, as in a container); `heartbeat_seconds_ago`; `stale_seconds` (older than this, jobs go to GitHub's runners);
`systems`; `repos` (served now); `repos_filter` (`[github] repos`; empty: all); `fallback` (each system's setting);
`ready` (each system: `null`, or why it isn't); `slots` (each VM: `name`, `phase`, `repo`); and `log`.

**Logs:** the service writes to `logs/serve.log` in the home folder, and its state (what `status` reads) to
`state.json` beside it. `runshed serve` also writes its log to standard output (`docker logs` in a container), which
the service drops. On a Mac, a crash's error goes to `launchd.log` there; on Linux, to systemd's journal
(`journalctl --user -u runshed`).

## Settings

**The home folder** is `~/.runshed` (`%USERPROFILE%\.runshed` on Windows), or the folder `RUNSHED_HOME` names. It
holds your `config.toml`, the App's key (a file only you can read, not in a keychain), this computer's ID, the
tools, the VMs, and the service's state and log.

**Your settings** go in `config.toml` there, read on top of the defaults a key at a time, so it needs only what you
change. Keep it where you like (a settings repo, say) and copy it in; run `runshed restart` after a change.

```toml
[linux]
max = 3
```

`--config FILE` or `RUNSHED_CONFIG` reads another file instead. One setting can also come from a variable,
`RUNSHED_<TABLE>_<KEY>` (`RUNSHED_LINUX_MAX=4`; a list's items separated by spaces), for that command only. A key
nothing reads, a string where the defaults have a list, or an unknown `RUNSHED_*` variable is an error. Each
setting's comment in `src/runshed/defaults/config.toml` says more. The pins (each `version`, `image` and `sha256`)
stay in the defaults: your settings can't change them.

| Setting | Default | What |
|---|---|---|
| `[github] repos` | empty: all | narrows the private repos the App is installed on to these, for a computer that should serve only some |
| `[github] probe_repo` | empty | where the probe workflow and the languages workflow are, for `test --workflow` |
| `[github] app_name` | runshed | the name `app` offers for a new App |
| `[service] systems` | empty: all it can | the systems this computer serves (`windows`, `linux` on Windows; `macos` on a Mac; `linux` on Linux) |
| `[service] poll_seconds` | 15 | how often it looks for queued jobs |
| `[service] heartbeat_seconds` | 60 | how often it writes the heartbeat (below) |
| `[service] job_timeout_minutes` | 120 | a longer job's VM is deleted |
| `[service] idle_minutes` | 10 | a runner without a job for this long is deleted |
| `[service] languages` | python, node, go, java, dotnet, rust | the languages jobs set up; Linux jobs get their sites allowed (below) |
| `[languages.<name>] sites` | each language's (the defaults) | where a language's setup action and packages come from |
| `[windows]`, `[linux]`, `[macos] fallback` | true | while this computer is off, the system's jobs go to GitHub's runners; `false`: they wait for it (below) |
| `[windows] warm` | 0 | 1 keeps the sandbox started before a job comes (a few seconds faster; holds its memory) |
| `[windows] memory_mb` | 4096 | memory per sandbox |
| `[windows] dns` | 1.1.1.1, 8.8.8.8 | the DNS servers jobs use |
| `[linux] max` | 2 | Linux sandboxes at once |
| `[linux] warm` | 0 | Linux sandboxes kept started before a job comes (a new one takes about 5 s) |
| `[linux] memory_mb`, `cpus` | 8192, 4 | the most memory a Linux sandbox may use, and its CPUs |
| `[macos] max` | 1 | macOS VMs at once (Apple allows 2) |
| `[macos] warm` | 0 | macOS VMs kept started before a job comes (about 30 s faster; holds their memory) |
| `[macos] memory_mb`, `cpus` | 8192, 4 | memory and CPUs per macOS VM |
| `[macos] dns` | 1.1.1.1, 8.8.8.8 | the DNS servers jobs use |

**The heartbeat's pace.** Each heartbeat is a call per repo and system, and the App's limit of 5,000 calls an hour
(each App's, for an organization's repos) is shared by all your machines: at 60 seconds, 4 repos and 2 systems take about 480 an hour; 20 repos, 2,400. A
heartbeat 3 times as old counts as off, so after a crash or a lost network, jobs go to GitHub's runners within 3
heartbeats. A slower heartbeat makes fewer calls and notices a crash later: at 120 seconds, the limit fits about 50
repos. Your workflows don't change: the service writes the stale limit to each repo as
`RUNSHED_<SYSTEM>_STALE_SECONDS`. `runshed test` says how many calls the heartbeat takes, and warns past half the
limit.

**Languages.** Jobs set up their languages as they do on GitHub's runners: `actions/setup-python`, `setup-node`,
`setup-go`, `setup-java`, `setup-dotnet` and rustup download the toolchain during the job. Windows and macOS jobs
reach the internet, so they can. Linux jobs reach only what sbx's global policy allows, and that leaves out some of
these downloads (.NET's, NuGet, Adoptium's API for Temurin). So for each language in `[service] languages`, runshed
allows its sites in each Linux job's own sandbox, and in no other: a rule for every sandbox would reach any agent's
sandbox on the computer too. The sites include the language's package registry, not only its toolchain, and
`src/runshed/defaults/config.toml` lists them. List only the languages your jobs use; `[]` allows nothing beyond
sbx's policy. For a language runshed doesn't know, give its sites:

```toml
[service]
languages = ["python", "ruby"]

[languages.ruby]
sites = ["rubygems.org", "*.rubygems.org"]
```

A site is a public host name, or `*.` and a name for its subdomains. An address, a port or a local name
(`.local`, `.lan`, `.internal`, `.ts.net`) is refused, and each sandbox's deny rule keeps private addresses out
whatever a name leads to (see [Security](#security)). Adding a site loosens what Linux jobs reach only by that
site, for jobs on this computer.

To check them, copy `examples/runshed-languages.yml` to `.github/workflows/` in your probe repo (`[github]
probe_repo`). It has a job per language that sets it up with the usual action and builds something with a package
from its registry. `runshed test --workflow` runs it on each system served, with your languages, and says how long
each one's setup took. Started by hand with `runner: github`, it runs the same jobs on GitHub's hosted runners, to
compare.

What works where, with the usual setup steps, from that workflow's runs in December 2026 (the timings are in
[#23](https://github.com/seanmccu/runshed/issues/23)):

| Language | Linux | Windows | macOS |
|---|---|---|---|
| Python | `actions/setup-python` | **`setup-python` fails**: its installer needs an administrator, and jobs run as a standard user. uv is on the PATH: `uv python install`, or `astral-sh/setup-uv` with `python-version` | not tested yet |
| Node | `actions/setup-node` | `actions/setup-node` (Node.js 22 is there already) | not tested yet |
| Go | `actions/setup-go` | `actions/setup-go` | not tested yet |
| Java | `actions/setup-java` and `gradle/actions/setup-gradle`. No Maven: a Maven project builds with its wrapper (`mvnw`) | as on Linux | not tested yet |
| .NET | `actions/setup-dotnet` | `actions/setup-dotnet` | not tested yet |
| Rust | rustup, then `rustup toolchain install` | rustup, with the GNU toolchain as its default. An MSVC toolchain doesn't build: a sandbox has no Visual Studio linker | not tested yet: the base VM has no rustup |

Setup takes longer than on GitHub's runners, whose images already hold the toolchains: 8 to 36 s more on runshed,
while whole jobs came out about even. Downloading during the job is fast enough that runshed builds no languages
into its images.

**Turning the fallback off.** `fallback = false` under a system's table makes its jobs wait for this machine
instead of going to GitHub's runners (paid minutes) while it's off, so CI waits too. The service writes it to each
repo it serves as `RUNSHED_<SYSTEM>_FALLBACK` (an organization can set that variable for all its repos instead). A
waiting job runs when the machine comes back; GitHub cancels one that has waited 24 hours. A repo that has never had
a heartbeat for a system still goes to GitHub's runners. To stop using runshed on a machine for good, set
`fallback = true` and `runshed restart` first, or delete the variables, or that system's jobs keep waiting for it.

## Security

CI runs whatever code a push or pull request brings, some of it written by agents. So:

- **One job per VM.** A VM and its runner are never reused.
- **Windows jobs:**
  - run as a standard user, not an administrator;
  - can't reach private addresses (`10/8`, `172.16/12`, `192.168/16`, `169.254/16`, `100.64/10`, `fc00::/7`,
    `fe80::/10`), so neither the host, nor your home network, nor a tailnet. The rules are in the sandbox's
    firewall, and a standard user can't change them;
  - can't reach your public address either (see below);
  - use public DNS servers (`[windows] dns`);
  - have no clipboard, printers, audio, video or GPU from the host;
  - get nothing from the host but the tools, read-only.
- **Linux jobs:**
  - reach only what sbx's network policy allows (GitHub, package and container registries, OS packages), and
    the sites of the languages they set up (`[service] languages`, [Settings](#settings)), allowed in each job's
    own sandbox only: never the host, your home network, a tailnet or any other site. The policy is enforced outside the VM, by sbx's
    proxy, so the job may have `sudo`, as on GitHub's runners;
  - can't reach private addresses (`10/8`, `172.16/12`, `192.168/16`, `100.64/10`, `169.254/16`, `127/8`, `0/8`,
    `192.0.0/24`, `198.18/15`, multicast, `::1`, `fc00::/7`, `fe80::/10`) or your public address (see below), even
    through a name sbx allows: its proxy connects an allowed name to wherever the name resolves, the host's own
    localhost included. So each job's sandbox gets a deny rule for those addresses, scoped to it, which wins over
    any allow. sbx deletes it with the sandbox;
  - get nothing from the host but its DNS settings: no folder;
  - get no sbx secret: the service runs no Linux job while sbx has a secret for every sandbox (one scoped to a
    sandbox, like an agent's GitHub token, stays there).
- **macOS jobs:**
  - run as the image's `admin` user, with `sudo`, as on GitHub's macOS runners, rather than as a standard user
    ([docs/design.md](docs/design.md)): jobs that install with `sudo` or Homebrew work as they do on GitHub. It
    gives nothing outside the VM, because what keeps a job in is outside it: Tart and softnet run on the Mac, and
    the job can change anything in its own VM, which is deleted afterwards;
  - can't reach private addresses: softnet, a program on the Mac that carries the VM's network, drops anything to
    `10/8`, `172.16/12`, `192.168/16`, `100.64/10`, `169.254/16`, `127/8`, `0/8`, `192.0.0/24`, `198.18/15` and
    multicast. So not the Mac (the VM's gateway), your home network, the tailnet or a metadata address. softnet
    filters IPv4 only; the VM gets no IPv6 address beyond its link, and the probe checks that;
  - can't reach your public address either (see below);
  - use public DNS servers (`[macos] dns`): the Mac's own DNS is blocked too;
  - get nothing from the host: no shared folder, clipboard, audio or screen. The base VM has SSH and screen
    sharing off, and each VM gets a random MAC address and serial number;
  - runshed reaches into the VM through Tart's guest agent, to start the runner; nothing in the VM can use it
    to reach the Mac.
- **Your public address.** A home router with NAT loopback (hairpin NAT, on by default on most) sends a connection
  to its own public address from inside back in: to the router, whose admin page often answers there even with
  remote admin off, or to a port forward, whose service may see a client on your home network and skip its
  password. So before each Windows or macOS job, runshed looks up this computer's public IPv4 address (from
  `1.1.1.1/cdn-cgi/trace` and `checkip.amazonaws.com`, blocking every address either gives) and blocks it in the
  VM: in the sandbox's firewall, or in softnet's list. If neither answers, no job starts, and a warm macOS VM is
  replaced when the address changed since it started. Linux jobs get it in their sandbox's deny rule, looked up
  the same way before each job, and no job starts without it; a bare address doesn't pass sbx's policy either, and
  the probe checks that too.
- **A service on the host** that listens on localhost only is out of every VM's reach.
- **Never a public repo.** The service skips one, and `test` fails on it.
- **No secrets in a job here** but its `GITHUB_TOKEN`. runshed doesn't check this, so it's up to the repos you
  serve:
  - **No repository or organization secrets for Actions, and no Dependabot secrets.** Any workflow on any branch
    can read the first two, an agent's branch too, and Dependabot's pull requests bring in new dependency code.
    Either way the secret would reach your machine.
  - **Environment secrets are fine** on an environment that only `main` can deploy to (its deployment branches),
    used only by jobs that stay on GitHub's runners: a plain `runs-on`, such as `ubuntu-latest`, not the pick job's
    output. A job gets only the secrets it names, so the workflow's other jobs can still run here. A branch can't
    get the secret, and a change to `main` is one you review, as long as `main` needs your approval to change.
  - Better still, no secret at all: PyPI's Trusted Publishing and other OIDC sign-ins need none.

  The probe workflow checks that its own job sees no secret. It would see repository and organization secrets, not
  an environment's.
- **Limits.**
  - Windows Sandbox has no network allowlist, only on or off: a Windows job reaches the whole internet. So does a
    macOS job: softnet filters by address, not by site name.
  - Linux jobs share sbx's global rules with every other sandbox on the computer (an agent's too): a global allow
    you add for one reaches CI jobs as well, except a private address or your public address, which each job's
    sandbox denies. sbx's proxy still opens a connection to such an address when a name it allows leads there, then
    refuses it and sends nothing: so a job can tell whether that port is open, but nothing gets through.
  - A job's writes outside the VM are what its `GITHUB_TOKEN` allows.
- **The GitHub App** has Administration, Actions and Variables (write), and is installed only on the repos you pick.
  Its key stays in the home folder (`~/.runshed`), one per machine, never in a VM or a repo. One App serves one
  account: it's private, so only the account that owns it can install it, and the service refuses an App installed
  on any other account (one made public could be), so it never serves a stranger's repos.
- **Runner names** carry the computer's name (`runshed-<computer>-<system>-<id>`), which the served repos' job logs
  and runner lists show.

`runshed test` checks a fresh VM on each system against this list; `runshed test --workflow` does it in a real job.
To show a VM can't reach the host, `runshed test` tries ports that are sure to answer there:
- **Linux and macOS jobs:** a port runshed opens on the host for the length of the test, which fails the test if
  anything connects to it. On Windows it listens on localhost only, which Linux jobs reach as
  `host.docker.internal`, so Windows Firewall doesn't ask about it. For Linux, runshed opens a second port and
  allows `localhost` on it in the test's sandbox only, which sbx's proxy would connect to the host: the sandbox's deny
  rule must still refuse it, and nothing may get through to that port. On a Mac whose firewall is on, macOS may ask
  whether Python may accept incoming connections: allow it, or the check proves less.
- **Windows jobs:** the sandbox first notes which of the host's usual Windows ports (135, 139, 445, 3389, 5985)
  answer, before its network rules are set, then checks a job can't reach them. If none answered, it says so.

For the public address, `runshed test` tries the usual ports of a router's admin page and of port forwards (22,
80, 443, 445, 3389, 5000, 5001, 8080, 8123, 8443 and 32400) on it from the host, then checks that no VM reaches those
that answered. If none answered (your router has no NAT loopback, or nothing listens there), it says so.

For Linux jobs, it does the same with the computer's default gateway: the router, or the computer under a VM when
runshed runs in one. It finds the gateway in the route table, tries the same ports and 53, 135, 139 and 5985 on it
from the host, then checks that no Linux VM reaches those that answered. If none answered, it warns that the check
proves nothing.

The probe workflow runs without runshed, so it tries only the usual addresses, where nothing may be listening.
