param(
    [ValidateSet('Inspect','Stop')][string]$Action = 'Inspect',
    [Parameter(Mandatory=$true)][string]$Root,
    [int]$TargetId,
    [string]$StartedTicks,
    [string]$ExpectedCommandHash
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$taskRootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\')
$taskBoundary = $taskRootPath + '\'
$taskMarker = Join-Path $taskRootPath 'bundle.json'
if (!(Test-Path -LiteralPath $taskMarker -PathType Leaf)) { throw 'Missing portable bundle marker.' }
$taskMetadata = Get-Content -LiteralPath $taskMarker -Raw -Encoding UTF8 | ConvertFrom-Json
if ($taskMetadata.kind -ne 'cidaren4b-teacher' -or $taskMetadata.schema -ne 1) { throw 'Invalid portable bundle marker.' }
function Get-CommandHash([string]$Text) {
    $taskHash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($taskHash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text)))).Replace('-','').ToLowerInvariant() }
    finally { $taskHash.Dispose() }
}
function Test-OwnedExecutable($Process) {
    if (!$Process.ExecutablePath) { return $false }
    try { $taskExecutable = (Get-Item -LiteralPath $Process.ExecutablePath -ErrorAction Stop).FullName }
    catch { return $false }
    return $taskExecutable.StartsWith($taskBoundary,[StringComparison]::OrdinalIgnoreCase)
}
if ($Action -eq 'Inspect') {
    $taskListening = @(Get-NetTCPConnection -State Listen -ErrorAction Stop)
    $taskRows = @(Get-CimInstance Win32_Process | Where-Object { Test-OwnedExecutable $_ } | ForEach-Object {
        @{pid=[int]$_.ProcessId; parent=[int]$_.ParentProcessId; executable=(Get-Item -LiteralPath $_.ExecutablePath).FullName;
          command=$_.CommandLine; command_hash=(Get-CommandHash ([string]$_.CommandLine));
          listening_ports=@($taskListening | Where-Object OwningProcess -eq $_.ProcessId | Select-Object -ExpandProperty LocalPort -Unique);
          started_ticks=[string]$_.CreationDate.ToUniversalTime().Ticks}
    })
    ConvertTo-Json -InputObject $taskRows -Compress -Depth 4
    exit 0
}
$taskBoundProcess = Get-Process -Id $TargetId -ErrorAction SilentlyContinue
if (!$taskBoundProcess) { exit 0 }
try {
    $null = $taskBoundProcess.Handle
    if ($taskBoundProcess.HasExited) { exit 0 }
    $taskProcess = Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $TargetId) -ErrorAction SilentlyContinue
    if ($taskBoundProcess.HasExited) { exit 0 }
    if (!$taskProcess -or !(Test-OwnedExecutable $taskProcess) -or
        [string]$taskProcess.CreationDate.ToUniversalTime().Ticks -ne $StartedTicks -or
        (Get-CommandHash ([string]$taskProcess.CommandLine)) -ne $ExpectedCommandHash) { throw 'Process identity changed; no process stopped.' }
    $taskBoundProcess.Kill()
    if (!$taskBoundProcess.WaitForExit(10000)) { throw 'The verified process did not stop.' }
} finally { $taskBoundProcess.Dispose() }
