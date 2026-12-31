# Design and decisions

Why runshed works the way it does. The README and the other pages in docs/ say how to use it, and AGENTS.md the
rules for changing it; this says why, with the choices made and when. Change a decision here, in the same PR as the
code that follows from it.

## The goal

Run the GitHub Actions jobs of private repos on their owner's own machines, so they don't use paid minutes. GitHub
Free includes $12 of Actions compute a month for private repos; past that, a minute costs $0.006 on Linux, $0.010
on Windows and $0.062 on macOS. CI runs a lot: a project that tests on Linux, Windows and macOS on every pull
request and push uses that up fast, and so do repos where coding agents open pull requests that go through CI
several times.

Public repos use GitHub's runners for free, so runshed is for private repos only. A repo that is about to go
public switches back to GitHub's runners first.

## CI runs code from pull requests

CI runs code from pull requests, some of them written by coding agents, which text in an issue or a pull request
can steer. So a self-hosted runner must be at least as isolated as an agent's sandbox, or it undoes it.
Five rules follow (AGENTS.md has them as rules for changing the code):

- **Never directly on a machine.** Not on Windows, macOS, or WSL, where your other services and files
  are. Always in a throwaway VM, with no Docker socket and no
  host folder but read-only tools.
- **One job per VM, and one runner per job.** See the next section.
- **No private networks.** A job reaches the internet, never the host, the home network or the tailnet. Nor the
  home's own public address (decided 2026-12-14): a router with NAT loopback sends a connection to it back in, to
  the router itself or to a port forward that may trust it as a client on the home network. Every VM gets it
  blocked, looked up before each job, and no job runs when it can't be found (Linux's since 2026-12-17, #105).
