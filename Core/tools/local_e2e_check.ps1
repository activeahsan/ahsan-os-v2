$ErrorActionPreference = 'Stop'

$runtime = "C:\Users\BaSiT_CoMpUtEr'S\.cache\codex-runtimes\codex-primary-runtime\dependencies"
$coreRoot = Split-Path -Parent $PSScriptRoot
$dashboardRoot = Join-Path (Split-Path -Parent $coreRoot) 'Dashboard'
$python = Join-Path $coreRoot '.venv\Scripts\python.exe'
$node = Join-Path $runtime 'node\bin\node.exe'
$logDirectory = Join-Path $coreRoot 'data\logs'
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
$dashboardOut = Join-Path $logDirectory 'dashboard_e2e.stdout.log'
$dashboardErr = Join-Path $logDirectory 'dashboard_e2e.stderr.log'

$env:CORE_SERVICE_SECRET = 'local-integration-test-secret'
$env:AHSAN_CORE_SERVICE_SECRET = 'local-integration-test-secret'
$env:AHSAN_CORE_URL = 'http://127.0.0.1:8765'
$env:Path = "$runtime\node\bin;$runtime\bin\fallback;$runtime\native\git\cmd;" + $env:Path

$api = $null
$dashboard = $null

function Stop-ProcessTree([int]$RootId) {
    $ids = @($RootId)
    do {
        $children = @(Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -in $ids -and $_.ProcessId -notin $ids } | Select-Object -ExpandProperty ProcessId)
        $new = @($children | Where-Object { $_ -notin $ids })
        $ids += $new
    } while ($new.Count -gt 0)
    [array]::Reverse($ids)
    foreach ($processId in $ids) {
        if (Get-Process -Id $processId -ErrorAction SilentlyContinue) {
            Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
        }
    }
}

try {
    $api = Start-Process -FilePath $python -ArgumentList '-m','uvicorn','ahsan_os.api:app','--host','127.0.0.1','--port','8765','--log-level','warning' -WorkingDirectory $coreRoot -WindowStyle Hidden -PassThru
    $dashboard = Start-Process -FilePath $node -ArgumentList '--import','./scripts/sites-env.mjs','./node_modules/wrangler/bin/wrangler.js','dev','--config','dist/server/wrangler.json','--local','--persist-to','.wrangler/state','--ip','127.0.0.1','--port','8787','--inspector-port','0','--var','AHSAN_CORE_URL:http://127.0.0.1:8765','--var','AHSAN_CORE_SERVICE_SECRET:local-integration-test-secret' -WorkingDirectory $dashboardRoot -WindowStyle Hidden -RedirectStandardOutput $dashboardOut -RedirectStandardError $dashboardErr -PassThru

    $health = $null
    foreach ($attempt in 1..30) {
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/healthz' -TimeoutSec 2
            if ($health.status -eq 'ok') { break }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (-not $health -or $health.status -ne 'ok') { throw 'Core did not become ready' }

    $headers = @{
        'oai-authenticated-user-id' = 'local-test-user'
        'oai-authenticated-user-email' = 'local-test@example.invalid'
    }
    $site = $null
    foreach ($attempt in 1..40) {
        try {
            $site = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8787/' -Headers $headers -TimeoutSec 2
            if ($site.StatusCode -eq 200) { break }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (-not $site -or $site.StatusCode -ne 200) {
        $diagnostic = if (Test-Path -LiteralPath $dashboardErr) { (Get-Content -LiteralPath $dashboardErr -Tail 10) -join ' ' } else { 'no diagnostic output' }
        throw "Dashboard did not become ready: $diagnostic"
    }

    $data = Invoke-RestMethod -Uri 'http://127.0.0.1:8787/api/core/today' -Headers $headers -TimeoutSec 10
    [pscustomobject]@{
        core_status = $health.status
        dashboard_status = $site.StatusCode
        operational_date = $data.operational_date
        timezone = $data.timezone
        metrics = $data.metrics.Count
        commitments = $data.commitments.Count
    } | ConvertTo-Json -Compress
} finally {
    if ($dashboard) { Stop-ProcessTree $dashboard.Id }
    if ($api -and -not $api.HasExited) { Stop-Process -Id $api.Id -Force -ErrorAction SilentlyContinue }
}
