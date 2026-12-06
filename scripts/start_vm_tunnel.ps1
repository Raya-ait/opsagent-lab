[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$opsRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$opsData = Join-Path $opsRoot 'data'
$opsConfig = Get-Content -LiteralPath (Join-Path $opsData 'vm-connection.json') -Raw | ConvertFrom-Json
$opsKey = Join-Path $opsRoot $opsConfig.identity_file
$opsKnownHosts = Join-Path $opsRoot $opsConfig.known_hosts_file
$opsSsh = (Get-Command ssh.exe -ErrorAction Stop).Source
$opsErrorLog = Join-Path $opsData 'vm-tunnel.stderr.log'
$opsOutputLog = Join-Path $opsData 'vm-tunnel.stdout.log'
$opsStatePath = Join-Path $opsData 'vm-tunnel-process.json'

Add-Type -AssemblyName System.Net.Http
$opsHttpHandler = [System.Net.Http.HttpClientHandler]::new()
$opsHttpHandler.UseProxy = $false
$opsHttp = [System.Net.Http.HttpClient]::new($opsHttpHandler)
$opsHttp.Timeout = [TimeSpan]::FromSeconds(2)

function Test-OpsTunnel {
    foreach ($opsUrl in @('http://127.0.0.1:18000/health', 'http://127.0.0.1:19090/-/ready', 'http://127.0.0.1:19093/-/ready')) {
        try {
            $opsResponse = $opsHttp.GetAsync($opsUrl).GetAwaiter().GetResult()
            $opsReady = $opsResponse.IsSuccessStatusCode
            $opsResponse.Dispose()
            if (-not $opsReady) { return $false }
        } catch { return $false }
    }
    return $true
}

try {
    if (Test-OpsTunnel) {
        Write-Output 'All three VM endpoints are already reachable.'
        Write-Output 'Platform: http://127.0.0.1:18000'
        return
    }
    if (-not (Test-Path -LiteralPath $opsKey)) {
        throw 'The project SSH key is unavailable to this Windows account. Use the password tunnel command in docs/VMWARE_STATUS.md.'
    }
    $opsArguments = @(
        '-N', '-T', '-i', ('"{0}"' -f $opsKey),
        '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
        '-o', 'StrictHostKeyChecking=yes', '-o', ('"UserKnownHostsFile={0}"' -f $opsKnownHosts),
        '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
        '-L', '127.0.0.1:18000:127.0.0.1:8000',
        '-L', '127.0.0.1:19090:127.0.0.1:9090',
        '-L', '127.0.0.1:19093:127.0.0.1:9093',
        ($opsConfig.user + '@' + $opsConfig.host)
    )
    $opsProcess = Start-Process -FilePath $opsSsh -ArgumentList $opsArguments -WindowStyle Hidden `
        -RedirectStandardError $opsErrorLog -RedirectStandardOutput $opsOutputLog -PassThru
    for ($opsAttempt = 0; $opsAttempt -lt 20; $opsAttempt++) {
        $opsProcess.Refresh()
        if ($opsProcess.HasExited) {
            $opsDetails = if (Test-Path -LiteralPath $opsErrorLog) { Get-Content -LiteralPath $opsErrorLog -Raw } else { '' }
            throw ('SSH exited before the tunnel was ready. ' + $opsDetails)
        }
        if (Test-OpsTunnel) {
            $opsState = [ordered]@{
                pid = $opsProcess.Id
                started_at_utc = $opsProcess.StartTime.ToUniversalTime().ToString('o')
                host = $opsConfig.host
                ports = @(18000, 19090, 19093)
                checked_at_utc = [DateTime]::UtcNow.ToString('o')
            }
            $opsState | ConvertTo-Json | Set-Content -LiteralPath $opsStatePath -Encoding UTF8
            Write-Output ('SSH tunnel started in the background. PID: ' + $opsProcess.Id)
            Write-Output 'Platform: http://127.0.0.1:18000'
            Write-Output 'Prometheus: http://127.0.0.1:19090'
            Write-Output 'Alertmanager: http://127.0.0.1:19093'
            return
        }
        Start-Sleep -Milliseconds 300
    }
    throw 'The background SSH process is running, but the endpoints are not ready. Check data/vm-tunnel.stderr.log.'
} finally {
    $opsHttp.Dispose()
    $opsHttpHandler.Dispose()
}
