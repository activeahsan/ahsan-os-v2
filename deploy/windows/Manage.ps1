param(
    [ValidateSet('Start','Stop','Status','Restart','Backup','InstallStartup','InstallBackup')]
    [string]$Action='Status',
    [Parameter(Mandatory=$true)][string]$Manifest
)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$python=Join-Path $repo 'Core\.venv\Scripts\python.exe'
$hostScript=Join-Path $PSScriptRoot 'host.py'
$resolvedManifest=[IO.Path]::GetFullPath($Manifest)
$state=Split-Path -Parent $resolvedManifest
if ($Action -eq 'Stop' -or $Action -eq 'Restart') {
    & $python $hostScript stop --manifest $resolvedManifest
    for ($attempt=0;$attempt -lt 30;$attempt++) {
        $statusPath=Join-Path $state 'status.json'
        if ((Test-Path -LiteralPath $statusPath) -and (Get-Content -Raw -LiteralPath $statusPath | ConvertFrom-Json).stopped) { break }
        Start-Sleep -Seconds 1
    }
    if ($attempt -eq 30) { throw 'Stop was not verified; reconcile before restarting.' }
}
if ($Action -eq 'Start' -or $Action -eq 'Restart') {
    $arguments='"'+$hostScript+'" run --manifest "'+$resolvedManifest+'"'
    Start-Process -FilePath $python -ArgumentList $arguments -WindowStyle Hidden | Out-Null
    Write-Output 'Start requested. Use Status to verify; this is not a readiness receipt.'
} elseif ($Action -eq 'Status' -or $Action -eq 'Backup') {
    & $python $hostScript $Action.ToLowerInvariant() --manifest $resolvedManifest
    if ($LASTEXITCODE -ne 0) { throw 'Operation failed; no private output was printed.' }
} elseif ($Action -eq 'InstallStartup') {
    if (-not (Test-Path -LiteralPath $resolvedManifest)) { throw 'Verified runtime manifest required first.' }
    $pythonWindowless=Join-Path $repo 'Core\.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonWindowless)) { throw 'Windowless Python runtime is required.' }
    $arguments='"'+$hostScript+'" run --manifest "'+$resolvedManifest+'"'
    $existing=Get-ScheduledTask -TaskName 'AhsanOS-DesktopHost' -ErrorAction SilentlyContinue
    if ($existing -and ($existing.Actions.Count -ne 1 -or $existing.Actions[0].Arguments -ne $arguments)) { throw 'Existing startup task targets another configuration; review before replacing.' }
    $taskAction=New-ScheduledTaskAction -Execute $pythonWindowless -Argument $arguments -WorkingDirectory (Join-Path $repo 'Core')
    $trigger=New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
    $principal=New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName 'AhsanOS-DesktopHost' -Action $taskAction -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Write-Output 'Startup installed for this Windows user after sign-in, not before sign-in.'
} elseif ($Action -eq 'InstallBackup') {
    if (-not (Test-Path -LiteralPath $resolvedManifest)) { throw 'Verified runtime manifest required first.' }
    if ((Get-TimeZone).Id -ne 'Pakistan Standard Time') { throw 'Review backup time: Windows timezone is not Pakistan Standard Time.' }
    $pythonWindowless=Join-Path $repo 'Core\.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonWindowless)) { throw 'Windowless Python runtime is required.' }
    $arguments='"'+$hostScript+'" backup --manifest "'+$resolvedManifest+'"'
    $taskAction=New-ScheduledTaskAction -Execute $pythonWindowless -Argument $arguments -WorkingDirectory (Join-Path $repo 'Core')
    $trigger=New-ScheduledTaskTrigger -Daily -At '03:00'
    $principal=New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 15) -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName 'AhsanOS-DesktopBackup' -Action $taskAction -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
    Write-Output 'Encrypted local backup scheduled daily at 03:00 Asia/Karachi, while signed in; missed runs start when available. No upload or automatic deletion.'
}
