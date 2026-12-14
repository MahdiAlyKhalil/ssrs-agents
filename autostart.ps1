# Starts the platform in the background, unless it is already running. Output goes to data\server.log.
#   .\autostart.ps1 -Install    start it every time this Windows account signs in (no admin rights needed)
#   .\autostart.ps1 -Remove     undo that
param([switch]$Install, [switch]$Remove)
$task = 'SSRS Analytics Team'

if ($Remove) { Unregister-ScheduledTask -TaskName $task -Confirm:$false; return }

if ($Install) {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $PSScriptRoot `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`""
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $me
    $trigger.Delay = 'PT30S'                                   # let the network come up before the share is mapped
    $who = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
    $set = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $who -Settings $set -Force `
        -Description 'Starts the SSRS Analytics Team platform at sign-in' -ErrorAction Stop
    return
}

$port = if ($env:PORT) { [int]$env:PORT } else { 8700 }
$up = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | Where-Object Port -eq $port
if ($up) { return }

Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force data | Out-Null
if (Test-Path data\server.log) { Move-Item data\server.log data\server.log.1 -Force }    # keep the previous run's log
cmd /c "powershell.exe -NoProfile -ExecutionPolicy Bypass -File run.ps1 > data\server.log 2>&1"
