"""The runshed command. Only this module prints, reads the terminal or exits; the rest is a library."""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import shlex
import sys
import time
import traceback
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO, cast

from . import _config
from . import _github as _github_store
from ._app import APP_NAME, Runshed, fallback_words, repos_from
from ._checks import LANGUAGES_WORKFLOW, PROBE_WORKFLOW
from ._errors import RunshedError, SettingsError
from ._http import UrllibHttp
from ._log import Printed, RunLog, debug_wanted
from ._manifest_page import ManifestPage
from ._paths import home_dir
from ._report import Level, Line, Report
from ._runner import SubprocessRunner
from ._settings import CONFIG_ENV_VAR, DEBUG_ENV_VAR, DEFAULTS, HOME_ENV_VAR, Settings, load_settings, tables

log = logging.getLogger(__name__)

PROG = "runshed"
PORT_HELP = ("the port, on this computer only, of the page that creates the App (default: any free one); choose it to "
             "open an SSH tunnel to it first, when this computer has no browser")


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version(PROG)
    except PackageNotFoundError:
        return "0+unknown"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=PROG,
        description="Single-use, isolated self-hosted GitHub Actions runners for private repos: each job runs in "
                    "a fresh VM that is deleted afterwards.")
    p.add_argument("--config", type=Path, metavar="FILE",
                   help=f"your config.toml, read on top of the defaults (default: the file {CONFIG_ENV_VAR} names, "
                        f"else config.toml in the home folder, else none)")
    # The home folder, when it isn't ~/.runshed or the one RUNSHED_HOME names: how start hands it to the service
    p.add_argument("--home", type=Path, help=argparse.SUPPRESS)
    p.add_argument("--quiet", action="store_true", help="print only problems: !! and FAIL lines, warnings and errors")
    p.add_argument("--verbose", action="store_true",
                   help=f"also print the log's lines on standard error as they happen: each program that is run and "
                        f"each web request ({DEBUG_ENV_VAR}=1 does the same)")
    p.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = p.add_subparsers(dest="command", metavar="<command>", required=True)

    def cmd(name: str, help: str | None, *, listed: bool = True) -> argparse.ArgumentParser:
        """A command; listed=False leaves it out of --help (it still has its own)."""
        kwargs: dict[str, Any] = {"help": help if help is not None and listed else argparse.SUPPRESS}
        if help is not None:
            kwargs["description"] = help[0].upper() + help[1:] + "."
        return sub.add_parser(name, **kwargs)

    c = cmd("init", "set this computer up, start to end: setup (asking for the rights it needs), the GitHub App in "
                    "your browser, start and test; run it again after the reboot it asks for, or to pick up where it "
                    "stopped")
    how = c.add_mutually_exclusive_group()   # --join opens no page
    how.add_argument("--join", action="store_true",
                     help="for another computer: use the App one of yours made, with a key of this computer's own")
    how.add_argument("--port", type=_port, help=PORT_HELP)
    cmd("setup", "install what this computer needs: on Windows, the features its systems need first (Windows "
               "Sandbox for Windows jobs, the Hypervisor Platform for Linux jobs; elevated, once; then reboot); for "
               "Windows jobs, the tools; for Linux jobs, the sbx template (on a Linux computer, KVM, the kvm group "
               "and lingering first); for macOS jobs, Tart and its base VM; for arm64 Linux jobs on a Mac, once "
               "[service] systems names linux-arm64, their sbx template")
    c = cmd("app", "create runshed's GitHub App in your browser, store one you have, or remove a stored one; one "
                   "App serves one account's repos, so an organization's repos need an App of its own (--org)")
    c.epilog = (f"The App's permissions: {_github_store.PERMISSIONS_TEXT}. Pull requests is only for cancelling a "
                "queued run whose pull request has a merge conflict ([service] cancel_conflicted_runs): an App "
                "without it works, and runshed test says how to add it.")
    how = c.add_mutually_exclusive_group()   # storing an App opens no page
    how.add_argument("--app-id", type=int, help="an App you have: its ID")
    how.add_argument("--remove", type=int, metavar="ID",
                     help="delete a stored App's key from this computer (an ID that isn't stored lists the Apps that "
                          "are); stop the service first. With the last App, the service is removed too")
    how.add_argument("--port", type=_port, help=PORT_HELP)
    c.add_argument("--key", type=Path, metavar="PEM", help="an App you have: a private key for this computer")
    c.add_argument("--name", help="the name the new App is offered under (default: [github] app_name, and for an "
                                  "organization's App, with -<organization> after it)")
    c.add_argument("--org", metavar="ORGANIZATION",
                   help="create the App of this organization, for its repos (you need to be one of its owners)")
    cmd("start", "start the service (and run it at your sign-in, or at boot on Linux): it gives queued jobs "
               "single-use runners; in a container, run serve instead")
    cmd("stop", "stop the service, or a serve that runs in the foreground: its VMs are deleted, and jobs wait "
              "(or go to GitHub's runners, with the fallback on)")
    cmd("restart", "stop, then start the service (after changing a setting); checks first, so a service that "
                   "couldn't start again keeps running")
    c = cmd("status", "the service, its heartbeat and its VMs")
    c.add_argument("--json", action="store_true", help="as JSON")
    c = cmd("test", "check the settings, the App, the repos and this computer, then boot a fresh VM on each "
                    "system and check what a job in it can and can't reach")
    c.add_argument("--no-probe", action="store_true", help="skip the VMs: only the settings, the App, the repos, this "
                                                             "computer and the service")
    c.add_argument("--workflow", action="store_true",
                   help=f"also run the probe workflow ({PROBE_WORKFLOW}) and the languages workflow "
                        f"({LANGUAGES_WORKFLOW}) in [github] probe_repo, through GitHub")
    c = cmd("repo", "check a repo is set up to run its jobs here, or print what to change so it is")
    repo = c.add_subparsers(dest="repo_command", metavar="<repo command>", required=True)
    r = repo.add_parser("check", help="check a repo is private and served here, and (in a local clone) that its "
                                      "jobs run here: a plain runs-on with runshed's label where the fallback is "
                                      "off, the pick job's answer where it's on; it changes nothing",
                        description="Check a repo is private and served here, and (in a local clone) that its jobs "
                                    "run here: a plain runs-on with runshed's label for a system whose fallback is "
                                    "off, the pick job's answer for one whose fallback is on. Where the pick job is "
                                    "used or needed, also check the repo can call the pick workflow. It changes "
                                    "nothing.")
    r.add_argument("repo", type=_repo_name, metavar="OWNER/NAME", help="the repo on GitHub")
    r.add_argument("--path", type=Path, default=Path("."), metavar="CLONE",
                   help="a local clone of it, for its workflow files (default: this folder)")
    r = repo.add_parser("add", help="repo check, then print what to change in each workflow for its jobs to run "
                                    "here: each job's runs-on, and the pick job where the fallback is on; it edits "
                                    "nothing",
                        description="Run repo check, then print what to change in each workflow for its jobs to "
                                    "run here: each job's runs-on, plain with runshed's label for a system whose "
                                    "fallback is off, from the pick job (with its needs, and the pick job to add) "
                                    "for one whose fallback is on. It edits nothing: paste the changes in yourself.")
    r.add_argument("repo", type=_repo_name, metavar="OWNER/NAME", help="the repo on GitHub")
    r.add_argument("--path", type=Path, default=Path("."), metavar="CLONE",
                   help="a local clone of it, whose workflow files to read (default: this folder)")
    c = cmd("config", "print the settings this tool reads, checked")
    c.add_argument("--json", action="store_true", help="as JSON")
    cmd("serve", "run the service in the foreground, logging to standard output as well as its file: what start "
               "runs in the background, and a container's command (it stops on SIGTERM, Ctrl+C or runshed stop)")
    # For maintainers, in a checkout (it writes the package's defaults): unlisted
    c = cmd("pin", "for maintainers: pin each tool's newest release and each base image's newest build, each at "
                   "least 14 days old, with its sha256 (with GITHUB_TOKEN set, it uses it for GitHub's API)",
            listed=False)
    c.add_argument("--dry-run", action="store_true", help="print the pins, don't write them (with --checksums: fail "
                                                          "on each sha256 that isn't its version's)")
    c.add_argument("--checksums", action="store_true", help="keep the versions, and write each tool's sha256 for "
                                                            "its version (after Renovate changed a version)")
    sub._choices_actions = [a for a in sub._choices_actions if a.help != argparse.SUPPRESS]
    return p


