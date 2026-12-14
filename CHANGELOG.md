# Changelog

## Unreleased

- The README says which secrets a served repo may have: environment secrets on an environment only `main` can deploy
  to, used by jobs on GitHub's runners. Repository, organization and Dependabot secrets stay out.
- `runshed test` shows a VM can't reach the host with ports that are sure to answer: one runshed opens on the host
  for the test (Linux and macOS jobs), and the host's ports that answered before the sandbox's network rules (Windows
  jobs). The Linux checks no longer try ports 4000 and 8000, which meant something only on the first machine.
- Each file on PyPI has a provenance attestation, which ties it to this repo and its release workflow.

## 0.1.0 - 2026-12-14

First release: runs the GitHub Actions jobs of your private repos on your own machines, each in a fresh VM that is
deleted afterwards. Windows jobs run on a Windows 11 Pro PC, Linux jobs on that PC or an x64 Linux computer, and
macOS jobs on a Mac with Apple silicon.
