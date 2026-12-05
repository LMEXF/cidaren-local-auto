param([string]$PlanPath)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

function Get-CleanPath([string]$Path) {
    if ($Path -notmatch '^[a-zA-Z]:[\\/]') { throw "Only a local absolute drive path is supported: $Path" }
    $full = [IO.Path]::GetFullPath($Path)
    if ($full.Length -gt 3) { $full = $full.TrimEnd('\') }
    return $full
}

function Test-InTree([string]$Path, [string]$Root) {
    return ($Path -ieq $Root) -or $Path.StartsWith($Root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Assert-NoLink([string]$Path) {
    if (([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "检测到链接或联接点，已停止清理：$Path"
    }
}

function Assert-SafeRoot([string]$Root) {
    if ($Root -ine (Get-CleanPath $Root) -or $Root -ieq [IO.Path]::GetPathRoot($Root)) {
        throw "不能清理驱动器根目录或未经规范化的路径：$Root"
    }
    $protected = @($env:USERPROFILE, $env:SystemRoot, $env:ProgramFiles, ${env:ProgramFiles(x86)},
        $env:ProgramData, $env:PUBLIC, $env:LOCALAPPDATA, $env:APPDATA, [IO.Path]::GetTempPath())
    foreach ($special in [Enum]::GetValues([Environment+SpecialFolder])) {
        $protected += [Environment]::GetFolderPath($special)
    }
    $protected += [IO.Path]::Combine($env:USERPROFILE, 'Downloads')
    $shellFolders = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -ErrorAction SilentlyContinue
    if ($shellFolders) {
        $dl = $shellFolders.PSObject.Properties['{374DE290-123F-4565-9164-39C4925E467B}']
        if ($dl -and $dl.Value) { $protected += [Environment]::ExpandEnvironmentVariables([string]$dl.Value) }
    }
    foreach ($folder in $protected) {
        if ($folder -and $folder -match '^[a-zA-Z]:[\\/]' -and (Test-InTree (Get-CleanPath $folder) $Root)) {
            throw "受保护的位置及其父目录不能用于清理：$Root"
        }
    }
    $dir = [IO.DirectoryInfo]::new($Root)
    while ($null -ne $dir) { Assert-NoLink $dir.FullName; $dir = $dir.Parent }
}

function Assert-NoTreeLinks([string]$Root) {
    $pending = [Collections.Generic.Stack[IO.DirectoryInfo]]::new()
    $pending.Push([IO.DirectoryInfo]::new($Root))
    while ($pending.Count) {
        foreach ($child in $pending.Pop().EnumerateFileSystemInfos()) {
            if (($child.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "包中包含链接或联接点，已停止清理：$($child.FullName)"
            }
            if ($child -is [IO.DirectoryInfo]) { $pending.Push($child) }
        }
    }
}

function Read-Marker([string]$Path) {
    Assert-NoLink $Path
    $info = [IO.FileInfo]::new($Path)
    if (-not $info.Exists -or $info.Length -gt 16384) { throw "无效的标记文件：$Path" }
    return ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8) | ConvertFrom-Json)
}

function Get-ValidGuid([string]$Value) {
    $id = [Guid]::Empty
    if (-not [Guid]::TryParseExact($Value, 'D', [ref]$id) -or $id -eq [Guid]::Empty) {
        throw '发行包或实例标记中缺少有效的 UUID。'
    }
    return $id.ToString('D')
}

function Get-BundleId([string]$Root) {
    Assert-SafeRoot $Root
    $required = @('runtime', 'app', 'models', 'data', 'tools', 'logs')
    $directories = $required + @('licenses', 'tests')
    $files = @('bundle.json', 'integrity.json', '使用说明.txt', 'Modelfile',
        '01_一键检查部署并启动.cmd', '02_一键清空作答记录.cmd', '03_一键删除整个项目含模型.cmd', '04_停止本包全部服务.cmd')
    foreach ($item in ([IO.DirectoryInfo]::new($Root)).EnumerateFileSystemInfos()) {
        if ($item -is [IO.DirectoryInfo]) {
            if ($directories -notcontains $item.Name) { throw "目录中存在包以外的文件夹：$($item.Name)" }
        } elseif ($files -notcontains $item.Name) {
            throw "目录中存在包以外的文件：$($item.Name)"
        }
    }
    Assert-NoTreeLinks $Root
    foreach ($dir in $required) {
        if (-not [IO.Directory]::Exists([IO.Path]::Combine($Root, $dir))) { throw "包内缺少目录：$dir" }
    }
    foreach ($file in @('runtime\python\python.exe','runtime\ollama\ollama.exe','tools\portable.py')) {
        if (-not [IO.File]::Exists([IO.Path]::Combine($Root, $file))) { throw "包内缺少文件：$file" }
    }
    $bundle = Read-Marker ([IO.Path]::Combine($Root, 'bundle.json'))
    if ($bundle.kind -cne 'cidaren4b-teacher' -or
        ($bundle.schema -isnot [int] -and $bundle.schema -isnot [long]) -or $bundle.schema -ne 1) {
        throw '发行标记未识别或版本不支持。'
    }
    return (Get-ValidGuid $bundle.bundle_id)
}

function Get-InstanceId([string]$Root, [switch]$Initialize) {
    $path = [IO.Path]::Combine($Root, 'data\instance.json')
    if (-not [IO.File]::Exists($path) -and $Initialize) {
        $json = @{ instance_id = [Guid]::NewGuid().ToString('D'); root = $Root } | ConvertTo-Json -Compress
        $bytes = [Text.Encoding]::UTF8.GetBytes($json)
        $stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try { $stream.Write($bytes,0,$bytes.Length) } finally { $stream.Dispose() }
    }
    $instance = Read-Marker $path
    if ((Get-CleanPath ([string]$instance.root)) -ine $Root) {
        throw '实例标记指向其他位置。请先从当前解压目录启动一次教师包。'
    }
    return (Get-ValidGuid $instance.instance_id)
}

function Enter-BundleLock([string]$Root) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Root.TrimEnd('\').ToLowerInvariant())) }
    finally { $sha.Dispose() }
    $suffix = ([BitConverter]::ToString($hash) -replace '-', '').Substring(0,24).ToLowerInvariant()
    $mutex = [Threading.Mutex]::new($false, ('Local\Cidaren4B-' + $suffix))
    try {
        try { $acquired = $mutex.WaitOne(10000) } catch [Threading.AbandonedMutexException] { $acquired = $true }
        if (-not $acquired) { throw '另一个启动或维护操作正在进行，请稍后重试。' }
        return $mutex
    } catch { $mutex.Dispose(); throw }
}

function Stop-Bundle([string]$Root, [switch]$WebOnly) {
    $python = [IO.Path]::Combine($Root, 'runtime\python\python.exe')
    $tool = [IO.Path]::Combine($Root, 'tools\portable.py')
    $arguments = @($tool, 'stop', '--external-lock')
    if ($WebOnly) { $arguments += '--web-only' }
    & $python @arguments
    if ($LASTEXITCODE -ne 0) { throw "未能确认本包进程已停止，未删除文件（退出码 $LASTEXITCODE）。" }
}

function Invoke-RemoveBundle([string]$PlanPath) {
    $plan = Read-Marker $PlanPath
    $root = Get-CleanPath $plan.root
    Assert-SafeRoot $root
    $mutex = Enter-BundleLock $root
    $ownsTicket = $false
    try {
        $bundle = Get-BundleId $root
        $instance = Get-InstanceId $root
        $nonce = Get-ValidGuid $plan.nonce
        $ticketName = "data\.uninstall-$nonce"
        $ticket = [IO.Path]::Combine($root, $ticketName)
        if ($bundle -ine $plan.bundle_id -or $instance -ine $plan.instance_id -or
            -not [IO.File]::Exists($ticket) -or [IO.File]::ReadAllText($ticket) -cne $nonce) {
            throw '卸载前目录或实例已更换，已停止。'
        }
        $ownsTicket = $true
        Stop-Bundle $root
        # Recheck the stable identifiers and tree after the services have exited.
        if ((Get-BundleId $root) -ine $bundle -or (Get-InstanceId $root) -ine $instance -or
            [IO.File]::ReadAllText($ticket) -cne $nonce) { throw '停止服务期间目录已改变，已停止。' }
        $parent = [IO.Directory]::GetParent($root).FullName
        $retired = Get-CleanPath ([IO.Path]::Combine($parent, ".cidaren-removing-$nonce"))
        if ([IO.Directory]::GetParent($retired).FullName -ine $parent -or $retired -ieq $root) {
            throw '隔离路径无效。'
        }
        [IO.Directory]::Move($root, $retired)
        $ownsTicket = $false
        try {
            Assert-SafeRoot $retired
            Assert-NoTreeLinks $retired
            if ([IO.File]::ReadAllText([IO.Path]::Combine($retired, $ticketName)) -cne $nonce) {
                throw '隔离目录标记不匹配。'
            }
            Remove-Item -LiteralPath $retired -Recurse -Force -ErrorAction Stop
        } catch {
            throw "卸载未完成，剩余文件在 $retired 。$($_.Exception.Message)"
        }
        Write-Host "教师包已卸载：$root"
    } finally {
        try {
            if ($ownsTicket -and [IO.Directory]::Exists($root) -and
                (Get-BundleId $root) -ieq $bundle -and (Get-InstanceId $root) -ieq $instance -and
                [IO.File]::Exists($ticket) -and [IO.File]::ReadAllText($ticket) -ceq $nonce) {
                Remove-Item -LiteralPath $ticket -Force
            }
        } catch { [Console]::Error.WriteLine('目录身份已改变或临时票据被占用，已停止清理票据。') }
        finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        if (-not $PlanPath) { throw '请使用教师包根目录的卸载入口。' }
        Invoke-RemoveBundle $PlanPath
        exit 0
    } catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
}
