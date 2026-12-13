# Design and decisions

Why runshed works the way it does. The README says how to use it and AGENTS.md the rules for changing it; this
says why, with the choices the owner made and when. Change a decision here, in the same PR as the code that follows
from it.

## The goal

Run the GitHub Actions jobs of the owner's private repos on the owner's own machines, so they don't use paid
minutes. GitHub Free includes $12 of Actions compute a month for private repos; past that, a minute costs $0.006 on
Linux, $0.010 on Windows and $0.062 on macOS. CI runs a lot: the owner's main project runs its tests on Linux,
Windows and macOS on every pull request and push, and every repo the agents work on has CI that an agent's pull
request often goes through several times.

Public repos use GitHub's runners for free, so runshed is for private repos only. A repo that is about to go
public switches back to GitHub's runners first.

## CI runs code the agents wrote

On the agents' repos, CI runs code from pull requests that agents wrote, and text in an issue or a pull request can
steer an agent. So a self-hosted runner must be at least as isolated as the agents' sandboxes, or it undoes them.
Five rules follow (AGENTS.md has them as rules for changing the code):

- **Never directly on a machine.** Not on Windows, macOS, or WSL, where the owner's other services and files
  are. Always in a throwaway VM, with no Docker socket and no
  host folder but read-only tools.
