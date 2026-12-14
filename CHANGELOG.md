# Changelog

## Unreleased

- Several computers can serve the same system, say Linux jobs on both the Windows PC and a Linux computer: each
  counts the others' idle runners before starting one, so their VMs add up and a job gets one runner. Give them the
  same `fallback` and `heartbeat_seconds`; `runshed test` warns when a repo's differ from this computer's.
- A job no longer gets a second runner while GitHub still lists it as queued after handing it to a runner, on one
  computer too: a busy runner that runs none of the jobs in progress counts as covering one.
- Runner names carry an ID for the computer, made on its first start and kept in the home folder:
  `runshed-<host>-<id>-<system>-<random>`. Two computers with the same host name, like WSL and its Windows host,
  no longer take each other's runners for their own. Runners named before the ID are still cleaned up.
- Two computers moving the same stranded run no longer report an error: the one that finds it already re-ran
  leaves it.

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
