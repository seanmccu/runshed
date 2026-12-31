# Changelog

## 0.7.0 - 2026-12-30

- Features
  - A Mac with Apple silicon can run arm64 Linux jobs too, once `[service] systems` names `linux-arm64` ([#225](https://github.com/seanmccu/runshed/pull/225))
  - `[macos] image` in your `config.toml` sets the image macOS jobs run in, such as one with Xcode ([#226](https://github.com/seanmccu/runshed/pull/226))
- Bugfixes
  - An sbx that fails or hangs stops only Linux jobs, not `start` and `test` for every system ([#225](https://github.com/seanmccu/runshed/pull/225))
  - A broken answer from GitHub no longer stops other repos' jobs, or takes a VM's place until a restart ([#233](https://github.com/seanmccu/runshed/pull/233))
  - A VM that couldn't be deleted is tried again every 10 minutes and at the next start ([#236](https://github.com/seanmccu/runshed/pull/236))
  - A Linux or macOS VM that was starting when the service died is deleted at the next start ([#236](https://github.com/seanmccu/runshed/pull/236))
  - A queued job past the first 100 of its run gets a runner ([#234](https://github.com/seanmccu/runshed/pull/234))
  - A run that starts while the service looks for jobs no longer gets two VMs for one job ([#234](https://github.com/seanmccu/runshed/pull/234))
  - After the App is uninstalled and installed again, jobs run without a restart ([#234](https://github.com/seanmccu/runshed/pull/234))
  - With the fallback on, a job without the pick job has its run moved once, not every few minutes ([#230](https://github.com/seanmccu/runshed/pull/230))
  - A run that GitHub won't cancel no longer keeps a repo's other jobs waiting for a quiet machine ([#230](https://github.com/seanmccu/runshed/pull/230))
  - Linux jobs wait when sbx's list of secrets can't be read, and `runshed status` says why ([#231](https://github.com/seanmccu/runshed/pull/231))
  - `repo add` leaves a job that needs another CPU on GitHub's runners, such as `windows-11-arm` ([#232](https://github.com/seanmccu/runshed/pull/232))
  - `repo add` prints the pick job for jobs with runshed's own label once the fallback is on ([#232](https://github.com/seanmccu/runshed/pull/232))
  - `repo add` and `repo check` read more ways to write a workflow, such as a list that isn't indented ([#232](https://github.com/seanmccu/runshed/pull/232))
  - A Mac that falls asleep while the service looks for jobs gets no new job and no fresh heartbeat ([#238](https://github.com/seanmccu/runshed/pull/238))
  - The service goes on when the computer's clock is set back, not only once it has caught up ([#238](https://github.com/seanmccu/runshed/pull/238))
  - A `config.toml` saved by Windows PowerShell is read, and one that isn't UTF-8 gets a clear error ([#235](https://github.com/seanmccu/runshed/pull/235))
  - `runshed app` no longer hangs when the browser opens a connection it doesn't use ([#235](https://github.com/seanmccu/runshed/pull/235))
  - A relative `RUNSHED_HOME` gives the service the same home folder as the command ([#235](https://github.com/seanmccu/runshed/pull/235))

## 0.6.1 - 2026-12-29

- Dependency updates
  - Actions runner 2.339.0 (was 2.338.2) in every job, without Node.js 20 ([#208](https://github.com/seanmccu/runshed/pull/208))
  - sbx 0.56.0 (was 0.55.0) is the version Linux jobs are tested with ([#208](https://github.com/seanmccu/runshed/pull/208))
  - Tart 2.43.0 (was 2.42.0) for macOS jobs ([#208](https://github.com/seanmccu/runshed/pull/208))
  - PowerShell 7.7.1 (was 7.7.0) in Windows jobs ([#208](https://github.com/seanmccu/runshed/pull/208))
  - uv 0.13.15 (was 0.13.12) in Windows jobs ([#208](https://github.com/seanmccu/runshed/pull/208))
  - Node.js 22.24.0 (was 22.23.5) in Windows jobs, a security release ([#208](https://github.com/seanmccu/runshed/pull/208))
  - cryptography 51.0.1 (was 50.0.2) ([#211](https://github.com/seanmccu/runshed/pull/211))

## 0.6.0 - 2026-12-27

- Features
  - `runshed app --remove ID` takes a stored GitHub App off this computer, and says what is left to do on GitHub ([#190](https://github.com/seanmccu/runshed/pull/190))
  - Every command leaves a log of the programs it ran and the requests it made, without secrets, and one that fails says where it is; `--verbose` or `RUNSHED_DEBUG=1` shows it as it happens ([#181](https://github.com/seanmccu/runshed/pull/181))
  - The error that ends a command is `runshed: error: ...`, no longer `FAIL ...`, and the `settings:` note goes to standard error ([#179](https://github.com/seanmccu/runshed/pull/179))
- Bugfixes
  - When a system's check fails, as while sbx doesn't answer, the other systems' jobs still run ([#202](https://github.com/seanmccu/runshed/pull/202))
  - The service and its jobs go on when `state.json` can't be written, as while another program reads it ([#202](https://github.com/seanmccu/runshed/pull/202))
  - The service's memory no longer grows with every run it has seen ([#202](https://github.com/seanmccu/runshed/pull/202))
  - A Windows or Linux sandbox whose start fails is deleted, so a Windows one no longer blocks the next jobs ([#203](https://github.com/seanmccu/runshed/pull/203))
  - A Linux job's runner is ended also when deleting its sandbox times out ([#203](https://github.com/seanmccu/runshed/pull/203))
  - The public address is looked up again before a warm Linux sandbox's job, and a new sandbox takes the job when it changed ([#203](https://github.com/seanmccu/runshed/pull/203))
  - `runshed test` names `runshed init`, not `setup`, as what turns lingering on ([#204](https://github.com/seanmccu/runshed/pull/204))

## 0.5.0 - 2026-12-22

- Features
  - **Breaking:** the fallback to GitHub's runners is off by default: while a machine is off, its jobs wait for it, and a repo needs no pick job; `fallback = true` turns it on ([#137](https://github.com/seanmccu/runshed/pull/137))
  - `runshed repo add` prints a plain `runs-on` for a system whose fallback is off, and `repo check` takes it as right ([#137](https://github.com/seanmccu/runshed/pull/137))
  - The README has setup steps to paste for Windows, Linux and macOS ([#130](https://github.com/seanmccu/runshed/pull/130))
  - `runshed init` turns on the Windows Hypervisor Platform for Linux jobs too, with the same prompt and restart as Windows Sandbox ([#136](https://github.com/seanmccu/runshed/pull/136))
  - A new setting, `[service] queue_timeout_minutes`, cancels a run whose job has waited longer for a runner, where the fallback is off ([#154](https://github.com/seanmccu/runshed/pull/154))
  - A queued run that a newer push to its pull request or branch replaced is cancelled before it takes a VM, unless someone ran it again; `[service] cancel_obsolete_runs = false` turns it off ([#155](https://github.com/seanmccu/runshed/pull/155), [#169](https://github.com/seanmccu/runshed/pull/169))
  - A queued run of a pull request with a merge conflict is cancelled too, which needs the App's new Pull requests: Read-only permission; `[service] cancel_conflicted_runs = false` turns it off ([#155](https://github.com/seanmccu/runshed/pull/155), [#169](https://github.com/seanmccu/runshed/pull/169))
  - A new setting for each system, `overflow_after`: with its fallback on, new jobs go to GitHub's runners while more than that many wait for a free VM ([#156](https://github.com/seanmccu/runshed/pull/156))
  - `runshed test` warns about an `overflow_after` that does nothing, as the system's fallback is off ([#169](https://github.com/seanmccu/runshed/pull/169))
- Bugfixes
  - The probe workflow's Linux job no longer reports the public address reached when nothing answers ([#145](https://github.com/seanmccu/runshed/pull/145))
  - A Linux VM deleted while its runner waits for a job no longer leaves the runner registered, or its place taken, until the job's timeout ([#148](https://github.com/seanmccu/runshed/pull/148))
  - `runshed test --workflow` no longer reports Python as failed on Windows: the languages workflow sets it up with uv there ([#161](https://github.com/seanmccu/runshed/pull/161))
  - `runshed repo add` links to the examples for a matrix, which an install from PyPI doesn't have ([#170](https://github.com/seanmccu/runshed/pull/170))
  - A sleeping Mac leaves jobs alone until it wakes, also when macOS wakes it for some seconds ([#173](https://github.com/seanmccu/runshed/pull/173))

## 0.4.0 - 2026-12-17

- Features
  - The docs have a page for each subject, and a troubleshooting page ([#123](https://github.com/seanmccu/runshed/pull/123))
  - Linux jobs can set up the languages in `[service] languages`, a new setting ([#118](https://github.com/seanmccu/runshed/pull/118))
  - Windows and Linux jobs get rustup 1.29.3, as on GitHub's runners ([#118](https://github.com/seanmccu/runshed/pull/118))
  - `runshed test --workflow` also runs a job for each language ([#118](https://github.com/seanmccu/runshed/pull/118))
  - The next free VM goes to the oldest queued job, whichever repo it's in ([#115](https://github.com/seanmccu/runshed/pull/115))
  - Windows jobs run git faster, from the sandbox's own disk ([#75](https://github.com/seanmccu/runshed/pull/75))
  - The GitHub App can be created on a computer without a browser, through an SSH tunnel ([#95](https://github.com/seanmccu/runshed/pull/95))
  - `runshed init` and `runshed app` say when their port is in use ([#95](https://github.com/seanmccu/runshed/pull/95))
  - Says plainly when sbx's Docker sign-in has ended ([#96](https://github.com/seanmccu/runshed/pull/96))
  - `runshed test` checks that Linux jobs can't reach the default gateway ([#102](https://github.com/seanmccu/runshed/pull/102))
  - runshed can run in a Linux VM with nested virtualization ([#102](https://github.com/seanmccu/runshed/pull/102))
  - runshed can run in a container, serving Linux jobs ([#113](https://github.com/seanmccu/runshed/pull/113))
  - `runshed config --json` shows the sbx package's sha256, and `runshed pin` updates it ([#113](https://github.com/seanmccu/runshed/pull/113))
  - `runshed serve` runs the service in the foreground, with its log on standard output ([#113](https://github.com/seanmccu/runshed/pull/113))
- Bugfixes
  - The macOS base VM keeps SSH and screen sharing off: its build VM shuts down before it's kept ([#125](https://github.com/seanmccu/runshed/pull/125))
  - Linux jobs can't reach private addresses, even through a name sbx allows ([#107](https://github.com/seanmccu/runshed/pull/107))
  - A job that GitHub refused a runner for no longer holds a VM slot until a restart ([#115](https://github.com/seanmccu/runshed/pull/115))
  - `runshed app --app-id --key` checks the key with GitHub before storing it ([#95](https://github.com/seanmccu/runshed/pull/95))
  - `runshed test --workflow` waits for GitHub to show the probe run it started ([#106](https://github.com/seanmccu/runshed/pull/106))
- Dependency updates
  - Git for Windows 2.56.1.windows.2 (was 2.56.1.windows.1) in Windows jobs ([#73](https://github.com/seanmccu/runshed/pull/73))
  - uv 0.13.12 (was 0.13.10) in Windows jobs ([#73](https://github.com/seanmccu/runshed/pull/73))
  - sbx's shell image of 2026-12-03 (was 2026-11-29) in Linux jobs ([#100](https://github.com/seanmccu/runshed/pull/100))
  - shellcheck 0.12.0 (was 0.11.0) in Linux jobs ([#99](https://github.com/seanmccu/runshed/pull/99))

## 0.3.1 - 2026-12-14

- Bugfixes
  - `runshed test --workflow` checks only the probe run it started ([#69](https://github.com/seanmccu/runshed/pull/69))

## 0.3.0 - 2026-12-14

- Features
  - Several computers can run jobs for the same operating system ([#66](https://github.com/seanmccu/runshed/pull/66))
  - Runner names include a per-computer ID ([#66](https://github.com/seanmccu/runshed/pull/66))
- Bugfixes
  - A queued job no longer gets a second runner while GitHub still lists it as queued ([#66](https://github.com/seanmccu/runshed/pull/66))
  - Two computers moving the same stranded run no longer log an error ([#66](https://github.com/seanmccu/runshed/pull/66))

## 0.2.1 - 2026-12-14

- Bugfixes
  - Windows and macOS jobs can't reach this computer's public address ([#63](https://github.com/seanmccu/runshed/pull/63))

## 0.2.0 - 2026-12-14

- Features
  - Serves repos in an organization, through an App the organization owns ([#59](https://github.com/seanmccu/runshed/pull/59))
  - The service refuses an App installed on an account other than the one that owns it ([#59](https://github.com/seanmccu/runshed/pull/59))
  - Each App's key is stored in `~/.runshed/github-app/<App ID>/` ([#59](https://github.com/seanmccu/runshed/pull/59))
  - `runshed test` checks that a VM can't reach the host, with ports that answer ([#58](https://github.com/seanmccu/runshed/pull/58))
  - The README says which secrets a served repo may have ([#60](https://github.com/seanmccu/runshed/pull/60))
  - Each file on PyPI has a provenance attestation ([#54](https://github.com/seanmccu/runshed/pull/54))

## 0.1.0 - 2026-12-14

First release: runs the GitHub Actions jobs of your private repos on your own machines, each in a fresh VM that is
deleted afterwards. Windows jobs run on a Windows 11 Pro PC, Linux jobs on that PC or an x64 Linux computer, and
macOS jobs on a Mac with Apple silicon.
