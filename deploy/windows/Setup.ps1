param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$core = Join-Path $repo 'Core'
$dashboard = Join-Path $repo 'Dashboard'
& $Python -c 'import sys; assert sys.version_info >= (3,13), "Python 3.13+ required"'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.13+ required' }
& node -e 'const [major,minor]=process.versions.node.split(String.fromCharCode(46)).map(Number);if(major<22||(major===22&&minor<13))process.exit(1)'
if ($LASTEXITCODE -ne 0) { throw 'Node.js 22.13+ required' }
if (-not (Test-Path -LiteralPath (Join-Path $core '.venv\Scripts\python.exe'))) {
    & $Python -m venv (Join-Path $core '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed' }
}
& (Join-Path $core '.venv\Scripts\python.exe') -m pip install -r (Join-Path $core 'requirements.lock.txt')
if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed' }
Push-Location $dashboard
try {
    $manager = (Get-Content -LiteralPath 'package.json' -Raw | ConvertFrom-Json).packageManager
    & npx --yes $manager install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw 'Dashboard dependency installation failed' }
} finally { Pop-Location }
Write-Output 'Dependencies installed. No database, API, worker, tunnel or scheduled task was activated.'
Write-Output 'Follow docs/OPERATIONS.md to recover data and complete the activation gate.'
