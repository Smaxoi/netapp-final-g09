param(
    [ValidateRange(1, 65535)][int]$Port = 8000,
    [ValidateRange(2, 6)][int]$Players = 4,
    [ValidateRange(0, 6)][int]$Bots = 0,
    [ValidateRange(0, 2147483647)][int]$Games = 0
)

$ErrorActionPreference = 'Stop'
if ($Bots -gt $Players) { throw 'Bots must not exceed Players.' }
$repoRoot = Split-Path -Parent $PSScriptRoot
$pythonCommand = Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1
$pythonPath = $pythonCommand.Source

# Check availability without stopping or replacing an existing listener.
$portCheck = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Any, $Port)
$portCheck.ExclusiveAddressUse = $true
try {
    $portCheck.Start()
} catch {
    throw "TCP $Port is unavailable. Choose another port; existing services were not changed."
} finally {
    $portCheck.Stop()
}

$sessionName = 'server-{0}-{1}' -f $Port, ([Guid]::NewGuid().ToString('N').Substring(0, 10))
$sessionPath = Join-Path (Join-Path $repoRoot 'runtime') $sessionName
$null = New-Item -ItemType Directory -Path $sessionPath -Force
$stdoutPath = Join-Path $sessionPath 'stdout.txt'
$stderrPath = Join-Path $sessionPath 'stderr.txt'
$stdinPath = Join-Path $sessionPath 'stdin.txt'
[IO.File]::WriteAllBytes($stdinPath, [byte[]]@())
$metadataPath = Join-Path $sessionPath 'server.json'
$entryPath = Join-Path $repoRoot 'bc.py'
$logPath = Join-Path $repoRoot 'logs'
$serverArguments = @(
    '-X', 'utf8', '-u', ('"{0}"' -f $entryPath), 'server',
    '--host', '0.0.0.0', '--port', "$Port", '--players', "$Players",
    '--bots', "$Bots", '--games', "$Games", '--log-dir', ('"{0}"' -f $logPath)
)
$serverProcess = Start-Process -FilePath $pythonPath -ArgumentList $serverArguments `
    -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath -RedirectStandardInput $stdinPath

try {
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    $ready = $false
    do {
        $serverProcess.Refresh()
        if ($serverProcess.HasExited) {
            $detail = Get-Content -LiteralPath $stderrPath -Encoding UTF8 -Raw
            throw "Server exited during startup: $detail"
        }
        if (Test-Path -LiteralPath $stdoutPath) {
            $ready = [bool](Select-String -LiteralPath $stdoutPath -Encoding UTF8 `
                -Pattern '^BC/1\.0 server ' -Quiet)
        }
        if (-not $ready) { Start-Sleep -Milliseconds 100 }
    } until ($ready -or [DateTime]::UtcNow -ge $deadline)
    if (-not $ready) { throw 'Server did not report readiness within 10 seconds.' }

    [ordered]@{
        process_id = $serverProcess.Id
        started_at_utc = [DateTime]::UtcNow.ToString('o')
        executable = $pythonPath
        host = '0.0.0.0'
        port = $Port
        players = $Players
        bots = $Bots
        games = $Games
        stdout = $stdoutPath
        stderr = $stderrPath
        server_log_dir = $logPath
        external_connectivity_verified = $false
    } | ConvertTo-Json | Set-Content -LiteralPath $metadataPath -Encoding UTF8
    Write-Output "BC server running. PID=$($serverProcess.Id), TCP=$Port, players=$Players, bots=$Bots, games=$Games"
    Write-Output "Runtime metadata: $metadataPath"
    Write-Output 'No firewall or router settings were changed. Console start is unavailable in this background mode.'
} catch {
    # Only clean up the process created by this invocation.
    $serverProcess.Refresh()
    if (-not $serverProcess.HasExited) { Stop-Process -Id $serverProcess.Id -ErrorAction SilentlyContinue }
    throw
}
