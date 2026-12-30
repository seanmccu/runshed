#!/usr/bin/env bash
# Builds the template each Linux job's sandbox is made from. runshed setup runs it as root in a throwaway sandbox
# made from the pinned base image ([linux] image), then saves that sandbox as the template.
#   build.sh <runner version> <runner sha256> <shellcheck version> <shellcheck sha256> <rustup version>
#            <rustup sha256> <the PATH a job's runner starts with>
# It builds for the CPU it runs on, x64 or arm64, whose builds' sha256s it's given. Everything it downloads is checked
# against its pinned sha256. It adds what GitHub's Ubuntu runners have and the base image lacks, and nothing that reaches
# the host: the sandbox's network stays sbx's policy, outside the VM.
set -euo pipefail
runner_version=$1 runner_sha256=$2 shellcheck_version=$3 shellcheck_sha256=$4
rustup_version=$5 rustup_sha256=$6 job_path=$7
[[ $job_path =~ ^[A-Za-z0-9_./:-]+$ ]] || { echo "not a PATH: $job_path" >&2; exit 1; }
case $(uname -m) in   # each project's own name for the CPU
  x86_64) runner_cpu=x64 cpu=x86_64 ;;
  aarch64) runner_cpu=arm64 cpu=aarch64 ;;
  *) echo "the Linux template is built for x64 and arm64 only, and this CPU is $(uname -m)" >&2; exit 1 ;;
esac
user=agent   # the base image's user: uid 1000, passwordless sudo, in the docker group (as on GitHub's runners)
home=/home/$user
work=$(mktemp -d)
cd "$work"

fetch() {  # url file sha256
  curl -fsSL --retry 3 -o "$2" "$1"
  echo "$3  $2" | sha256sum --check --quiet -
}

# The Actions runner, in the user's home: it writes its work folder and logs next to itself
fetch "https://github.com/actions/runner/releases/download/v${runner_version}/actions-runner-linux-${runner_cpu}-${runner_version}.tar.gz" \
  runner.tar.gz "$runner_sha256"
rm -rf "$home/actions-runner"
install -d -o "$user" -g "$user" "$home/actions-runner"
tar -xzf runner.tar.gz -C "$home/actions-runner"
chown -R "$user:$user" "$home/actions-runner"
# Checked as the user it runs as: run as root, it would leave its log folder (_diag) to root
sudo -u "$user" "$home/actions-runner/bin/Runner.Listener" --version

# The shellcheck binary
fetch "https://github.com/koalaman/shellcheck/releases/download/v${shellcheck_version}/shellcheck-v${shellcheck_version}.linux.${cpu}.tar.xz" \
  shellcheck.tar.xz "$shellcheck_sha256"
tar -xJf shellcheck.tar.xz
install -m 755 "shellcheck-v${shellcheck_version}/shellcheck" /usr/local/bin/shellcheck
shellcheck --version

# rustup, without a toolchain, in the user's home as on GitHub's runners (~/.cargo/bin): a job installs the toolchain
# it needs (rustup toolchain install). Its own updates are off, so the pin decides its version
fetch "https://static.rust-lang.org/rustup/archive/${rustup_version}/${cpu}-unknown-linux-gnu/rustup-init" \
  rustup-init "$rustup_sha256"
install -m 755 -o "$user" -g "$user" rustup-init "$home/rustup-init"   # $work is root's alone
sudo -u "$user" -H "$home/rustup-init" -y --no-modify-path --default-toolchain none
rm -f "$home/rustup-init"
sudo -u "$user" -H "$home/.cargo/bin/rustup" set auto-self-update disable
sudo -u "$user" -H "$home/.cargo/bin/rustup" --version

# The runner sets each line of its .env in its environment as it starts, and its jobs inherit it: the PATH a job
# starts with, with rustup's folder first
printf 'PATH=%s\n' "$home/.cargo/bin:$job_path" > "$home/actions-runner/.env"
chown "$user:$user" "$home/actions-runner/.env"

# pip install --user works, as on GitHub's runners (they drop the same marker)
rm -f /usr/lib/python3*/EXTERNALLY-MANAGED

cd /
rm -rf "$work"
echo "template ready"