- **One job per VM, and one runner per job.** See the next section.
- **No private networks.** A job reaches the internet, never the host, the home network or the tailnet.
- **No secrets** but the job's own `GITHUB_TOKEN`. Each runner gets a just-in-time config (`POST
  /repos/{owner}/{repo}/actions/runners/generate-jitconfig`), good for one runner and one job, so no reusable
  registration token is ever in a VM.
- **Never a public repo.** Anyone can open a pull request there and run code on the runner; GitHub [advises
  against it](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions#hardening-for-self-hosted-runners).

## Runners are never reused

Decided 2026-12-12, for every repo. A job on a reused runner can leave something behind for the next one: a process
that reads the next job's checkout and `GITHUB_TOKEN`, or a changed tool, cache or runner, so that a later build of
`main` runs a pull request's code. Every repo can get pull requests from agents or Renovate (the agents' GitHub Apps
are on all of them), so no repo is safe to reuse a runner on. And mixing reused and single-use runners makes it
easy to send a job to the wrong one.

What reuse would save is starting a VM and installing tools and dependencies; most of a job's time is its own work.
That speed comes back without reuse:

- **Pre-built images,** built by a trusted script, never by a job: the Linux template, the macOS base VM, and the
  read-only tools folder for Windows Sandbox.
- **A warm VM** (`RUNSHED_<SYSTEM>_WARM`): the next VM is started before a job is queued, and gets its runner
  config when one is.
- **`actions/cache`** works on self-hosted runners, and GitHub keeps a pull request's caches apart from `main`'s.
- **No package caches from the host** (decided 2026-12-13). Measured on the owner's Python jobs: uv, Python and 20
  packages take 2 to 5 seconds of a 48 to 142 second job, and the rest is the tests. Filling a host cache safely is
  the hard part: a job can't write to the host, and installing packages can run their own code, which on the host
  would run outside any VM. A slow tool install is better pinned in the pre-built image or the tools folder (one
  repo's Windows job spends about 23 of its 55 seconds installing two PowerShell modules).

## Each machine, and how it isolates a job

Decided 2026-12-11: Windows and Linux jobs on the owner's Windows 11 Pro PC, macOS jobs on the owner's Mac.
Each machine serves the systems its platform can (`[service] systems` overrides it), and a job picks its system by
its labels, `[self-hosted, runshed-<system>]`.

| System | Isolated by | Network | The job's user | Since |
|---|---|---|---|---|
| Windows | Windows Sandbox: a throwaway VM, gone when it stops | The internet; private addresses blocked by the sandbox's firewall | a standard user | 0.1.0 |
| Linux | Docker Sandboxes (sbx): a microVM per job, from a template | What sbx's global policy allows, enforced by its proxy outside the VM | `sudo` | 0.2.0 |
| macOS | Tart: a clone of a base VM per job, deleted afterwards | The internet; private addresses blocked by softnet, on the Mac | `admin`, with `sudo` | 0.3.0 |

### Windows

- **One sandbox at a time:** Windows Sandbox runs one per computer, so Windows jobs run one after another.
- **A standard user** (decided 2026-12-12): the sandbox's own user is an administrator, who could remove the
  firewall rules that block private addresses. The bootstrap script sets the rules as SYSTEM, then runs the runner
  as a standard user, who can't. The owner's Windows jobs don't need an administrator.
- **No allowlist:** Windows Sandbox's network is on or off. Accepted on 2026-12-12: Windows jobs reach the whole
  internet, minus private addresses. The stronger choice, a Hyper-V VM behind its own switch, needs its own Windows
  license.
- **A scheduled task at sign-in** runs the service, because `wsb` needs a signed-in session.

### Linux: sbx, not WSL

Every WSL distro runs in the same VM and kernel as everything else in WSL, and by default sees `C:\` and can run
Windows programs. A separate distro with `automount` and `interop` off, and the runner in a container, helps, but
still shares that kernel. sbx gives each job a microVM with its own kernel and a network policy
enforced outside it, as the agents' sandboxes have, and doesn't touch WSL.

- **The template:** `setup` builds it once per set of pins, from sbx's shell image (with Docker inside, so jobs can
  use `docker` and `docker compose` without the PC's Docker). A job's sandbox starts from it in about 5 seconds.
- **sbx's global policy:** the plan was a kit of runshed's own, with rules scoped to its sandboxes. As built, Linux
  jobs get sbx's global policy (GitHub, package and container registries), because runshed must never add a rule
  that reaches every sandbox, the agents' included. Since the policy is enforced outside the VM, the job keeps
  `sudo`, as on GitHub's runners. The cost: a global allow the owner adds for the agents reaches CI jobs too.
- **Secrets:** a secret sbx sets for every sandbox would reach jobs, so no Linux job runs while one exists.
- **Attached:** sbx stops a sandbox once nothing is attached to it, so the runner runs attached (`sbx exec`) for
  the whole job.

### macOS: Tart and softnet

- **Tart** clones the base VM (copy on write, so instantly and without using space until the job writes), runs it
  without a screen, and deletes it afterwards. Apple allows two macOS VMs at once on a Mac; the Air runs one
  (`[macos] max = 1`).
- **softnet** carries the VM's network and drops private addresses, the Mac, the tailnet and link-local included.
  It filters by address only, with no list of allowed sites (checked 2026-12-12), so macOS jobs, like Windows jobs,
  reach the whole internet. It filters IPv4 only; the VMs get no IPv6 beyond their link, and the probe checks that.
  It needs to be owned by root with the setuid bit, which the owner sets with `sudo`.
- **`admin` with `sudo`** (decided 2026-12-12 by the owner: "match GitHub"): jobs run as the image's admin user,
  as on GitHub's macOS runners, so jobs that install with `sudo` or Homebrew work as they do there. It gives nothing
  outside the VM: what keeps a job in is softnet and Tart, on the Mac.
- **The way in** is Tart's guest agent (`tart exec`), so the base VM has SSH and screen sharing off.
- **A LaunchAgent** runs the service, in the sign-in session that Tart's VMs need.
- **Licenses** (checked 2026-12-12): Tart and softnet are under the Functional Source License (FSL-1.1-ALv2), which
  allows any use but a competing product; running the owner's own CI is allowed. Each release becomes Apache 2.0 two
  years on.

## Falling back to GitHub's runners

Decided 2026-12-12: when a machine is off, asleep or broken, its jobs run on GitHub's runners instead of waiting. A
job can't be moved once it's queued, so where it runs is chosen before it's queued.

- **The heartbeat:** while the service runs, it writes the time into a variable in each repo it serves, every
  minute: `RUNSHED_WINDOWS_SEEN`, `RUNSHED_LINUX_SEEN` and `RUNSHED_MACOS_SEEN`. A personal account has no
  account-wide variables, so it's one per repo. While VMs keep failing, the service backs off and the heartbeat
  stops.
- **The pick job:** each workflow starts with a small job on GitHub's cheapest runner, `ubuntu-slim`
  (`.github/workflows/pick.yml`, a reusable workflow other private repos call). It reads the heartbeats: under 3
  minutes old, a job goes to `[self-hosted, runshed-<system>]`; older or missing, to GitHub's runner. It costs
  about one `ubuntu-slim` minute ($0.002) a workflow run, and 10 to 20 seconds before the real jobs are queued.
- **Why not simpler:** a flag the service clears on a clean stop is free, but it stays set after a crash, a power
  cut or a sleep, and jobs then wait.
- **A Mac going to sleep** (0.3.0) sets its heartbeat to 0 first, from macOS's sleep notice, so new jobs go to
  GitHub's runners at once. While a job runs, it keeps the Mac from idling to sleep; a closed lid still sleeps it.
- **A job already queued** for a machine that then went quiet would wait up to 24 hours, when GitHub fails it.
  From 0.3.0, any machine's service moves such a job: after 5 minutes, it cancels the job's run and re-runs all of
  it, and the pick job sends it to GitHub's runner. All of it, because "re-run failed jobs" would reuse the pick
  job's old answer. With no other machine running, the job waits for its own.
- **A fallback is said on the PR** (0.5.0), since it costs paid minutes and was only in the pick job's
  log. The pick job says it, not the service: a fallback usually means the service is off. One comment per PR,
  found again by a hidden marker and edited on later runs, including when the jobs are back. It covers only the
  systems the repo has a heartbeat variable for, so a Linux-only repo isn't told about macOS. A push without a PR
  gets the job summary instead. The caller gives its pick job `pull-requests: write`: a called workflow can't ask
  for more than its caller grants without failing to start, so a repo that grants nothing gets no comment and keeps
  working. The write token is safe there because the pick job runs only runshed's script, never the PR's code.
- **The heartbeat's pace** (runshed#22): `[service] heartbeat_seconds`, 60 by default. Every heartbeat is a write
  the App's rate limit counts (polling isn't: it's cached with ETags, and GitHub doesn't count a 304), so the pace
  sets how many repos fit: about 25 at 60 seconds. The stale limit (3 heartbeats) and the rescue's wait (5) follow
  from it instead of being settings of their own, so they can't disagree. Each machine writes its stale limit to the
  repos it serves as `RUNSHED_<SYSTEM>_STALE_SECONDS`, per system like the fallback, and only when it isn't the
  default; the pick job reads it there, with its `stale-seconds` input for a repo without one. A machine moving a
  stranded job uses the stale limit of the job's system from the repo, since the other machine may beat at another
  pace. The default stays 60: at a few repos it takes a small share of the limit, and it notices a crash within 3
  minutes. `runshed test` warns past half the limit.
- **Turning the fallback off** (runshed#21): `[<system>] fallback = false` makes a system's jobs wait for its machine
  instead, for someone who would rather wait than pay, or whose jobs only work on their own machines. The default
  stays on: an update changes nothing, and CI never sits waiting for a machine that's asleep with nothing on the PR
  but a comment. The service writes the setting to each repo it serves as `RUNSHED_<SYSTEM>_FALLBACK` (only when
  it's off; the variable is deleted otherwise), once per repo while it runs, so the pick job reads it through the
  same `toJSON(vars)` and callers' workflows don't change. An organization can set it once as an organization
  variable instead. Per system, because each `config.toml` belongs to one machine and normally one machine serves
  each system, so two machines don't overwrite each other's setting. The pick job applies it only to a system the
  repo has a heartbeat for: one no machine has served still goes to GitHub, or its jobs would wait forever. The
  rescue above skips a system whose variable is false, since a re-run would only wait again. A repo that leaves
  the served list gets the variable deleted along with its heartbeat set to 0, so it never waits for a machine
  that no longer serves it. The PR comment says the jobs are waiting, and when they're back.

## Keeping the pins current

Decided 2026-12-12: Renovate, as in the owner's other repos. GitHub stops
sending jobs to an Actions runner 63 days after a newer release, and a pin must be at least 14 days old when chosen,
so a new runner leaves 49 days to update. Nothing updated the pins but someone remembering to run `runshed pin`.

- **Renovate** (`renovate.json`) runs daily with a `minimumReleaseAge` of 14 days, so a release reaches a PR the day
  it turns 14 days old, and `internalChecksFilter` is `strict`, so a younger release should get no PR. Not yet
  confirmed: Renovate's onboarding preview listed releases under 14 days old for the VM tools (uv from the day
  before), with or without `strict`. The Dependency Dashboard shows whether those are PRs or wait for the 14 days. A `# renovate:` comment above each pin in the defaults says where it comes from; custom regex
  managers read them, and `tests/check_repo.py` checks that each comment is matched. It also updates CI's actions
  and uv, and the package's dependencies and `uv.lock`.
