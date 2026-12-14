# Changelog

## Unreleased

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