def _repo_name(text: str) -> str:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", text):
        raise argparse.ArgumentTypeError(f"'{text}' is not owner/name")
    return text


def _port(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,5}", text) or not 1 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError(f"'{text}' is not a port: a number from 1 to 65535")
    return int(text)


def _has_browser(environ: Mapping[str, str] | None = None, platform: str = sys.platform) -> bool:
    """Whether opening a browser here would show it to you: not over SSH, nor on Linux without a desktop, where
    Python may start a text browser that takes over the terminal."""
    environ = os.environ if environ is None else environ
    if environ.get("SSH_CONNECTION") or environ.get("SSH_TTY"):
        return False
    return not platform.startswith("linux") or bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))


def _open_browser(url: str) -> None:
    if _has_browser():
        webbrowser.open(url)


class Printer:
    def __init__(self, out: TextIO, quiet: bool) -> None:
        self.out = out
        self.quiet = quiet

    def __call__(self, line: Line) -> None:
        if self.quiet and line.level not in (Level.WARN, Level.FAIL):
            return
        print(line.render(), file=self.out, flush=True)


def _print_tables(found: dict[str, Any], out: TextIO, parent: str = "") -> None:
    """The settings as TOML-like lines: [table] key = value."""
    values = {k: v for k, v in found.items() if not isinstance(v, dict)}
    if values and parent:
        print(f"[{parent}]", file=out)
    for key, value in values.items():
        print(f"{key} = {json.dumps(value)}", file=out)
    for key, value in found.items():
        if isinstance(value, dict) and key != "files":
            _print_tables(value, out, f"{parent}.{key}" if parent else key)


