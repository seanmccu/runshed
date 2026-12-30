---
name: live-test
description: Run runshed's live test, real jobs in real VMs through a test service beside the installed one, and add or change its scenarios. Use for a new feature, a change to how jobs run, the service or the VMs, before the last pull request of a feature branch or a release, or when asked for a live or end-to-end test. Not for the unit tests, which are pytest.
---

# Run the live test

`pytest` runs runshed with fakes, and CI never starts a VM. [tests/live](../../../tests/live) runs the real service,
`runshed serve`, through real GitHub Actions jobs in real VMs, scenario by scenario, on the computer you run it on. It
runs beside the maintainer's installed service, which keeps serving its own jobs: how the two stay apart is in
[docs/testing.md](../../../docs/testing.md#the-live-test). Run every command from the top of the repo.

The test is a set of scenarios, each a file in [tests/live/scenarios](../../../tests/live/scenarios). `list` shows what
each one checks:

```
uv run python tests/live list
```

After every scenario, the run checks that each machine stopped as `runshed stop` stops it, that no VM of the test's is
left on the computer or in a machine's state, and that no runner of the test's is left in the repo. At its end it checks
that the installed service kept running and that nothing of its changed.

## What it needs

- **runshed set up on this computer, with its service installed.** The test uses that service's GitHub App, whose key
  each machine reads in place through a link, and the systems it serves: `runshed status` shows them.
- **The App on every repo of the account,** or added to each run's repo: each run makes a new private repo, and the
  first scenario stops, saying so, when the App can't see it.
- **`gh`, signed in** to the account the App is on, allowed to create repos (`gh auth status`).
- **No Windows Sandbox open** for Windows: Windows Sandbox runs one at a time, so each scenario waits until none is,
  the installed service's included.
- **On a Mac:** the maintainer signed in to its desktop, about 80 GB free for the first run, and two `sudo` commands from
  them for the test's own softnet: the first run stops and prints them. Never ask for their password. What else differs
  there is in [docs/testing.md](../../../docs/testing.md#the-live-test).
- **For arm64 Linux on a Mac:** sbx, installed, signed in and with its policy set, and on the `PATH` of the run. Never
  sign in or set the policy yourself: ask the maintainer. A run without `--system linux-arm64` doesn't need sbx.
- **Time:** a whole run takes about 35 minutes on a computer that serves Windows and Linux, and about 40 on a
  Mac. Most scenarios take a minute or two.

## Run it

```
uv run python tests/live run                                   every scenario, on each system this computer serves
uv run python tests/live run --only stopped --system linux     one scenario (--only repeats), on one system
uv run python tests/live run --system linux-arm64              on a Mac, arm64 Linux: only when it's named
uv run python tests/live run --keep                            keep each scenario's folder, also when it passed
uv run python tests/live run --runshed 0.5.0                   another runshed: a release, a git ref or a wheel
uv run python tests/live run --paid                            also the scenarios that spend paid Actions minutes
```

When to run what:

- **While working on a change:** the scenario that covers it, on one system.
- **Before its pull request:** each scenario the change could affect, on each system this computer serves.
- **Before the last pull request of a feature branch, and before a release:** every scenario.
- **`--paid`** adds the scenarios that send a job to GitHub's runners, which costs Actions minutes: `list` marks them
  `paid`. Run it for a change to the fallback, the pick job or overflow, and before a release.

- **`--sleep`** adds `sleep`, which puts a Mac to sleep for 4 minutes (9 with arm64 Linux) and needs the maintainer,
  for `sudo`. Never run it yourself: give the maintainer the command, `uv run python tests/live run --only sleep
  --sleep`, for a change to `_power.py` or to what the service does around a sleep. For arm64 Linux's wait after a
  wake, add `--system macos --system linux-arm64`. It's started from a terminal on the Mac's desktop, over a remote
  desktop if it has no screen, with every SSH session to the Mac closed, yours too: one keeps it from sleeping.

While a run uses the checkout, don't run `uv sync` or `uv run` in it: they can reinstall the package each machine's
`serve` runs from. Use `.venv`'s Python, or a second worktree.

- **`PASS` and `FAIL`** are about runshed. A `FAIL` is a bug, in runshed or in the test: the scenario's folder stays,
  and the run names it (`its folder:`). Each machine's log is `<machine>-serve.log` there, and its state is
  `<machine>/state.json`.
- **`SKIP`** names a scenario that can't run, and why: the runshed under test is older than it needs, it spends paid
  minutes and the run has no `--paid`, it puts the Mac to sleep and the run has no `--sleep`, or this computer can't (two machines can't share Windows on one computer). It
  isn't a failure. `update` starts from the last release: `LIVE_UPDATE_FROM=<a commit>` runs it from that commit
  instead ([docs/testing.md](../../../docs/testing.md#the-live-test)).

The test covers the systems this computer serves. A change to the others is tested on their computers: ask the
maintainer, and say in the pull request what wasn't run.

## After the run

- **The run's repo stays.** The run prints its name and the command that deletes it. Give that command to the
  maintainer, and never delete a repo yourself.
- **A kept folder** holds links to the installed service's App key folder and to the test's shared folders. Delete it
  only through the harness, which removes the links first, never with `rm -r` or `Remove-Item -Recurse`, which may
  follow them:

  ```
  uv run python -c "import sys; sys.path.insert(0, 'tests/live'); from pathlib import Path; from machines import delete_folder; delete_folder(Path(sys.argv[1]))" <folder>
  ```

## Add or change a scenario

A new feature, or a change to how the service or a VM behaves, adds or changes a scenario in the same pull request,
when real jobs can show it. When they can't, or when unit tests and the scenarios there already cover it, say so in the
pull request.

- **A file in `tests/live/scenarios`,** found by its name. Its docstring says what it checks: `list` shows the first
  paragraph. It ends with `SCENARIO = Scenario(run)`, where `run(world, systems, results)` gets the systems to run on.
  `fresh_vm.py` is the smallest.
- **`needs`** is the oldest runshed with what it tests: `Scenario(run, needs="after 0.5.0")` for something that isn't
  released yet, if 0.5.0 is the last release. An older runshed skips it. `skip=` gives a reason of its own, asked
  before the run makes anything, and `paid=True` marks one that sends a job to GitHub's runners: it runs only with
  `--paid`. `sleeps=True` marks one that puts the computer to sleep: it runs only with `--sleep`.
- **Machines:** `world.machine("pc1", systems)` makes one, with `fallback` and `most` (its VMs at once) when the
  scenario needs them, and any other setting through `service` (for `[service]`) and `each` (for every system's own
  table), and `debug=True` for a log with each program and request (`logs()` reads its log files); `setup()`, `start()`, `stop()` and `kill()` act on it; `owns(runner)` says whether a runner is its.
  `world.github` starts jobs (`dispatch`, with `seconds` for jobs that keep their VM busy), waits for them (`wait`)
  and lists them (`jobs`). `results.check(what, ok, why)` records a check, and `raise Skip(why)` skips the scenario
  where this computer can't run it.
- **Pushes and pull requests:** `world.github` also makes branches (`branch_from`), commits a file to one (`commit`,
  which is a push), opens a pull request (`pull_request`) and finds the run a push started (`pushed`). The workflow
  that runs for them is `pushed_text(system, seconds)`, put in the repo as `pushed_workflow(system)`: only a new pull
  request's run waits `seconds`, so it keeps its VM busy while later pushes queue behind it. Name branches with
  `PUSH_BRANCHES`, `PULL_BRANCHES` or `BASE_BRANCHES` and `tag()`: `obsolete_run.py` and `conflicted_run.py` show how.
- **The pick job,** for a paid scenario: `put_pick(world.github)` puts this checkout's `pick.yml` into the run's
  repo, with the test's variable names and labels, and a workflow that calls it and runs one short job on the runner
  it picked. `world.github.start(PICK_CALLER, {"system": system})` starts it, and `picked_job` says where its job ran.
  `world.github.variable(name)` reads a repo variable, such as `github.variable(system, "WAITING")`. Keep the paid
  minutes few: one system, and GitHub's cheapest runner. `overflow.py` shows it.
- **Never** run `start`, `stop`, `restart`, `init` or `app` with a test machine's home (the harness refuses), and never
  touch `~/.runshed` or the installed service's labels.
- **Show that it fails** with the code it tests broken: put that bug into `src/` in the working tree, run the scenario,
  see its `FAIL`, and revert it. Say in the pull request what you broke and which check failed. A check that depends on
  timing, such as which machine polls first, says so.
- **Its harness parts that need no VM** get unit tests in `tests/test_live.py`, and a scenario's in
  `tests/test_live_scenarios.py`.

## Report it

Put in the pull request the report the run prints at its end, from `## Live test` to its table: the commit, the systems
and each scenario's result. Leave out the run's repo, computer names and the public address. Add what failed with the
code broken, for a new scenario, and what wasn't run.