- **No secrets** but the job's own `GITHUB_TOKEN`. Each runner gets a just-in-time config (`POST
  /repos/{owner}/{repo}/actions/runners/generate-jitconfig`), good for one runner and one job, so no reusable
  registration token is ever in a VM. A repo's other secrets stay off the machine: only environment secrets,
  on an environment only `main` can deploy to, used by jobs on GitHub's runners (decided 2026-12-14, #51; the
  rule is in docs/workflows.md, Secrets). runshed doesn't check this: it would take another App permission, to
  read secret names and environments, for a rule the repo's owner sets once.
- **Never a public repo.** Anyone can open a pull request there and run code on the runner; GitHub [advises
  against it](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions#hardening-for-self-hosted-runners).

## Runners are never reused

Decided 2026-12-12, for every repo. A job on a reused runner can leave something behind for the next one: a process
that reads the next job's checkout and `GITHUB_TOKEN`, or a changed tool, cache or runner, so that a later build of
`main` runs a pull request's code. Any repo can get pull requests from agents or bots, so no repo is safe to reuse a
runner on. And mixing reused and single-use runners makes it
easy to send a job to the wrong one.

What reuse would save is starting a VM and installing tools and dependencies; most of a job's time is its own work.
That speed comes back without reuse:

- **Pre-built images,** built by a trusted script, never by a job: the Linux template, the macOS base VM, and the
  read-only tools folder for Windows Sandbox.
- **A warm VM** (`warm` in the system's table of `config.toml`): the next VM is started before a job is queued, and gets
  its runner config when one is.
- **`actions/cache`** works on self-hosted runners, and GitHub keeps a pull request's caches apart from `main`'s.
- **No package caches from the host** (decided 2026-12-13). Measured on Python jobs: uv, Python and 20
  packages take 2 to 5 seconds of a 48 to 142 second job, and the rest is the tests. Filling a host cache safely is
  the hard part: a job can't write to the host, and installing packages can run their own code, which on the host
  would run outside any VM. A slow tool install is better pinned in the pre-built image or the tools folder (one
  repo's Windows job spends about 23 of its 55 seconds installing two PowerShell modules).

**A VM that can't be deleted** (#228) stays in the service's state file until a delete works: the service tries again
every 10 minutes, and at its next start. Before, it was logged and forgotten, and kept its memory and disk. A VM whose
name is known before it boots (Linux, macOS) is in the file from then on, so one that was booting when the service died
is deleted too. Windows gives a sandbox's ID only once it has started.

- **It gives its place back:** the next job gets a VM all the same. One that never goes would otherwise stop its system
  for good. Where it does block a new VM (Windows Sandbox runs one at a time, and macOS two), that VM fails to boot and
  the system pauses, as after any failed boot.
- **Which failures count:** `sbx rm` and `tart delete` that fail, when the VM is still listed afterwards, or when the
  list can't be read. For Windows only a `wsb stop` that times out: what else it answers for a sandbox that is gone or
  stuck is untested.

## Each machine, and how it isolates a job

Decided 2026-12-11: Windows and Linux jobs on a Windows 11 Pro PC, macOS jobs on a Mac.
Decided 2026-12-14 (#35): a Linux computer (x64, with KVM) may serve Linux jobs too, in sbx as on Windows. Several
computers may serve one system (#44, "Several computers serving one system" below). On Linux the service is a systemd user service with
lingering, so it runs from boot without anyone signed in (unlike Windows Sandbox and Tart, sbx needs no sign-in
session). The computer is taken to be always on: runshed doesn't watch for sleep there.
Decided 2026-12-17 (#93): that Linux computer may be a VM with nested virtualization, where sbx starts each job's
microVM as on a computer. Only for Linux jobs: Windows Sandbox in a Windows VM is #97, and Apple's Virtualization
framework has no nested virtualization for macOS guests. `runshed test` also tries the computer's default gateway,
which in a VM on a NAT network is the computer under it, and warns when none of its ports answer, since sbx accepts
every connection and then drops it.
Decided 2026-12-18 (#94): that Linux computer may also be a container. There sbx needs only `/dev/kvm` and the
computer's `kvm` group, with Docker's default seccomp and AppArmor, no added capabilities and a normal user; runshed
supports no container that needs `--privileged`, since a job that broke out of its microVM could then get root on
the computer. A container has no systemd, which runshed tells by systemd's own check (`/run/systemd/system`): there
it has no service, and `runshed serve` runs in the foreground as the container's command, logging to standard output.
The example container (`examples/container`) is built from the user's clone, so its runshed and pins are that
release's: no image is published yet. Its sbx is the version the defaults pin, from its Ubuntu package, checked
against a sha256 the defaults also pin (`runshed pin` keeps the two in step); its Ubuntu packages come from Ubuntu's
snapshot of the base image's date, so a build is reproducible. Each start runs `runshed setup` before `serve`, so a
rebuilt image builds its template without a step of the user's.
Decided 2026-12-29 (#216): a Mac with Apple silicon may serve arm64 Linux jobs too, in sbx, for someone whose only spare
computer is a Mac ([Arm64 Linux on a Mac](#arm64-linux-on-a-mac) below).
Each machine serves the systems its platform can, but arm64 Linux only when `[service] systems` names it (the setting
overrides the rest too), and a job picks its system by its labels, `[self-hosted, runshed-<system>]`.

| System | Isolated by | Network | The job's user |
|---|---|---|---|
| Windows | Windows Sandbox: a throwaway VM, gone when it stops | The internet; private addresses and the public address blocked by the sandbox's firewall | a standard user |
| Linux | Docker Sandboxes (sbx): a microVM per job, from a template | What sbx's global policy allows, and the sites of the languages jobs set up, enforced by its proxy outside the VM | `sudo` |
| arm64 Linux | sbx, as for Linux, on a Mac | As for Linux | `sudo` |
| macOS | Tart: a clone of a base VM per job, deleted afterwards | The internet; private addresses and the public address blocked by softnet, on the Mac | `admin`, with `sudo` |

### Windows

- **One sandbox at a time:** Windows Sandbox runs one per computer, so Windows jobs run one after another.
- **A standard user** (decided 2026-12-12): the sandbox's own user is an administrator, who could remove the
  firewall rules that block private addresses. The bootstrap script sets the rules as SYSTEM, then runs the runner
  as a standard user, who can't. None of the Windows jobs it was built with needed an administrator.
- **No allowlist:** Windows Sandbox's network is on or off. Accepted on 2026-12-12: Windows jobs reach the whole
  internet, minus private addresses. The stronger choice, a Hyper-V VM behind its own switch, needs its own Windows
  license.
- **Git on the sandbox's own disk** (decided 2026-12-15): from the mapped tools folder a git command took 135 ms and a
  `git submodule foreach` 3.7 seconds, against 50 ms and 1.3 seconds from the sandbox's disk, and `actions/checkout`
  with its cleanup runs over 40 git commands, nine of them that one. `setup` keeps git as one tar, and the bootstrap
  unpacks it while it sets the rest up, which takes about 4 seconds more. Neither the job's priority nor Defender
  (off in Windows Sandbox) was the cause.
- **A scheduled task at sign-in** runs the service, because `wsb` needs a signed-in session.
- **The public address** (decided 2026-12-14): blocking private ranges by address left the home's public address
  open, which NAT loopback leads home. runshed looks it up on the host just before each job (two services; every
  address either gives is blocked, so a wrong answer only blocks one more) and passes it to the bootstrap, which
  blocks it with the private ranges. No answer, no job. An ISP that changes the address during a job leaves the new
  one open until the next job; leases rarely change that fast.

### Linux: sbx, not WSL

Every WSL distro runs in the same VM and kernel as everything else in WSL, and by default sees `C:\` and can run
Windows programs. A separate distro with `automount` and `interop` off, and the runner in a container, helps, but
still shares that kernel. sbx gives each job a microVM with its own kernel and a network policy
enforced outside it, as agent sandboxes in sbx have, and doesn't touch WSL.

- **The template:** `setup` builds it once per set of pins, from sbx's shell image (with Docker inside, so jobs can
  use `docker` and `docker compose` without the host's Docker). A job's sandbox starts from it in about 5 seconds.
- **sbx's global policy:** the plan was a kit of runshed's own, with rules scoped to its sandboxes. As built, Linux
  jobs get sbx's global policy (GitHub, package and container registries), because runshed must never add a rule
  that reaches every sandbox, an agent's included. Since the policy is enforced outside the VM, the job keeps
  `sudo`, as on GitHub's runners. The cost: a global allow added for an agent reaches CI jobs too.
- **Languages' sites, by allow rule** (decided 2026-12-17, #23): a job written for GitHub's runners downloads its
  toolchain during the job (`setup-dotnet`, `setup-java`), and sbx's `balanced` policy blocks some of those sites
  (.NET's, NuGet, Adoptium's API). Each job's sandbox gets an allow rule, scoped to it, for the sites of the
  languages in `[service] languages`, including each one's package registry. Building the languages into the
  template instead would mean about 15 more pins and 2 to 3 GB more per image; #23 measures whether the downloads
  are fast enough. A rule for every sandbox stays out: it would reach any agent's sandbox on the computer. This
  loosens what Linux jobs reach by those sites only, and the deny rule below still keeps private addresses out.
- **Private addresses, by deny rule** (checked 2026-12-17, #105): sbx's proxy connects an allowed name to wherever
  it resolves. A name that led to 127.0.0.1 or the host's LAN address reached a web server on the host. So each
  job's sandbox gets a deny rule scoped to it, for the private ranges and the host's public address (looked up
  before each job, as for Windows and macOS): a sandbox's deny wins over any allow, Docker inside the sandbox still
  works, and sbx deletes the rule with the sandbox. Not IPv4-mapped addresses (`::ffff:0:0/96`): with them sbx
  refuses every connection. When an allowed name leads to a denied address, the proxy still opens the connection,
  then refuses it with a 403 and sends nothing: a job can learn that the port is open, nothing more. Without an
  allow for the name, it opens none. `runshed test` allows `localhost` on a second port of its own in its sandbox,
  which the proxy would connect to the host, and checks that the deny refuses it and nothing gets through; its
  first port stays strict about any connection.
- **Secrets:** a secret sbx sets for every sandbox would reach jobs, so no Linux job runs while one exists.
- **Attached:** sbx stops a sandbox once nothing is attached to it, so the runner runs attached (`sbx exec`) for
  the whole job. Deleting the sandbox should end that `sbx exec`, but sbx doesn't always (0.55.0, seen
  2026-12-21): it then runs until the job's timeout, with the runner still registered. So runshed ends it itself
  once `sbx rm -f` has returned or timed out. And when `stop` stops waiting for a VM's thread, it removes that VM's
  runner itself: the thread ends with the service.
- **The Docker sign-in** (checked 2026-12-17, #84): sbx keeps it fresh by itself while it's used, renewing a
  15-minute access token every 10 minutes with a refresh token that changes each time. When Docker refuses a renewal,
  sbx drops the sign-in and every command fails at once with "not signed in to Docker", so the `sbx ls` before each
  pass stops Linux jobs without a check of its own. runshed keeps no Docker token and never signs in itself: the
  sign-in stays between the user and sbx.

### Arm64 Linux on a Mac

- **arm64 only:** sbx runs no x64 programs or images on a Mac, and Docker has no plans to add that
  (docker/sbx-releases#510, #603). Macs with an Intel CPU, and arm64 Linux computers, stay out.
- **A system of its own,** `linux-arm64`, with its own label and repo variables: no job that expects x64 lands on a Mac,
  and its heartbeat and fallback never mix with an x64 computer's.
- **Only when `[service] systems` names it:** sbx has to be installed and signed in to Docker first, and sandboxes take
  memory that macOS VMs need. So an update changes nothing on a Mac that serves macOS jobs.
- **The same code and template script** as on the other computers, with the arm64 builds of the pinned tools. What
  keeps a job in is sbx's policy and each sandbox's deny rule, as there.
- **A wait after a sleep:** for about 2.5 minutes after a Mac wakes, sbx refuses its sandboxes all traffic
  (docker/sbx-releases#1030), and a job started then would fail. So for 4 minutes after the wake notice, the service
  starts no arm64 Linux sandbox and leaves that system's heartbeat off. macOS jobs don't wait. A fixed time, as sbx
  doesn't say when it's over.
- **The service's PATH:** launchd gives an agent a PATH without Homebrew's folder, where sbx is. So `start` writes the
  PATH it runs with into the LaunchAgent, as into the systemd unit on Linux. Tart runs by its full path either way.
- **Memory** is the user's to divide between `[macos]` and `[linux]`: sharing it out automatically would need the
  service to refuse one system's jobs because of the other's.

### macOS: Tart and softnet

- **Tart** clones the base VM (copy on write, so instantly and without using space until the job writes), runs it
  without a screen, and deletes it afterwards. Apple allows two macOS VMs at once on a Mac; the default runs one
  (`[macos] max = 1`).
- **softnet** carries the VM's network and drops private addresses, the Mac, the tailnet and link-local included.
  It filters by address only, with no list of allowed sites (checked 2026-12-12), so macOS jobs, like Windows jobs,
  reach the whole internet. It filters IPv4 only; the VMs get no IPv6 beyond their link, and the probe checks that.
  Its list is set when a VM starts, so the Mac's public address is looked up then (as on Windows) and again when the
  job comes: a warm VM started under an address that changed is replaced.
  It needs to be owned by root with the setuid bit, which the user sets with `sudo` (`runshed init` runs it).
- **`admin` with `sudo`** (decided 2026-12-12: match GitHub): jobs run as the image's admin user,
  as on GitHub's macOS runners, so jobs that install with `sudo` or Homebrew work as they do there. It gives nothing
  outside the VM: what keeps a job in is softnet and Tart, on the Mac.
- **The way in** is Tart's guest agent (`tart exec`), so the base VM has SSH and screen sharing off.
- **The image is the user's to change** (decided 2026-12-29, #215): the default has no Xcode, and installing it in each
  job isn't practical, so without this a Mac couldn't build for iPhone. The default stays without it: it is 27 GB to
  download, against 71 GB with Xcode. The isolation doesn't depend on the image, as what keeps a job in is outside the
  VM.
  - **`setup` checks the space only for the default image,** and says how much is free for another. The registry gives
    an image's size as a whole disk, 140 GB for one that takes about 85, and other publishers may not give it. A check
    on that number would refuse Macs with room enough.
  - **Several Macs need the same image,** since they share a label. A label for each image would be a system of its own,
    with its own repo variables, for a case the docs can cover.
- **A LaunchAgent** runs the service, in the sign-in session that Tart's VMs need.
- **Licenses** (checked 2026-12-12): Tart and softnet are under the Functional Source License (FSL-1.1-ALv2), which
  allows any use but a competing product; running your own CI is allowed. Each release becomes Apache 2.0 two
  years on.

## Falling back to GitHub's runners

Decided 2026-12-12: when a machine is off, asleep or broken, its jobs run on GitHub's runners instead of waiting. A
job can't be moved once it's queued, so where it runs is chosen before it's queued. From 2026-12-21 (#132) this is a
setting, off by default ([below](#off-by-default)); the rest of this section is how it works when it's on.

- **The heartbeat:** while the service runs, it writes the time into a variable in each repo it serves, every
  minute: `RUNSHED_WINDOWS_SEEN`, `RUNSHED_LINUX_SEEN`, `RUNSHED_LINUX_ARM64_SEEN` and `RUNSHED_MACOS_SEEN`. A personal
  account has no account-wide variables, so it's one per repo. While VMs keep failing, the service backs off and the
  heartbeat stops, as it does for a system that can't run jobs.
- **The pick job:** each workflow starts with a small job on GitHub's cheapest runner, `ubuntu-slim`
  (`.github/workflows/pick.yml`, a reusable workflow other private repos call). It reads the heartbeats: under 3
  minutes old, a job goes to `[self-hosted, runshed-<system>]`; older or missing, to GitHub's runner. It costs
  about one `ubuntu-slim` minute ($0.002) a workflow run, and 10 to 20 seconds before the real jobs are queued.
- **Why not simpler:** a flag the service clears on a clean stop is free, but it stays set after a crash, a power
  cut or a sleep, and jobs then wait.
- **A Mac going to sleep** (ci-runners 0.3.0) sets its heartbeat to 0 first, from macOS's sleep notice, so new jobs go
  to GitHub's runners at once. While a job runs, it keeps the Mac from idling to sleep; a closed lid still sleeps it.
- **While the Mac sleeps, the service leaves jobs alone** (2026-12-22, #134). A sleeping Mac wakes for some seconds
  now and then (a dark wake), and macOS doesn't tell programs. The service runs in those seconds: in the live test it
  counted the time asleep as a job's wait and cancelled the job. It would also have started a VM just before the Mac
  slept again. So from macOS's sleep notice to its wake notice, a pass starts no VM and cancels no run. A Mac that was
  told to sleep but keeps running with its display off, because a program asks it to, takes no jobs either until
  it's awake: its heartbeat is off too. A pass under way at the sleep notice (#228) ends before its next repo, heartbeat,
  runner or VM. The notice waits for at most the one heartbeat being written, since macOS waits only 30 seconds.
- **A job already queued** for a machine that then went quiet would wait up to 24 hours, when GitHub fails it. From
  ci-runners 0.3.0, any machine's service moves such a job: after 5 minutes, it cancels the job's run and re-runs all of
  it, and the pick job sends it to GitHub's runner. All of it, because "re-run failed jobs" would reuse the pick job's
  old answer. It can be the same machine's own service, when only that system can't run jobs there. With no service
  running, the job waits. A computer's service moves a run once (#228): when the new attempt waits for a quiet machine
  too, a job most likely has runshed's plain label, which no pick job sends elsewhere, and moving it again would start
  the whole run over every few minutes. It's left to wait, and the log says why. The service forgets a moved run 10
  minutes after it has finished, not at once, so two computers that cancel it at the same time don't move it in turns.
- **A fallback is said on the PR** (ci-runners 0.5.0), since it costs paid minutes and was only in the pick job's
  log. The pick job says it, not the service: a fallback usually means the service is off. One comment per PR,
  found again by a hidden marker and edited on later runs, including when the jobs are back. It covers only the
  systems the repo has a heartbeat variable for, so a Linux-only repo isn't told about macOS. A push without a PR
  gets the job summary instead. The caller gives its pick job `pull-requests: write`: a called workflow can't ask
  for more than its caller grants without failing to start, so a repo that grants nothing gets no comment and keeps
  working. The write token is safe there because the pick job runs only runshed's script, never the PR's code.
  The comment is tested with a fake `gh` (`tests/test_pick.py`), not on this repo's own PRs: CI's call to the
  pick job gets no write token, since a comment there would read as news about runners this repo doesn't use.
- **The heartbeat's pace** (runshed#22): `[service] heartbeat_seconds`, 60 by default. Every heartbeat is a write the
  App's rate limit counts (polling isn't: it's cached with ETags, and GitHub doesn't count a 304), so the pace sets how
  many repos fit: at 60 seconds, about 40 with two systems, or 25 with three. The stale limit (3 heartbeats) and the
  rescue's wait (5) follow from it instead of being settings of their own, so they can't disagree. Each machine writes
  its stale limit to the repos it serves as `RUNSHED_<SYSTEM>_STALE_SECONDS`, per system like the fallback, and only
  when it isn't the default; the pick job reads it there, and takes 180 seconds for a repo without one. A machine moving
  a stranded job uses the stale limit of the job's system from the repo, since the other machine may beat at another
  pace. The default stays 60: at a few repos it takes a small share of the limit, and it notices a crash within 3
  minutes. `runshed test` warns past half the limit.
  When the clock is set back (#228), the service moves its stored times back with it and sends a heartbeat in that pass,
  since the last one lies in the future.
- **Turning the fallback off** (runshed#21): `[<system>] fallback = false` makes a system's jobs wait for its machine
  instead, for someone who would rather wait than pay, or whose jobs only work on their own machines. It was a setting
  with the default on, until #132 turned it off. The service writes the setting to each repo it serves as
  `RUNSHED_<SYSTEM>_FALLBACK` (only when it's off; the variable is deleted otherwise), once per repo while it runs, so
  the pick job reads it through the same `toJSON(vars)` and callers' workflows don't change. Per system, because each
  `config.toml` belongs to one machine, so machines serving different systems don't overwrite each other's setting;
  machines serving the same system need the same one. The pick job applies it only to a system the repo has a heartbeat
  for: one no machine has served still goes to GitHub, or its jobs would wait forever. The rescue above skips a system
  whose variable is false, since a re-run would only wait again. A repo that leaves the served list gets the variable
  deleted along with its heartbeat set to 0, so it never waits for a machine that no longer serves it. The PR comment
  says the jobs are waiting, and when they're back.

### Off by default

Decided 2026-12-21 (#132): `[<system>] fallback` is `false` by default. runshed exists so that CI doesn't need
GitHub's paid runners, yet with the fallback on every workflow run starts with the pick job on GitHub's `ubuntu-slim`
runner, and every job of a machine that's off runs on GitHub's runners: a served repo never stopped paying. With the
fallback off, a job's `runs-on` is plainly `[self-hosted, runshed-<system>]`, with no pick job, and the repo uses no
Actions minutes. A job then waits while every machine serving its system is off (GitHub cancels it after 24 hours),
and nothing on the PR says so: a check that sits queued is the sign. A machine that is on can cancel the run of a job
that has waited too long ([below](#a-job-that-waited-too-long)).

- **`repo add` and `repo check` follow each system's setting:** a plain `runs-on` where the fallback is off, the pick
  job where it's on. `repo add` prints a plain `runs-on` only for a system the computer it runs on serves, since a
  job for a system no computer serves would wait until GitHub cancels it; the pick job would have sent it to GitHub.
  The pick workflow's own checks (the Actions policy, pick access) run only where the workflows call it or would.
- **The heartbeat stays on** with the fallback off. It costs API calls, not Actions minutes. A repo that still calls
  the pick job reads it: with the fallback variable `false`, the pick job sends the jobs to runshed's runner either
  way, and the heartbeat lets it tell a machine that's on from one that's off, so it doesn't report every run as
  waiting. Dropping it would have meant changing `pick.yml`, which callers get only when they move their pin.
- **Stranded jobs aren't moved** with the fallback off: the rescue already skipped a system whose variable is
  `false`, since a re-run would wait for the same machine.
- **Upgrading:** each machine writes its setting to the repos it serves, so a machine on a release from before this
  (on by default) and one after (off) that serve the same system overwrite each other, and `runshed test` warns.
  Machines serving one system are upgraded together, or have `fallback` set in their `config.toml` first.
- **Not done:** a fallback that survives a crash without the pick job, where runshed would write each system's
  `runs-on` to a repo variable ahead of time and another machine would flip it when the heartbeat goes stale. Left
  for later.

### Overflow: a computer that is too far behind

Decided 2026-12-21 (#52). By itself, a fresh heartbeat sends every job of its system to the computer, however many
already wait there. With a system's fallback on and `[<system>] overflow_after` set, the pick job also sends the
system's jobs to GitHub's runners while more than that many wait for a free VM on the computer.

- **Opt-in twice.** The fallback must be on: someone who doesn't want jobs on GitHub's runners while their machine is
  off doesn't want them there while it's behind either, and with the fallback off there is no pick job to decide
  anything. And the setting has no default, so an upgrade changes nothing and costs nothing. A default was weighed
  and dropped: as many as the system's VMs, twice and four times that. Any default spends paid minutes for people who
  never asked for overflow, and the low ones already do on an ordinary burst, since one push whose workflow has
  several jobs for a system would send the next push to GitHub's runners. The docs suggest about four times the
  system's VMs instead, so that a job waits about four jobs' lengths before paid minutes start.
- **What's counted:** the system's queued jobs this computer has no free VM for, across the repos it serves: what a
  pass leaves once every VM the system may run has a job (`Fleet._hand_out`). Not a job that runs, one a VM is
  starting for, or one another computer's runner covers. Nor the jobs of a repo GitHub refused a runner for, which
  wait on that and not on a VM. Each system has its own number and its own limit, since they differ in size and a
  macOS minute costs far more than a Linux one.
- **A variable of its own, not the heartbeat.** Callers pin `pick.yml` to a commit, and the pick job at any released
  commit reads `RUNSHED_<SYSTEM>_SEEN` as a plain number of seconds: anything else is "the local runner's heartbeat
  isn't a time", which sends the jobs to GitHub's runners. A changed heartbeat would break every caller that hasn't
  moved its pin. So the count is `RUNSHED_<SYSTEM>_WAITING`, written beside each heartbeat: one more write per repo
  and system each heartbeat, which `runshed test`'s count of the heartbeat's calls includes. An old pick job ignores
  it, so a caller gets overflow once it moves its pin.
- **The limit goes to the repo too,** as `RUNSHED_<SYSTEM>_OVERFLOW_AFTER`, since the pick job can't read a
  computer's settings: once per repo, with the fallback and the stale limit. Both variables are there only for a
  system whose fallback is on and whose `overflow_after` is set. Otherwise the service deletes them, as it deletes
  the fallback's variable, also from a repo it no longer serves.
- **The pick job** sends a system's jobs to GitHub's runners when the heartbeat is fresh, the fallback isn't off, and
  the count is a number above the limit. Either variable missing, or not a number: no overflow. It says so where it
  says any fallback: its log, the run's summary and the pull request's comment.
- **As old as the heartbeat, and a pass more.** The heartbeat is written before a pass looks at the jobs, so it
  carries the count of the pass before, and the first one after a start says 0. A burst is seen within
  `heartbeat_seconds` plus `poll_seconds`, and so is its end. That is fine for a limit of several jobs' lengths, and
  it keeps the count to one write a heartbeat.
- **Written before its heartbeat.** After a stop, a sleep or a crash, the repo keeps the last count. Nothing clears
  it: a heartbeat that is 0 or stale already sends the jobs to GitHub's runners, with the fallback on. At each beat
  the count is written first, so a fresh heartbeat never stands beside a count from before the stop; when the count
  can't be written, neither is that heartbeat.
- **Jobs already queued stay.** A job can't be moved once it's queued, so overflow decides only for runs that start
  while the computer is behind. It ends by itself: once no more than `overflow_after` jobs wait, the next heartbeat
  says so.
- **Several computers** serving one system each write their own count, and the last write wins, as for the heartbeat.
  Both count from GitHub's lists, and a job another computer's runner covers isn't counted, so their numbers agree
  within a tick or two. They need the same `overflow_after`, or none: `runshed test` warns when the repo's differs.
- **With the fallback off** nothing decides where a job goes before it's queued, so there is no overflow: its jobs
  wait for the computer however long the queue is. A long wait there is #138's to limit.

## Runs cancelled for good

Decided 2026-12-21 (#138, #140). The stranded rescue cancels a run only to re-run it. The service can also cancel a
queued run for good, before it starts a VM for it (`Canceller.drop` in `_cancel.py`):

- **Before any VM.** In each pass over a repo, the checks that cancel runs come first, and the jobs of a run they
  cancel are taken out of what the rest of the pass sees. So no runner is started for a run cancelled in the same
  pass, and the stranded rescue never moves one.
- **Once.** GitHub lists a run's jobs as queued for some seconds while it cancels. The service remembers the run
  until GitHub says it has finished or shows a new attempt of it, or for 10 minutes, and meanwhile neither cancels it
  nor logs it again. It never re-runs it: whoever wants the run again re-runs it on GitHub, or pushes.
- **Never a run the stranded rescue is moving.** That one is about to run again on GitHub's runners.
- **Two computers** may cancel the same run. GitHub answers the second with "already cancelled", which is fine.
- **The whole run.** GitHub has no call that cancels one job, so a run's other jobs stop with it, as in the rescue.

### A job that waited too long

Decided 2026-12-21 (#138). With the fallback off, a job waits for its computer, and GitHub cancels it only after 24
hours: `timeout-minutes` counts the time a job runs, not the time it waits, and GitHub has no setting for a shorter
wait. `[service] queue_timeout_minutes` has the service cancel the run of a job that has waited longer for a runner.

- **Each computer's own setting, enforced only for the systems it serves.** Nothing is written to the repos. A PC
  serving Windows and Linux leaves a macOS job alone while the Mac is off. Computers serving one system should have
  the same value: where they differ, the shorter limit wins, since whichever sees the job past its limit first
  cancels it.
- **Any job past the limit counts, whatever it waits for:** behind a busy computer, or on one that can't run jobs.
  Whoever waits on CI doesn't care which, "busy" and "broken" blur at the edges, and the time a job has waited is a
  plain fact from GitHub. In a long backlog this cancels jobs as they reach the front, since the oldest job gets the
  next VM: the fix is a limit above the usual wait, or more VMs, and the log line says which.
- **Only for a system whose fallback is off.** With it on, the jobs of a computer that's off are moved by the
  stranded rescue: cancelling there would undo what the user pays for, and one run could be both moved and
  cancelled. A computer reads the fallback from its own settings.
- **A computer coming back runs what's queued.** A job's wait counts from when it was queued, or from when this
  service started serving or the Mac woke, whichever is later. Cancelling a night's checks the moment one computer
  is turned on would be worse than waiting. It follows that the setting never shortens the wait for a computer that
  is off, and the docs say so plainly.
- **1440 minutes by default, GitHub's own 24 hours,** in a range of 1 to 1440 with no special value. `0` could read
  as "at once" as easily as "never". At 1440 the default changes nothing: GitHub cancels the job then anyway, and
  cancelling a run that is already cancelled is fine. A lower default was rejected: one slow Windows job can hold the
  next for `job_timeout_minutes` (120), so 60 would cancel healthy runs behind it.
- **The reason is in the service log only:** which job, how long it waited, and why (all VMs busy, or the system
  can't run jobs here). `runshed status` doesn't list cancelled runs, which would change the public interface for a
  list lost on restart. There is no note on the PR: the App would need Pull requests: write, and a repo with the
  fallback off has no pick job to write one.

### Runs a newer push or a merge conflict made pointless

Decided 2026-12-21 (#140). When several agents work on one repo, each pushes to its pull request often, and each
merge into the default branch can leave the others with a conflict. Every push queues a run, and the oldest queued
job gets the next VM ([Which job gets a free VM](#which-job-gets-a-free-vm)), so the runs most likely to be pointless
ran first. A workflow's own `concurrency` can cancel its older runs, but each workflow of each served repo has to
add it, and it does nothing about conflicts. So the service cancels two kinds of queued run
(`Canceller.cancel_pointless`), each with a `[service]` switch that is on by default:

- **Obsolete** (`cancel_obsolete_runs`): a newer run of the same workflow, for the same event and branch, is queued
  or in progress. It reads only fields of the runs list the service already fetches, so it costs no call. Only
  `pull_request` runs, and `push` runs on any branch but the default one, where each commit keeps its own result;
  never `schedule` or `workflow_dispatch`. The default branch comes from the list of installed repos, read every 5
  minutes: while it isn't known, no push is cancelled.
- **Conflicted** (`cancel_conflicted_runs`): the run's pull request has `mergeable_state` `dirty`. GitHub reports a
  conflict on the pull request, not on the run, so this needs Pull requests: Read-only and one read for each pull
  request with a queued run, on each pass: cached by its ETag, so one that hasn't changed isn't counted. GitHub
  starts no run for a pull request that already has a conflict, so this finds runs queued before the base branch
  moved. Anything but `dirty` leaves the run for the next pass: GitHub says `unknown` while it works the answer out.
- **As soon as it has a queued job,** also while its other jobs run, as `concurrency` with `cancel-in-progress`
  does: the result isn't wanted either way, and the running jobs' VMs come free.
- **Only a run waiting for this service's runners.** A run whose queued jobs all wait for GitHub's runners takes no
  VM, and isn't runshed's to cancel. The live test's service, with labels of its own, and the installed one each
  cancel only their own.
- **Never on a guess.** One push starts a run for each pull request from its branch, with the same commit and a
  higher run number: a run for the same commit replaces nothing. A fork's branch of the same name is another branch.
  A run lists every open pull request from its branch without saying which one started it, so it's cancelled for a
  conflict only when each of them has one. What GitHub leaves out of a run counts as not known.
- **Never a run that was run again** (2026-12-22, #135). Whoever re-runs a cancelled run wants its result, and the
  newer run or the conflict that cancelled it is often still there: it would be cancelled again each time. So only a
  first attempt (`run_attempt` 1) is ever cancelled for these two reasons. One the stranded rescue ran again is left
  alone too.
- **The permission is optional.** An App made before has no Pull requests permission, and GitHub refuses the read.
  The conflict check is then off for that App's account, with one line in the log, until the permission is added
  and the service restarted; `runshed test` warns, and doesn't fail. Everything else works as before.
- **Nothing here blocks a job.** A pull request that can't be read, or a cancel that fails, is logged once, and the
  repo's jobs get their VMs as before.

Not covered: a run with no job left queued (a workflow's `concurrency` does that, which
[workflows.md](workflows.md#runs-cancelled-before-they-start) suggests), a pull request closed or merged while its
run waited (GitHub lists only a run's open pull requests, so it can't be told from a run with none), and a run made
pointless by one that has already finished (only queued and in-progress runs are listed).

## Several computers serving one system

Decided 2026-12-14 (#44): any number of computers may serve the same system, so their VMs add up and one can be off
while another serves. There's no lock or leader between them; each one's service decides alone, on every tick.

- **Counting from GitHub:** a computer used to count only its own VMs as covering a queued job, so two computers
  each started a runner for every job. Now it also counts other computers' runshed runners that GitHub lists in
  the repo with the system's label and not busy. GitHub gives a queued job to any idle runner with its labels, so a
  count is enough, and it lists a JIT runner as soon as it's made, so a VM still booting counts. A busy runner that
  runs none of the jobs in progress counts too: GitHub marks a runner busy when it hands it a job, and lists the job
  as queued until the runner starts it, which the live test saw take up to a minute. Before starting a runner, a
  computer lists the jobs again, after the runners, so a job taken between the two lists isn't counted as waiting.
  The runner list costs one call per repo on a tick when a job waits, and the second job list only when a runner is
  about to start.
- **Offline runners count for a stranded job's wait** (5 minutes by default), from when this computer first saw
  them offline. A computer that crashed or sleeps leaves its runners listed offline, and GitHub removes one that
  never connected only after about a day: counted all that time, they would keep the job waiting.
- **Races only cost time:** GitHub gives a job to one runner, so no race runs a job twice. Two computers that see
  a new job at the same moment, before either runner is listed, both start one: the extra runner takes the next
  job, or is deleted after `idle_minutes`. A counted runner that goes (its VM failed to boot, it was deleted, it
  took another job) is put right on the next tick. Two computers can move the same stranded run: the run's attempt
  number, read before cancelling, says when another computer already re-ran it, so neither reports an error.
- **Runner names carry an ID per computer:** `runshed-<host>-<id>-<system>-<random>`. A computer finds its
  leftovers by its prefix, so two computers with the same host name (WSL takes its Windows host's) would delete
  each other's runners. The ID is 6 hex digits made on the first start and kept in the home folder; checking for
  a clash instead would need a setting to rename a computer. The host name stays, so the runner list still shows
  which computer ran a job.
- **The heartbeat stays as it is**, one variable per system, written by every computer serving it: the last write
  wins, and it means what the pick job needs, that some computer serves the system. A computer that stops writes
  `0`, so with the fallback on, jobs go to GitHub's runners for up to a heartbeat until another writes. Dropping the heartbeat for a
  fallback after a job waits a few minutes was weighed and rejected: GitHub can't move a queued job and a workflow's
  token can't list runners, so with every computer off, something on GitHub's side would have to cancel and re-run
  each run, and every job would wait first.
- **Settings the repo holds are shared:** each computer writes its fallback, stale limit and overflow limit to the
  repos it serves, so the computers serving a system need the same `fallback`, `heartbeat_seconds` and
  `overflow_after`. `runshed test` warns when a repo's differ from this computer's.
- **The probe checks its own run, on its own computer** (#68): `runshed test --workflow` used to wait for the first
  new probe run, which could be one another computer started at the same moment. It now asks GitHub for the ID of
  the run it starts (`return_run_details`, which GitHub added 2026-02-19) and waits for that run alone; with no ID
  it stops rather than guess. GitHub gives the job to any idle runner with its label, so it can still run on
  another computer: the runner name's prefix tells, and then a pass is only a warning, since it checked that
  computer, not this one. A failure there still fails the test.
- **Which computer takes a job** is whichever looks first. A preference between computers would need a setting, and
  isn't needed yet.

## Which job gets a free VM

Decided 2026-12-17: when a system is at its limit of VMs, the oldest queued job gets the next free one, whichever
repo it's in. The service used to start runners as it went through the repos, so a busy repo early in the list took
every VM that came free, and a later repo's jobs waited as long as it had any queued: six Windows jobs once waited
over 25 minutes while an earlier repo got the one sandbox every 2 minutes. Now a tick first goes through every repo
to find the jobs no runner covers, then starts runners for them oldest first, by when GitHub says each was queued.
Runners aren't tied to jobs, so in a repo with some jobs covered, the newest count as the ones still waiting. A
rotating start repo was weighed: it would take turns between repos, but not by how long a job has waited.

## Keeping the pins current

Decided 2026-12-12: Renovate. GitHub stops
sending jobs to an Actions runner 63 days after a newer release, and a pin must be at least 14 days old when chosen,
so a new runner leaves 49 days to update. Nothing updated the pins but someone remembering to run `runshed pin`.

- **Renovate** (`renovate.json`) has a `minimumReleaseAge` of 14 days, and `internalChecksFilter` is `strict`, so a
  younger release gets no PR. Its first PRs (2026-12-14) confirmed it: uv 0.13.10, 20 days old, and none of the five
  newer ones, the oldest of them 13 days old. A `# renovate:` comment above each pin it updates in the defaults says
  where it comes from; custom regex managers read them, and `tests/check_repo.py` checks that each comment is
  matched. It also updates CI's actions and uv, and the package's dependencies and `uv.lock`.