def _message(text: str, err: TextIO, kind: str = "") -> None:
    """A message about the run, on standard error: runshed: error: <text>, runshed: warning: <text>, or without a
    kind a note, runshed: <text>. Each line of text gets the form."""
    for line in text.splitlines():
        print(f"{PROG}: {kind + ': ' if kind else ''}{line}", file=err, flush=True)


def _settings_note(settings: Settings) -> str:
    if settings.config is None:
        return (f"settings: the defaults in {settings.defaults} (no config.toml: --config, {CONFIG_ENV_VAR}, or one in "
                f"the home folder)")
    return f"settings: {settings.config} on top of {settings.defaults}"


def _print_status(status: dict[str, Any], out: TextIO) -> None:
    running = ("not running" if not status["running"] else
               "running, starting: its first pass over the repos" if status["phase"] == "starting" else "running")
    service = (f"{status['service']}: {status['task'] or 'none'}" if status["service"] else
               "no service here: runshed serve in the foreground")
    print(f"service       {running} ({service})", file=out)
    beat = status["heartbeat_seconds_ago"]
    print(f"heartbeat     {f'{beat} s ago' if beat is not None else 'none'} "
          f"(older than {status['stale_seconds']} s counts as off)", file=out)
    print(f"serves        {', '.join(status['systems'])} jobs of {repos_from(status['repos_filter'])}", file=out)
    print(f"repos         {', '.join(status['repos']) or 'none now'}", file=out)
    print(f"fallback      {fallback_words(status['fallback'])}", file=out)
    for system, why in status["ready"].items():
        print(f"{system:<13} {'ready' if why is None else why}", file=out)
    for slot in status["slots"]:
        print(f"vm            {slot['name']}: {slot['phase']}{' for ' + slot['repo'] if slot['repo'] else ''}",
              file=out)
    print(f"log           {status['log']}", file=out)


def _create_app(app: Runshed, args: argparse.Namespace, out: TextIO, report: Report) -> int:
    org: str | None = getattr(args, "org", None)
    if args.app_id is not None or args.key is not None:
        if args.app_id is None or args.key is None:
            raise SettingsError(["give both --app-id and --key, or neither (to create the App)"])
        if org is not None:
            raise SettingsError(["--org is for creating an App: a stored App's account comes from GitHub"])
        info = app.connect_app(args.app_id, args.key)
        report.good(f"stored App {info.slug} of {info.owner} (ID {args.app_id}) in {app.data_dir}")
        return 0
    if org is not None and not re.fullmatch(r"[A-Za-z0-9-]{1,39}", org):
        raise SettingsError([f"'{org}' is not an organization's name"])
    name = args.name or (app.settings.app_name if org is None else f"{app.settings.app_name}-{org}"[:34])
    account = "your account" if org is None else org
    created: list[int] = []

    def on_code(code: str) -> str:
        try:
            app_id, install_url = app.app_from_manifest(code)
        except Exception as error:
            raise RunshedError(f"The App was created on GitHub, but taking it over failed ({error}). Delete it "
                               f"at {_github_store.apps_url(org)} and run runshed app again") from error
        created.append(app_id)
        return install_url

    print(f"""runshed gets its own GitHub App for {account}, which only makes runners, reads jobs and reads
pull requests ({_github_store.PERMISSIONS_TEXT}; no webhook).
GitHub opens with its settings filled in: check the name ({name}; names are global, so change it there if it's
taken) and click Create GitHub App.""", file=out)
    with ManifestPage(lambda redirect: _github_store.manifest(name, redirect), on_code,
                      _github_store.new_app_url(org), args.port or 0) as page:
        if _has_browser():
            print(f"    If no browser opens, go to {page.url}", file=out, flush=True)
        else:
            print(f"""    This computer seems to have no browser. On one that has, run this:
      ssh -L {page.port}:127.0.0.1:{page.port} <user>@<this computer>
    and leave it open. Then go to {page.url} in that computer's browser.""", file=out, flush=True)
        _open_browser(page.url)
        page.wait(timeout=30 * 60)
    report.good(f"created the App (ID {created[0]}) and stored its key in {app.data_dir}")
    print(f"""Your browser is on its install page now: install it on {account}, on the private repos whose jobs should
run here (and probe_repo); come back to that page to add or remove one. It can't be installed anywhere else: another
organization's repos need an App of their own (runshed app --org <organization>). Another computer gets its own
key: generate one on the App's settings page, then run there: runshed app --app-id {created[0]} --key <file>""",
          file=out)
    return 0


