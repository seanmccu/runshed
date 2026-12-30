# Working on runshed

runshed runs the GitHub Actions jobs of private repos on their owner's own machines, each job in a fresh VM that is
deleted afterwards. Why it works this way, and the decisions behind it, are in `docs/design.md`: a change to a
decision updates it in the same PR. These rules apply to any agent changing this repo.

## What it must never do

CI runs code from pull requests, some of them written by agents that text in an issue can steer. A runner must be at
least as isolated as an agent's sandbox, or it undoes it:

- **One job per VM.** Never reuse a VM or a runner: a job could leave something behind for the next one. Speed comes
  from pre-built images and warm VMs, never from reuse.
- **Nothing from the host** but read-only tools. No writable host folder, no Docker socket (a Linux job's Docker is
  the engine inside its own sandbox).
- **No private networks.** A job reaches the internet, not the host, the home network or the tailnet. Linux jobs reach
  only what sbx's global policy allows, plus the sites of the languages they set up (`[service] languages`, allowed in
  each job's own sandbox: the maintainer agreed to this in #23), and each job's sandbox denies the private ranges and
  the public address (`PRIVATE` in `_linux.py`), since sbx's proxy connects an allowed name wherever it resolves.
  runshed never adds an sbx rule or secret that applies to every sandbox: those reach every other sandbox on the
  computer too. And it runs no Linux job while sbx has a secret for every sandbox. macOS jobs: softnet, on the Mac,
  drops private addresses (`BLOCKED` in `_macos.py`); it filters IPv4 only, so a VM must get no IPv6 beyond its link.
  Every VM also blocks the computer's public address, looked up before each job (`_public.py`): a router's NAT
  loopback leads home from it. No address, no job.
- **No secrets** in a VM beyond the job's own `GITHUB_TOKEN` and its single-use runner config. The App's key stays in
  the home folder (`~/.runshed`).
- **Never a public repo.** Anyone can open a pull request there. The service skips public repos, and `test` fails on
  one that `[github] repos` names, and while that is empty warns about each one the App reaches.

Loosening any of these needs the maintainer's OK, said in the commit and in `docs/isolation.md`.

## Keep it reproducible

- `src/runshed/defaults/config.toml` holds defaults that work for anyone and the pins; a user's values go in
  their own `config.toml` (`~/.runshed/config.toml`, `--config` or `RUNSHED_CONFIG`), never here. A new setting
  gets a comment above it saying what it does and what to run after changing it. Only the defaults set pins, but for
  one: a user's `config.toml` may set `[macos] image`, by digest (`MACOS_IMAGE_KEY` in `_settings.py`).
- Pin everything: downloads by exact version and sha256, actions by commit, packages through `uv.lock` with
  `exclude-newer` of 14 days. Each pin at least 14 days old when chosen (Renovate's `minimumReleaseAge`, or
  `runshed pin`), except a digest with no release date: Renovate offers those monthly. A pin Renovate updates has a
  `# renovate:` comment directly above it, which a custom manager in `renovate.json` matches
  (`tests/check_repo.py` checks that each one is).
- To change a pin or finish a Renovate pull request, follow [update-pins](.agents/skills/update-pins/SKILL.md). The
  Actions runner's can't wait: GitHub stops sending jobs to a runner 63 days after the release that follows it.
- `setup` and `start` are idempotent: safe to run again after a failure.

## Keep the docs current

The README is for someone new: what it is and why, what it needs, how to start, how it works, and a short section on
each subject that links to its page. It stays about 200 lines. Everything else is in `docs/`, a page for each
subject. PyPI shows the README too, and relative links are broken there, so its links are full GitHub addresses
(`tests/check_repo.py` checks the links). Write for a stranger: no one person's computers, repos or prices.

Update them when a change makes them wrong or incomplete, in the same change. Check at least:

- `docs/cli.md`, and the README, for any command or switch you touched (and its `--help`)
- `docs/configuration.md` and the comments in the defaults, for a setting; `docs/languages.md` for the languages
- `docs/setup.md`, when `setup` or `init` does something else, or for a new system or way to run, and
  `docs/troubleshooting.md` when a command can stop on something new
- `docs/workflows.md`, for the pick workflow and what a served repo needs
- `docs/isolation.md`, and `docs/design.md`, when the change affects what a job can reach
- `docs/project-structure.md` for new or moved files, `docs/testing.md` for CI and the tests, `docs/releasing.md` for
  pins and releases, and `CONTRIBUTING.md` for what a contributor does
- `CHANGELOG.md`: a line under Unreleased for a change a user would notice

Then search them and the commands' `--help` for the old name or value before calling it done. Users' pages say
`runshed`; only `CONTRIBUTING.md`, `docs/testing.md` and `docs/releasing.md` say `uv run runshed`.

## Code

- Python 3.12+, typed (mypy strict), standard library plus `cryptography`. The commands are the public interface; the
  Python API is internal. A change to a command, a switch or `--json` output is called out in the PR and in
  `docs/cli.md`.
