#!/usr/bin/env bash
# Builds the base VM each macOS job's VM is cloned from. runshed setup runs it as root (sudo, through the Tart
# guest agent) in a throwaway clone of the pinned image ([macos] image), then keeps that clone.
#   build.sh <runner version> <runner sha256> <dns servers, comma-separated>
# Everything it downloads is checked against its pinned sha256. It adds the Actions runner, points DNS at public
# servers (softnet blocks the Mac, which the VM would otherwise ask) and turns off every way into the VM but the guest
# agent, which only the Mac can reach.
set -euo pipefail
runner_version=$1 runner_sha256=$2 dns=$3
user=admin   # the image's user: passwordless sudo, as on GitHub's macOS runners
home=/Users/$user
work=$(mktemp -d)
cd "$work"

# Public DNS servers on every network service (a disabled one is listed with a * in front), first: softnet blocks
# the Mac, which the VM asks until then
IFS=, read -r -a servers <<< "$dns"
networksetup -listallnetworkservices | tail -n +2 | sed 's/^\*//' | while IFS= read -r service; do
  networksetup -setdnsservers "$service" "${servers[@]}"
done

fetch() {  # url file sha256
  curl -fsSL --retry 3 -o "$2" "$1"
  echo "$3  $2" | shasum -a 256 --check --quiet -
}

# The Actions runner, in the user's home: it writes its work folder and logs next to itself
fetch "https://github.com/actions/runner/releases/download/v${runner_version}/actions-runner-osx-arm64-${runner_version}.tar.gz" \
  runner.tar.gz "$runner_sha256"
rm -rf "$home/actions-runner"
install -d -o "$user" -g staff "$home/actions-runner"
tar -xzf runner.tar.gz -C "$home/actions-runner"
chown -R "$user:staff" "$home/actions-runner"
# Checked as the user it runs as: run as root, it would leave its log folder (_diag) to root
sudo -u "$user" "$home/actions-runner/bin/Runner.Listener" --version

# No way in but the guest agent: SSH and Screen Sharing off from the next boot (each job's VM). launchd writes this
# to disk a little later, so wait for it: stopped sooner, the base VM would keep them on.
overrides=/private/var/db/com.apple.xpc.launchd/disabled.plist
for service in com.openssh.sshd com.apple.screensharing; do
  launchctl disable "system/$service"
done
for _ in $(seq 60); do
  if [ "$(defaults read "$overrides" com.openssh.sshd 2>/dev/null)" = 1 ] &&
     [ "$(defaults read "$overrides" com.apple.screensharing 2>/dev/null)" = 1 ]; then
    break
  fi
  sleep 1
done
[ "$(defaults read "$overrides" com.openssh.sshd)" = 1 ]
[ "$(defaults read "$overrides" com.apple.screensharing)" = 1 ]
# Onto the disk now: runshed shuts this VM down next, and a VM cut off before macOS wrote it would keep them on
sync

cd /
rm -rf "$work"
echo "base ready"
