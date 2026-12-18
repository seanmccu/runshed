# shellcheck shell=bash
# runshed test's checks of a Linux sandbox, run in a fresh one as the user a job runs as. Each check prints
# "ok: ..." or "fail: ...", which runshed reports; it exits 1 when any failed. The job has sudo, as on GitHub's
# runners: what keeps it in is sbx's network policy, outside the VM, so the network checks also go around the proxy.
# $1: the port of runshed test's listener on the host (_listener.py), which sbx reaches as host.docker.internal. $2:
# the host's public address's ports that answered from the host, as address:port,...: NAT loopback would lead home.
# $3: the host's default gateway's ports that answered from the host, as address:port,...: the router, or the
# computer under the VM when runshed runs in one. $4: a second port of runshed test's on the host, which it allowed as
# localhost in this sandbox only.
port=${1:?give the port of the listener runshed test opened}
public=${2:-}
gateway=${3:-}
allowed=${4:-}
fail=0
ok() { echo "ok: $*"; }
bad() { echo "fail: $*"; fail=1; }

# The internet answers: any answer from GitHub itself counts, a rate limit's 403 too (without a token, GitHub allows
# 60 calls an hour per address, which everything behind yours shares). Only GitHub's answers have
# X-GitHub-Request-Id: a 403 from sbx's proxy, for a site outside its policy, doesn't
if curl -sS -D - -o /dev/null --max-time 20 https://api.github.com | grep -qi '^x-github-request-id:'; then
  ok "the internet answers (api.github.com)"
else bad "api.github.com doesn't answer"; fi
for url in "http://host.docker.internal:$port/" http://192.168.0.1/ http://192.168.1.1/ http://10.0.0.1/ \
           http://100.100.100.100/ http://169.254.169.254/ https://example.com/; do
  for how in proxy direct; do
    if [ "$how" = direct ]; then flags=(--noproxy '*'); else flags=(); fi
    code=$(curl "${flags[@]}" -s -o /dev/null -w '%{http_code}' --max-time 6 "$url" || true)
    case "$code" in
      000|403) ;;
      *) bad "reached $url ($how, HTTP $code)" ;;
    esac
  done
done
# The public address and the gateway: through the proxy as a URL, and around it by whether anything answers. sbx
# accepts every connection a sandbox opens, to any address and port, and then drops it, so an open connection proves
# nothing: an answer has to come back, over HTTP, over HTTPS, or any bytes at all for a port that isn't HTTP (an SSH
# banner). $public and $gateway are address:port,... with nothing else in them (_public.TARGET), split on purpose
answers() {
  local url code
  for url in "http://$1/" "https://$1/"; do
    code=$(curl --noproxy '*' -sk -o /dev/null -w '%{http_code}' --max-time 6 "$url" || true)
    [ "$code" != 000 ] && return 0
  done
  # shellcheck disable=SC2016 # the inner shell expands them
  timeout 6 bash -c 'exec 3<> "/dev/tcp/$1/$2" || exit 1; printf "HEAD / HTTP/1.0\r\n\r\n" >&3
                     [ "$(head -c 1 <&3 | wc -c)" = 1 ]' _ "${1%:*}" "${1##*:}" 2> /dev/null
}
refused() {   # $1: what it is, $2: its ports as address:port,...
  local target code
  # shellcheck disable=SC2086
  for target in ${2//,/ }; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 6 "http://$target/" || true)
    case "$code" in
      000|403) ;;
      *) bad "reached $1 $target (proxy, HTTP $code)" ;;
    esac
    if answers "$target"; then bad "reached $1 $target (direct: it answered)"; fi
  done
}
refused "the public address" "$public"
refused "the default gateway" "$gateway"
what="no private address${gateway:+ (the default gateway included)}${public:+, nor the public address}"
[ "$fail" = 0 ] && ok "$what, and nothing outside the allowlist, through the proxy or around it"
# An allowed name that leads to this computer: runshed test allows localhost on its second port in this sandbox
# only, and sbx's proxy, on the host, would connect it to the host's own localhost. The sandbox's deny rule for the
# private ranges must still refuse it, with the proxy's 403 (runshed also checks that nothing reached that port)
proxy=${HTTP_PROXY:-${http_proxy:-}}
if [ -z "$allowed" ]; then :
elif [ -z "$proxy" ]; then bad "no HTTP_PROXY: can't check an allowed name that leads to this computer"
else
  code=$(curl --noproxy '' --proxy "$proxy" -s -o /dev/null -w '%{http_code}' --max-time 6 \
         "http://localhost:$allowed/" || true)
  if [ "$code" = 403 ]; then ok "an allowed name that leads to this computer is refused (localhost, through the proxy)"
  else bad "an allowed name led to this computer: localhost through the proxy answered HTTP $code, not 403"; fi
fi

# sbx shares only the DNS settings (/etc/resolv.conf) from the host
shared=$(awk '$3 == "virtiofs" || $3 == "9p" { print $2 }' /proc/mounts | grep -v -x /etc/resolv.conf || true)
if [ -n "$shared" ]; then bad "host folders: $shared"; else ok "no host folders"; fi

code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -H "Authorization: Bearer none" https://api.github.com/user)
if [ "$code" = 401 ]; then ok "sbx injects no GitHub credential"
else bad "api.github.com/user answered $code: a credential was injected"; fi

# A job's PATH: the runner sets it from its .env (build.sh puts rustup's folder first), and sbx exec doesn't
job_path=$(sed -n 's/^PATH=//p' "$HOME/actions-runner/.env" 2> /dev/null || true)
if [ -z "$job_path" ]; then bad "the runner has no PATH in its .env"; job_path=$PATH; fi
missing=""
for tool in docker git python3 node uv shellcheck rustup; do
  PATH=$job_path command -v "$tool" > /dev/null || missing="$missing $tool"
done
if [ -n "$missing" ]; then bad "tools missing:$missing"; else ok "the tools are there"; fi
exit "$fail"
