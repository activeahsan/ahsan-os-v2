[CmdletBinding()]
param(
    [ValidateRange(0, 3600)]
    [int]$TestSeconds = 0
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$Core = "C:\Users\BaSiT_CoMpUtEr'S\Desktop\Ahsan OS\Core"
$Python = Join-Path $Core '.venv\Scripts\python.exe'
$App = Join-Path $Core 'app.py'
$DataDir = Join-Path $Core 'data'
$LogDir = Join-Path $DataDir 'logs'
$Log = Join-Path $LogDir 'autostart.log'
$StateFile = Join-Path $DataDir 'ahsan_os_supervisor.json'
$StopRequest = Join-Path $DataDir 'ahsan_os.stop'
$MutexName = 'Local\AhsanOS_Core_Supervisor_4F716A8D'
$MaxLogBytes = 5MB
$ScriptStartedAt = Get-Date

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

function Write-Log {
    param([Parameter(Mandatory = $true)][string]$Message)

    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    try {
        Add-Content -LiteralPath $Log -Value "[$stamp] $Message" -Encoding UTF8
    }
    catch {
        # A logging failure must not take down the supervisor.
    }
}

function Rotate-LogIfNeeded {
    try {
        if ((Test-Path -LiteralPath $Log -PathType Leaf) -and
            ((Get-Item -LiteralPath $Log).Length -ge $MaxLogBytes)) {
            $archive = "$Log.1"
            Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
            Move-Item -LiteralPath $Log -Destination $archive -Force
        }
    }
    catch {
        # Continue with the existing log if rotation is temporarily unavailable.
    }
}

function Write-State {
    param(
        [Parameter(Mandatory = $true)][string]$Status,
        [Nullable[int]]$BotPid = $null
    )

    try {
        $state = [ordered]@{
            SupervisorPid = $PID
            BotPid = if ($null -eq $BotPid) { $null } else { [int]$BotPid }
            Status = $Status
            UpdatedAt = (Get-Date).ToString('o')
        }
        $temporary = "$StateFile.$PID.tmp"
        $state | ConvertTo-Json | Set-Content -LiteralPath $temporary -Encoding UTF8
        Move-Item -LiteralPath $temporary -Destination $StateFile -Force
    }
    catch {
        Write-Log "WARNING: Could not update the supervisor state file: $($_.Exception.Message)"
    }
}

function Remove-OwnedState {
    try {
        if (Test-Path -LiteralPath $StateFile -PathType Leaf) {
            $state = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json
            if ([int]$state.SupervisorPid -eq $PID) {
                Remove-Item -LiteralPath $StateFile -Force
            }
        }
    }
    catch {
        # A stale state file is harmless and will be replaced on the next start.
    }
}

function Test-StopRequested {
    return (Test-Path -LiteralPath $StopRequest -PathType Leaf)
}

function Test-ShouldStop {
    if (Test-StopRequested) {
        return $true
    }
    if (($TestSeconds -gt 0) -and (((Get-Date) - $ScriptStartedAt).TotalSeconds -ge $TestSeconds)) {
        return $true
    }
    return $false
}

function Wait-WithStopCheck {
    param([Parameter(Mandatory = $true)][int]$Seconds)

    for ($i = 0; $i -lt $Seconds; $i++) {
        if (Test-ShouldStop) {
            return $false
        }
        Start-Sleep -Seconds 1
    }
    return $true
}

function Test-TelegramHttps {
    $handler = $null
    $client = $null
    $request = $null
    $response = $null
    try {
        Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
        $handler = [System.Net.Http.HttpClientHandler]::new()
        $handler.UseProxy = $false
        $client = [System.Net.Http.HttpClient]::new($handler)
        $client.Timeout = [TimeSpan]::FromSeconds(8)
        $request = [System.Net.Http.HttpRequestMessage]::new(
            [System.Net.Http.HttpMethod]::Get,
            [Uri]'https://api.telegram.org/'
        )
        $response = $client.SendAsync(
            $request,
            [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead
        ).GetAwaiter().GetResult()
        return $true
    }
    catch {
        return $false
    }
    finally {
        if ($null -ne $response) {
            $response.Dispose()
        }
        if ($null -ne $request) {
            $request.Dispose()
        }
        if ($null -ne $client) {
            $client.Dispose()
        }
        if ($null -ne $handler) {
            $handler.Dispose()
        }
    }
}

function Wait-ForTelegram {
    Write-Log 'Checking real HTTPS connectivity to api.telegram.org before launching app.py.'
    Write-State -Status 'WaitingForTelegram'
    $attempt = 0

    while (-not (Test-ShouldStop)) {
        $attempt++
        $attemptStarted = Get-Date
        if (Test-TelegramHttps) {
            Write-Log 'Telegram API HTTPS handshake succeeded.'
            return $true
        }

        if (($attempt -eq 1) -or (($attempt % 6) -eq 0)) {
            Write-Log "Waiting for Proton VPN / Telegram connectivity (attempt $attempt)."
        }

        $elapsed = [int][Math]::Floor(((Get-Date) - $attemptStarted).TotalSeconds)
        $remaining = [Math]::Max(1, 10 - $elapsed)
        if (-not (Wait-WithStopCheck -Seconds $remaining)) {
            return $false
        }
    }

    return $false
}

function Get-AhsanAppProcesses {
    $pythonFullPath = [System.IO.Path]::GetFullPath($Python)
    $appPattern = '(?i)(?:^|[\\/\s"])app\.py(?:["\s]|$)'

    try {
        return @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
            Where-Object {
                $executableMatches = $false
                if (-not [string]::IsNullOrWhiteSpace($_.ExecutablePath)) {
                    try {
                        $candidatePath = [System.IO.Path]::GetFullPath($_.ExecutablePath)
                        $executableMatches = $candidatePath.Equals(
                            $pythonFullPath,
                            [System.StringComparison]::OrdinalIgnoreCase
                        )
                    }
                    catch {
                        $executableMatches = $false
                    }
                }

                $commandLine = [string]$_.CommandLine
                $appMatches = (-not [string]::IsNullOrWhiteSpace($commandLine)) -and (
                    ($commandLine.IndexOf($App, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) -or
                    ($commandLine -match $appPattern)
                )

                $executableMatches -and $appMatches
            })
    }
    catch {
        Write-Log "WARNING: Could not inspect existing Python processes: $($_.Exception.Message)"
        return @()
    }
}

function Start-AhsanApp {
    if ($App.Contains('"')) {
        throw 'The app.py path contains an unsupported quotation mark.'
    }

    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $Python
    $startInfo.Arguments = '"' + $App + '"'
    $startInfo.WorkingDirectory = $Core
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true

    $process = [System.Diagnostics.Process]::Start($startInfo)
    if ($null -eq $process) {
        throw 'Windows did not return a process object for app.py.'
    }
    return $process
}

function Stop-ExactAhsanProcess {
    param([Parameter(Mandatory = $true)][int]$ProcessId)

    $matching = @(Get-AhsanAppProcesses | Where-Object { [int]$_.ProcessId -eq $ProcessId })
    if ($matching.Count -eq 1) {
        Stop-Process -Id $ProcessId -Force -ErrorAction Stop
        Write-Log "Stopped Ahsan OS app.py PID $ProcessId after a supervisor stop request."
    }
}

$mutex = $null
$hasMutex = $false
$exitCode = 0

try {
    $mutex = New-Object System.Threading.Mutex($false, $MutexName)
    try {
        $hasMutex = $mutex.WaitOne(0, $false)
    }
    catch [System.Threading.AbandonedMutexException] {
        $hasMutex = $true
    }

    if (-not $hasMutex) {
        Write-Log 'A second supervisor launch was ignored because one is already running.'
        return
    }

    Rotate-LogIfNeeded
    Write-Log "Supervisor started (PID $PID)."

    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        Write-Log "ERROR: Virtual-environment Python was not found at $Python"
        $exitCode = 2
        return
    }
    Write-Log 'Virtual-environment Python found.'

    if (-not (Test-Path -LiteralPath $App -PathType Leaf)) {
        Write-Log "ERROR: app.py was not found at $App"
        $exitCode = 3
        return
    }
    Write-Log 'app.py found.'

    if (Test-Path -LiteralPath $StopRequest -PathType Leaf) {
        Remove-Item -LiteralPath $StopRequest -Force
        Write-Log 'Removed a stale maintenance stop request.'
    }

    Set-Location -LiteralPath $Core
    Write-Log "Working directory set to $Core"
    Write-State -Status 'Starting'

    $shortExitCount = 0
    $restartAttempt = 0

    while ($true) {
        if (Test-ShouldStop) {
            Write-Log 'Supervisor stop condition detected. Supervisor is exiting.'
            break
        }

        $existing = @(Get-AhsanAppProcesses)
        $process = $null

        if ($existing.Count -gt 0) {
            if ($existing.Count -gt 1) {
                Write-Log "WARNING: Found $($existing.Count) matching Ahsan OS app.py processes; no additional process will be started."
            }
            $selectedPid = [int]($existing | Sort-Object ProcessId | Select-Object -First 1).ProcessId
            $process = Get-Process -Id $selectedPid -ErrorAction Stop
            Write-Log "Existing Ahsan OS app.py detected at PID $selectedPid; monitoring it instead of starting a duplicate."
        }
        else {
            if (-not (Wait-ForTelegram)) {
                Write-Log 'Stop requested while waiting for Telegram connectivity.'
                break
            }

            # Close the small race where another launcher starts app.py during the network check.
            $existing = @(Get-AhsanAppProcesses)
            if ($existing.Count -gt 0) {
                $selectedPid = [int]($existing | Sort-Object ProcessId | Select-Object -First 1).ProcessId
                $process = Get-Process -Id $selectedPid -ErrorAction Stop
                Write-Log "Ahsan OS app.py appeared during the readiness check at PID $selectedPid; monitoring it instead of starting a duplicate."
            }
            else {
                $restartAttempt++
                $process = Start-AhsanApp
                Write-Log "app.py started successfully (PID $($process.Id), launch attempt $restartAttempt)."
            }
        }

        Write-State -Status 'Running' -BotPid $process.Id
        $runStarted = Get-Date
        $maintenanceStop = $false

        while (-not $process.WaitForExit(5000)) {
            if (Test-ShouldStop) {
                Write-Log 'Supervisor stop condition detected while app.py is running.'
                Stop-ExactAhsanProcess -ProcessId $process.Id
                $maintenanceStop = $true
                break
            }
        }

        if ($maintenanceStop) {
            break
        }

        $runSeconds = [int][Math]::Floor(((Get-Date) - $runStarted).TotalSeconds)
        $reportedExitCode = 'unavailable'
        try {
            $reportedExitCode = [string]$process.ExitCode
        }
        catch {
            # ExitCode can be unavailable for an attached process in rare races.
        }
        Write-Log "app.py PID $($process.Id) exited after $runSeconds seconds with code $reportedExitCode."

        if ($runSeconds -ge 300) {
            $shortExitCount = 0
        }
        else {
            $shortExitCount++
        }

        $backoffPower = [Math]::Min([Math]::Max($shortExitCount - 1, 0), 3)
        $restartDelay = [int][Math]::Min(60, 10 * [Math]::Pow(2, $backoffPower))
        Write-State -Status 'Restarting'
        Write-Log "Restart attempt will begin in $restartDelay seconds; Telegram reachability will be checked again first."

        if (-not (Wait-WithStopCheck -Seconds $restartDelay)) {
            Write-Log 'Maintenance stop request detected during restart delay.'
            break
        }
    }
}
catch {
    $exitCode = 1
    Write-Log "FATAL supervisor error: $($_.Exception.Message)"
}
finally {
    if ($hasMutex) {
        Remove-OwnedState
        try {
            $mutex.ReleaseMutex()
        }
        catch {
        }
    }
    if ($null -ne $mutex) {
        $mutex.Dispose()
    }
    if ($hasMutex) {
        Write-Log "Supervisor stopped (PID $PID, exit code $exitCode)."
    }
}

exit $exitCode