- Only `cli.py` prints, reads the terminal or exits (ruff's `T20` fails a `print` elsewhere). Programs and HTTP go through the `Runner` and `Http` a class is
  given, so tests pass fakes. Tests never reach GitHub or start a VM.
- A printed line is one of two kinds. What a command found or did goes through its `Report`, to standard output (`==>`,
  `ok`, `!!`, `FAIL`); a table, JSON or text to paste goes there too. A message about the run goes to standard error, as
  `runshed: error: ...`, `runshed: warning: ...` or `runshed: ...` (`_message` in `cli.py`).
- A module logs through `logging.getLogger(__name__)`. Only `cli.py` decides where the lines go, through `_log.py`:
  nothing else adds a handler. Every run writes a log, so a line in it must be fit for a bug report. Never log what a
  program gets on standard input or in its environment, its output, a request's query, headers or body, or what was
  read from a secrets file. A secret in a program's arguments or a URL is named to `Runner.run` or `Http.request` as
  `secret`, and `***` stands in its place.
- Each system is a `Backend` (`src/runshed/_fleet.py`): ready, boot, run, probe, destroy. Its module
  (`_windows.py`, `_linux.py`, `_macos.py`) also has its `setup`. The core knows nothing about VMs.
- What runs inside a VM lives in `src/runshed/payload/`. The Windows bootstrap is Windows PowerShell 5.1, ASCII,
  CRLF: Windows Sandbox has nothing else. The Linux template's `build.sh` is bash with LF; it checks each download
  against a pin passed to it, and a change to it means a new template (its hash is in the template's tag).
- Linux jobs run in sbx on Windows, on an x64 Linux computer, and on a Mac with Apple silicon. A Mac runs arm64 ones
  only: they are a system of their own (`System.LINUX_ARM64`), which a Mac serves only when `[service] systems` names
  it. A job for `runshed-linux` (x64) must never land there, and a Mac that doesn't ask for it must never need sbx.
- sbx stops a sandbox once nothing is attached to it: the Linux runner runs attached (`sbx exec`) for the whole job.
- The macOS base VM's `build.sh` is bash with LF, run as root in a throwaway build VM; it checks the runner against
  the pin passed to it, and its hash is in the base VM's name, so a change to it means a new base VM. Each job's VM
  is a clone, started with `tart run` (held by a thread for the whole job) and stopped and deleted afterwards. On a
  Mac the service is a LaunchAgent: Tart's VMs need the sign-in session.
- Agent skills (the steps for one kind of task) go in `.agents/skills/<name>/SKILL.md`, and link to the docs instead of
  repeating them. Claude Code reads only `.claude/skills/`, which holds a pointer to each: write those with
  `uv run python tests/check_repo.py --fix`, never by hand, except a setting only Claude Code has.
- Line endings: `.gitattributes`. Markdown keeps a file's line endings as they are.

## Checking your work

CI (`.github/workflows/ci.yml`) runs on GitHub's hosted runners, never on runshed's own: ruff, mypy and pytest on
Linux, Windows and macOS with Python 3.12, and on Linux with the newest Python too (coverage floor on Linux, 3.12),
the package installed from its wheel, `tests/check_repo.py`, each pinned tool's sha256 in the defaults checked
against its version (Linux; not the NuGet provider's), the Windows payload parsed in Windows PowerShell 5.1,
shellcheck on the payload and actionlint on the workflows, the Linux template's `build.sh` run in a container of the
pinned base image with the pinned runner, shellcheck and rustup (on x64 and on arm64), the example container built, the
pick workflow's own test and a secret scan. Its last job, `runshed: all checks`, passes only when every
other job passed or was skipped; it's the one check main's ruleset requires, so a new job goes in its `needs`.
Run before pushing, from the top folder:

```
uv run ruff check
uv run mypy
uv run pytest
uv run python tests/check_repo.py
```

CI never starts a VM. A change to what happens in or around one is also tested on the maintainer's machines, with the
live test (`tests/live`: real jobs through this checkout's service, beside the installed one) or `runshed test`, and the
result goes in the PR: follow [test-on-machines](.agents/skills/test-on-machines/SKILL.md). The checks are in
`payload/<system>/probe.*` and in `examples/runshed-probe.yml`: a change to one goes into the other.

A new feature, or a change to how the service or a VM behaves, adds or changes a live test scenario in the same PR, when
real jobs can show it, and the PR shows that the scenario fails with the code it tests broken. When real jobs can't show
it, the PR says why. Run the scenario that covers a change while working on it, and every scenario before the last PR
of a feature branch and before a release: [live-test](.agents/skills/live-test/SKILL.md).

## Commits and branches

Work on a branch; the maintainer approves and merges pull requests into `main`, as squash merges only. Each becomes
one commit on `main`, whose message is the pull request's title and description: so the title says what changed, and
the description says why, what was verified, and what a user has to run to apply it (`runshed setup`,
`runshed restart`). On the branch, one logical change per commit, written the same way. Plain, direct language,
without em dashes.

Every commit carries the author's GitHub noreply address (`git config user.email`), never a personal one. No AI
attribution anywhere: no `Co-Authored-By` trailer on a commit and no "Generated with" line in a pull request, in the
branch's commits too, since a squash merge copies them. `.claude/settings.json` turns Claude Code's attribution off.

A change a user would notice adds a line under Unreleased in `CHANGELOG.md`, in the same pull request. The line goes
in one of three groups, in this order: Features, Bugfixes, Dependency updates, and a group with nothing in it is left
out. It is one short sub-bullet that ends with a link to the pull request:
`([#N](https://github.com/seanmccu/runshed/pull/N))`. The pull request needs its number first, so the line goes in a
commit after it's opened. What to run to apply a change goes in the pull request's description, not in the changelog.
Tests, CI and refactors get no line. A change to the
public interface (a command, a switch, `--json` output, a setting, or the pick workflow's inputs and outputs) is called
out in its PR.

A release has a pull request of its own: when the maintainer asks for one, follow
[prepare-release](.agents/skills/prepare-release/SKILL.md). The maintainer decides each version, by SemVer: the patch
(0.1.0 to 0.1.1) by default, the minor (0.1.0 to 0.2.0) for a change to the public interface. The maintainer tags
the release `v<version>` on `main` (only an admin may create a `v*` tag). Publishing it to PyPI is a separate step,
since it makes the code public there: the maintainer runs `publish.yml` by hand on that tag (Trusted Publishing, no
token).