- **The sha256s are `pin`'s:** Renovate changes a tool's version, but has no documented way to fetch the sha256 of one
  file in a release (the runner has three). So the tools the VMs get come in one PR labelled `needs-pin`; on its
  branch, `runshed pin --checksums` writes the sha256 GitHub publishes for each pinned version. CI checks each
  sha256 against its version, so the PR can't pass without it.
- **Images:** sbx's daily builds have dated tags, so Renovate follows the tag (in the comment above the image) and
  the 14 days hold. The macOS image has only `latest`; a digest has no release date, so Renovate offers it monthly
  without the wait, as the owner's other repos do with digests. `runshed pin` still waits 14 days for it.
- **Not a scheduled workflow running `pin`,** the first version of this change: a pull request opened with
  `GITHUB_TOKEN` starts no CI, it needed a repo setting that lets Actions open PRs, and it was a second way to do what
  Renovate does in the other repos.
- **The service stops in time.** A job queued for a runner GitHub won't use waits. Every 6 hours, the service looks
  for the first runner release after its pin (the first, not the newest: GitHub's clock starts when the pin stops
  being the newest). 61 days after it, two days before GitHub stops, every system it serves counts as not ready: the
  heartbeat stops, so the pick job sends new jobs to GitHub's runners, and jobs already queued are moved there after
  5 minutes, as for a quiet machine. `runshed test` warns from 40 days and fails from 61.

