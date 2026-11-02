param([string]$PythonPath='', [int]$IdleSeconds=0)
$ErrorActionPreference='Stop'
if($IdleSeconds -ne 0 -and ($IdleSeconds -lt 60 -or $IdleSeconds -gt 1800)){throw 'IdleSeconds must be 60–1800.'}
$target=Join-Path $env:LOCALAPPDATA 'AhsanOSDigitalBridge'
if(!(Test-NetConnection 127.0.0.1 -Port 5600 -InformationLevel Quiet -WarningAction SilentlyContinue)){
 Write-Host 'Install/start ActivityWatch first (classic Windows installer). Keep it on localhost. Then run this setup again.'
 Start-Process 'https://docs.activitywatch.net/en/latest/getting-started.html'
 exit 1
}
$listeners=@(Get-NetTCPConnection -State Listen -LocalPort 5600 -ErrorAction Stop)
if(@($listeners | Where-Object {$_.LocalAddress -notin @('127.0.0.1','::1')}).Count){throw 'ActivityWatch is listening beyond loopback. Set its server address to localhost/127.0.0.1 and restart it before pairing.'}
if(!$PythonPath){
 $existing=Join-Path $env:USERPROFILE 'Desktop/Ahsan OS/Core/.venv/Scripts/python.exe'
 if(Test-Path -LiteralPath $existing){$PythonPath=$existing}
 else { $py=Get-Command py.exe -ErrorAction SilentlyContinue; if($py){$PythonPath=(& $py.Source -3 -c 'import sys;print(sys.executable)' 2>$null | Select-Object -First 1)} }
}
if(!$PythonPath -or !(Test-Path -LiteralPath $PythonPath)){throw 'Install Python 3.11+ (python.org), or rerun with -PythonPath pointing to an existing python.exe.'}
$PythonPath=(Resolve-Path -LiteralPath $PythonPath).Path
& $PythonPath -c 'import sys,sqlite3,ctypes;assert sys.version_info>=(3,11)'
if($LASTEXITCODE -ne 0){throw 'A working Python 3.11+ is required.'}
$pythonw=Join-Path (Split-Path -Parent $PythonPath) 'pythonw.exe'
if(!(Test-Path -LiteralPath $pythonw)){throw 'pythonw.exe is required for background operation.'}
Write-Host 'This separate bridge uploads minimized app names/domain-only time summaries for YOUR Windows user. No keystrokes, screenshots, page titles or full URLs. ActivityWatch keeps its own local data. No automatic XP.'
if((Read-Host 'Type YES to install and pair this collector for your own Windows account') -cne 'YES'){exit 0}
New-Item -ItemType Directory -Path $target -Force | Out-Null
foreach($file in @('bridge.py','Control.ps1','README.md')){Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path $target $file) -Force}
# This runtime reference starts only the bridge, never Core or Obsidian workers.
@{python=$PythonPath;pythonw=$pythonw} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $target 'runtime.json') -Encoding utf8
$acl=Get-Acl -LiteralPath $target
$acl.SetAccessRuleProtection($true,$false)
$identity=[Security.Principal.WindowsIdentity]::GetCurrent().User
$rule=New-Object Security.AccessControl.FileSystemAccessRule($identity,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
$acl.AddAccessRule($rule);Set-Acl -LiteralPath $target -AclObject $acl
& $PythonPath (Join-Path $target 'bridge.py') pair
if($LASTEXITCODE -ne 0){throw 'Pairing failed; nothing started. Recheck the owner-issued pairing credential.'}
if($IdleSeconds -eq 0){$IdleSeconds=[int](& $PythonPath (Join-Path $target 'bridge.py') idle-threshold)}
$awRoot=Join-Path $env:LOCALAPPDATA 'activitywatch'
$configs=@(Get-ChildItem -LiteralPath $awRoot -Recurse -File -Filter 'aw-watcher-afk.toml' -ErrorAction SilentlyContinue)
if($configs.Count -eq 1){
 $content=Get-Content -LiteralPath $configs[0].FullName -Raw
 $matches=[regex]::Matches($content,'(?m)^\s*#?\s*timeout\s*=\s*\d+[^\r\n]*$')
 if($matches.Count -eq 1){
  Copy-Item -LiteralPath $configs[0].FullName -Destination ($configs[0].FullName+'.before-ahsan-'+(Get-Date -Format yyyyMMddHHmmss))
  [IO.File]::WriteAllText($configs[0].FullName,[regex]::Replace($content,'(?m)^\s*#?\s*timeout\s*=\s*\d+[^\r\n]*$',('timeout = '+$IdleSeconds)),(New-Object Text.UTF8Encoding($false)))
  Write-Host "Idle threshold configured to $IdleSeconds seconds. Restart ActivityWatch once to apply it. No absence inference is made."
 }else{Write-Host "Set timeout = $IdleSeconds in ActivityWatch's aw-watcher-afk config, then restart ActivityWatch. Existing ambiguous config was not changed."}
}else{Write-Host "ActivityWatch defaults to 180 seconds. For another threshold, use its tray > config folder > aw-watcher-afk.toml, then restart ActivityWatch."}
$startup='HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
if((Read-Host 'Start this bridge at your Windows login? Y/N') -match '^[Yy]$'){
 New-Item -Path $startup -Force | Out-Null
 New-ItemProperty -Path $startup -Name 'AhsanOSDigitalBridge' -PropertyType String -Value ('"'+$pythonw+'" "'+(Join-Path $target 'bridge.py')+'" run') -Force | Out-Null
}
$menu=Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs/Ahsan OS Digital Activity'
New-Item -ItemType Directory -Path $menu -Force | Out-Null
$shell=New-Object -ComObject WScript.Shell
foreach($action in @('Pause','Resume','Status','Uninstall')){
 $shortcut=$shell.CreateShortcut((Join-Path $menu ($action+'.lnk')))
 $shortcut.TargetPath=Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
 $shortcut.Arguments='-NoProfile -ExecutionPolicy Bypass -File "'+(Join-Path $target 'Control.ps1')+'" -Action '+$action
 $shortcut.Save()
}
Remove-Item -LiteralPath (Join-Path $target 'STOP') -ErrorAction SilentlyContinue
Start-Process -FilePath $pythonw -ArgumentList @(('"'+(Join-Path $target 'bridge.py')+'"'),'run') -WindowStyle Hidden
Write-Host 'Installed. Start menu > Ahsan OS Digital Activity has Pause, Resume, Status and Uninstall. First completed intervals appear after roughly 10–15 minutes. Optional browser extension must NOT be enabled in private/incognito windows.'
Read-Host 'Press Enter to close'
