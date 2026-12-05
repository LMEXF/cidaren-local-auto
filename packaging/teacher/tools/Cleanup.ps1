param(
    [Parameter(Mandatory=$true)][ValidateSet('Reset','Uninstall')][string]$Action,
    [switch]$NoPause
)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$exitCode = 0
$work = $null
$planFile = $null
$workerCopy = $null
$ticket = $null

function Get-ResetRecordPaths([string]$DataDirectory) {
    $names = @('task_history.sqlite3', 'task_history.sqlite3-wal', 'task_history.sqlite3-shm',
        'task_history.sqlite3-journal', 'bank.json', 'bank.json.lock')
    foreach ($name in $names) {
        $path = [IO.Path]::Combine($DataDirectory, $name)
        if ([IO.Directory]::Exists($path)) { throw "记录路径不是普通文件：$path" }
        if ([IO.File]::Exists($path)) { Assert-NoLink $path }
        $path
    }
    foreach ($file in ([IO.DirectoryInfo]::new($DataDirectory)).EnumerateFiles()) {
        if ($file.Name -cmatch '^bank\.json\.[0-9]+\.tmp$') {
            Assert-NoLink $file.FullName
            $file.FullName
        }
    }
}

try {
    $source = [IO.Path]::Combine($PSScriptRoot, 'Uninstall-Worker.ps1')
    . $source
    $root = Get-CleanPath ([IO.Directory]::GetParent($PSScriptRoot).FullName)
    Assert-SafeRoot $root
    $mutex = Enter-BundleLock $root
    try {
        $bundle = Get-BundleId $root
        $instance = Get-InstanceId $root -Initialize
        if ($Action -eq 'Reset') {
            $dataDirectory = [IO.Path]::Combine($root, 'data')
            [void](Get-ResetRecordPaths $dataDirectory)
            Stop-Bundle $root -WebOnly
            if ((Get-BundleId $root) -ine $bundle -or (Get-InstanceId $root) -ine $instance) {
                throw '停止服务期间包目录发生变化，已停止。'
            }
            # A writer can create its PID-specific temp file while it is stopping.
            $records = @(Get-ResetRecordPaths $dataDirectory)
            # Detect remaining locks on any journal or bank before removing the first record.
            $handles = [Collections.Generic.List[IO.FileStream]]::new()
            try {
                foreach ($file in $records) {
                    if ([IO.Directory]::Exists($file)) { throw "记录路径不是普通文件：$file" }
                    if ([IO.File]::Exists($file)) {
                        Assert-NoLink $file
                        $handles.Add([IO.File]::Open($file,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::None))
                    }
                }
            } finally { foreach ($handle in $handles) { $handle.Dispose() } }
            foreach ($file in $records) {
                if ([IO.File]::Exists($file)) {
                    Assert-NoLink $file
                    Remove-Item -LiteralPath $file -Force -ErrorAction Stop
                }
            }
            Write-Host '本包刷题记录已清除。下次从启动入口打开控制台即可练习。'
        } else {
            $temp = Get-CleanPath ([IO.Path]::GetTempPath())
            if (Test-InTree $temp $root) { throw '临时目录位于包内，无法安全卸载。' }
            $nonce = [Guid]::NewGuid().ToString('D')
            $work = [IO.Path]::Combine($temp, "Cidaren-Remove-$nonce")
            if ([IO.Directory]::Exists($work) -or [IO.File]::Exists($work)) { throw '临时目录名称已被占用。' }
            [void][IO.Directory]::CreateDirectory($work)
            $workerCopy = [IO.Path]::Combine($work, 'Uninstall-Worker.ps1')
            [IO.File]::Copy($source, $workerCopy)
            $planFile = [IO.Path]::Combine($work, 'plan.json')
            $plan = @{ root = $root; bundle_id = $bundle; instance_id = $instance; nonce = $nonce }
            [IO.File]::WriteAllText($planFile, ($plan | ConvertTo-Json -Compress))
            # A delayed worker must also find a one-use token created by this invocation.
            $ticket = [IO.Path]::Combine($root, 'data', ".uninstall-$nonce")
            $stream = [IO.File]::Open($ticket,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
            try {
                $bytes = [Text.Encoding]::ASCII.GetBytes($nonce)
                $stream.Write($bytes, 0, $bytes.Length)
            } finally { $stream.Dispose() }
        }
    } finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
    if ($Action -eq 'Uninstall') {
        Set-Location -LiteralPath $work
        [Environment]::CurrentDirectory = $work
        $shell = [IO.Path]::Combine($env:SystemRoot, 'System32\WindowsPowerShell\v1.0\powershell.exe')
        & $shell -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $workerCopy -PlanPath $planFile
        if ($LASTEXITCODE -ne 0) { throw "卸载未完成（退出码 $LASTEXITCODE），请查看上方原因。" }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    $exitCode = 1
} finally {
    if ($work -and [IO.Directory]::Exists($work)) {
        try {
            # Only remove our two temporary files; never recursively clean the temp parent.
            $parent = [IO.Directory]::GetParent($work).FullName
            Set-Location -LiteralPath $parent
            [Environment]::CurrentDirectory = $parent
            foreach ($file in @($planFile, $workerCopy)) {
                if ($file -and [IO.File]::Exists($file)) { Remove-Item -LiteralPath $file -Force }
            }
            [IO.Directory]::Delete($work, $false)
        } catch { [Console]::Error.WriteLine("请检查临时工作目录 $work 。") }
    }
}
if (-not $NoPause) { [void](Read-Host '按 Enter 关闭') }
exit $exitCode
