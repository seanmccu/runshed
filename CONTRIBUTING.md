# Contributing

## What is welcome

- **Bug reports and questions,** as an issue. Say which system runs the jobs (Windows, Linux, macOS, a VM or a
  container), and paste what the command printed. `runshed status` and `runshed config` help too. They print no keys,
  but they and `runshed test` show your computer's name, your repos' names and your public address: take those out.
- **Results from other machines.** runshed was tested on a few: a Windows 11 PC, Ubuntu 24.04 in WSL 2 and in a
  Hyper-V VM, and a Mac with Apple silicon. If yours is another, such as a separate Linux computer, open an issue with
  what it is and whether `runshed init`, `runshed test` and `runshed test --workflow` passed.
- **Small fixes,** as a pull request right away.
- **Anything larger,** as an issue first, so you don't write something that doesn't fit. What is planned is in the
  [open issues](https://github.com/seanmccu/runshed/issues). A change that loosens what a job can reach needs the
  maintainer's OK first: [AGENTS.md](AGENTS.md#what-it-must-never-do).

One person maintains this, so an answer can take a while. Report a vulnerability privately:
[SECURITY.md](SECURITY.md).

## Working from a checkout

```sh
git clone https://github.com/seanmccu/runshed
cd runshed
uv run runshed --help
```

uv installs Python and the pinned tools. `uv run runshed` runs the checkout's code, with the same home folder as an
installed runshed: never run `uv run runshed setup` while an installed service runs, since it replaces the tools,
template or base VM that service uses. `uv tool install .` installs the checkout.

The package uses the standard library and `cryptography`. Its commands are the public interface, and its Python API is
internal. It carries its defaults and the payload it copies into the VMs.

## Before you open a pull request

Run the checks from the top folder:

```sh
uv sync
uv run ruff check
uv run mypy
uv run pytest
uv run python tests/check_repo.py
```

[AGENTS.md](AGENTS.md) has the rules for a change, for people and agents alike: what a job must never get, every
version pinned, the docs updated with the change, and no values of your own in the defaults. The pull request says
what you tested and what you couldn't. A change to what happens in or around a VM is also tested in real VMs:
[docs/testing.md](docs/testing.md#on-the-machines). A new feature, or a change to how the service or a VM behaves,
adds or changes a scenario of the live test, which runs real jobs through your checkout's service:
[docs/testing.md](docs/testing.md#the-live-test).

## What CI runs

Every pull request gets the same checks on GitHub's runners, on Linux, Windows and macOS, a build of the Linux
template and the example container, and a scan for secrets: [docs/testing.md](docs/testing.md#ci). All of them have
to pass before it can be merged. CI never starts a VM, so say in the pull request what you tested on your machines.

## More

| Page | What's in it |
|---|---|
| [docs/project-structure.md](docs/project-structure.md) | what each file is for |
| [docs/testing.md](docs/testing.md) | what CI checks, and how to test what it can't |
| [docs/design.md](docs/design.md) | why it works this way, and the decisions behind it |
| [docs/releasing.md](docs/releasing.md) | how the pinned versions are updated, how a release is made, and what isn't in the repo |
