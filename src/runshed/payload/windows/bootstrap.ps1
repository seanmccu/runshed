# Runs inside a fresh Windows Sandbox as SYSTEM (wsb exec --run-as System), started by runshed for one job.
# It cuts the sandbox off from private networks and this computer's public address, makes a standard user, and runs
# the GitHub Actions runner as that user until its one job is done. It exits non-zero only when it failed itself:
# run.cmd exits 0 whatever the job did (GitHub has the job's result), and starts the runner again after a
# self-update. With -Probe (runshed test) it runs probe.ps1 as that user instead, and exits with its code.
# Windows PowerShell 5.1: the sandbox has nothing else.
# -Block: this computer's public IPv4 addresses, looked up by runshed just before (_public.py). -PublicPorts (with
# -Probe): those addresses' ports that answered from the host, as address:port, for probe.ps1 to try.
param(
    [string]$JitConfig,
    [switch]$Probe,
    [string]$Dns = '1.1.1.1,8.8.8.8',
    [string]$Block = '',
    [string]$PublicPorts = ''
)
$ErrorActionPreference = 'Stop'
if (-not $Probe -and -not $JitConfig) { throw 'give -JitConfig, or -Probe' }
if (-not $Block) { throw 'give -Block: the public addresses no job may reach' }
$blocked = @($Block -split ',' | ForEach-Object { [System.Net.IPAddress]::Parse($_).ToString() })
if ($PublicPorts -notmatch '^[0-9.:,]*$') { throw "-PublicPorts takes address:port, ...: $PublicPorts" }
$tools = 'C:\ci-tools'
$runnerDir = 'C:\actions-runner'
$user = 'runner'
$task = 'ci-runner'
$git = "$env:ProgramFiles\Git"
$rust = 'C:\rust'

# Git for Windows onto the sandbox's own disk, in the background while the rest is set up: from the mapped tools folder
# each git command takes about three times as long, and a job runs many. One tar (setup makes it), as its thousands
# of files take far longer to copy one by one. Where GitHub's Windows runners have it; a standard user can't change it
New-Item -ItemType Directory $git -Force | Out-Null
$unpack = Start-Process "$env:SystemRoot\System32\tar.exe" "-xf $tools\git\files.tar -C `"$git`"" -WindowStyle Hidden -PassThru
$null = $unpack.Handle   # without it, ExitCode stays empty once it's done

# 0. With -Probe: which of the host's ports answer before the rules below, for probe.ps1 to try after them. On another
#    machine a port the probe tries may have nothing behind it, and then a check that nothing answered proves nothing.
#    (runshed test's own listener is on the host's localhost only, out of a sandbox's reach either way: _listener.py.)
$hostPorts = @()
if ($Probe) {
    $gateway = (Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Select-Object -First 1).NextHop
    foreach ($port in 135, 139, 445, 3389, 5985) {
        $client = New-Object System.Net.Sockets.TcpClient
        try { if ($client.ConnectAsync($gateway, $port).Wait(2000) -and $client.Connected) { $hostPorts += $port } }
        catch { }
        $client.Dispose()
    }
}

# 1. Network: public DNS servers, then nothing out to private, link-local or tailnet (CGNAT) addresses: not the
#    host, not the home network, not the tailnet. The rules are the machine's; a standard user can't change them.
Set-NetFirewallProfile -All -Enabled True -DefaultInboundAction Block -DefaultOutboundAction Allow
foreach ($adapter in Get-NetAdapter | Where-Object Status -eq 'Up') {
    Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses ($Dns -split ',')
}
Clear-DnsClientCache
$private = '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '100.64.0.0/10', 'fc00::/7', 'fe80::/10'
New-NetFirewallRule -DisplayName 'runshed: no private networks' -Direction Outbound -Action Block `
    -RemoteAddress $private | Out-Null
#    Nor this computer's public address: a router with NAT loopback sends a connection to it back home, to the router
#    itself or to a port forward, which may trust it as a client on the home network
New-NetFirewallRule -DisplayName 'runshed: not the public address' -Direction Outbound -Action Block `
    -RemoteAddress $blocked | Out-Null

# 2. A standard user, not an administrator, so a job can't undo the rules above
$password = 'Ci1!' + [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N').ToUpper()
$secure = ConvertTo-SecureString $password -AsPlainText -Force
New-LocalUser -Name $user -Password $secure -PasswordNeverExpires -AccountNeverExpires | Out-Null
Add-LocalGroupMember -Group 'Users' -Member $user
#    A scheduled task runs as the user, which needs the right to log on as a batch job
$sid = (New-Object System.Security.Principal.NTAccount($user)).Translate(
    [System.Security.Principal.SecurityIdentifier]).Value
$inf = 'C:\Windows\Temp\ci-rights.inf'
secedit /export /cfg $inf /areas USER_RIGHTS | Out-Null
if ($LASTEXITCODE -ne 0) { throw "secedit /export failed ($LASTEXITCODE)" }
$rights = Get-Content $inf
if ($rights -match '^SeBatchLogonRight') {
    $rights = $rights -replace '^(SeBatchLogonRight = .*)$', "`$1,*$sid"
} else {
    $rights = $rights -replace '^\[Privilege Rights\]$', "[Privilege Rights]`r`nSeBatchLogonRight = *$sid"
}
Set-Content $inf $rights -Encoding Unicode
secedit /configure /db C:\Windows\Temp\ci-rights.sdb /cfg $inf /areas USER_RIGHTS | Out-Null
if ($LASTEXITCODE -ne 0) { throw "secedit /configure failed ($LASTEXITCODE)" }

