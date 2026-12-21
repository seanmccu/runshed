# Workflows

How a repo's workflows send their jobs to your machines: the pick job, what happens while your machines are off, and
which secrets a served repo may have.

## The pick job

Each workflow starts with a small job, the pick job, that sends the others to your machine, or to GitHub's runners
while it's off ([How it works](../README.md#how-it-works)). It runs on GitHub's `ubuntu-slim` runner, about $0.002 a
run, and runs only runshed's script, never the repo's code.

In a clone of the repo, run `runshed repo add <owner/name>`. It checks the repo and prints the changes to paste into
each workflow, with the pick workflow pinned to a commit; it edits nothing. For example:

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

`examples/using-pick.yml` has a matrix over systems too.

| | |
|---|---|
| **Outputs** | `linux`, `windows` and `macos`: the `runs-on` of each system's jobs, as JSON. `[self-hosted, runshed-<system>]` while your machine serves it, else GitHub's runner |
| **Inputs** | `vars`: the repo's variables, `toJSON(vars)`, which hold runshed's heartbeat, fallback and stale limit. `linux-hosted`, `windows-hosted` and `macos-hosted`: GitHub's runner to fall back to (default `ubuntu-latest`, `windows-latest`, `macos-latest`) |

`runshed repo check <owner/name>` says what's missing for a repo, without printing changes: that the repo is
private and served here, that its organization lets it have its own runners, and that its jobs run here, each from
the pick job or, for a system whose fallback is off, with runshed's label. Where the pick job is used or needed, it
also checks the repo can call the pick workflow (its Actions policy too). An organization's repos need a little more:
[setup.md](setup.md#repos-in-an-organization).

**Check it's working:** the next run of a workflow you changed shows a `runshed-<computer>-...` runner in its jobs'
logs.

## When your machine is off

While a system's heartbeat is older than 3 heartbeats, the pick job sends its jobs to GitHub's runners (paid
minutes). On a pull request, it keeps one comment saying which systems ran on GitHub's runners or waited, and why,
and edits it when they're back. On a push, it writes the same to the run's summary. A system no machine has served in
that repo gets neither. Leave out the pick job's `pull-requests: write` for no comment.

A job left waiting 5 minutes for a machine that went quiet (off, asleep, crashed) is moved by another machine's
service: it cancels the run and runs all of it again, and the pick job sends the job to GitHub's runner.

### Turning the fallback off

`fallback = false` under a system's table in your `config.toml` makes its jobs wait for this machine instead of going
to GitHub's runners while it's off, so CI waits too. The service writes it to each repo it serves as
`RUNSHED_<SYSTEM>_FALLBACK` (an organization can set that variable for all its repos instead). A waiting job runs when
the machine comes back; GitHub cancels one that has waited 24 hours. A repo that has never had a heartbeat for a
system still goes to GitHub's runners.

That system's jobs then need no pick job, and use no Actions minutes: `runshed repo add` prints a plain `runs-on`
for them, and `repo check` takes it as right.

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

A repo that still calls the pick job keeps working: with the fallback off, the pick job sends the jobs to runshed's
runners too. A job for a system that no computer serving the repo has, with a plain `runs-on`, waits until GitHub
cancels it, so `repo add` prints a plain `runs-on` only for the systems served on the computer it runs on.

To stop using runshed on a machine for good, set `fallback = true` and `runshed restart` first, or delete the
variables, or that system's jobs keep waiting for it.

## Secrets

A job here gets no secret but its `GITHUB_TOKEN`. runshed doesn't check this, so it's up to the repos you serve:

- **No repository or organization secrets for Actions, and no Dependabot secrets.** Any workflow on any branch can
  read the first two, an agent's branch too, and Dependabot's pull requests bring in new dependency code. Either way
  the secret would reach your machine.
- **Environment secrets are fine** on an environment that only `main` can deploy to (its deployment branches), used
  only by jobs that stay on GitHub's runners: a plain `runs-on`, such as `ubuntu-latest`, not the pick job's output. A
  job gets only the secrets it names, so the workflow's other jobs can still run here. A branch can't get the secret,
  and a change to `main` is one you review, as long as `main` needs your approval to change.
- Better still, no secret at all: PyPI's Trusted Publishing and other OIDC sign-ins need none.

The probe workflow checks that its own job sees no secret. It would see repository and organization secrets, not an
environment's.
