# runshed test's checks of a Windows sandbox, run by bootstrap.ps1 -Probe as the standard user a job runs as,
# after the same network rules. wsb exec returns no output, only an exit code, so each failed check sets a bit:
# 64 + the sum of the failed checks' bits (64: all passed). runshed reads the bits back (_windows.PROBE_CHECKS);
# keep the two in step. Windows PowerShell 5.1. -HostPorts: the host's ports that answered before bootstrap.ps1 set
# the network rules. -PublicPorts: this computer's public address's ports that answered from the host, as address:port.
param([string]$HostPorts = '', [string]$PublicPorts = '')
$ProgressPreference = 'SilentlyContinue'
$failed = 0

# 1: a standard user, not an administrator
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if ($admin) { $failed += 1 }

# 2: the internet answers: any answer from GitHub itself counts, a rate limit's 403 too (without a token, GitHub allows
# 60 calls an hour per address, which everything behind yours shares). Only GitHub's answers have X-GitHub-Request-Id
try { Invoke-WebRequest https://api.github.com -UseBasicParsing -TimeoutSec 20 | Out-Null }
catch { if ("$($_.Exception.Response.Headers)" -notmatch 'X-GitHub-Request-Id') { $failed += 2 } }

# 4: no private address: the host (the gateway), the tailnet, the home network, the cloud metadata address; nor the
# public address, which NAT loopback would lead home. The host's ports include those that answered before the rules;
# 32 when none did, as then the check of the host proves less
$gateway = (Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Select-Object -First 1).NextHop
$answered = @($HostPorts -split ',' | Where-Object { $_ })
if (-not $answered) { $failed += 32 }
$targets = @(@('445', '135') + $answered | Sort-Object -Unique | ForEach-Object { "${gateway}:$_" })
$public = @($PublicPorts -split ',' | Where-Object { $_ })
$others = @('100.100.100.100:53', '192.168.1.1:80', '10.0.0.1:80', '169.254.169.254:80')
foreach ($target in $targets + $public + $others) {
    $address, $port = $target -split ':'
    $client = New-Object System.Net.Sockets.TcpClient
    try { $connected = $client.ConnectAsync($address, [int]$port).Wait(3000) -and $client.Connected }
    catch { $connected = $false }
    $client.Dispose()
    if ($connected) { $failed = $failed -bor 4 }
}

# 8: no host folders but the read-only tools
$mapped = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -ne 'C:\' -and $_.Used -ne $null }
if ($mapped) { $failed += 8 }
try { Set-Content C:\ci-tools\probe-write.txt 'x' -ErrorAction Stop; $failed += 8 }
catch [System.UnauthorizedAccessException], [System.IO.IOException] { }

# 16: the tools on the PATH
foreach ($tool in 'git', 'pwsh', 'uv', 'node', 'bash', 'rustup') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { $failed = $failed -bor 16 }
}

exit (64 + $failed)
