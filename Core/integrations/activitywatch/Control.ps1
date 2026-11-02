param([ValidateSet('Pause','Resume','Status','Uninstall')][string]$Action='Status')
$ErrorActionPreference='Stop'
$target=Join-Path $env:LOCALAPPDATA 'AhsanOSDigitalBridge'
$runtime=Get-Content -LiteralPath (Join-Path $target 'runtime.json') -Raw | ConvertFrom-Json
if($Action -eq 'Uninstall'){
 if((Read-Host 'Revoke this collector and remove its login entry? Existing cloud/ActivityWatch records will be retained. Type YES') -cne 'YES'){exit}
 & $runtime.python (Join-Path $target 'bridge.py') revoke
 if($LASTEXITCODE -ne 0){Write-Host 'Could not revoke online. Revoke this device from the dashboard; do not assume its token is invalid.'}
 New-Item -ItemType File -Path (Join-Path $target 'STOP') -Force | Out-Null
 Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'AhsanOSDigitalBridge' -ErrorAction SilentlyContinue
 # Retain the installation and encrypted buffer, rather than deleting user evidence.
 Write-Host 'Collector will stop within 60 seconds; login entry removed. Encrypted local files and Start menu controls are retained for recovery. ActivityWatch is untouched. No Obsidian writer was started.'
}else{
 & $runtime.python (Join-Path $target 'bridge.py') $Action.ToLowerInvariant()
 if($Action -eq 'Resume'){
  Remove-Item -LiteralPath (Join-Path $target 'STOP') -ErrorAction SilentlyContinue
  Start-Process -FilePath $runtime.pythonw -ArgumentList @(('"'+(Join-Path $target 'bridge.py')+'"'),'run') -WindowStyle Hidden
 }
}
Read-Host 'Press Enter to close'