## Repos, not an organization

Answered 2026-12-12. Runners register on a repository, an organization or an enterprise; a personal account has no
level that covers all its repos. With single-use runners nothing stays registered, so that doesn't mean setting up
each repo by hand: the service watches a list of repos (`[github] repos`) for queued jobs and asks each repo's
just-in-time endpoint for a runner. Adding a repo is a line in that list and installing the App on it.

- **The GitHub App** has Administration (write) for runners, Actions (write) for queued jobs, cancelling, re-running
  and starting the probe, and Variables (write) for the heartbeat. It's installed only on the repos the owner picks.
  Each machine has its own key, so either can be revoked alone.
- **An organization** would let one set of runners serve all its repos. On the free plan there's only the default
  runner group, so every private repo in it would use them (choosing repos needs Team). Moving repos changes their
  URLs, App installations and rulesets, so it's only worth it if an organization is wanted anyway. If one is, the
  service needs the organization's endpoints, which it doesn't have yet.

## Where it lives

Decided 2026-12-12: its own private repo, not the agent platform (only sbx is shared, and runshed also drives
Windows Sandbox and Tart) and not the settings repo (which holds the owner's values: the repo list, sizes, the App's
name). It's built like the owner's other Python projects: a typed Python package run with uv,
programs and HTTP behind classes that tests replace with fakes. Its own CI runs on GitHub's runners, so a broken
runner can't block its own fix.

**The name and the move** (0.6.0, decided 2026-12-13). It was ci-runners until 0.5.1: a generic name (23 public
repos have it) that says nothing about what makes this one different. runshed, the shed out back where the CI runs,
passed the checks the owner's other names did: free on PyPI and as runshed.dev, no public repo and no GitHub account
with that name (a GitHub App can't take an account's name), no "github" or "actions", and no VM technology, so it
still fits other systems. It names the command, the settings (`RUNSHED_*`), the home folder (`~/.runshed`), the
runner labels and the heartbeat variables. The project moved to a new repo starting from one commit, not a rename:
the old history had a personal email address on commits and Claude's attribution on commits and pull requests, and
rewriting history doesn't fully remove an email address from GitHub. The old repo stays private as an archive, and
the machines moved by hand, as in 0.4.

It was built in three parts, each checked on the machine with the probe workflow and a real CI run: Windows and the
core (0.1.0), Linux (0.2.0) and macOS (0.3.0).

**Settings and files** (0.4.0): TOML in layers. The package's `defaults/config.toml` has every
setting and is the only layer with pins; the owner's `config.toml` goes on top a key at a time, then
`RUNSHED_<TABLE>_<KEY>` variables. A key nothing reads, a pin outside the defaults or an unknown variable is an
error, so a typo can't pass unnoticed. Everything a machine keeps is in one home folder, `~/.runshed`: the
owner's `config.toml` (kept in the settings repo and copied in), the App's key as a file only the owner can read (no
OS keychain, the same on Windows and a Mac), the tools, the VMs, and the service's state and log. The move from the
0.3 folders was done by hand, with no migration code; 0.4 only still finds a service started from the old folder,
so it can be stopped.

## Open questions

- **Is it free?** In December 2025 GitHub announced a per-minute platform fee for self-hosted runners on private
  repos from March 2026, then [postponed it](https://resources.github.com/actions/2026-pricing-changes-for-github-actions/)
  with no new date. Checked 2026-12-12: [GitHub's billing docs](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
  still list self-hosted runners as free. If the fee comes, compare it with what the jobs would cost on GitHub's
  runners.
