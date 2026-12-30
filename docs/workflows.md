# Workflows

How a repo's workflows send their jobs to your machines, what happens while your machines are off, which queued runs
runshed cancels, the fallback to GitHub's runners with its pick job and overflow, and which secrets a served repo may
have.

## Running a repo's jobs here

A job runs on your machine when its `runs-on` is runshed's label for its system:

```yaml
jobs:
  test:
    runs-on: [self-hosted, runshed-windows]
  matrix:
    strategy:
      matrix:
        system: [linux, windows]
    runs-on: [self-hosted, "runshed-${{ matrix.system }}"]
```

The systems are `windows`, `linux` (x64), `macos` and `linux-arm64` ([below](#arm64-linux-jobs)).

It uses no Actions minutes. In a clone of the repo, run `runshed repo add <owner/name>`: it checks the repo and prints
the changes to paste into each workflow; it edits nothing. A job for a system the computer you run it on doesn't serve
is left for one that does: run `repo add` there.

`runshed repo check <owner/name>` says what's missing for a repo, without printing changes: that the repo is
private and served here, that its organization lets it have its own runners, and that its jobs run here, each with
runshed's label or, for a system whose fallback is on, from the pick job. Where the pick job is used or needed, it
also checks the repo can call the pick workflow (its Actions policy too). An organization's repos need a little more:
[setup.md](setup.md#repos-in-an-organization).

**Check it's working:** the next run of a workflow you changed shows a `runshed-<computer>-...` runner in its jobs'
logs.

### Arm64 Linux jobs

A Mac with Apple silicon can run arm64 Linux jobs. They are a system of their own, `linux-arm64`, with the label
`runshed-linux-arm64`:

```yaml
jobs:
  test:
    runs-on: [self-hosted, runshed-linux-arm64]
```

With the fallback on, the job takes its `runs-on` from [the pick job](#the-pick-job) instead:
`${{ fromJSON(needs.pick.outputs.linux-arm64) }}`.

**x64 programs and container images don't run there.** A job that downloads an x64 program, or uses an image with no
arm64 build, fails with "exec format error". Leave such a job on `runshed-linux`, which only x64 computers serve. A
job for one of the two never goes to a computer that serves the other, on or off.

## When your machine is off

A job waits in GitHub's queue until a machine serving its system takes it: another computer serving that system
([setup.md](setup.md#several-computers-per-system)), or yours when it's back. GitHub cancels a job that has waited 24
hours. A job that had started on a machine that went off fails, and runs again when you re-run it.

To have CI fail sooner when a computer is on but busy, or can't run jobs, lower `[service] queue_timeout_minutes`
([configuration.md](configuration.md)): the service cancels the run of a job that has waited longer for a runner, and
its log says how long the job waited and why. Set it above your longest normal wait, such as 240: one slow job can
hold the next for `job_timeout_minutes`, and a cancel takes the whole run with it, its jobs on other systems too.

- **It doesn't shorten the wait for a computer that is off.** Only a running computer that serves the job's system
  cancels its run. While none runs, GitHub's 24 hours hold.
- **A computer coming back runs what's queued.** A job's wait counts from when it was queued, or from when the
  service started or the Mac woke, whichever is later. So the jobs left from a night it was off run when it comes
  back, and one is cancelled only if it then waits past the limit again.
- **Only where the fallback is off.** With it on, a job goes to GitHub's runners instead.
- **The run isn't started again.** Re-run it on GitHub, or push again.

## Runs cancelled before they start

When several people or agents push to one repo, many queued runs are pointless by the time a VM is free. The service
cancels two kinds while they still wait for one of its runners, so the VM goes to a run whose result is wanted:

- **A newer push replaced it.** A newer run of the same workflow is queued or running for the same pull request, or
  for the same branch. Only for a pull request's runs, and a push's on any branch but the default one: each commit
  on the default branch keeps its own result, and a scheduled or manually started run is never cancelled.
  `cancel_obsolete_runs = false` under `[service]` runs every push.
- **Its pull request has a merge conflict.** Another pull request was merged while the run waited, so this one has
  to be pushed again anyway. `cancel_conflicted_runs = false` turns it off. It needs the App's Pull requests:
  Read-only permission, which an App made by an older runshed lacks: the check is then skipped, with a line in the
  log, until you add it ([setup.md](setup.md#a-permission-a-newer-runshed-asks-for)).

The run shows as cancelled on GitHub, and the service's log says which run and why. It isn't run again: push again,
or re-run it on GitHub. What to know:

- **A run you run again is left alone,** even while the newer run or the merge conflict is still there.
- **The whole run stops.** GitHub can't cancel a single job. So a run with one job still waiting and others already
  running is cancelled as a whole, on GitHub's runners too.
- **Only runs waiting for runshed.** A run whose queued jobs all wait for GitHub's runners is left alone.
- **Any computer serving the repo** cancels such a run, for any system, when it has the check on.
- **Not** a run whose jobs have all started, one whose pull request comes from a fork or was closed meanwhile, or
  one replaced by a run that has already finished.

For a run whose jobs have all started, a workflow can cancel its own older runs. runshed doesn't need it, and it
works on GitHub's runners too:

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

## The fallback to GitHub's runners

`fallback = true` under a system's table in your `config.toml` sends its jobs to GitHub's runners while this machine
is off (paid minutes), instead of waiting. A job can't move once it's queued, so where it runs is decided before
that, by the pick job. The service writes the setting to each repo it serves as `RUNSHED_<SYSTEM>_FALLBACK`, deleted
while it's on and `false` while it's off (an organization can set that variable for all its repos instead).

### The pick job

With the fallback on, each workflow starts with a small job, the pick job, that sends the others to your machine, or
to GitHub's runners while it's off ([How it works](../README.md#how-it-works)). It runs on GitHub's `ubuntu-slim`
runner, about $0.002 a run, and runs only runshed's script, never the repo's code. `runshed repo add` prints it, with
the pick workflow pinned to a commit, for each system whose fallback is on. For example:

```yaml
jobs:
  pick:
    uses: seanmccu/runshed/.github/workflows/pick.yml@<commit>
    permissions:
      pull-requests: write    # for the comment when jobs fall back; leave it out for none
    with:
      vars: ${{ toJSON(vars) }}
  test:
    needs: pick
    runs-on: ${{ fromJSON(needs.pick.outputs.windows) }}
```

`examples/using-pick.yml` has an arm64 Linux job and a matrix over systems too.

| | |
|---|---|
| **Outputs** | `linux`, `linux-arm64`, `windows` and `macos`: the `runs-on` of each system's jobs, as JSON. `[self-hosted, runshed-<system>]` while your machine serves it, else GitHub's runner |
| **Inputs** | `vars`: the repo's variables, `toJSON(vars)`, which hold runshed's heartbeat, fallback and stale limit, and for [overflow](#when-your-machine-is-too-far-behind) its limit and the count of waiting jobs. `linux-hosted`, `linux-arm64-hosted`, `windows-hosted` and `macos-hosted`: GitHub's runner to fall back to (default `ubuntu-latest`, `ubuntu-26.04-arm`, `windows-latest`, `macos-latest`) |

GitHub has no `-latest` label for arm64 Linux, so that default names a version: the one `ubuntu-latest` has. In the
names of the repo's variables, `linux-arm64` is `LINUX_ARM64`, such as `RUNSHED_LINUX_ARM64_FALLBACK`.

**For `linux-arm64`, move the pin first.** A workflow pins the pick workflow to a commit, and one from before arm64
Linux has no such output or input: a job that asks for the output gets an empty answer and fails. In each workflow
that wants it, change the commit in `uses: seanmccu/runshed/.github/workflows/pick.yml@<commit>` to one whose
`pick.yml` has the output. For a workflow that doesn't use it, the output changes nothing.

While a system's heartbeat is older than 3 heartbeats, the pick job sends its jobs to GitHub's runners. On a pull
request, it keeps one comment saying which systems ran on GitHub's runners or waited, and why, and edits it when
they're back. On a push, it writes the same to the run's summary. A system no machine has served in that repo gets
neither. Leave out the pick job's `pull-requests: write` for no comment.

A job left waiting 5 minutes for a machine that went quiet (off, asleep, crashed) is moved by another machine's
service: it cancels the run and runs all of it again, and the pick job sends the job to GitHub's runner.

A repo that calls the pick job keeps working with the fallback off: the pick job then sends the jobs to runshed's
runners too, and says on the pull request when they wait for a machine that's off. Only a system that no machine has
ever served in that repo still goes to GitHub's runners.

### When your machine is too far behind

A machine that is on gets every job of its system, however many already wait for it. To send a system's jobs to
GitHub's runners (paid minutes) once too many wait, set `overflow_after` beside its `fallback = true`, and run
`runshed restart`:

```toml
[linux]
fallback = true
overflow_after = 8
```

Once more than that many of the system's jobs wait for a free VM on the machine, across the repos it serves, the pick
job sends the system's new jobs to GitHub's runners, until no more than that many wait. Jobs already queued stay where
they are. About four times the system's VMs is a place to start (8 for Linux with `max = 2`, 4 for a system with one
VM): a job then waits about four jobs' lengths before paid minutes start. The setting has no default: left out, jobs
wait for the machine however many are queued. With `fallback = false` it does nothing.

The service writes the limit to each repo it serves as `RUNSHED_<SYSTEM>_OVERFLOW_AFTER`, and beside each heartbeat
`RUNSHED_<SYSTEM>_WAITING`, how many jobs wait: so the pick job's count is up to a heartbeat old. It deletes both when
the setting is taken out or the fallback turned off. The pick job says an overflow where it says any fallback, in the
pull request's comment and the run's summary: "the local runner is too far behind".

**Move the pin first.** A workflow pins the pick workflow to a commit, and a commit from before overflow ignores both
variables, so its jobs keep going to your machine. In each workflow, change the commit in
`uses: seanmccu/runshed/.github/workflows/pick.yml@<commit>` to one that has overflow: 0.5.0 or newer. Nothing
else in the workflow changes: the pick job's inputs and outputs are the same.

## Stopping for good

To stop using runshed on a machine for good, change its jobs' `runs-on` back to GitHub's runners first, or they keep
waiting for it. With the pick job, set `fallback = true` and `runshed restart` first instead, or delete the repo's
`RUNSHED_<SYSTEM>_FALLBACK` variable. Then `runshed stop`, and `runshed app --remove <ID>` for each App: that deletes
its key from the machine, and with the last App the service.

## Secrets

A job here gets no secret but its `GITHUB_TOKEN`. runshed doesn't check this, so it's up to the repos you serve:

- **No repository or organization secrets for Actions, and no Dependabot secrets.** Any workflow on any branch can
  read the first two, an agent's branch too, and Dependabot's pull requests bring in new dependency code. Either way
  the secret would reach your machine.
- **Environment secrets are fine** on an environment that only `main` can deploy to (its deployment branches), used
  only by jobs that stay on GitHub's runners: a `runs-on` of GitHub's, such as `ubuntu-latest`, not runshed's label
  or the pick job's output. A job gets only the secrets it names, so the workflow's other jobs can still run here. A
  branch can't get the secret, and a change to `main` is one you review, as long as `main` needs your approval to
  change.
- Better still, no secret at all: PyPI's Trusted Publishing and other OIDC sign-ins need none.

The probe workflow checks that its own job sees no secret. It would see repository and organization secrets, not an
environment's.