# 3. Windows PowerShell runs scripts, as on GitHub's Windows runners: the runner runs each step as a script.
#    (An execution policy isn't a security boundary.) PowerShell 7's own default, RemoteSigned, already does.
#    The value Set-ExecutionPolicy writes; it would also fail here, as this script runs with Bypass.
Set-ItemProperty 'HKLM:\SOFTWARE\Microsoft\PowerShell\1\ShellIds\Microsoft.PowerShell' ExecutionPolicy Unrestricted

# 4. The runner in a folder the user can write; git and Git Bash (unpacked above), and PowerShell 7, uv and Node.js
#    (read-only from the host) on the PATH; rustup; the NuGet provider
Copy-Item "$tools\runner" $runnerDir -Recurse
icacls $runnerDir /grant "${user}:(OI)(CI)M" | Out-Null
$path = [Environment]::GetEnvironmentVariable('Path', 'Machine')
#    git\bin has bash.exe, for shell: bash (the runner looks for it on the PATH, as on GitHub's Windows runners)
#    Node.js's zip has one folder, node-v<version>-win-x64
$node = (Get-ChildItem "$tools\node" -Directory | Select-Object -First 1).FullName
[Environment]::SetEnvironmentVariable('Path', "$tools\pwsh;$git\cmd;$git\bin;$tools\uv;$node;$path",
    'Machine')
#    rustup, without a toolchain, as on GitHub's Windows runners: a job installs the one it needs (rustup toolchain
#    install). The GNU toolchain is the default, as the MSVC one needs Visual Studio's linker, which the sandbox hasn't.
#    In a folder the user can write, as its toolchains go there too; its own updates off, so the pin decides
New-Item -ItemType Directory $rust -Force | Out-Null
$env:CARGO_HOME = "$rust\cargo"
$env:RUSTUP_HOME = "$rust\rustup"
& "$tools\rustup\rustup-init.exe" -y --no-modify-path --default-toolchain none --default-host x86_64-pc-windows-gnu |
    Out-Null
if ($LASTEXITCODE -ne 0) { throw "installing rustup failed ($LASTEXITCODE)" }
& "$rust\cargo\bin\rustup.exe" set auto-self-update disable | Out-Null
if ($LASTEXITCODE -ne 0) { throw "turning off rustup's updates failed ($LASTEXITCODE)" }
icacls $rust /grant "${user}:(OI)(CI)M" | Out-Null
[Environment]::SetEnvironmentVariable('CARGO_HOME', $env:CARGO_HOME, 'Machine')
[Environment]::SetEnvironmentVariable('RUSTUP_HOME', $env:RUSTUP_HOME, 'Machine')
[Environment]::SetEnvironmentVariable('Path', "$rust\cargo\bin;$([Environment]::GetEnvironmentVariable('Path', 'Machine'))",
    'Machine')
#    The NuGet provider, where Windows PowerShell's PowerShellGet looks for it: Install-Module works without asking
$provider = "$tools\nuget\Microsoft.PackageManagement.NuGetProvider.dll"
$providers = "$env:ProgramFiles\PackageManagement\ProviderAssemblies\nuget\$((Get-Item $provider).VersionInfo.FileVersion)"
New-Item -ItemType Directory $providers -Force | Out-Null
Copy-Item $provider $providers

$unpack.WaitForExit()
if ($unpack.ExitCode -ne 0) { throw "unpacking Git for Windows failed ($($unpack.ExitCode))" }

# 5. The runner, as the user, for one job (or the probe's checks); wait for it
if ($Probe) {
    $arguments = "-NoProfile -ExecutionPolicy Bypass -File $tools\probe.ps1"
    if ($hostPorts) { $arguments += " -HostPorts $($hostPorts -join ',')" }   # -File passes quotes on as they are
    if ($PublicPorts) { $arguments += " -PublicPorts $PublicPorts" }
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments -WorkingDirectory $runnerDir
} else {
    $action = New-ScheduledTaskAction -Execute "$runnerDir\run.cmd" -Argument "--jitconfig $JitConfig" `
        -WorkingDirectory $runnerDir
}
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $task -Action $action -Settings $settings -User $user -Password $password `
    -RunLevel Limited | Out-Null
Start-ScheduledTask -TaskName $task
Start-Sleep -Seconds 5
while ((Get-ScheduledTask -TaskName $task).State -eq 'Running') { Start-Sleep -Seconds 5 }
exit (Get-ScheduledTaskInfo -TaskName $task).LastTaskResult
