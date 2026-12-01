$ErrorActionPreference = "Stop"
$hash = [System.Security.Cryptography.SHA256]::Create()
try { $key = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($PSScriptRoot.ToLowerInvariant()))).Replace('-', '') }
finally { $hash.Dispose() }
$stopped = $false

foreach ($port in 4174..4190) {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 1
    } catch {
        continue
    }
    if ($health.workspaceId -ne $key -or $health.analysisApi -ne $true) { continue }

    $connection = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $connection) { continue }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($connection.OwningProcess)"
    if (-not $process -or $process.CommandLine -notmatch "server.py") {
        Write-Warning "端口 $port 返回了本项目健康信息，但进程身份无法确认；未结束任何进程。"
        continue
    }
    Stop-Process -Id $process.ProcessId
    Write-Host "已停止本项目的地图服务（端口 $port）。"
    $stopped = $true
}

if (-not $stopped) { Write-Host "没有发现由此项目运行的新版地图服务。旧版或其他程序未作修改。" }
