# Security

runshed runs code from pull requests on your own machines, so its isolation is the point of it. The README's
Security section says what each system isolates and what it doesn't, and `docs/design.md` says why.

## Reporting a vulnerability

Report it privately: on this repo's Security tab, choose "Report a vulnerability". Please don't open a public issue
or pull request for it.

Worth reporting, for example:

- A job that reaches the host, the home network or another private address, or that writes to the host.
- A job that gets a secret beyond its own `GITHUB_TOKEN` and runner config, or the App's key.
- A VM or runner that serves a second job, or something a job leaves behind that a later job can read.
- A public repo's jobs running on runshed.
- A download that isn't checked against its pinned sha256.

Limits the README already lists, such as a job reaching the whole internet, aren't vulnerabilities on their own.

## Supported versions

Only the latest release gets fixes.
