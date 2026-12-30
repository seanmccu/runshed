# Project structure

Where everything is in the repo. How the parts work together, and why: [design.md](design.md).

```
pyproject.toml, uv.lock            the Python package runshed and its pinned tools
src/runshed/                       its code: cli.py is the command line; the Python API is internal
  cli.py                           the commands: the only module that prints, reads the terminal or exits
  _app.py                          what the commands do; cli.py turns arguments into calls here and prints the reports
  _checks.py                       what runshed test checks, a function for each section of its report
  _report.py                       what a command found, line by line: the ok, !! and FAIL lines
  _log.py                          where the log goes: a file for each run, the service's, and the trace of --verbose
  _errors.py                       the errors runshed raises, each saying what to do about it
  _fleet.py                        the service's core: a fresh VM for each queued job; the Backend of each system
  _cancel.py                       the runs the service cancels: to move them off a quiet machine, or for good
  _windows.py, _tools.py           Windows jobs in Windows Sandbox: setup and each job's sandbox; the tools it gets
  _linux.py                        Linux jobs in sbx, arm64 ones on a Mac: the template and each job's sandbox
  _macos.py                        macOS jobs in Tart: setup, the base VM and each job's clone
  _runner.py                       running programs (wsb, sbx, tart, launchctl): through a Runner, which tests fake
  _public.py, _gateway.py          this computer's public address and default gateway, which no VM may reach
  _listener.py                     a port on the host, open during runshed test, that no VM may reach
  _github.py, _manifest_page.py    the GitHub Apps and the API calls; the page that creates an App
  _keys.py                         the App's key, in a file only you can read
  _repos.py, _workflows.py         repo check and repo add; reading a clone's workflows for where each job runs
  _service.py                      the service in the background (task, LaunchAgent, systemd unit), and its state
  _power.py                        a Mac's sleep: the heartbeat is cleared first (what waits after it: _fleet.py)
  _config.py, _settings.py         reading the settings in layers, and checking them
  _paths.py                        the home folder, ~/.runshed
  _http.py                         HTTP (GitHub, downloads, registries): through an Http, which tests fake
  _pin.py                          runshed pin: the newest releases at least 14 days old, with their sha256s
  defaults/config.toml             the defaults that work for anyone, and the pins
  payload/windows/bootstrap.ps1    sets up a Windows sandbox, starts the runner (PowerShell 5.1, ASCII, CRLF)
  payload/linux/build.sh           builds the Linux template
  payload/macos/build.sh           builds the macOS base VM
  payload/<system>/probe.*         runshed test's checks of a fresh VM
tests/                             pytest, with fakes for programs and HTTP (fakes.py) and the fleet (fleet_harness.py)
tests/check_repo.py                the rules in AGENTS.md a script can check; --fix writes .claude/skills/
tests/live/                        the live test: real jobs in real VMs, beside the installed service
tests/live/scenarios/              its scenarios, one in each file, whose docstring says what it checks
examples/using-pick.yml            how a repo's workflow uses the pick job
examples/runshed-probe.yml         the probe workflow, for runshed test --workflow: the probe's checks in a real job
examples/runshed-languages.yml     the languages workflow: a job per language, for runshed test --workflow
examples/container/                runshed in a container, serving Linux jobs: docs/setup.md, In a container
docs/                              what the README links to: a page for each subject
.agents/skills/                    steps for coding agents, a folder with a SKILL.md for each task
.claude/skills/                    a pointer to each of them for Claude Code, which reads only this folder
.github/workflows/ci.yml           CI, on GitHub's runners: docs/testing.md
.github/workflows/pick.yml         the pick job other repos call
.github/workflows/publish.yml      a release to PyPI, started by hand on its tag
.github/CODEOWNERS                 the maintainer owns every file, so main's ruleset counts only their approval
renovate.json                      which pins Renovate updates, and how each of its PRs says to apply it
CONTRIBUTING.md                    how to report a problem, or work on runshed
CHANGELOG.md                       what changed in each release
SECURITY.md                        how to report a vulnerability privately
LICENSE                            MIT
.gitattributes, .gitignore         line endings, and what git leaves out
.shellcheckrc                      shellcheck's settings for the payload
```
