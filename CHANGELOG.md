# Changelog

What changed in each release of runshed, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [SemVer](https://semver.org/).

## Unreleased

## 0.1.0 - 2026-12-14

The first release.

### Added

- **Jobs on your own machines.** The GitHub Actions jobs of your private repos run on your own machines, each in a
  fresh VM that is deleted afterwards: Windows jobs in Windows Sandbox and Linux jobs in Docker Sandboxes (sbx) on a
  Windows 11 Pro PC, macOS jobs in Tart on a Mac with Apple silicon.
- **The pick workflow** (`.github/workflows/pick.yml`), which a repo's workflows call first. It sends each job to
  your machine while its heartbeat is fresh, and otherwise to GitHub's runners, or makes it wait for your machine
  when that system's `fallback` is `false`. On a pull request it says in one comment when jobs fell back or waited.
- **Moving stranded jobs.** A job left waiting for a machine that went quiet is moved to GitHub's runners by another
  machine's service. A Mac going to sleep turns its heartbeat off first.
- **Commands:** `init` (set up, make the GitHub App, start and test, in one go; `--join` for another computer),
  `setup`, `app`, `start`, `stop`, `restart`, `status` (with `--json`), `test` (a fresh VM on each system, or
  `--workflow` for a real job), `repo check`, `repo add` and `config`.
- **Isolation.** One job per VM; no private network, host folder or secret beyond the job's own `GITHUB_TOKEN`; never
  a public repo. `runshed test` checks each of these in a fresh VM.
- **Pinned downloads.** Every tool and image is pinned by version and sha256, and Renovate proposes updates once
  they are 14 days old.
- The MIT license, and `SECURITY.md` on reporting a vulnerability.

runshed was called ci-runners before, with versions 0.1.0 to 0.5.1 of its own; runshed's numbering starts again
(docs/design.md, The name and the move).
