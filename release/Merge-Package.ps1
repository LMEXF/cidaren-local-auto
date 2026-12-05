param([switch]$MergeOnly)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

$PackageName = 'Cidaren4B-Teacher-Windows-x64'
$ZipName = $PackageName + '.zip'
$ExpectedZipHash = '80ccd8a5ab2fee4fa92a38c3c25342baa88143c6a7e0c6214a3b341bf3a110ae'
$Parts = @(
    @{ Name = 'Cidaren4B-Teacher-Windows-x64.zip.part01'; Size = 2100000000; Hash = '604541944f4772bf2adb72c48f33a312db7808bdbc79fc5b9bb9ee9319ff5d06' },
    @{ Name = 'Cidaren4B-Teacher-Windows-x64.zip.part02'; Size = 1995635067; Hash = '2ec7f7078f87c4cdde4d92e209ab9d50dc981f460be60999aff98816b890598b' }
)

function Get-FileDigest([string]$LiteralPath) {
    $Hash = [Security.Cryptography.SHA256]::Create()
    $Stream = [IO.File]::OpenRead($LiteralPath)
    try { return [BitConverter]::ToString($Hash.ComputeHash($Stream)).Replace('-', '').ToLowerInvariant() }
    finally { $Stream.Dispose(); $Hash.Dispose() }
}

try {
    $Folder = (Get-Item -LiteralPath $PSScriptRoot).FullName
    $ZipPath = Join-Path $Folder $ZipName
    $FinalPath = Join-Path $Folder $PackageName
    if (-not $MergeOnly -and (Test-Path -LiteralPath $FinalPath)) {
        throw '解压目录已存在。请直接运行目录内的01入口，或将下载文件移到新的专用文件夹；本工具不会覆盖已有部署。'
    }
    if (Test-Path -LiteralPath $ZipPath) {
        Write-Host '正在校验已有完整ZIP……'
        if ((Get-FileDigest $ZipPath) -ne $ExpectedZipHash) {
            throw '同名ZIP已经存在但校验不符，请保留或移走该文件后重试。'
        }
    } else {
        foreach ($Part in $Parts) {
            $PartPath = Join-Path $Folder $Part.Name
            if (-not (Test-Path -LiteralPath $PartPath -PathType Leaf)) {
                throw ('缺少文件：' + $Part.Name + '。请从同一个Release下载两份分片和两个合并工具，放在同一文件夹。')
            }
            if ((Get-Item -LiteralPath $PartPath).Length -ne $Part.Size) {
                throw ('分片长度不正确，请重新下载：' + $Part.Name)
            }
            Write-Host ('校验分片：' + $Part.Name)
            if ((Get-FileDigest $PartPath) -ne $Part.Hash) {
                throw ('分片校验失败，请重新下载：' + $Part.Name)
            }
        }
        $TemporaryZip = Join-Path $Folder ('.cidaren-merge-' + [Guid]::NewGuid().ToString('N') + '.tmp')
        Write-Host '正在合并完整ZIP，请勿关闭窗口……'
        $Destination = [IO.File]::Open($TemporaryZip, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            foreach ($Part in $Parts) {
                $Source = [IO.File]::OpenRead((Join-Path $Folder $Part.Name))
                try { $Source.CopyTo($Destination, 1048576) } finally { $Source.Dispose() }
            }
        } finally { $Destination.Dispose() }
        if ((Get-FileDigest $TemporaryZip) -ne $ExpectedZipHash) {
            throw ('完整ZIP校验失败。临时文件保留在：' + $TemporaryZip)
        }
        Move-Item -LiteralPath $TemporaryZip -Destination $ZipPath
    }
    Write-Host '完整ZIP的SHA256校验通过。'
    if ($MergeOnly) { exit 0 }

    # Copy entry streams explicitly: the model file is larger than 2GB.
    # No external archiver, Python installation or Expand-Archive size assumption is needed.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $ExtractRoot = Join-Path $Folder ('.cidaren-extract-' + [Guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($ExtractRoot) | Out-Null
    $ExtractPrefix = [IO.Path]::GetFullPath($ExtractRoot).TrimEnd('\') + '\'
    Write-Host '正在解压模型与运行环境，请勿关闭窗口……'
    $Archive = [IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $Count = 0
        foreach ($Entry in $Archive.Entries) {
            if (-not $Entry.FullName.StartsWith($PackageName + '/', [StringComparison]::Ordinal)) {
                throw '压缩包目录结构不正确。'
            }
            $Target = [IO.Path]::GetFullPath((Join-Path $ExtractRoot $Entry.FullName.Replace('/', '\')))
            if (-not $Target.StartsWith($ExtractPrefix, [StringComparison]::OrdinalIgnoreCase)) {
                throw '压缩包中包含非法路径。'
            }
            if ($Entry.FullName.EndsWith('/')) {
                [IO.Directory]::CreateDirectory($Target) | Out-Null
            } else {
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Target)) | Out-Null
                $InputStream = $Entry.Open()
                try {
                    $OutputStream = [IO.File]::Open($Target, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
                    try { $InputStream.CopyTo($OutputStream, 1048576) } finally { $OutputStream.Dispose() }
                } finally { $InputStream.Dispose() }
                if ((Get-Item -LiteralPath $Target).Length -ne $Entry.Length) { throw '解压文件长度不正确。' }
            }
            $Count++
            if ($Count % 100 -eq 0) { Write-Host ('已处理 ' + $Count + ' / ' + $Archive.Entries.Count + ' 项。') }
        }
    } finally { $Archive.Dispose() }
    Move-Item -LiteralPath (Join-Path $ExtractRoot $PackageName) -Destination $FinalPath
    Remove-Item -LiteralPath $ExtractRoot
    Write-Host ('完成！请打开：' + $FinalPath)
    Write-Host '双击 01_一键检查部署并启动.cmd 即可检查、启动模型并打开控制台。'
    Write-Host '分片和完整ZIP均予保留；确认部署正常后可自行删除它们以释放磁盘空间。'
    exit 0
} catch {
    Write-Host ('未完成：' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