- **One weekly run, grouped by what moves together** (decided 2026-12-17). The VM tools in one PR, CI's actions in
  one PR, majors included, so one action's minor and major aren't two PRs; uv in the workflows and `uv_build` in one
  PR, so CI never builds with one uv and another backend; and the lock file. Daily and ungrouped, the first run opened
  six PRs, two of them duplicates, and each needs the maintainer's merge, after which the PRs that touch the same
  workflow rebase. Security alerts come at once, off the schedule. Not automerge: Renovate would need a way past
  main's code-owner approval.
  - **What changed:** from 2026-12-14 the VM tools and the sbx image were checked daily, so a new runner would reach a
    PR the day it turned 14 days old. Weekly, it arrives at most a week later, about 21 days after its release,
    which still leaves about 40 days of the 63 for the merge, a release and `runshed setup`. The daily run gained
    those few days at the cost of a PR, and an email, on any day a tool had a release.
  - **All of Monday,** not Renovate's `schedule:weekly`, which is only its first four hours (changed 2026-12-29).
    Renovate's service runs a repo every four hours, but only once a day until one of its update PRs is merged, at any
    hour. A daily run can miss four hours every week, and then no PR ever opens.
- **The sha256s are `pin`'s:** Renovate changes a tool's version, but has no documented way to fetch the sha256 of one
  file in a release (the runner has four). So the tools the VMs get come in one PR labelled `needs-pin`; on its branch,
  `runshed pin --checksums` writes the sha256 GitHub publishes for each pinned version. rustup has git tags, not GitHub
  releases: Renovate follows its tags, and `pin` takes its sha256 from the file Rust publishes beside `rustup-init`.
  Node.js has no files on GitHub: both read nodejs.org's list of releases, and `pin` takes the sha256 from the release's
  `SHASUMS256.txt`. CI checks each of these sha256s against its version, so the PR can't pass without it. gitleaks and
  actionlint run only in CI, which checks their sha256s as it downloads them: those are set by hand.
