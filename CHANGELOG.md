# Changelog

## Unreleased

- Windows jobs get rustup 1.29.3, as on GitHub's Windows runners, without a toolchain: a Rust job that runs
  `rustup toolchain install` works, where it failed with "rustup: command not found". Its default toolchain is GNU
  (`x86_64-pc-windows-gnu`), which links by itself: the MSVC one needs Visual Studio's linker, which Windows Sandbox
  hasn't. A job that names an MSVC toolchain, or a crate that needs MSVC, doesn't build. Apply with `runshed setup`,
  then `runshed restart`.
- `runshed test --workflow` also runs `examples/runshed-languages.yml`, when the probe repo has a copy: a job per
  language in `[service] languages` that sets it up as on GitHub's runners and builds something with a package from
  its registry. It reports each language's job on each system, and how long its setup took. Started by hand with
  `runner: github`, the workflow runs the same jobs on GitHub's hosted runners, to compare.
- Linux jobs get rustup 1.29.3, as on GitHub's Linux runners: a Rust job that runs `rustup toolchain install` (or
  `rustup show active-toolchain`) works, where it failed with "rustup: command not found". The template has no
  toolchain: a job installs the one it needs from Rust's sites. rustup's own updates are off, so its pin decides.
  Apply with `runshed setup` (it builds a new Linux template), then `runshed restart`.
