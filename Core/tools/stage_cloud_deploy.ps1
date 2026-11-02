$ErrorActionPreference = 'Stop'
$deploySource = Split-Path -Parent $PSScriptRoot
$deployTarget = Join-Path ([System.IO.Path]::GetTempPath()) ('ahsan-command-center-deploy-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $deployTarget | Out-Null
foreach ($deployFile in @('Dockerfile','requirements.txt','pyproject.toml','alembic.ini','railway.toml','web.py','conversation_state.py','start_api.sh','start_worker.sh','start_service.sh','.gitignore','.dockerignore','.railwayignore')) {
    Copy-Item -LiteralPath (Join-Path $deploySource $deployFile) -Destination $deployTarget
}
foreach ($deployFolder in @('ahsan_os','alembic')) {
    Copy-Item -LiteralPath (Join-Path $deploySource $deployFolder) -Destination $deployTarget -Recurse
}
$connectorTarget = Join-Path $deployTarget 'integrations/obsidian-sync'
New-Item -ItemType Directory -Path $connectorTarget -Force | Out-Null
foreach ($connectorFile in @('main.js','manifest.json','styles.css')) {
    Copy-Item -LiteralPath (Join-Path $deploySource ('integrations/obsidian-sync/' + $connectorFile)) -Destination $connectorTarget
}
Copy-Item -LiteralPath (Join-Path $deploySource 'integrations/activitywatch') -Destination (Join-Path $deployTarget 'integrations/activitywatch') -Recurse
Get-ChildItem -LiteralPath $deploySource -File -Filter '*.py' | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination $deployTarget
}
Write-Output $deployTarget
