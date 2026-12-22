---
name: prepare-release
description: Prepare runshed's next release as a pull request, with the version, the changelog and what to run afterwards. Use only when the maintainer asks for a release. Never tags or publishes.
---

# Prepare a release

[Commits and branches](../../../AGENTS.md#commits-and-branches) has the rules: who decides the version, and what counts
as the public interface. Run every command from the top of the repo.

1. **See what it would contain.** Fetch, then compare the last tag with `main`:
   `git log --oneline "$(git describe --tags --abbrev=0 origin/main)..origin/main"`. Check that each change a user would
   notice has a line under Unreleased in `CHANGELOG.md`, with a link to its pull request, in the form that
   [Commits and branches](../../../AGENTS.md#commits-and-branches) describes. A bot's pull request, such as
   Renovate's, has no line of its own: add it. A line that is missing there may sit under the last release by mistake,
   when that one was merged just before the change: move it then. Note what each pull request's description says to
   run to apply it. Look at the open pull requests (`gh pr list`): one that is nearly ready may belong in this release.
2. **Propose the version and wait.** Give the next number and say why: what changed for users, and whether the public
   interface did. List the changes that haven't been tested on a machine, from what their pull requests say, and offer to
   test them first ([test-on-machines](../test-on-machines/SKILL.md)). Run every scenario of the live test on this
   computer, with `main` ([live-test](../live-test/SKILL.md)), and say what passed and which systems it didn't cover.
   Change nothing until the maintainer has answered with a number.
3. **Start a branch** from a fresh `main`, and change only these:
   - `uv version <version>`, which writes `pyproject.toml` and `uv.lock`. In `uv.lock` only runshed's own version may
     change.
   - `CHANGELOG.md`: the heading `## Unreleased` becomes `## <version> - <date>`, with today's date as `yyyy-mm-dd`. Add
     or move the lines step 1 found.
   - `README.md`, only where an install line names a version. Today none does.
4. **Run the checks** in `AGENTS.md`, and `uv lock --check`.
5. **Open the pull request** into `main`. Its title is `<version>: <what the release does, in a few words>`. Its
   description has:
   - why this number, and that the maintainer decided it;
   - what's in it: the changelog's lines;
   - what changed in the public interface, or that nothing did;
   - what was tested, on which systems, with the live test's report, and what still has to be tested before the tag;
   - what is left after the merge: the tag `v<version>` on `main`, `publish.yml` run by hand on that tag, the GitHub
     release, and what to run on each machine, from what step 1 noted. [Updating](../../../docs/setup.md#updating) has the commands, but
     `uv tool upgrade` stays on a build that was installed from a commit: there it's
     `uv tool install --force --refresh runshed`. Say which systems `runshed setup` builds something new for: those
     whose pins or payload changed.

**Stop there.** Never merge, tag, start `publish.yml` or make the GitHub release as part of this skill. A published
version can't be taken back: PyPI never accepts the same file twice.
