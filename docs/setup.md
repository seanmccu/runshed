# Setup

How to install it is in the [README](../README.md#getting-started). This page says what `runshed init` and
`runshed setup` do on each system, and covers the less common cases: an organization's repos, a computer without a
browser, a VM, a container, several computers, and updating.

## What `setup` does

`init` runs `setup`, `app`, `start` and `test`; you can run them one at a time instead ([cli.md](cli.md)). `init`
reports a system it can't set up yet (sbx not signed in, say) and serves the others: that system's jobs wait (or go to
GitHub's runners, with the fallback on) until you fix it and run `init` again. `setup` alone stops there. Every download
is checked against its pinned sha256. `setup` only changes what is missing, so you can run it again at any time.

### Windows

Two Windows features have to be on, and turning one on takes a restart:

- **Windows Sandbox** (`Containers-DisposableClientVM`), for Windows jobs.
- **Windows Hypervisor Platform** (`HypervisorPlatform`), which sbx needs for Linux jobs.

The [README](../README.md#on-windows)'s first command turns on both, so there is one restart, before `init`. To serve
Windows jobs only, leave `HypervisorPlatform` out of it, skip sbx, and set `[service] systems = ["windows"]`.

`setup` checks the features of the systems this computer serves, which needs no administrator rights, and turns on
all those that are off with one command: one permission prompt (with `init`) and one restart. Without those rights,
`setup` says what to run.

For Linux jobs, install sbx in a normal terminal. It installs for your user only and adds itself to your `PATH`, so
open a new terminal after it:

```powershell
winget install -h Docker.sbx
```

Then sign in to Docker, through a browser, and set sbx's network policy:

```powershell
sbx login
sbx policy init balanced
```

`winget` installs the newest sbx. runshed is tested with one version, and `setup` warns when yours is
another: that is expected, and it may well work.

`setup` then downloads the jobs' tools: the Actions runner, Git for Windows (with Git Bash), PowerShell 7, uv,
Node.js 22, the NuGet provider and rustup. Each sandbox installs rustup without a toolchain, with the GNU toolchain as
its default: the MSVC one, which GitHub's Windows runners use, needs Visual Studio's linker, which a sandbox hasn't.

If it says Windows Sandbox lacks the `wsb` command, open Windows Sandbox once from the Start menu to update it.
Windows Sandbox runs one sandbox at a time, so Windows jobs run one after another, and you can't open it yourself
while one runs: `runshed stop` first.

### Linux jobs

Builds the template each job's sandbox is made from (a minute or two): sbx's shell image, with Docker inside, plus
the Actions runner, shellcheck and rustup (without a toolchain, as on GitHub's runners: a job installs the one it
needs). runshed never sets sbx's global network rules: `balanced`, sbx's recommended policy, lets sandboxes reach
GitHub, package registries and AI services and nothing else. Its own rules apply to its jobs' sandboxes only
([isolation.md](isolation.md#linux-jobs)). How to install sbx: on [Windows](#windows), on
[Ubuntu](#a-linux-computer), on a [Mac](#arm64-linux-jobs-on-a-mac).

sbx needs a Docker account. It keeps its sign-in fresh while it's used, but Docker can still end it. Linux jobs then
stop on this computer: they wait, or go to GitHub's runners with `fallback = true`, until you run `sbx login`
again. `runshed status` and the service's log say "sbx isn't signed in to Docker". Other systems' jobs go on.

### A Linux computer

First checks the CPU is x64 and `/dev/kvm` is there, then adds you to the `kvm` group (sbx needs it) and turns on
lingering (so the service, a systemd user service, runs from boot without anyone signed in): `init` runs the two
`sudo` commands, and `setup` alone prints them. A new group takes a reboot to reach your sessions, so `init` asks for
one and picks up after it. runshed is tested on Ubuntu 24.04 in WSL 2 and in a Hyper-V VM ([In a VM](#in-a-vm)); a
separate Linux computer isn't tested yet. To install sbx on Ubuntu:

```sh
curl -fsSL https://get.docker.com | sudo REPO_ONLY=1 sh
sudo apt install docker-sbx
sbx login
sbx policy init balanced
```

`sbx login` signs in through a browser. On a headless machine, you can sign in with a Docker
[personal access token](https://docs.docker.com/security/access-tokens/) instead, read without showing it or keeping
it in your shell's history. Make the token in Docker's account settings, under Personal access tokens. Then run
`read -rs DOCKER_PAT` alone: it waits on an empty line without showing what you type, so paste the token there and
press Enter. Then:

```sh
echo "$DOCKER_PAT" | sbx login --username <your Docker username> --password-stdin
unset DOCKER_PAT
```

### macOS

Downloads Tart (the VMs) and softnet (their network filter), and builds the base VM from Cirrus Labs' macOS 26 image
(a 27 GB download), adding the Actions runner, public DNS, and SSH and screen sharing off. Each job's VM is a clone of
it, which takes no space until the job writes. softnet must be owned by root with the setuid bit to filter: `init`
runs the two `sudo` commands, and `setup` alone prints them. macOS may say "Background Items Added" after `start`:
that's the LaunchAgent. Tart and softnet are under the Functional Source License (FSL-1.1-ALv2): any use but a
competing product, and Apache 2.0 two years after each release.

### A macOS image with Xcode

The default image has no Xcode, so jobs that build for iPhone or iPad need another one. Cirrus Labs publishes
[macos-tahoe-xcode](https://github.com/cirruslabs/macos-image-templates/pkgs/container/macos-tahoe-xcode), tagged by
Xcode version. It's big: Xcode 27.2's is 71 GB to download and about 85 GB on disk, so have about 120 GB free. `setup`
checks the free space only for the default image. For another, it says how much is free and goes on.

1. **Find the image's digest.** This prints it for the tag `27.2`:

   ```sh
   IMAGE=cirruslabs/macos-tahoe-xcode TAG=27.2
   TOKEN=$(curl -s "https://ghcr.io/token?scope=repository:$IMAGE:pull" | plutil -extract token raw -)
   curl -sI -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.oci.image.manifest.v1+json" \
     "https://ghcr.io/v2/$IMAGE/manifests/$TAG" | grep -i docker-content-digest
   ```
2. **Set it** in `~/.runshed/config.toml`:

   ```toml
   [macos]
   image = "ghcr.io/cirruslabs/macos-tahoe-xcode@sha256:<the digest>"
   ```
3. **Run `runshed setup`,** which downloads the image, builds a new base VM and then removes the old one, **then
   `runshed restart` and `runshed test`.**

- **Any Tart image works** whose guest agent runs as the user `admin` with passwordless `sudo`, as in Cirrus Labs'.
  `setup` checks that. Choose a publisher you trust: each job, with its `GITHUB_TOKEN`, runs inside the image
  ([isolation.md](isolation.md#macos-jobs)).
- **You update it yourself:** a new version of runshed changes only the default image. For a newer Xcode, set the new
  digest and do step 3 again. To go back to the default, take the line out and do the same.
- **Set the same image on every Mac that serves the same repos.** They share the label `runshed-macos`, so a job may
  land on any of them.
- **Wait a minute before tests in a simulator.** macOS is busy with its own startup for about the first minute after a
  VM starts, and a simulator test begun then often fails. Builds aren't affected. Put a step before the test:

  ```yaml
  - run: xcodebuild build ...
  - run: sleep 60   # macOS is still busy after the VM's start
  - run: xcodebuild test ...
  ```

  Keep `[macos] memory_mb` at its default of 8192 if the Mac has room: with 4096, a small test took four minutes
  instead of 45 seconds.

### Arm64 Linux jobs on a Mac

A Mac with Apple silicon can also serve arm64 Linux jobs, in sbx. They are a system of their own, `linux-arm64`, and a
Mac serves them only when you turn them on. **Programs and images for x64 don't run there:** they fail with "exec format
error". So a job for `runshed-linux` never runs on a Mac ([workflows.md](workflows.md#arm64-linux-jobs)).

1. **Install sbx** with [Homebrew](https://brew.sh), sign in to Docker (it needs an account), and set sbx's network
   policy:

   ```sh
   brew trust docker/tap
   brew install docker/tap/sbx
   sbx login
   sbx policy init balanced
   ```
2. **Turn them on,** in `~/.runshed/config.toml`, with sizes that fit the Mac's memory (below):

   ```toml
   [service]
   systems = ["macos", "linux-arm64"]
   ```
3. **Run `runshed setup`,** which builds the arm64 template, **then `runshed restart` and `runshed test`.** On a new
   Mac, run `runshed init` instead.

Run `restart` from a terminal where `sbx version` works: it gives the service that terminal's `PATH`, which is how the
service finds sbx. If sbx is missing or signed out, macOS jobs run all the same, and `runshed status` says what arm64
Linux jobs wait for. runshed is tested with one version of sbx, and `setup` warns when yours is another.

**Memory:** a macOS VM holds all of its `[macos] memory_mb` while it runs. A sandbox takes what its job needs, up to
`[linux] memory_mb`. runshed doesn't watch the total, so make both fit at their most, with about 4 GB left for the Mac
itself: `[macos] max` × `memory_mb` + `[linux] max` × `memory_mb`. The defaults come to 24 GB (one macOS VM and two
sandboxes of 8 GB each), too much for a Mac with 16 GB or 24 GB. For 16 GB, for example:

```toml
[macos]
memory_mb = 8192

[linux]
max = 1
memory_mb = 4096
```

**After a sleep,** arm64 Linux jobs wait 4 minutes from when the Mac wakes: sbx refuses its sandboxes all traffic at
first. macOS jobs start at once. With the fallback on, new arm64 Linux jobs go to GitHub's runners meanwhile, and one
that was queued more than 5 minutes ago is moved there.

## Repos in an organization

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
   check it there. And where the repo uses the pick job, it says whether the repo's Actions policy lets it call the
   pick workflow: one that allows only its own organization's actions, or only selected ones, needs
   `seanmccu/runshed/.github/workflows/pick.yml@*` allowed.

To stop serving an account's repos on a computer, run `runshed stop` (a job running there fails: check `runshed status`
first), `runshed app --remove <ID>`, then `runshed start` for the other accounts. The ID is on the App's page, and an ID
that isn't stored lists the ones that are. `app --remove` says what is left to do on GitHub, with the fingerprint of the
key to delete there. In a container: `docker compose stop`, `docker compose run --rm runshed runshed app --remove <ID>`,
then `docker compose up -d`.

The service serves each account's repos through that account's App. Each App has its own limit of calls an hour, so
the heartbeat counts against each separately.

## A headless machine

Creating runshed's GitHub App takes a browser, because GitHub asks you to confirm it there. On a headless machine,
such as a Linux server you reach over SSH, use the browser of another computer, in one of two ways. Once the App is
there, runshed needs no browser. It only makes outgoing connections to the internet: nothing has to be able to connect
to the computer, so there is no port to open or forward.

### With an SSH tunnel

`init` creates the App through a page on the computer it runs on, which only that computer can open. A tunnel brings
the page to your browser:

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

### Without a tunnel

Create the App by hand, and give the server a key of it:

1. Open GitHub's form for a new App, with runshed's settings filled in:
   [for your account](https://github.com/settings/apps/new?url=https://github.com/seanmccu/runshed&public=false&webhook_active=false&administration=write&actions=write&actions_variables=write&metadata=read&pull_requests=read),
   or for an organization, as one of its owners, with its name in place of `ORGANIZATION`:

   ```
   https://github.com/organizations/ORGANIZATION/settings/apps/new?url=https://github.com/seanmccu/runshed&public=false&webhook_active=false&administration=write&actions=write&actions_variables=write&metadata=read&pull_requests=read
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

## In a VM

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

## In a container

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
   access token, as on a [Linux computer](#a-linux-computer) (`read -rs DOCKER_PAT`, then `sbx login` and
   `unset DOCKER_PAT`), then run `sbx policy init balanced` and `exit`.
3. **Give it the GitHub App,** made by hand as on a headless machine ([Without a tunnel](#without-a-tunnel)), or
   one you already have. With the key file in this folder:

   ```sh
   docker compose run --rm -T runshed sh -c 'cat > /tmp/app.pem && runshed app --app-id <ID> --key /tmp/app.pem' < <file>.pem
   ```

   It checks the key with GitHub and keeps a copy in the volume. Delete the file.
4. **Start it:** `docker compose up -d`. Each start runs `runshed setup` (it builds the template the first time, a
   minute or two), then `runshed serve`. The container starts again when the computer does.
5. **Check it:** `docker compose exec runshed runshed test`. Then install the App on your repos and point their
   jobs at your machines, as in the [README](../README.md#your-repos).

`docker compose logs -f` shows the service's log, and `docker compose exec runshed runshed status` its state. Runner
names carry the container's host name, `runshed` unless `.env` sets `RUNSHED_HOSTNAME`. A setting goes in the
volume's `config.toml` (`docker compose exec runshed sh -c 'cat >> ~/.runshed/config.toml'`), or in the Compose
file as a `RUNSHED_<TABLE>_<KEY>` variable under `environment:`. To apply a change, run `docker compose restart`, or
`docker compose up -d` after one to the Compose file: `runshed restart` doesn't work in a container. Either way
`runshed setup` runs again first, and a job that runs meanwhile fails.

**Updating:** check out the new release, then `docker compose build` and `docker compose up -d`. The old container
gets three minutes to delete its VMs, and the new one builds a new template if the pins changed.

**Tested** on Ubuntu 24.04 in a Hyper-V VM, with Ubuntu's Docker 29: the steps above, `runshed test --workflow`, and
`docker compose up -d` again after a rebuild, which kept sbx's sign-in and the App.

## Several computers per system

Two computers can serve the same system, say Linux jobs on both the Windows PC and a Linux computer: their VMs add
up, and while one is off the other serves. Run `runshed init --join` on each computer after the first. Each counts
the other's idle runners before starting one, so a job gets one VM; when both see a new job at the same moment it can
get two, and the extra one takes the next job or is deleted after `idle_minutes`.

Give the computers serving a system the same `fallback`, `heartbeat_seconds` and `overflow_after` (or none): each
writes them to the repos it serves, and `runshed test` warns when a repo's differ from this computer's. Runner names carry the computer's host
name and an ID made on its first start (the `id` file in the home folder), so two computers with the same host name,
like WSL and its Windows host, never take each other's runners for their own. Don't copy a home folder from one
computer to another.

## Updating

Stop the service first: its program is in the folder the install replaces. `stop` deletes the VMs, so a job running
in one fails: check `runshed status` first.

```sh
runshed stop
uv tool upgrade runshed
runshed setup      # downloads new tools, and builds a new template or base VM, when the pins changed
runshed start
```

A macOS image of your own stays as it is: [you update it yourself](#a-macos-image-with-xcode).

If an install on Windows already failed with "Access is denied" (the `runshed` command is gone, the service still
runs), stop the service by hand with `New-Item "$HOME\.runshed\stop-requested" -ItemType File`, wait 15 seconds, then
install and start again.

To stop using runshed on a computer for good, first make sure no system waits for it:
[Stopping for good](workflows.md#stopping-for-good).

### From 0.4.0 or older: the fallback is off by default

Since 0.5.0, a system's jobs wait for its computer while that is off, instead of going to GitHub's runners. To keep
them going there, set `fallback = true` under the system's table in your `config.toml` before `runshed start`:

```toml
[linux]
fallback = true
```

A workflow that calls the pick job keeps working either way
([workflows.md](workflows.md#the-fallback-to-githubs-runners)).

Update the computers that serve one system together, or first set `fallback` to the same value in each one's
`config.toml`: each writes its own setting to the repos when its service starts, so an old and a new one would
disagree, and the last to start would win.

### A permission a newer runshed asks for

An App keeps the permissions it was made with. runshed has asked for **Pull requests: Read-only** since the version
that cancels a queued run whose pull request has a merge conflict (`[service] cancel_conflicted_runs`,
[configuration.md](configuration.md#settings)). An App made before then works as before, without that check, and
`runshed test` warns of it. To add the permission:

1. On the App's settings page (your Settings, Developer settings, GitHub Apps; for an organization's App, the
   organization's), under **Permissions & events**, Repository permissions, set **Pull requests** to **Read-only**,
   and save.
2. GitHub then asks the account the App is installed on to accept it: open the App's installation (Settings,
   Applications, Installed GitHub Apps, Configure) and accept the new permission.
3. `runshed restart` on each computer.

`runshed test` then says nothing about the permission. While the installation hasn't accepted it, it warns that the
App has the permission but its installation hasn't accepted it.

What the permission lets the App's key read: [isolation.md](isolation.md#the-github-app). To do without it, set
`cancel_conflicted_runs = false`, which also ends the warning.
