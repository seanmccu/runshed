# Working on runshed

For changing runshed rather than using it. [AGENTS.md](AGENTS.md) has the rules every change follows (what a job
must never get, pins, commits and releases), and [docs/design.md](docs/design.md) the decisions behind them.

## Checks

From the top folder, before pushing:

```sh
uv sync
uv run ruff check
uv run mypy
uv run pytest
uv run python tests/check_repo.py
```

CI runs these and more on GitHub's runners (`.github/workflows/ci.yml`). A change to how jobs run also needs
`runshed test` on the machines, and `runshed test --workflow`: the PR says what they showed.

## Pins and Renovate

Renovate keeps the pins current (`renovate.json`), with releases at least 14 days old, in one weekly run, grouped:
the tools the VMs get, CI's actions, uv and the lock file (`docs/design.md` says why). A `# renovate:` comment
above a pin in the defaults says where it comes from. For the tools the VMs get, it changes the versions only, in
one PR labelled `needs-pin`: on that branch run `uv run runshed pin --checksums`, then commit and push the defaults
(CI fails until the sha256s are the versions'). Each PR says how to apply it.

`runshed pin` takes all of those and the base images at once, for an update outside Renovate (`--dry-run` prints the
pins without writing them). Neither it nor Renovate updates Node.js, the NuGet provider or the tested sbx version, nor
gitleaks and actionlint in CI: those change by hand. It writes the package's defaults, so it runs in a checkout, and
`--help` doesn't list it. Nor does it list `runshed serve`, the service itself, which `start` runs.

## Layout

```
src/runshed/                the package: cli.py (the commands), _app.py (what they do), _fleet.py (the service's
                            core), _windows.py (Windows Sandbox: setup and each job's sandbox), _tools.py (the
                            Windows sandboxes' tools), _linux.py (sbx: the template and each job's sandbox),
                            _macos.py (Tart: setup, the base VM and each job's VM), _repos.py (repo check and add),
                            _github.py (the App and GitHub's API), _service.py (the scheduled task or LaunchAgent,
                            state and log), _power.py (a Mac's sleep), _listener.py (a port on the host that
                            runshed test's VMs mustn't reach), _pin.py (runshed pin), _config.py (reads the TOML
                            layers), _settings.py (checks them), _paths.py (the home folder)
src/runshed/defaults/       config.toml: the defaults and pins
src/runshed/payload/        what runs inside a VM: windows/bootstrap.ps1, linux/build.sh (builds the Linux template),
                            macos/build.sh (builds the macOS base VM)
.github/workflows/          ci.yml (this repo's CI, on GitHub's runners), pick.yml (the pick job other repos call) and
                            publish.yml (a release to PyPI, started by hand on its tag)
.github/CODEOWNERS          the maintainer owns every file, so main's ruleset counts only their approval
renovate.json               Renovate's settings: which pins it updates, and how each PR says to apply it
docs/                       what the README links to, a page for each subject; design.md: why it works this
                            way, and the decisions behind it
examples/                   using-pick.yml and the probe workflow
tests/                      pytest, with fakes for programs and HTTP; check_repo.py (the rules a script can check)
.agents/skills/             steps for coding agents, one folder per task; .claude/skills/ points Claude Code to them
CHANGELOG.md                what changed in each release
SECURITY.md                 how to report a vulnerability privately
LICENSE                     MIT
```

## Outside this repo

What runshed needs that the repo doesn't hold, so it has to be set up again by hand if lost:

- **The GitHub App,** made by `runshed app`, lives on GitHub; its key is in each machine's home folder.
- **Renovate's GitHub App,** installed on this repo; `renovate.json` holds its settings.
- **PyPI's trusted publisher** for `runshed`: this repo, `publish.yml`, environment `pypi`. No token exists.
- **On each machine:** the maintainer's `config.toml`, copied into the home folder; on a Mac, softnet's setuid bit, set
  with `sudo`; on a Linux computer, its owner in the `kvm` group and lingering on, also with `sudo`; wherever Linux
  jobs run, sbx, installed and signed in, with its global network policy, which Linux jobs share with every sandbox
  on the computer.