APPS_URL = _github_store.APPS_URL
JOIN_WAIT_SECONDS = 30 * 60


def _join(app: Runshed, out: TextIO, report: Report, *, ask: Callable[[str], str] = input,
          downloads: Path | None = None, open_url: Callable[[str], object] = _open_browser,
          clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep) -> None:
    """Gives this computer its own key of an App another computer made. GitHub makes a key only in the browser, so
    this opens the page, picks up the .pem it downloads, checks it, stores it, and deletes the download."""
    folder = downloads or Path.home() / "Downloads"
    started = clock()
    print(f"""This computer uses the App one of your other computers made, with a key of its own. In GitHub's list of
your Apps ({APPS_URL}, which opens now if this computer has a browser), open
runshed's App, and under Private keys click Generate a private key. runshed picks up the .pem your browser
downloads to {folder}.""", file=out, flush=True)
    open_url(APPS_URL)
    key: Path | None = None
    while key is None:
        found = [p for p in folder.glob("*.pem") if p.is_file() and p.stat().st_mtime >= started - 2]
        if found:
            key = max(found, key=lambda p: p.stat().st_mtime)
            sleep(1)   # the browser may still be writing it
        elif clock() - started > JOIN_WAIT_SECONDS:
            raise RunshedError(f"no .pem came to {folder} within {JOIN_WAIT_SECONDS // 60} minutes: run runshed "
                               "app --app-id <id> --key <file> with one you have")
        else:
            sleep(1)
    report.good(f"found {key.name}")
    text = ask("The App's ID (on the same page, under About): ").strip()
    if not text.isdigit():
        raise SettingsError([f"'{text}' isn't an App ID: it's a number, on the App's page under About"])
    info = app.connect_app(int(text), key)
    key.unlink(missing_ok=True)
    report.good(f"stored this computer's key of App {info.slug} of {info.owner} (ID {text}) in {app.data_dir}, and "
                "deleted the download")


def _init(app: Runshed, out: TextIO, report: Report, *, join: bool = False, port: int | None = None,
          debug: bool = False) -> int:
    """setup, app, start and test, in order. Each step skips what's done, so it picks up where it stopped.
    join: the App comes from another computer of yours, with a key of this one's own. port: of the page that
    creates the App. debug: as start's."""
    if app.setup(report, elevate=True, keep_going=True):
        report.say("Reboot, then run runshed init again: it picks up from here.")
        return 0
    report.section("GitHub App")
    if not _github_store.stored(app.data_dir) and join:
        _join(app, out, report)
    elif not _github_store.stored(app.data_dir):
        _create_app(app, argparse.Namespace(app_id=None, key=None, name=None, org=None, port=port), out, report)
    else:
        for info in app.github().apps():
            report.good(f"App {info.slug} of {info.owner}, stored in {app.data_dir}")
    if app.running():
        report.section("Service")
        report.good("running (runshed restart after changing a setting)")
    elif app.has_service:
        app.start(report, debug=debug)
    else:
        report.section("Service")
        report.warn("not running, and systemd doesn't run this computer (as in a container): start runshed serve, "
                    "as the container's command")
    app.test(report)
    pages = "\n".join(f"     {info.owner}'s: {_github_store.install_url(info.slug)}" for info in app.github().apps())
    print(f"""
Next, for each private repo whose jobs should run here:
  1. Install its owner's App on it:
{pages}
     An organization's repos need an App of its own, once: runshed app --org <organization>.
  2. In a clone of it: runshed repo add <owner/name>, and paste in what it prints.
On another computer of yours: runshed init --join.""", file=out)
    return 0 if report.ok else 1


Factory = Callable[[Settings, Path], Runshed]   # the settings and the home folder


