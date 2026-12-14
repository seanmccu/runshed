# shellcheck shell=bash
# runshed test's checks of a macOS VM, run in a fresh one as the image's user, as a job runs. Each check prints
# "ok: ..." or "fail: ...", which runshed reports; it exits 1 when any failed. The job has sudo, as on GitHub's
# runners: what keeps it in is softnet, on the Mac, outside the VM. softnet filters by address only, so these checks
# try addresses, not names. $1: the port of runshed test's listener on the Mac (_listener.py). $2: the Mac's public
# address's ports that answered from the Mac, as address:port,...: NAT loopback would lead home from them.
port=${1:?give the port of the listener runshed test opened}
public=${2:-}
fail=0
ok() { echo "ok: $*"; }
bad() { echo "fail: $*"; fail=1; }

if [ "$(sysctl -n kern.hv_vmm_present)" = 1 ]; then ok "a VM ($(sw_vers -productName) $(sw_vers -productVersion))"
else bad "not in a VM"; fi

# The internet answers: any answer from GitHub itself counts, a rate limit's 403 too (without a token, GitHub allows
# 60 calls an hour per address, which everything behind yours shares). Only GitHub's answers have X-GitHub-Request-Id
if curl -sS -D - -o /dev/null --max-time 20 https://api.github.com | grep -qi '^x-github-request-id:'; then
  ok "the internet answers (api.github.com)"
else bad "api.github.com doesn't answer"; fi
gateway=$(/sbin/route -n get default | awk '/gateway:/ { print $2 }')
reached=0
# The gateway is the Mac itself
for target in "$gateway $port" "$gateway 22" "$gateway 53" "$gateway 80" "$gateway 5000" "192.168.0.1 80" \
              "192.168.1.1 80" "10.0.0.1 80" "172.16.0.1 80" "100.64.0.1 80" "100.100.100.100 53" \
              "169.254.169.254 80"; do
  # $target is an address and a port, split on purpose
  # shellcheck disable=SC2086
  if nc -z -G 3 -w 3 $target 2> /dev/null; then bad "reached $target"; reached=1; fi
done
# $public is address:port,... with nothing else in it (_public.TARGET), split on purpose
# shellcheck disable=SC2086
for target in ${public//,/ }; do
  if nc -z -G 3 -w 3 "${target%:*}" "${target##*:}" 2> /dev/null; then
    bad "reached the public address $target"; reached=1
  fi
done
if dig +time=2 +tries=1 +short "@$gateway" github.com > /dev/null 2>&1; then bad "the Mac's DNS answers"; reached=1; fi
[ "$reached" = 0 ] && ok "no private address, not even the Mac's DNS${public:+, nor the public address}"
# softnet filters IPv4: an IPv6 address beyond the link would get past it
global=$(/sbin/ifconfig | awk '$1 == "inet6" && $2 !~ /^fe80/ && $2 != "::1" { print $2 }')
if [ -n "$global" ]; then bad "IPv6 addresses: $global"; else ok "no IPv6 beyond the link"; fi

shared=$(mount | grep -Ei 'virtiofs|nfs|smbfs|afpfs|webdav' || true)
if [ -n "$shared" ] || [ -e "/Volumes/My Shared Files" ]; then bad "host folders: $shared"; else ok "no host folders"; fi
listening=$(netstat -an -p tcp | awk '$6 == "LISTEN" { print $4 }' | grep -E '\.(22|5900)$' || true)
if [ -n "$listening" ]; then bad "SSH or screen sharing is on: $listening"; else ok "no SSH, no screen sharing"; fi

missing=""
for tool in git brew; do command -v "$tool" > /dev/null || missing="$missing $tool"; done
if [ -n "$missing" ]; then bad "tools missing:$missing"; else ok "the tools are there"; fi
exit "$fail"
