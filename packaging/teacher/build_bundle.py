"""Assemble and archive an explicit allowlist; never copy local account state."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import uuid
import zipfile

WORKSPACE = Path(__file__).resolve().parents[2]
SOURCE = WORKSPACE / 'cidaren'
TEMPLATE = Path(__file__).resolve().parent
BUNDLE_ID = 'e3ca71d4-3a79-4f26-8583-6f2a8bb37540'
CMD_NAMES = (
    '01_一键检查部署并启动.cmd', '02_一键清空作答记录.cmd',
    '03_一键删除整个项目含模型.cmd', '04_停止本包全部服务.cmd',
)


def text(path, content, bom=False):
    path.write_text(content.replace('\n', '\r\n'), encoding='utf-8-sig' if bom else 'utf-8', newline='')


def cmd_text(path, content):
    text(path, content.replace(r'\"', '"').replace(r'\\', '\\'))


def stage(root):
    root = root.resolve()
    if not (root / 'runtime' / 'python' / 'python.exe').is_file() or not (root / 'models').is_dir():
        raise RuntimeError('Verified runtime and model assets must be staged first.')
    for directory in ('app/cidaren', 'tools', 'tests/gateway', 'data', 'logs', 'licenses'):
        (root / directory).mkdir(parents=True, exist_ok=True)
    marker = {'kind': 'cidaren4b-teacher', 'schema': 1, 'bundle_id': BUNDLE_ID,
              'name': '词达人 4B 教师离线包', 'platform': 'windows-amd64',
              'model': 'english-tutor:4b', 'model_source': 'Qwen3-4B-Instruct-2507 Q4_K_M',
              'source': 'https://github.com/LangQi99/cidaren',
              'startup_files': list(CMD_NAMES)}
    text(root / 'bundle.json', json.dumps(marker, ensure_ascii=False, indent=2))
    for source in (SOURCE / 'cidaren').glob('*.py'):
        if source.name == 'test_config.py':
            continue
        shutil.copy2(source, root / 'app' / 'cidaren' / source.name)
    for name in ('tutor_gateway.py', 'tutor_phrase.py'):
        shutil.copy2(WORKSPACE / name, root / 'app' / name)
    for source in (WORKSPACE / 'runtime' / 'gateway').glob('test_*.py'):
        shutil.copy2(source, root / 'tests' / 'gateway' / source.name)
    for source in (TEMPLATE / 'tools').iterdir():
        if source.is_file():
            target = root / 'tools' / source.name
            if source.suffix == '.ps1':
                text(target, source.read_text(encoding='utf-8-sig').replace('\r\n', '\n'), bom=True)
            else:
                shutil.copy2(source, target)
    shutil.copy2(WORKSPACE / 'Modelfile', root / 'Modelfile')
    # Keep the upstream notice and source attribution with the modified code.
    shutil.copy2(SOURCE / 'README.md', root / 'licenses' / 'cidaren-upstream-README.md')
    report = root / 'assets-report.json'
    if report.is_file():
        shutil.move(str(report), str(root / 'licenses' / 'assets-report.json'))
    start = r'''@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if not exist "%~dp0runtime\python\python.exe" (
  echo 请先完整解压压缩包，再双击本文件。
  pause
  exit /b 1
)
"%~dp0runtime\python\python.exe" -B -u "%~dp0tools\portable.py" start
set "CIDAREN_EXIT=%ERRORLEVEL%"
if errorlevel 1 (
  echo 部署未完成。请查看上方提示和包内 logs 文件夹。
) else (
  echo 已打开控制台。关闭本窗口不会停止后台服务；需要停止时使用04入口。
)
if /i not "%~1"=="--no-pause" pause
exit /b %CIDAREN_EXIT%
'''
    cmd_text(root / CMD_NAMES[0], start)
    for index, action in ((1, 'Reset'), (2, 'Uninstall')):
        content = r'''@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "CIDAREN_BUNDLE_DIR=%~dp0"
cd /d "%TEMP%"
(
if /i "%~1"=="--no-pause" (
  powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%CIDAREN_BUNDLE_DIR%tools\Cleanup.ps1" -Action ACTION -NoPause
) else (
  powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%CIDAREN_BUNDLE_DIR%tools\Cleanup.ps1" -Action ACTION
)
if errorlevel 1 (exit /b 1)
exit /b 0
)
'''.replace('ACTION', action)
        if action == 'Uninstall':
            # Release the batch file before the PowerShell worker removes its directory.
            # /b keeps progress in the user's current console instead of opening another window.
            content = content.replace('  powershell.exe ', '  start "" /b powershell.exe ')
        cmd_text(root / CMD_NAMES[index], content)
    stop = r'''@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%~dp0runtime\python\python.exe" -B -u "%~dp0tools\portable.py" stop
set "CIDAREN_EXIT=%ERRORLEVEL%"
if /i not "%~1"=="--no-pause" pause
exit /b %CIDAREN_EXIT%
'''
    cmd_text(root / CMD_NAMES[3], stop)
    text(root / '使用说明.txt', '''词达人 4B 教师离线包（Windows 10/11 64 位）

一、第一次使用
1. 把整个 ZIP 解压到一个新的专用文件夹；不要直接在压缩包里运行。
2. 双击「01_一键检查部署并启动.cmd」。它会校验文件、检查便携依赖、运行离线自检、启动 4B 模型与接口，再打开词达人 Web 控制台。
3. 模型 URL / MODEL / KEY 会自动填写。首次启动会生成本机独有密钥。模型不需要联网下载。
4. 老师需要填写自己账号的 USERTOKEN、ABC、AUTH_V，再刷新任务。包内不包含制作人的登录信息、接口密钥、题库或作答记录。访问词达人任务仍需要互联网。

二、四个入口
01：检查环境、部署并打开本地模型和控制台。再次双击会复用本包服务。
02：停止本包控制台和答题进程，清空本包的作答历史与累积题库；账号配置、模型和本机密钥保留。完成后用01重新打开控制台。
03：停止本包所有服务，删除本解压目录，包括模型、环境、账号配置和作答记录。请先关闭文件编辑器和资源管理器中的文件预览。本目录外的下载ZIP请自行删除。
04：停止本包的全部后台服务，保留文件，下次用01恢复。

三、运行要求
Windows 10 22H2 或 Windows 11，64位。建议16GB内存、解压前10GB以上空余磁盘空间；有兼容显卡会更快，没有兼容显卡时可使用CPU，首次加载和答题会更慢。
已内置CPU、NVIDIA CUDA 12/13、Vulkan运行文件。GPU加速依赖电脑已安装的相应显卡驱动；本包不会自动更改驱动或系统环境变量。
没有管理员权限也可以运行。默认只在本机127.0.0.1开放服务；端口冲突时自动选择空闲端口，不复用电脑里其他Ollama实例。
请先用04停止服务再移动文件夹。整体移动后用01重新检查，模型配置会适配新位置。
建议解压目录不含方括号。此版本Ollama在方括号路径下可能只使用CPU；若磁盘禁用了短文件名，启动器会要求移到普通目录。

四、检查结果和故障
日志在本目录logs中。URL/MODEL/KEY本机配置保存在data/本机模型接口.txt；不要把其中的密钥公开。
若解压后缺文件或校验失败，请重新完整解压。若电脑提示防火墙访问，本地使用无需开放公网端口。
词达人任务ID需要初始化为正整数。无效任务或网络状态不确定时程序会停止该轮并保存已有判分，不会把网络故障当作答错。

五、来源
应用：https://github.com/LangQi99/cidaren （本包包含当前修复版）
模型：https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507
Ollama：https://github.com/ollama/ollama
Python：https://www.python.org/
版权声明及许可在licenses与各依赖的dist-info中。原项目README中的非商业使用说明随包保留。
''')
    # Refuse to archive any state generated by a previous test/start.
    if any((root / 'data').iterdir()) or any((root / 'logs').iterdir()):
        raise RuntimeError('Release data/ and logs/ must be empty; do not package a previously used directory.')
    prohibited = {'.env', 'api.key', 'settings.env', 'bank.json', 'task_history.sqlite3', 'pyvenv.cfg'}
    for path in root.rglob('*'):
        if path.is_file() and (path.name in prohibited or path.name.startswith('__editable__')):
            raise RuntimeError(f'Private or nonportable file found: {path}')
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_file() and path.name != 'integrity.json':
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            files[path.relative_to(root).as_posix()] = {'size': path.stat().st_size, 'sha256': digest}
    text(root / 'integrity.json', json.dumps({'bundle_id': BUNDLE_ID, 'files': files}, ensure_ascii=False, indent=2))
    print(json.dumps({'files': len(files), 'bytes': sum(r['size'] for r in files.values()), 'root': str(root)}, ensure_ascii=False), flush=True)


def archive(root, output):
    records = json.loads((root / 'integrity.json').read_text(encoding='utf-8'))['files']
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=3, allowZip64=True) as zip_file:
        for directory in ('data', 'logs'):
            zip_file.writestr(root.name + '/' + directory + '/', b'')
        # Archive only the release allowlist, even if somebody starts the staging copy meanwhile.
        for name in sorted([*records, 'integrity.json']):
            zip_file.write(root / name, root.name + '/' + name)
    with output.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    output.with_suffix(output.suffix + '.sha256').write_text(digest + '  ' + output.name + '\n', encoding='ascii')
    print(json.dumps({'zip': str(output), 'bytes': output.stat().st_size, 'sha256': digest}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=WORKSPACE / 'dist' / 'Cidaren4B-Teacher-Windows-x64')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    stage(args.root)
    if args.archive:
        archive(args.root, args.archive)
