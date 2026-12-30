# Isolation

What a job can and can't reach on each system, and how `runshed test` checks it. Why it works this way:
[design.md](design.md#each-machine-and-how-it-isolates-a-job). To report a vulnerability:
[SECURITY.md](../SECURITY.md).

CI runs whatever code a push or pull request brings, some of it written by agents. So:

- **One job per VM.** A VM and its runner are never reused.
- **Never a public repo.** The service skips one. `test` fails on one that `[github] repos` names. While
  that setting is empty, it warns about each one the App reaches.
- **No secrets in a job here** but its `GITHUB_TOKEN`. runshed doesn't check this, so it's up to the repos you
  serve: [workflows.md](workflows.md#secrets).
- **A service on the host** that listens on localhost only is out of every VM's reach.

## Windows jobs

- run as a standard user, not an administrator;
- can't reach private addresses (`10/8`, `172.16/12`, `192.168/16`, `169.254/16`, `100.64/10`, `fc00::/7`,
  `fe80::/10`), so neither the host, nor your home network, nor a tailnet. The rules are in the sandbox's firewall,
  and a standard user can't change them;
- can't reach [your public address](#your-public-address) either;
- use public DNS servers (`[windows] dns`);
- have no clipboard, printers, audio, video or GPU from the host;
- get nothing from the host but the tools, read-only.

## Linux jobs

The same on every computer that serves them, arm64 Linux jobs on a Mac included. They

- reach only what sbx's network policy allows (GitHub, package and container registries, OS packages), and the sites
  of the languages they set up (`[service] languages`, [languages.md](languages.md)), allowed in each job's own
  sandbox only: never the host, your home network, a tailnet or any other site. The policy is enforced outside the
  VM, by sbx's proxy, so the job may have `sudo`, as on GitHub's runners;
- can't reach private addresses (`10/8`, `172.16/12`, `192.168/16`, `100.64/10`, `169.254/16`, `127/8`, `0/8`,
  `192.0.0/24`, `198.18/15`, multicast, `::1`, `fc00::/7`, `fe80::/10`) or
  [your public address](#your-public-address), even through a name sbx allows: its proxy connects an allowed name to
  wherever the name resolves, the host's own localhost included. So each job's sandbox gets a deny rule for those
  addresses, scoped to it, which wins over any allow. sbx deletes it with the sandbox;
- get nothing from the host but its DNS settings: no folder;
- get no sbx secret: the service runs no Linux job while sbx has a secret for every sandbox (one scoped to a sandbox,
  like an agent's GitHub token, stays there).

## macOS jobs

- run as the image's `admin` user, with `sudo`, as on GitHub's macOS runners, rather than as a standard user
  ([design.md](design.md#macos-tart-and-softnet)): jobs that install with `sudo` or Homebrew work as they do on
  GitHub. It gives nothing outside the VM, because what keeps a job in is outside it: Tart and softnet run on the
  Mac, and the job can change anything in its own VM, which is deleted afterwards;
- can't reach private addresses: softnet, a program on the Mac that carries the VM's network, drops anything to
  `10/8`, `172.16/12`, `192.168/16`, `100.64/10`, `169.254/16`, `127/8`, `0/8`, `192.0.0/24`, `198.18/15` and
  multicast. So not the Mac (the VM's gateway), your home network, the tailnet or a metadata address. softnet filters
  IPv4 only; the VM gets no IPv6 address beyond its link, and the probe checks that;
- can't reach [your public address](#your-public-address) either;
- use public DNS servers (`[macos] dns`): the Mac's own DNS is blocked too;
- get nothing from the host: no shared folder, clipboard, audio or screen. The base VM has SSH and screen sharing
  off, and each VM gets a random MAC address and serial number;
- runshed reaches into the VM through Tart's guest agent, to start the runner; nothing in the VM can use it to reach
  the Mac;
- run in an image somebody else made: Cirrus Labs, or whoever publishes the one your `[macos] image` names
  ([setup.md](setup.md#a-macos-image-with-xcode)). What keeps a job in is outside the VM, so another image loosens none
  of the above. But the job's code and its `GITHUB_TOKEN` are used inside it, so trust its publisher. It's named by
  digest, so it can't change unnoticed.

## Your public address

A home router with NAT loopback (hairpin NAT, on by default on most) sends a connection to its own public address
from inside back in: to the router, whose admin page often answers there even with remote admin off, or to a port
forward, whose service may see a client on your home network and skip its password.

So before each Windows or macOS job, runshed looks up this computer's public IPv4 address (from
`1.1.1.1/cdn-cgi/trace` and `checkip.amazonaws.com`, blocking every address either gives) and blocks it in the VM: in
the sandbox's firewall, or in softnet's list. If neither answers, no job starts, and a warm macOS VM is replaced when
the address changed since it started. Linux jobs get it in their sandbox's deny rule, looked up the same way before
each job: no job starts without it, and a warm sandbox is replaced when it changed. A bare address doesn't pass sbx's
policy either, and the probe checks that too.

## Limits

- Windows Sandbox has no network allowlist, only on or off: a Windows job reaches the whole internet. So does a macOS
  job: softnet filters by address, not by site name.
- Linux jobs share sbx's global rules with every other sandbox on the computer (an agent's too): a global allow you
  add for one reaches CI jobs as well, except a private address or your public address, which each job's sandbox
  denies. sbx's proxy still opens a connection to such an address when a name it allows leads there, then refuses it
  and sends nothing: so a job can tell whether that port is open, but nothing gets through.
- A job's writes outside the VM are what its `GITHUB_TOKEN` allows.

## The GitHub App

It has Administration, Actions and Variables (write) and Pull requests (read), and is installed only on the repos
you pick. With Pull requests, its key can read a pull request's title, text, commits, changed files with their diffs,
reviews and comments in those repos, and can write nothing to one. runshed reads only whether a pull request has a
merge conflict (`[service] cancel_conflicted_runs`). That is little next to what the key already has: Administration
covers a repo's settings, and Actions reads every run's logs and artifacts. An App made before runshed asked for Pull
requests works without it ([setup.md](setup.md#a-permission-a-newer-runshed-asks-for)). Its key stays in
the home folder (`~/.runshed`), one per machine, never in a VM or a repo. One App serves one account: it's private,
so only the account that owns it can install it, and the service refuses an App installed on any other account (one
made public could be), so it never serves a stranger's repos.

**Runner names** carry the computer's name (`runshed-<computer>-<ID>-<system>-<random>`, with the ID runshed gave the
computer), which the served repos' job logs and runner lists show.

## How `runshed test` checks it

`runshed test` checks a fresh VM on each system against this page; `runshed test --workflow` does it in a real job.
To show a VM can't reach the host, `runshed test` tries ports that are sure to answer there:

- **Linux and macOS jobs:** a port runshed opens on the host for the length of the test, which fails the test if
  anything connects to it. On Windows it listens on localhost only, which Linux jobs reach as
  `host.docker.internal`, so Windows Firewall doesn't ask about it. For Linux, runshed opens a second port and allows
  `localhost` on it in the test's sandbox only, which sbx's proxy would connect to the host: the sandbox's deny rule
  must still refuse it, and nothing may get through to that port. On a Mac whose firewall is on, macOS may ask
  whether Python may accept incoming connections: allow it, or the check proves less.
- **Windows jobs:** the sandbox first notes which of the host's usual Windows ports (135, 139, 445, 3389, 5985)
  answer, before its network rules are set, then checks a job can't reach them. If none answered, it says so.

For the public address, `runshed test` tries the usual ports of a router's admin page and of port forwards (22, 80,
443, 445, 3389, 5000, 5001, 8080, 8123, 8443 and 32400) on it from the host, then checks that no VM reaches those
that answered. If none answered (your router has no NAT loopback, or nothing listens there), it says so.

For Linux jobs, it does the same with the computer's default gateway: the router, or the computer under a VM when
runshed runs in one. It finds the gateway in the route table, tries the same ports and 53, 135, 139 and 5985 on it
from the host, then checks that no Linux VM reaches those that answered. If none answered, it warns that the check
proves nothing.

The probe workflow runs without runshed, so it tries only the usual addresses, where nothing may be listening.
