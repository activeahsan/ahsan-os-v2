$ErrorActionPreference = 'Stop'

$coreRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $coreRoot '.venv\Scripts\python.exe'
$logDirectory = Join-Path $coreRoot 'data\logs'
$logFile = Join-Path $logDirectory 'v2_backup.log'

New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
if (-not (Test-Path -LiteralPath $python)) {
    throw "Ahsan OS Python environment is missing: $python"
}

$started = Get-Date -Format 'yyyy-MM-ddTHH:mm:ssK'
try {
    $output = & $python -m tools.backup_v2 --tier auto 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw ($output -join [Environment]::NewLine)
    }
    Add-Content -LiteralPath $logFile -Value "$started success $($output -join ' ')"
} catch {
    Add-Content -LiteralPath $logFile -Value "$started failed $($_.Exception.Message)"
    throw
}