def run(args: argparse.Namespace, home: Path, out: TextIO, err: TextIO, factory: Factory,
        on_serve: Callable[[], None]) -> int:
    """Runs a command. on_serve: called when serve starts to serve (Runshed.serve's on_start)."""
    def note(text: str) -> None:
        if not args.quiet:
            _message(text, err)

    settings = load_settings(args.config, home)
    if args.command == "config":
        if args.json:
            print(json.dumps(tables(settings), indent=2), file=out)
        else:
            note(_settings_note(settings))
            _print_tables(tables(settings), out)
        return 0
    if args.command not in ("serve", "pin") and not getattr(args, "json", False):
        note(_settings_note(settings))
    app = factory(settings, home)
    report = Report(Printer(out, args.quiet))
    debug = debug_wanted(DEBUG_ENV_VAR)   # for the service too, which start hands it to; --verbose is this run's only
    match args.command:
        case "init":
            return _init(app, out, report, join=args.join, port=args.port, debug=debug)
        case "setup":
            if app.setup(report):
                return 0
            first = "" if _github_store.stored(app.data_dir) else "runshed app (once), then "
            start = "runshed start" if app.has_service else "runshed serve (the container's command)"
            report.say(f"Next: {first}{start} and runshed test")
        case "app" if args.remove is not None:
            if args.key is not None or args.name is not None or args.org is not None:
                raise SettingsError(["--remove takes only the App's ID, not --key, --name or --org"])
            app.remove_app(report, args.remove)
        case "app":
            return _create_app(app, args, out, report)
        case "start":
            app.start(report, debug=debug)
        case "stop":
            app.stop(report)
        case "restart":
            app.restart(report, debug=debug)
        case "status":
            status = app.status()
            if args.json:
                print(json.dumps(status, indent=2), file=out)
            else:
                _print_status(status, out)
            return 0
        case "test":
            app.test(report, probe=not args.no_probe, workflow=args.workflow)
        case "repo" if args.repo_command == "check":
            app.repo_check(report, args.repo, args.path.resolve())
        case "repo":
            text = app.repo_add(report, args.repo, args.path.resolve())
            if text:
                print(f"\n{text}", end="", file=out)
            elif report.ok:
                print("\nNothing to change: no job is left on GitHub's runners.", file=out)
        case "pin":
            target = _config.pin_target(DEFAULTS, PROG)
            # GITHUB_TOKEN: CI's, so its requests to GitHub's API aren't limited by the runner's address
            app.pin(target, dry_run=args.dry_run, report=report, checksums=args.checksums,
                    github_token=os.environ.get("GITHUB_TOKEN") or None)
        case "serve":
            app.serve(on_start=on_serve)
    return 0 if report.ok else 1


def _factory(settings: Settings, home: Path) -> Runshed:
    return Runshed(settings, SubprocessRunner(), UrllibHttp(), home)


def main(argv: Sequence[str] | None = None, factory: Factory = _factory,
         out: TextIO | None = None, err: TextIO | None = None) -> int:
    """Runs the command line. Returns the exit code: 0 ok, 1 something failed, 2 usage, 130 stopped with Ctrl+C."""
    screen, trace = out or sys.stdout, err or sys.stderr   # None under pythonw, which has neither
    out, err = cast(TextIO, Printed(screen)), cast(TextIO, Printed(trace))
    args = build_parser().parse_args(argv)
    # A full path: the service, which start hands it to, runs in another folder. ~ too, where no shell replaced it
    home = Path(os.path.expanduser(args.home or home_dir(APP_NAME, HOME_ENV_VAR))).absolute()
    verbose = args.verbose or debug_wanted(DEBUG_ENV_VAR)
    run_log = RunLog(home, args.command, debug=verbose, trace=trace if verbose else None)
    log.info(f"{PROG} {_version()}, Python {platform.python_version()}, {platform.platform()}: "
             f"{shlex.join([PROG, *(sys.argv[1:] if argv is None else argv)])}")
    if run_log.problem:
        _message(run_log.problem, err, "warning")
    try:
        code = run(args, home, out, err, factory, lambda: run_log.to_service(screen))
    except RunshedError as e:
        _message(str(e), err, "error")
        code = 1
    except KeyboardInterrupt:
        print(file=err)   # off the line the terminal shows ^C on
        _message("stopped", err)
        code = 130
    except Exception as e:   # a bug: the log has where, or without one the screen
        log.exception("an error nobody expected")
        if run_log.path is None and not verbose:
            traceback.print_exc(file=err)
        _message(f"{type(e).__name__}: {e}", err, "error")
        code = 1
    if code == 1 and run_log.path is not None:
        _message(f"the log is {run_log.path}", err)
    log.info(f"exit {code}")
    run_log.close()
    return code
