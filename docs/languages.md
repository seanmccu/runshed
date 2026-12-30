# Languages

Jobs set up their languages as they do on GitHub's runners: `actions/setup-python`, `setup-node`, `setup-go`,
`setup-java`, `setup-dotnet` and rustup download the toolchain during the job. This page says what that takes on each
system, and how to check it.

## Which sites Linux jobs reach

Windows and macOS jobs reach the internet, so they can download any toolchain. Linux jobs reach only what sbx's
global policy allows, and that leaves out some of these downloads (.NET's, NuGet, Adoptium's API for Temurin). So for
each language in `[service] languages`, runshed allows its sites in each Linux job's own sandbox, and in no other: a
rule for every sandbox would reach any agent's sandbox on the computer too. The sites include the language's package
registry, not only its toolchain, and `src/runshed/defaults/config.toml` lists them.

The default is `python`, `node`, `go`, `java`, `dotnet` and `rust`. List only the languages your jobs use; `[]`
allows nothing beyond sbx's policy. For a language runshed doesn't know, give its sites:

```toml
[service]
languages = ["python", "ruby"]

[languages.ruby]
sites = ["rubygems.org", "*.rubygems.org"]
```

A site is a public host name, or `*.` and a name for its subdomains. An address, a port or a local name
(`.local`, `.lan`, `.internal`, `.ts.net`) is refused, and each sandbox's deny rule keeps private addresses out
whatever a name leads to ([isolation.md](isolation.md#linux-jobs)). Adding a site loosens what Linux jobs reach only
by that site, for jobs on this computer. Run `runshed restart` after a change.

## Checking them

Copy `examples/runshed-languages.yml` to `.github/workflows/` in your probe repo (`[github] probe_repo`). It has a
job per language that sets it up as in the table below and builds something with a package from its registry.
`runshed test --workflow` runs it on each system served, with your languages, and says how long each one's setup
took. Started by hand with `runner: github`, it runs the same jobs on GitHub's hosted runners, to compare.

**On a Mac, it fails with the default languages:** Rust is one of them, and the macOS VM has no rustup
([below](#what-works-where)). To check the others, leave it out for that run:

```sh
RUNSHED_SERVICE_LANGUAGES="python node go java dotnet" runshed test --workflow
```

## What works where

With the usual setup steps, from that workflow's runs in December 2026 (the timings are in
[#23](https://github.com/seanmccu/runshed/issues/23)). Its Linux jobs were x64: an arm64 Linux job takes the same steps,
and needs a version of the language that has an arm64 build:

| Language | Linux | Windows | macOS |
|---|---|---|---|
| Python | `actions/setup-python` | **`setup-python` fails**: its installer needs an administrator, and jobs run as a standard user. Use `astral-sh/setup-uv` with `python-version`, and `activate-environment: true` when steps call `python`. uv itself is on the PATH too, for `uv python install` | `actions/setup-python` |
| Node | `actions/setup-node` | `actions/setup-node` (Node.js 22 is there already) | `actions/setup-node` |
| Go | `actions/setup-go` | `actions/setup-go` | `actions/setup-go` |
| Java | `actions/setup-java` and `gradle/actions/setup-gradle`. No Maven: a Maven project builds with its wrapper (`mvnw`) | same as Linux | same as Linux |
| .NET | `actions/setup-dotnet` | `actions/setup-dotnet` | `actions/setup-dotnet` |
| Rust | rustup, then `rustup toolchain install` | rustup, with the GNU toolchain as its default. An MSVC toolchain doesn't build: a sandbox has no Visual Studio linker | **fails**: the base VM has no rustup, which GitHub's macOS runners have |

Setup takes longer than on GitHub's runners, whose images already hold the toolchains: 8 to 36 s more on runshed,
while whole jobs came out about even. Downloading during the job is fast enough that runshed builds no languages
into its images.