- **Images:** sbx's daily builds have dated tags, so Renovate follows the tag (in the comment above the image) and the
  14 days hold. Its PR stays open and moves to a newer build on Mondays (`groupName`, `updateNotScheduled`). The date
  is the major version, and each major version had a branch of its own, so four PRs were closed four to six hours
  after they opened, when the next day's build turned 14 days old. The macOS image has only `latest`; a digest has no
  release date, so Renovate offers it monthly without the wait. `runshed pin` still waits 14 days for it. The example
  container's Ubuntu has dated tags too (`noble-<yyyymmdd>`), and one PR in the same way; its package snapshot's date
  follows the tag by hand, which `tests/check_repo.py` checks, and its uv image comes in the same PR as CI's uv.
  ghcr.io gives no release date, so Renovate offers the newest image without the wait: when that is ahead of CI's uv,
  it's set to CI's version by hand, which the same script checks.
- **One pin a user may set:** `[macos] image` (#215), in `config.toml` only and by digest. runshed doesn't update a
  user's own image, and `runshed pin` reads the image in the defaults, so a maintainer's own never ends up there.
- **Not a scheduled workflow running `pin`,** the first version of this change: a pull request opened with
  `GITHUB_TOKEN` starts no CI, it needed a repo setting that lets Actions open PRs, and it was a second way to do what
  Renovate does.
- **The service stops in time.** A job queued for a runner GitHub won't use waits. Every 6 hours, the service looks
  for the first runner release after its pin (the first, not the newest: GitHub's clock starts when the pin stops
  being the newest). 61 days after it, two days before GitHub stops, every system it serves counts as not ready: the
  heartbeat stops, so with the fallback on, the pick job sends new jobs to GitHub's runners, and jobs already queued
  are moved there after 5 minutes, as for a quiet machine; with it off, they wait for an update. `runshed test` warns
  from 40 days and fails from 61.

## Repos, not organization-level runners

Answered 2026-12-12. Runners register on a repository, an organization or an enterprise; a personal account has no level
that covers all its repos. With single-use runners nothing stays registered, so that doesn't mean setting up each repo
by hand: the service watches the private repos its App is installed on for queued jobs and asks each repo's just-in-time
endpoint for a runner. Adding a repo is installing the App on it; `[github] repos` can narrow the list.

- **The GitHub App** has Administration (write) for runners, Actions (write) for queued jobs, cancelling, re-running
  and starting the probe, Variables (write) for the heartbeat, and Pull requests (read) to see whether a queued
  run's pull request has a merge conflict (added 2026-12-21, #140: an App made before then works without it, and
  only that check is skipped). It's installed only on the repos the user picks. Each machine has its own key, so
  either can be revoked alone.
