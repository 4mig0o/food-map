param([switch]$NoBrowser, [int[]]$Ports = (4174..4190))

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$expectedVersion = 'food-map-analysis-20261201-60'
$logDirectory = Join-Path $env:LOCALAPPDATA 'FoodMap\logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null

function Test-MapPortOpen([int]$Port) {
    $client = [System.Net.Sockets.TcpClient]::new()
    try { return $client.ConnectAsync('127.0.0.1', $Port).Wait(200) -and $client.Connected }
    catch { return $false } finally { $client.Dispose() }
}

function Get-MapHealth([int]$Port) {
    try {
        if (-not (Test-MapPortOpen $Port)) { return $null }
        return Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
    } catch { return $null }
}

function Test-CurrentMap($Health) {
    return $Health -and $Health.ok -eq $true -and $Health.appVersion -eq $expectedVersion -and $Health.analysisApi -eq $true -and $Health.workspaceId -eq $key
}

function Open-Map([int]$Port) {
    $url = "http://127.0.0.1:$Port/"
    Write-Host "Food map is ready: $url"
    if (-not $NoBrowser) {
        try { Start-Process $url } catch { Write-Warning "Open this address in your browser: $url" }
    }
}

# Serialize double clicks for this checkout, including readiness polling.
$hash = [System.Security.Cryptography.SHA256]::Create()
try { $key = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))).Replace('-', '') }
finally { $hash.Dispose() }
$mutex = [System.Threading.Mutex]::new($false, "Local\FoodMapLauncher-$key")
$locked = $false
try {
    try { $locked = $mutex.WaitOne(60000) } catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another launcher is starting. Wait and try again.' }
    if (-not (Test-Path -LiteralPath (Join-Path $root 'server.py'))) { throw "server.py is missing from $root" }
    foreach ($port in $Ports) {
        if (Test-CurrentMap (Get-MapHealth $port)) { Open-Map $port; exit 0 }
    }
    $pythonCommand = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) { $pythonArguments = @('-3', '-u', 'server.py') }
    else {
        $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
        $pythonArguments = @('-u', 'server.py')
    }
    if (-not $pythonCommand) { throw 'Python 3.10+ was not found. Install Python and try again.' }
    $pythonPath = $pythonCommand.Source
    $probeArguments = if ($pythonArguments[0] -eq '-3') { @('-3', '-c') } else { @('-c') }
    & $pythonPath @probeArguments 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'
    if ($LASTEXITCODE -ne 0) { throw "Python 3.10+ could not run: $pythonPath" }
    $port = $Ports | Where-Object { -not (Test-MapPortOpen $_) } | Select-Object -First 1
    if (-not $port) { throw 'All configured ports are occupied. No existing process was stopped.' }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $stdout = Join-Path $logDirectory "server-$port-$stamp.out.log"
    $stderr = Join-Path $logDirectory "server-$port-$stamp.err.log"
    $oldPort = $env:FOOD_MAP_PORT
    $oldEncoding = $env:PYTHONIOENCODING
    $env:FOOD_MAP_PORT = [string]$port
    $env:PYTHONIOENCODING = 'utf-8'
    try {
        $process = Start-Process -FilePath $pythonPath -ArgumentList $pythonArguments -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
    } finally {
        if ($null -eq $oldPort) { Remove-Item Env:FOOD_MAP_PORT -ErrorAction SilentlyContinue } else { $env:FOOD_MAP_PORT = $oldPort }
        if ($null -eq $oldEncoding) { Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue } else { $env:PYTHONIOENCODING = $oldEncoding }
    }
    Write-Host "Starting food map (PID $($process.Id)). Log: $stderr"
    $deadline = (Get-Date).AddSeconds(60)
    do {
        $process.Refresh()
        if ($process.HasExited) { break }
        if (Test-CurrentMap (Get-MapHealth $port)) { Open-Map $port; exit 0 }
        Start-Sleep -Milliseconds 400
    } while ((Get-Date) -lt $deadline)
    if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
    $details = [string](Get-Content -LiteralPath $stderr -Raw -Encoding UTF8 -ErrorAction SilentlyContinue)
    throw "Service did not become ready. Log: $stderr`n$($details.Trim())"
} catch {
    Write-Host "START FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Logs: $logDirectory"
    exit 1
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
