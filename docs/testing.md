# Testing

What CI checks, the same checks on your computer, and what only a real VM can test. Paths start at the top of the
repo.

## CI

CI is one workflow (`.github/workflows/ci.yml`), run on every pull request, into `main` or any other branch, and on
every push to `main` and `feature/**` branches (which collect several pull requests to test together). It never
starts a VM, so it checks everything around one:

| Job | What it checks |
|---|---|
| Python (each system) | on Linux, Windows and macOS with Python 3.12, and on Linux with the newest Python too, with the tools `uv.lock` pins: ruff, mypy (strict), pytest, and `tests/check_repo.py` (the rules in `AGENTS.md` a script can check, listed at its top). On Linux with 3.12, `pytest --cov` fails below the coverage floor in `pyproject.toml`, and `runshed pin --checksums --dry-run` checks each pinned tool's sha256 against its version (not the NuGet provider's: that one is checked by hand). On Windows, the payload's `.ps1` files must parse in Windows PowerShell 5.1. Then the package is built as a wheel, installed outside the checkout, and `runshed config` runs |
| Pick workflow, and its outputs | `pick.yml` called twice as a repo calls it, with variables that give each system a different answer, and the outputs checked: once for a heartbeat that is fresh, stale, stale with the fallback off, or missing, and once for overflow (over the limit, at it, and over it with the fallback off). Each case, and the pull request's comment, is in `tests/test_pick.py` with a fake `gh` |
| Scripts | shellcheck (the version the Linux template gets) on the Linux and macOS payload and the example container's script, and actionlint on the workflows and two example ones (`examples/runshed-languages.yml` and `examples/using-pick.yml`) |
| Linux template build | `payload/linux/build.sh`, run as `runshed setup` runs it, in a container of the pinned base image with the pinned runner, shellcheck and rustup, then what a job gets checked as the user it runs as. Once on an x64 runner, and once on an arm64 one for `linux-arm64` |
| Example container build | `examples/container` built with `docker compose build`, and the runshed, sbx and user in it checked |
| Secret scan | gitleaks over the whole history |
| runshed: all checks | passes only when every other job passed or was skipped: the one check `main`'s ruleset requires, so a new job goes in its `needs` |

**Where it runs:** on GitHub's runners, never on runshed's own, so a broken runner can't block its own fix. Each job
has a token that can only read the repo, and no secrets.

## On your computer

The same checks from a checkout, from the top folder:

```sh
uv sync
uv run ruff check
uv run mypy
uv run pytest                # in parallel, one worker per CPU (-n 0: one at a time); --cov for coverage
uv run python tests/check_repo.py
```

The tests use fakes for programs and HTTP (`tests/fakes.py`): they never reach GitHub or start a VM.

What a command prints, on which stream and in which form (`AGENTS.md`, Code), is held by `tests/test_cli.py`, and by
ruff's `T20` rule, which fails a `print` anywhere in the package but `cli.py`. What the log has, and that a secret
never gets there, is held by `tests/test_log.py`, `tests/test_runner.py` and `tests/test_http.py`: they send a made-up
secret through every way runshed hands one on. The live test's `debug-log` does it with a real job.

## On the machines

CI never starts a VM, and the tests use fakes. So a change to what happens in or around a VM is tested on the
maintainer's machines, with [the live test](#the-live-test) (real jobs through the checkout's service, beside the
installed one), `runshed test` (a fresh VM on each system, checked against [isolation.md](isolation.md)) or
`runshed test --workflow` (also a real job, through GitHub, as the installed service). The result goes in the pull
request. [test-on-machines](../.agents/skills/test-on-machines/SKILL.md) has the steps: which test a change needs, on
which system, and when to test as the installed service.

The checks a VM runs are in `src/runshed/payload/<system>/probe.*`, and the same checks in a job are in
`examples/runshed-probe.yml`: a change to one goes into the other. `--workflow` runs the copy in the probe repo
(`[github] probe_repo`), and `examples/runshed-languages.yml` after it.

## The live test

`tests/live` tests runshed through real jobs in real VMs, scenario by scenario, on the computer it runs on: beside
the installed service, which keeps serving its own jobs. An agent runs it from start to end, with no steps by hand.
pytest doesn't run it, and CI doesn't either. Only its own parts that need no VM are in
`tests/test_live.py`, and its scenarios' in `tests/test_live_scenarios.py`.

```sh
uv run python tests/live list                  # each scenario, and what it checks
uv run python tests/live run                   # every scenario, on each system this computer serves
uv run python tests/live run --only fresh-vm   # one scenario (repeat it for more), --system linux for one system
```

On a Mac, a run tests macOS jobs only, as a Mac serves arm64 Linux jobs only when it's told to. `--system linux-arm64`
tests those, and `--system macos --system linux-arm64` both together.

It tests this checkout's runshed, or with `--runshed` another one: a release from PyPI (`--runshed 0.5.0`), a branch,
tag or commit of this repo, or a wheel, each installed in a venv of its own that the run deletes. A scenario says the
oldest runshed it needs, and with an older one it's a `SKIP` that names it.

The `update` scenario starts a machine on the newest release on PyPI, then updates it in place to the runshed under
test. `LIVE_UPDATE_FROM` names another runshed to start from, as `--runshed` names one, such as an older commit of
this repo. The scenario is a `SKIP` when that is a release without the test's names (0.4.0 and older), or the release
under test itself.

A scenario that sends a job to GitHub's runners spends paid Actions minutes, and runs only with `--paid`. `overflow`
is one: it puts this checkout's `pick.yml` into the run's repo, with the test's variable names and labels in place of
runshed's, and a workflow that calls it and runs one short job where the pick job says. It queues four jobs for a
machine with one VM and `overflow_after = 1`, and checks that a workflow started then runs on GitHub's runner, and one
started after the machine caught up on the machine. It runs on one system (Linux where the run has it, x64 or arm64) and
costs about 3 minutes of GitHub's `ubuntu-slim` runner: two pick jobs, and the job that overflows.