- **Organization-level runners** would let one set of runners serve all of an organization's repos. On the free
  plan there's only the default runner group, so every private repo in it would use them (choosing repos needs
  Team). runshed keeps repo-level runners there too (below).

## Repos in an organization: one App per account

Decided 2026-12-13 (runshed#50). An organization's repos are served the same way as a personal account's: repo-level
single-use runners, a heartbeat per repo, through an App the organization owns.

- **One private App per account.** runshed's App is private, and GitHub lets only the account that owns a private App
  install it. So an organization gets its own App (`runshed app --org`, from the organization's new-App page), and
  each computer stores one key per App (`github-app/<App ID>/key.pem`). The App stored before this stays in
  `github-app/app-id` and `key.pem`, where a running service reads it. The other way, one public App installed on
  each account with a list of the accounts to serve, was turned down: anyone could install a public App, and a
  mistake in that list would run a stranger's pull requests on the user's machines.
- **Removing an App needs the service stopped** (runshed#183, decided 2026-12-25). `runshed app --remove` refuses while
  serve runs, which needs each App's key to sign in and to clear its heartbeat. It doesn't stop the service itself:
  that fails the jobs of every account, so the user picks the moment. With the last App it removes the service too,
  which would otherwise fail at each start, every minute on a Mac or Linux; `start` installs it again.
- **The page that creates an App stays on `127.0.0.1`,** also on a computer without a browser (runshed#85, decided
  2026-12-17): its form carries the state that ties GitHub's answer to this setup, so nobody else on the network may
  open it. An SSH tunnel reaches it (`--port`), or the App is made by hand from a link in docs/setup.md.
- **Each App serves only its owner.** The service checks that an App's one installation is on the account that owns
  it (`GET /app`'s owner), and refuses it otherwise: an App made public by hand could be installed by anyone. A
  repo's calls go through the App of the repo's owner, and an App's list of repos is narrowed to its owner's.
- **Each App has its own rate limit,** so `runshed test` counts the heartbeat against each App's.
- **The organization's runner policy.** An organization can turn off repo-level self-hosted runners (Settings,
  Actions, Runners). Reading that (`GET /orgs/{org}/actions/permissions/self-hosted-runners`) needs an organization
  permission the App doesn't ask for, and asking for one would widen every installation. So `repo check` reads it
  when GitHub answers, and otherwise says where to look.
- **The repo's Actions policy.** A repo that allows only its own account's actions, or only selected ones, can't call
  the pick workflow unless it's allowed. `repo check` reads the repo's policy (Administration, which the App has)
  and says so, where the repo uses the pick job or would.
- **Not yet:** organization-level runners, or the heartbeat as one organization variable instead of one per repo.
  Both need organization permissions; repo-level keeps one App's permissions the same on any account.

## Where it lives

Decided 2026-12-12: its own repo, apart from the agent platform it was first built beside (only sbx is shared, and
runshed also drives Windows Sandbox and Tart). Each user's values (the repo list, sizes, the App's name) are in their
own `config.toml`, never in this repo. It's a typed Python package run with uv, with programs and HTTP behind classes
that tests replace with fakes. Its own CI runs on GitHub's runners, so a broken runner can't block its own fix.

**The name and the move** (decided 2026-12-13). It was called ci-runners before, with versions 0.1.0 to 0.5.1 of
its own, which runshed's numbering doesn't continue: runshed's first release is 0.1.0. ci-runners was a generic name
(23 public repos have it) that says nothing about what makes this one different. runshed, the shed out back where
the CI runs, was free on PyPI and as runshed.dev, with no public repo and no GitHub account of that name (a GitHub
App can't take an account's name), and has no "github", "actions" or VM technology in it, so it still fits other
systems. It names the command, the settings (`RUNSHED_*`), the home folder (`~/.runshed`), the runner labels and the
heartbeat variables. The project moved to a new repo starting from one commit, not a rename, so the old history
stayed behind in a private archive; the machines moved by hand.

ci-runners was built in three parts, each checked on a machine with the probe workflow and a real CI run: Windows
and the core (its 0.1.0), Linux (0.2.0) and macOS (0.3.0).

**Settings and files** (ci-runners 0.4.0): TOML in layers. The package's `defaults/config.toml` has every setting
and is the only layer with pins; the user's `config.toml` goes on top a key at a time, then `RUNSHED_<TABLE>_<KEY>`
variables. A key nothing reads, a pin outside the defaults (but `[macos] image`) or an unknown variable is an error, so
a typo can't pass unnoticed. Everything a machine keeps is in one home folder, `~/.runshed`: the user's `config.toml`,
the App's key as a file only the user can read (no OS keychain, the same on Windows and a Mac), the tools, the VMs, the
service's state, and the logs.

**Logs** (#152): every command writes one at debug level, since a failed run often doesn't fail the same way twice.

- **A file for each run.** The service and a command run side by side, and Python's `logging` doesn't support two
  processes writing one file. The newest 10 of each command are kept, not the newest 10 of all: a script that asks for
  the status every minute would push out the log of the `setup` that failed.
- **The service's file has no programs and requests** unless `RUNSHED_DEBUG` asks for them. A service with 16 repos
  makes about 184,000 requests a day, which would fill its 4 MB in about 4 hours. Without them, 10 days took 0.9 MB.
  `start` hands the variable on as a switch, since a scheduled task or a LaunchAgent doesn't get a terminal's
  environment.
- **A program's output isn't logged:** it's where a secret could slip in. The error of one that fails has its last
  lines, as printed.
- **A secret in a program's arguments or a URL is hidden where it's used:** the runner's config, and the code that
  fetches a new App's key. A filter that looks for secrets in finished lines would miss one it doesn't know.

## Open questions

- **Is it free?** In December 2025 GitHub announced a per-minute platform fee for self-hosted runners on private
  repos from March 2026, then [postponed it](https://resources.github.com/actions/2026-pricing-changes-for-github-actions/)
  with no new date. Checked 2026-12-12: [GitHub's billing docs](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
  still list self-hosted runners as free. If the fee comes, compare it with what the jobs would cost on GitHub's
  runners.
