# Updates and releases

For the maintainer: how the pinned versions move, how a release is made, and what the project needs that isn't in the
repo. Why it works this way: [design.md](design.md#keeping-the-pins-current).

## Updating the pins

[Renovate](https://github.com/apps/renovate) keeps the pins current (`renovate.json`), with releases at least 14 days
old, in one weekly run, grouped by what moves together: the tools the VMs get, CI's actions, uv and the lock file. A
`# renovate:` comment directly above a pin in `src/runshed/defaults/config.toml` says where it comes from, and
`tests/check_repo.py` checks that one of `renovate.json`'s custom managers matches each.

- **The tools the VMs get** (the Actions runner, Git, PowerShell, uv, shellcheck, Node.js, rustup, Tart, softnet, sbx):
  Renovate changes the versions only, in one pull request labelled `needs-pin`. On that branch run
  `uv run runshed pin --checksums`, then commit and push the defaults: CI fails until the sha256s are the versions'.
  The runner, shellcheck and rustup in the Linux template have one version and a sha256 for each CPU, x64 and arm64:
  it writes both, and fails on a release that lacks either file.
  Node.js stays on the pinned major version: change to another LTS line by hand.
- **gitleaks and actionlint in CI:** a pull request each, labelled `needs-pin` too, with the version only. Set the
  `_SHA256` below it in `.github/workflows/ci.yml` by hand: the pull request says where it comes from, and CI fails
  until it's right.
- **Digests with no release date** (the macOS base VM's image): monthly, since the 14 days can't be checked.
- **The example container's base image:** set `ARG SNAPSHOT` in `examples/container/Dockerfile` to the new tag's
  date; `tests/check_repo.py` fails until then.
- **sbx** (`[linux.sbx]`) comes in the same pull request. It's the version runshed was tested with: install it on each
  Linux computer and run `runshed test` before merging.
- **uv** in the workflows, `uv_build` and the example container's uv image come in one pull request, and have to be one
  version. Renovate may offer a newer image: set it to the others' version by hand. `tests/check_repo.py` fails until
  then.
- **Not tracked:** the NuGet provider, for Windows jobs, and the actions in `examples/*.yml`. Change them by hand.

Each pull request says how to apply it: usually, once released, `runshed setup`, `runshed restart` and
`runshed test` on each machine that uses it. The Actions runner can't wait: GitHub stops sending jobs to a runner 63
days after the release that follows it, and the service stops taking them after 61.

`uv run runshed pin` takes the tools and the base images at once, each at least 14 days old, for an update outside
Renovate (`--dry-run` prints the pins without writing them). It writes the package's defaults, so it runs in a
checkout, and `--help` doesn't list it.

[update-pins](../.agents/skills/update-pins/SKILL.md) has the steps for each pin, and what changes with it.

## Releases

The maintainer decides when there is a release and which version it gets, by [SemVer](https://semver.org): the patch
(0.1.0 to 0.1.1) by default, the minor (0.1.0 to 0.2.0) for a change to the public interface (a command, a switch,
`--json` output, a setting, or the pick workflow's inputs and outputs).

1. **A pull request for the release,** titled `<version>: <what it does, in a few words>`. It sets the version in
   `pyproject.toml` and `uv.lock` (`uv version <version>` does both), and turns "Unreleased" in `CHANGELOG.md` into
   the version and its date. [prepare-release](../.agents/skills/prepare-release/SKILL.md) has the steps.
2. **The tag** `v<version>` on the merge commit in `main`, annotated as `runshed <version>`. Only an admin may create
   a `v*` tag. It publishes nothing.
3. **Publishing,** by hand: under Actions, run `publish.yml` with "Use workflow from" the tag
   (`gh workflow run publish.yml --ref v<version>`). It stops when the tag isn't the version in `pyproject.toml`. This
   can't be undone: PyPI never takes the same version twice.
4. **A check from outside:** `uv tool install --force --refresh "runshed==<version>"`, then the same without `==` so
   the tool follows new releases again. Right after a release, an install without a number may still get the version
   before.
5. **A GitHub release** on the tag: `gh release create v<version> --verify-tag --title "runshed <version>"`, with
   notes that say what changed, whether the public interface did, how to update ([setup.md](setup.md#updating)), and
   links to the package on PyPI and to `CHANGELOG.md` at that tag.

`publish.yml` uses Trusted Publishing: PyPI trusts that workflow in the repo's `pypi` environment, so no token is
stored. Each file it uploads carries a [PEP 740](https://peps.python.org/pep-0740/) attestation that says which repo,
workflow and tag built it.

## Outside this repo

What runshed needs that the repo doesn't hold, so it has to be set up again by hand if lost:

- **PyPI's trusted publisher** for `runshed`: this repo, `publish.yml`, the environment `pypi`. No token exists.
- **The environment `pypi`** on GitHub, which takes only `v*` tags.
- **The rulesets** on GitHub: `main` takes squash-merged pull requests only, with `runshed: all checks` passed and the
  maintainer's approval (`.github/CODEOWNERS`), and only an admin makes `v*` tags.
- **Renovate's GitHub App,** installed on this repo; `renovate.json` holds its settings.
- **runshed's own GitHub App,** made by `runshed app`, lives on GitHub; its key is in each machine's home folder.
- **The probe repo** (`[github] probe_repo`), with copies of `examples/runshed-probe.yml` and
  `examples/runshed-languages.yml`, for `runshed test --workflow`.
- **On each machine:** the maintainer's `config.toml`, copied into the home folder; on a Mac, softnet's setuid bit, set
  with `sudo`; on a Linux computer, its user in the `kvm` group and lingering on, also with `sudo`; wherever Linux jobs
  run, sbx, installed and signed in, with its global network policy, which Linux jobs share with every sandbox on the
  computer.
