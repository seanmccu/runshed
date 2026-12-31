# Troubleshooting

Every command marks what is wrong with `FAIL`, and what may become a problem with `!!`. A command that can't go on ends
with `runshed: error: ...`. Most say what to do. Fix the first one, then run the same command again: `init` and `setup`
go on from where they stopped.

These show what is going on:

```sh
runshed status                  # the service, its heartbeat, the repos it serves, each system: ready, or why not
runshed test                    # the settings, each App, the repos and this computer, then a fresh VM on each system
runshed repo check OWNER/NAME   # what's missing for one repo
runshed config                  # the settings runshed ends up with, checked
```

A command that fails says last where its log is: each program it ran and each request it made. `runshed --verbose
<command>` shows them as they happen. The service's own log is `logs/serve.log` in the home folder
([cli.md](cli.md#logs)): its `WARNING` and `ERROR` lines say why a job didn't run here.

## Settings

**"... isn't one of these settings".** A key in your `config.toml`, or a `RUNSHED_*` variable, that runshed doesn't
read: usually a typing mistake. [configuration.md](configuration.md#settings) lists them.

**"...: pins stay in ...".** Versions, images and sha256s can't be set in your `config.toml` or with a `RUNSHED_*`
variable: they change with a new version of runshed. Only `[macos] image` can be set, in `config.toml` and not with a
variable ([setup.md](setup.md#a-macos-image-with-xcode)).

**"service.systems: this computer can't run ... jobs".** A Windows PC serves `windows` and `linux`, a Mac `macos` and
`linux-arm64`, and a Linux computer `linux`.

**"runshed doesn't know which sites '...' downloads from".** A language in `[service] languages` that runshed has no
sites for: give them as `[languages.<name>] sites` ([languages.md](languages.md#which-sites-linux-jobs-reach)).

## Setup on Windows

**"Windows Sandbox is off. Turning it on needs an elevated terminal"** (or the Windows Hypervisor Platform, or both).
Run `runshed setup` in a terminal opened with Run as administrator, then reboot. `runshed init` asks for the rights
itself.

**"... turned on: reboot".** Reboot, then run `runshed init` (or `setup`) again: it picks up from there.

**"... wasn't turned on (was the prompt declined?)".** Windows' permission prompt was declined or failed. Run
`runshed init` again and allow it, or run `runshed setup` in a terminal opened with Run as administrator.

**"Windows Sandbox is on, but not the version with the wsb command".** Open Windows Sandbox once from the Start menu:
it updates itself from the Microsoft Store in a minute or two. Close it, then run `runshed setup` again.

**"... has sha256 ..., not the pinned ...".** A download isn't the file runshed was tested with, so it wasn't used. Run
`setup` again; if it says the same, open an issue.

## Setup for Linux jobs

**"sbx isn't installed".** Install Docker Sandboxes (on [Windows](setup.md#windows), on
[Ubuntu](setup.md#a-linux-computer), on a [Mac](setup.md#arm64-linux-jobs-on-a-mac)), sign in with `sbx login`, and run `sbx policy init balanced`. If you just
installed it, open a new terminal. On Windows, to serve Windows jobs only, set `[service] systems = ["windows"]`.
On a Mac or Linux, when `sbx version` works in your terminal but the service says this, run `runshed restart` there: the
service gets that terminal's `PATH`.

**"the Windows Hypervisor Platform is unavailable".** sbx says this on Windows when that feature is off. Run
`runshed init` again: it turns the feature on, then asks you to restart. If the feature is on, Windows itself runs in
a VM without nested virtualization, where sbx can't start a sandbox.

**"sbx isn't signed in to Docker".** Run `sbx login`. Docker can end a sign-in, and then Linux jobs wait, or go to
GitHub's runners with the fallback on, until you sign in again. On a headless machine, sign in with an access token
([setup.md](setup.md#a-linux-computer)).

**"sbx's global network policy isn't set up".** Run `sbx policy init balanced`. runshed never sets sbx's global rules.

**"sbx has secrets for every sandbox".** A secret that every sandbox gets would reach CI jobs too, so runshed runs no
Linux job while there is one. Scope it to its sandbox (`sbx secret set --sandbox <name>`) or remove it, then run
`runshed setup` again.

**"runshed can't read sbx's list of secrets for every sandbox".** runshed checks that list before it runs Linux jobs, and
sbx answered in a form it doesn't know, so Linux jobs wait. Compare `sbx version` with the version the message names, the
one runshed is tested with. If yours is another, install that one, or update runshed if yours is newer. If they are the
same, open an issue.

**"sbx secret ls failed".** The same check, when sbx's command failed: run `sbx secret ls --global` to see why.

**"sbx ... is installed; runshed is tested with ...".** It may work. To be sure, install the version runshed names.

**"there is no KVM (/dev/kvm)".** Turn on virtualization (Intel VT-x or AMD-V) in the computer's firmware settings, or
nested virtualization when it is a VM ([setup.md](setup.md#in-a-vm)). In a container, give it the device
([setup.md](setup.md#in-a-container)).

**"this session can't open /dev/kvm", or "you're in the kvm group, but this session started before".** Reboot:
signing out isn't enough while lingering keeps your services running. Then run `setup` again.

**"runshed serves Linux jobs on x64 computers only".** An Arm computer that runs Linux can't serve Linux jobs. A Mac with
Apple silicon can serve arm64 ones ([setup.md](setup.md#arm64-linux-jobs-on-a-mac)).

**"arm64 Linux jobs need a Mac with Apple silicon".** This Mac has an Intel CPU: take `linux-arm64` out of
`[service] systems`.

**"sbx doesn't answer as it should".** One of sbx's commands failed or took too long; the rest of the line says which.
Run `sbx ls` yourself, then `sbx diagnose`. The other systems' jobs go on.

**"building the Linux template failed".** The lines after it say why: often a download that didn't answer. Run
`setup` again once the network works.

## Setup on a Mac

**"softnet must be owned by root with the setuid bit".** Run the two `sudo` commands it prints (they ask for your
password), then `runshed setup` again. `runshed init` runs them itself.

**"building the macOS base VM needs about 80 GB free".** Free that much space on the Mac's disk, then run `setup`
again.

**"runshed doesn't know its size".** `setup` is downloading the image your `[macos] image` names, and checks the free
space only for the default one. If the space it shows isn't enough, stop it with Ctrl+C, free some, and run it again.

**"... can't run jobs: its guest agent must run as the user admin".** The image your `[macos] image` names isn't made
like Cirrus Labs' images, which runshed needs. Choose another ([setup.md](setup.md#a-macos-image-with-xcode)).

**"VM ... didn't answer within 300 s".** The Mac may have been busy. Run the command again; when it keeps failing,
open an issue with what it printed. If it asks whether Tart's guest agent is in the image, your `[macos] image` may
lack it: choose another.

**"VM ... didn't shut down within 180 s"** or **"VM ... didn't shut down: ..."**. The base VM's build was done, but
the VM didn't shut down, so it wasn't kept: a VM cut off before macOS wrote its changes could keep SSH and screen
sharing on, and lose the Actions runner. The second says what the VM answered. Run `setup` again; when it keeps
failing, open an issue with what it printed.

## The GitHub App and repos

**"no GitHub App on this computer yet".** Run `runshed app`, or `runshed init`. On a computer without a browser:
[setup.md](setup.md#a-headless-machine).

**"can't open the page on port ...".** Another program uses that port: give `--port` another number, or none for any
free one.

**"The App was created on GitHub, but taking it over failed".** Delete the App at the address it prints, then run
`runshed app` again.

**"The key was not stored: check that ... is the App's ID".** The App ID is a number on the App's page, under About,
and the key has to be one of that App's private keys (a `.pem` file).

**"App ... can't sign in".** GitHub refuses the App's key. If only this computer's key was deleted there, store a new
one: `runshed app --app-id <ID> --key <file>`. If the App is gone from GitHub, run `runshed stop`,
`runshed app --remove <ID>`, then `runshed start` for the Apps that are left.

**"App ... belongs to ... too, whose repos App ... serves".** Two Apps of one account are stored, and only the first is
used. Remove the other in the same way.

**"runshed is running, and needs its Apps' keys until it stops".** `app --remove` changes nothing while the service
runs, or a `runshed serve` does: it needs the key to turn its heartbeat off. Run `runshed stop` first.

**"... couldn't be removed (it is still there: ...), so App ... was not removed either".** `app --remove` takes the
service away with the last App, and the system refused that. The App's key is still here, so run the command again: on
Windows, in a terminal opened with Run as administrator.

**"App ... is installed on ..., not on ..., which owns it".** One App serves one account. Uninstall it from the other
account, and keep the App private. For an organization's repos, make its own App:
[setup.md](setup.md#repos-in-an-organization).

**"App ... needs ...: ...".** The App lacks a permission: change it in the App's settings on GitHub, then accept the
new permissions on its installation.

**"App ... has no pull_requests: read".** A warning: the App was made before runshed asked for Pull requests:
Read-only. Everything works but one check: a queued run of a pull request with a merge conflict isn't cancelled. Add
the permission ([setup.md](setup.md#a-permission-a-newer-runshed-asks-for)), or set `cancel_conflicted_runs = false`
under `[service]` to do without it.

**"App ... has ...: ..., but its installation hasn't accepted it".** The permission was saved in the App's settings,
but GitHub applies it only once the account the App is installed on accepts it. Open the address in the message
(or Settings, Applications, Installed GitHub Apps, Configure), accept the new permission, then `runshed restart`.

**"no repos to serve".** Install the App on your private repos, at the address it prints. The service picks a repo up
within 5 minutes.

**"... is public: runshed never serves it".** Anyone can open a pull request on a public repo, so its jobs never run
here ([isolation.md](isolation.md)).

**"... isn't in [github] repos".** `[github] repos` narrows the repos this computer serves: add the repo there, or
empty the list.

**"... turns off repo-level self-hosted runners", or "lets only selected repos have their own self-hosted
runners".** In the organization's settings, under Actions, Runners, allow them for this repo.

**"... may use only its own account's actions", or "only selected actions".** In the repo's (or its organization's)
Actions settings, allow `seanmccu/runshed/.github/workflows/pick.yml@*`.

**"no job runs on runshed's runners".** Every job runs on GitHub's runners, or on other self-hosted runners.
`runshed repo add <owner/name>` prints what to change for those on GitHub's ([workflows.md](workflows.md)).

**"... always waits for a self-hosted runner that isn't runshed's".** A job's `runs-on` names a self-hosted runner
that no runshed machine serves. To run it here, change it by hand, since `runshed repo add` leaves such a job out: give
it runshed's label, or with the fallback on, take its `runs-on` from [the pick job](workflows.md#the-pick-job).

**"... always waits for runshed's runners ..., though [...] fallback is on".** The job has a plain `runs-on`, so it
waits while its machine is off instead of going to GitHub's runners. After 5 minutes, any service that runs and serves
the repo may cancel its run and run all of it again, once, which doesn't help: the job waits for the same machine again,
and that service's log says so. Take its `runs-on` from the pick job if it should fall back
(`runshed repo add <owner/name>` prints what to change), or turn that system's `fallback` off.

**"... is ..., but this computer's ... makes it ...".** Two computers serving the same system have a different
`fallback`, `overflow_after` or `heartbeat_seconds`, or one hasn't restarted since a change. Give them the same values and run
`runshed restart` on each ([setup.md](setup.md#several-computers-per-system)).

## The service

**"not serving ... jobs, which wait: ...", or "which go to GitHub's runners".** That system isn't ready; the reason
follows, and one of the sections above covers it. The other systems are served.

**"the service didn't start within 30 seconds".** The newest log of `serve` in `logs/` in the home folder says why: one
named `...-serve-...log` when it never came to serve, else `serve.log`, and on a Mac also `launchd.log`.

**"systemd doesn't run this computer (as in a container)".** There is no service to start: run `runshed serve` in the
foreground, as a container's command ([setup.md](setup.md#in-a-container)).

**"lingering is off, so the service runs only while you're signed in".** Run
`sudo loginctl enable-linger <your user>`, or `runshed setup`, which prints it.

**"Actions runner ... is pinned and ... came out ... days ago".** GitHub stops sending jobs to a runner 63 days after a
newer release, and the service stops taking them after 61. Update runshed, then run `runshed setup` and
`runshed restart` ([setup.md](setup.md#updating)).

**"Access is denied" while installing on Windows.** The service still runs from the folder the install replaces:
[setup.md](setup.md#updating) says how to stop it by hand.

**"the heartbeat: about ... writes an hour".** The heartbeat uses more than half the App's 5,000 calls an hour. Raise
`[service] heartbeat_seconds` ([configuration.md](configuration.md#the-heartbeats-pace)).

## Jobs

**Jobs go to GitHub's runners while the computer is on** (with the fallback on). `runshed status` says whether the
service runs and how old its heartbeat is. Its log says why it skipped a system or a repo. A system whose VMs kept
failing gets no new VM for a while (`no new VM for ... s after ... failed in a row`), and has no heartbeat meanwhile.
On a Mac, arm64 Linux jobs also get none for 4 minutes after it wakes (`no new VM for ... s after this computer woke`),
as sbx refuses its sandboxes all traffic at first. When the pick job's comment or summary says "the local runner is too far behind", the system has an `overflow_after`
and more jobs than that waited for a free VM: raise it, or take it out for no overflow
([workflows.md](workflows.md#when-your-machine-is-too-far-behind)).

**Jobs keep waiting for a busy computer though `overflow_after` is set.** Overflow needs that system's
`fallback = true` (`runshed test` warns when it's off), a `runshed restart` after the change, and in each workflow a
pick job pinned to a commit that has overflow ([workflows.md](workflows.md#when-your-machine-is-too-far-behind)). It
decides only for new runs: a job that is already queued stays. And the count is the jobs waiting for a free VM, not
those running.

**Jobs wait and never start.** A system's jobs wait for its computer while that is off, unless its `fallback` is on.
GitHub cancels a job that has waited 24 hours ([workflows.md](workflows.md#when-your-machine-is-off)). A job for a
system that no computer serving the repo has waits too: `runshed status` on each says which systems it serves.

**A run was cancelled after a long wait, and nobody cancelled it.** One of its jobs waited for a runner longer than
`[service] queue_timeout_minutes` on a computer serving its system, whose log (`logs/serve.log` in the home folder) says
so: `run ...: job "..." waited ... minutes for a runshed-<system> runner, ...: cancelled`. The line also says why the
job waited: all the system's VMs were busy (raise the limit, or `[<system>] max`, or add a computer), or the system
can't run jobs there (the reason is in the line, and in `runshed status`). Re-run the run on GitHub: runshed doesn't
([workflows.md](workflows.md#when-your-machine-is-off)).

**A run was cancelled before it started, and nobody cancelled it.** The service cancels a queued run that a newer
push to the same pull request or branch replaced, or whose pull request has a merge conflict. Its log says which
run and why: `run ... cancelled before it started: run ... is newer`, or `the PR has a merge conflict`. Push again, or
re-run it on GitHub: a run that was run again is left alone. To turn either off:
[workflows.md](workflows.md#runs-cancelled-before-they-start).

**"its App may not read pull requests" in the log.** The App was made before runshed asked for Pull requests:
Read-only, or its installation hasn't accepted the permission yet, so a queued run of a pull request with a merge
conflict isn't cancelled. Everything else works. `runshed test` says which of the two it is, and the line ends with
GitHub's own answer. Add the permission, or accept it, and restart
([setup.md](setup.md#a-permission-a-newer-runshed-asks-for)), or set `cancel_conflicted_runs = false` under
`[service]`.

**"can't find this computer's public address".** No job starts until runshed knows the address to block
([isolation.md](isolation.md#your-public-address)): `1.1.1.1` and `checkip.amazonaws.com` didn't answer. Check this
computer's internet connection.

**A Python job on Windows fails in `setup-python`.** Its installer needs an administrator, and jobs run as a standard
user: use uv instead ([languages.md](languages.md#what-works-where)).

**"Process spawn via launchd failed"** or **"Test crashed with signal term before establishing connection"** in a
simulator's test. The test began while macOS was still busy with its own startup. Wait a minute before it
([setup.md](setup.md#a-macos-image-with-xcode)).

**"exec format error" in an arm64 Linux job.** The program or image is for x64, which sbx doesn't run on a Mac. Use its
arm64 build, or run the job on `runshed-linux` ([workflows.md](workflows.md#arm64-linux-jobs)).

**A Mac gets slow, or jobs are killed, while macOS and Linux jobs run together.** Their VMs may need more memory than the
Mac has: make `[macos]` and `[linux]` fit ([setup.md](setup.md#arm64-linux-jobs-on-a-mac)).

**A Linux job can't download something.** Linux jobs reach only what sbx's policy and their languages allow. Add the
language to `[service] languages`, or its sites ([languages.md](languages.md)).

## `runshed test`

**"the checks didn't run", or "the checks exited ...".** The VM started, but its checks didn't finish. Run `test`
again; when it keeps failing, open an issue with what it printed.

**A check fails, such as "reached ...".** A VM reached something it must not. Don't serve that system until it is
fixed, and report it privately ([SECURITY.md](../SECURITY.md)).

**"macos: SSH or screen sharing is on".** The macOS base VM kept a way in that its build turns off. Stop serving
macOS jobs (`runshed stop`), delete the base VM so that `setup` builds it again, then start:

```sh
tart=(~/.runshed/macos/tart-*/tart.app/Contents/MacOS/tart)
TART_HOME=~/.runshed/tart $tart list --source local    # the base VM is runshed-macos-base-...
TART_HOME=~/.runshed/tart $tart delete runshed-macos-base-...   # the name from the list
runshed setup && runshed start && runshed test
```

When it comes back, report it as above.

**"... answers from here on none of the ports tried, so the check ... proves less" (or "proves nothing").** Nothing
answered on your public address or gateway, even from this computer, so the VM had nothing to try. It isn't a
failure: your router has no NAT loopback, or nothing listens there.

**Windows: a fresh VM didn't boot.** Windows Sandbox runs one sandbox at a time: `test` fails while a Windows job runs,
while `[windows] warm = 1` keeps one started, or while you have one open. Look at `runshed status` first.

**"--workflow needs [github] probe_repo".** Set it to a private repo with copies of `examples/runshed-probe.yml` and
`examples/runshed-languages.yml` ([languages.md](languages.md#checking-them)).

**"the probe passed on ..., not on this computer".** GitHub gave the job to another computer that serves the same
system. Run the test again.

## Still stuck

[Open an issue](https://github.com/seanmccu/runshed/issues) with what the command printed and its log, whose first line
has runshed's version. Neither has a key in it, but they show your computer's name, your repos' names and your public
address, and the last lines a failed program printed: take out what is yours.