`obsolete-run` and `conflicted-run` check the runs the service cancels before they start
([workflows.md](workflows.md#runs-cancelled-before-they-start)). They push to branches and open pull requests in the
run's repo, where a workflow of the test's runs for each push, and run on one system only, Linux where the run has
it, since the check is the same for every system. Each also runs the cancelled run again by hand, and checks
that it then passes. `conflicted-run` is a `SKIP` while the installed service's
App has no Pull requests: Read-only permission ([setup.md](setup.md#a-permission-a-newer-runshed-asks-for)).

How it stays apart from the installed service:

- **A machine is a home folder.** Each scenario makes its own, in the test's folder (`~/.runshed-live`). Each runs
  `runshed serve` as a process of the test's, and serves only the run's repo. The test never runs `start`, `stop`,
  `restart`, `init` or `app` there: those act on the installed service or its App.
- **Names of its own.** A setting only the test writes gives its machines their own runner labels
  (`runshed-live-<system>`), repo variables and Linux template, so neither service takes the other's jobs.
- **The installed service's App,** whose key each machine reads in place through a link, never copied.
- **A new private repo for each run,** under the account `gh` is signed in to. The run prints its name before it
  makes it, and never deletes it: at the end it prints the command that does.
- **Stopped as `runshed stop` stops it:** through the stop file in its home, never the installed service's task. A
  machine that doesn't stop within 150 s is killed, and its scenario fails.
- **Apple allows two macOS VMs at once on a Mac,** so there each scenario waits until none runs. A job the installed
  service takes in the middle of `two-machines`, which needs both, can still make it fail: run it again.
- **Windows Sandbox runs one at a time,** so on Windows each scenario waits until none is open, and no scenario has
  two machines that both serve Windows.

After every scenario it checks that no VM is left, that no runner of its machines is left in the repo, and once the
run ends, that the installed service's settings, App keys and definition and sbx's other templates didn't change. At
the end it prints a report for the pull request. A scenario is a file in `tests/live/scenarios` whose docstring says
what it checks. A new feature, or a change to how the service or a VM behaves, adds or changes one in the same pull
request: [live-test](../.agents/skills/live-test/SKILL.md) has the steps, and how to run it.

On a Mac:

- **softnet needs `sudo` once.** The test has its own Tart, softnet and base VM, in `~/.runshed-live/shared`, and
  softnet has to be owned by root. The first run downloads it, stops before it makes a repo, and prints the two `sudo`
  commands to run in a terminal. A new softnet version needs them again.
- **The first run builds the base VM:** about 27 GB to download, with 80 GB free. Later runs use it again, until its
  image or build script changes.
- **The VMs get the memory and CPUs the installed service's `config.toml` gives its own,** since a VM holds all its
  memory and two may run at once.
- **The run keeps the Mac awake** until it ends (`caffeinate`). You have to be signed in to its desktop, as for the
  service, but the run itself can be started over SSH.
- **Arm64 Linux needs sbx,** installed, signed in and with its policy set
  ([setup.md](setup.md#arm64-linux-jobs-on-a-mac)), and on the `PATH` of the terminal the run starts from. A run without
  `--system linux-arm64` never uses it. Each of the test's sandboxes gets up to 3 GB, so that two fit in 16 GB beside
  two macOS VMs of 4 GB: the test's, and one of the installed service's.
- **What it leaves out:** `languages` doesn't check Rust, which the base VM lacks ([languages.md](languages.md)), and
  `update` is a `SKIP` when the release it starts from pins another Tart, softnet or image. It leaves arm64 Linux out
  when that release doesn't serve it yet (0.6.1 and older).

`sleep` runs only with `--sleep`, on a Mac, and needs you: scheduling the wake needs root, so `sudo` asks for your
password. It puts the whole Mac to sleep for 4 minutes (9 with arm64 Linux), the installed service included, and checks
that the service turned its heartbeat off first and on again after the wake, that it left jobs alone in between, and
that a job's time in the queue counts from the wake. With `--system macos --system linux-arm64`, it also checks that
after the wake the arm64 Linux job gets no VM, and its system no heartbeat, until the service's 4-minute wait is over
([design.md](design.md#arm64-linux-on-a-mac)), and that the macOS job doesn't wait for that.

Run it from a terminal on the Mac's desktop. For a Mac without a screen, a remote desktop will do: it may freeze or
disconnect during the sleep, and the test goes on. Close every SSH session to the Mac first: while one is open, the
Mac only turns its display off and keeps running, and the scenario is a `SKIP` that says so.

```sh
uv run python tests/live run --only sleep --sleep
uv run python tests/live run --only sleep --sleep --system macos --system linux-arm64   # with arm64 Linux
```

A whole run takes about 35 minutes on a computer that serves Windows and Linux, without `--paid`, and about 40
on a Mac with one VM at a time. On arm64 Linux alone it takes about 25. Most scenarios take a minute or two, `quiet` about 4.5 (a job has to wait past the
time after which runshed would move it), `queue-timeout` about 7 (a job has to wait 2 minutes behind another that
keeps the VM), `languages` about 6.5 (a fresh VM installs Java, .NET and Rust), and `obsolete-run` and
`conflicted-run` 3 to 4 each on Linux (a job keeps the one VM busy for 2 minutes while other runs queue behind it).
With `--paid`, `overflow` adds four jobs that each hold the one VM for 45 seconds, one after another. So while working
on a change, run the scenario that covers it, on one system, and the whole run before the last pull request of a
change or a release.