- Linux jobs can set up .NET, Java and the other languages GitHub's runners can: a new setting, `[service]
  languages` (Python, Node, Go, Java, .NET and Rust by default), allows each listed language's download sites and
  package registry in each Linux job's own sandbox, and in no other. A language runshed doesn't know takes its sites
  from your config.toml (`[languages.<name>] sites`). `runshed config --json` shows both. `runshed test` checks that
  sbx allows them in its sandbox. Apply with `runshed restart`.
- Linux jobs run on sbx's shell image of 2026-12-03 (was 2026-11-29). Apply with `runshed setup` (it builds a new
  Linux template), then `runshed restart`.
- Linux jobs get shellcheck 0.12.0 (was 0.11.0). Apply with `runshed setup` (it builds a new Linux template), then
  `runshed restart`. On a Mac, `runshed setup` also builds a new base VM, since its build script changed.
- When a system's VMs are all in use, the next free one goes to the oldest queued job, whichever repo it's in. Before,
  it went to the first repo in the list with a queued job, so a busy repo could keep the jobs of repos after it
  waiting for as long as it had any. Apply with `runshed restart`.
- Fixed: when GitHub refused to make a runner for a job, the service kept a VM slot that never started, and gave the
  next job to it. That job never ran, and the slot held one of the system's VMs until the service restarted: with
  Windows' one VM, no Windows job ran there until then. Apply with `runshed restart`.
- Linux jobs can't reach a private address or this computer's public address even through a name sbx allows: sbx's
  proxy connects an allowed name to wherever it resolves, the host's own localhost included. Each job's sandbox now
  gets a deny rule for those addresses, scoped to it, and `runshed test` checks it. Linux jobs now need the public
  address, as Windows and macOS jobs do: none starts while it can't be looked up. Apply with `runshed restart`.

- Windows jobs run git faster: each sandbox unpacks Git for Windows onto its own disk, in `C:\Program Files\Git` as on
  GitHub's Windows runners, instead of running it from the read-only folder on the host. A job runs many git commands
  (`actions/checkout` and its cleanup alone over 40). Apply with `runshed setup`, then `runshed restart`.
- Windows jobs get Git for Windows 2.56.1.windows.2 (was 2.56.1.windows.1) and uv 0.13.12 (was 0.13.10). Apply with
  `runshed setup`, then `runshed restart`.
- Creating the GitHub App is easier on a computer without a browser, such as a server reached over SSH. `runshed init`
  and `runshed app` take `--port PORT`, the port of the page that creates the App, so an SSH tunnel to it can be open
  from the start. Over SSH, or on Linux without a desktop, they print the tunnel's command and open no browser there.
  The README has the steps, and a way without a tunnel.
- `runshed init` and `runshed app` say so when the port is in use. On Windows they no longer share a port with another
  program.
- Fixed: `runshed app --app-id --key` stored a key before checking it with GitHub, so a wrong ID or key stayed stored
  and the next `runshed init` took it for a working App. It now signs in with the key first, and stores it only if that
  works.
- When sbx's Docker sign-in has ended, `runshed status`, `runshed test` and the service's log say so in one line,
  "sbx isn't signed in to Docker: run sbx login", instead of "sbx ls failed" and sbx's own output, and
  `runshed setup` stops with it on Windows too. The README says that Linux jobs need a Docker account, what
  happens when its sign-in ends, and how to sign in with an access token on a headless machine. Apply
  with `runshed restart`.
- `runshed test` also checks that a Linux job can't reach the computer's default gateway: the router, or the computer
  under a VM when runshed runs in one. It tries the gateway's ports that answer from the computer, and warns when none
  do. The Linux checks also try 192.168.0.1, a common router address. Nothing to apply: `runshed test` runs them.
- runshed can run in a Linux VM with nested virtualization, serving Linux jobs: the README's "In a VM" says what the VM
  needs and what was tested (Ubuntu 24.04 in Hyper-V, with nobody signed in).
- runshed can run in a container on a Linux computer, serving Linux jobs: `examples/container` has a Dockerfile and a
  Compose file that build it from a clone, with sbx and Ubuntu's packages pinned. The container gets `/dev/kvm` and
  the `kvm` group, and nothing else. The README's "In a container" has the steps.
- `runshed config --json` shows `[linux.sbx] deb_sha256`, the sha256 of the sbx package the example container
  installs, and `runshed pin` updates it with sbx's version.
- `runshed serve`, the service itself, is now a listed command: it runs in the foreground, as a container's command,
  and writes its log to standard output as well as `logs/serve.log`. On Linux without systemd, as in a container,
  `runshed setup` only checks that it can open `/dev/kvm` (no `kvm` group or lingering to change), `runshed start`
  and `runshed restart` say to run `runshed serve` instead, and `runshed stop` stops a `serve` in the foreground.
  The systemd service and the LaunchAgent drop `serve`'s standard output, so their logs don't double: apply with
  `runshed restart`.
- Fixed: `runshed test --workflow` could fail at once with "HTTP 404" for the probe run it had just started, although
  the run was there and passed: GitHub can take some seconds to show a new run. It now waits up to a minute for it.

## 0.3.1 - 2026-12-14

- Fixed: `runshed test --workflow` could check a probe run that another computer started at the same moment, and
  fail even though its own run passed. It now asks GitHub for the ID of the run it starts and checks only that run.
  When GitHub gives the probe job to another computer's runner, the test now warns that it checked that computer
  instead of reporting a pass for this one.

## 0.3.0 - 2026-12-14

- Several computers can run jobs for the same operating system (Windows, Linux or macOS). Before starting a runner,
  each computer counts the runners already able to take the job, including those started by other computers, so
  capacity adds up and each job receives one runner. Computers serving the same system need the same `fallback` and
  `heartbeat_seconds`; `runshed test` reports a mismatch with a repository's settings.
- Runner names now include a per-computer ID: `runshed-<host>-<id>-<system>-<random>`. The ID is generated on first
  start and stored in the home folder. Runners named with the previous scheme are still cleaned up.
- Fixed: a queued job could receive a second runner while GitHub still listed it as queued after assigning it to a
  runner. This also affected single-computer setups.
- Fixed: when two computers moved the same stranded run, one of them logged an error.

## 0.2.1 - 2026-12-14

- Windows and macOS jobs can't reach this computer's public address any more. A home router with NAT loopback
  (hairpin NAT) sent a connection to it back in, to the router's admin page or to a port forward that may trust a
  client on the home network. runshed looks the address up before each job (`1.1.1.1` and `checkip.amazonaws.com`)
  and blocks it in the VM; no job starts when it can't be found. `runshed test` tries the ports that answer there
  from the host, from each VM, Linux included.

## 0.2.0 - 2026-12-14

- The README says which secrets a served repo may have: environment secrets on an environment only `main` can deploy
  to, used by jobs on GitHub's runners. Repository, organization and Dependabot secrets stay out.
- `runshed test` shows a VM can't reach the host with ports that are sure to answer: one runshed opens on the host
  for the test (Linux and macOS jobs), and the host's ports that answered before the sandbox's network rules (Windows
  jobs). The Linux checks no longer try ports 4000 and 8000, which meant something only on the first machine.
- Each file on PyPI has a provenance attestation, which ties it to this repo and its release workflow.
- Serves repos in an organization, through an App the organization owns: `runshed app --org <organization>` makes
  it. Each account's repos go through its own App, each with its own rate limit. `repo check` says when an
  organization turns off repo-level self-hosted runners, or when a repo's Actions policy doesn't allow the pick
  workflow.
- The service refuses an App installed on an account other than the one that owns it.
- Each App's key is stored in `~/.runshed/github-app/<App ID>/`; the App stored before stays where it is.

## 0.1.0 - 2026-12-14

First release: runs the GitHub Actions jobs of your private repos on your own machines, each in a fresh VM that is
deleted afterwards. Windows jobs run on a Windows 11 Pro PC, Linux jobs on that PC or an x64 Linux computer, and
macOS jobs on a Mac with Apple silicon.
