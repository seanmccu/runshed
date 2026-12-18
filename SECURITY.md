# Security

runshed runs your private repos' GitHub Actions jobs on your own machines, each in a fresh VM.
[docs/isolation.md](docs/isolation.md) says what each system isolates and what it doesn't, and
[docs/design.md](docs/design.md) says why.

## Reporting a vulnerability

Report it privately: on this repo's Security tab, choose "Report a vulnerability". Please don't open a public issue
or pull request for it.

Worth reporting, for example:

- A job that reaches the host, the home network or another private address, or that writes to the host.
- A job that gets a secret beyond its own `GITHUB_TOKEN` and runner config, or the App's key.
- A VM or runner that serves a second job, or something a job leaves behind that a later job can read.
- A public repo's jobs running on runshed.
- A download that isn't checked against its pinned sha256.

Limits that docs/isolation.md already lists, such as a job reaching the whole internet, aren't vulnerabilities on
their own.

## Supported versions

Only the latest release gets fixes.
