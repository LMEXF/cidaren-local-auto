"""Check and manage a self-contained Windows x64 teacher bundle."""
from contextlib import contextmanager
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import stat
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
LOGS = ROOT / 'logs'
MODEL = 'english-tutor:4b'
FIELDS = ('USERTOKEN', 'ABC', 'AUTH_V', 'LLM_URL', 'LLM_KEY', 'LLM_MODEL', 'COURSE_ID', 'STUDY_GRADE')
CREATE_HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def say(message):
    print(message, flush=True)


def write_json(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def load_json(path, default=None):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else default


def validate_root():
    metadata = load_json(ROOT / 'bundle.json', {})
    if metadata.get('kind') != 'cidaren4b-teacher' or metadata.get('schema') != 1:
        raise RuntimeError('目录标记不正确，请完整解压后从包内入口启动。')
    uuid.UUID(metadata['bundle_id'])
    for name in ('runtime', 'app', 'models', 'tools'):
        if not (ROOT / name).is_dir():
            raise RuntimeError(f'缺少 {name} 目录，请完整解压压缩包。')
    for parent in (ROOT, *ROOT.parents):
        attributes = parent.stat(follow_symlinks=False).st_file_attributes
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError('请将包解压到普通目录，不能从目录链接或联接点运行。')
    for path in ROOT.rglob('*'):
        if path.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError(f'包内存在目录链接或重解析点：{path.relative_to(ROOT)}')
    DATA.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    return metadata


@contextmanager
def management_lock(external=False):
    if external:
        yield
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    digest = hashlib.sha256(str(ROOT).rstrip('\\').lower().encode('utf-8')).hexdigest()[:24]
    handle = kernel.CreateMutexW(None, False, 'Local\\Cidaren4B-' + digest)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = False
    try:
        result = kernel.WaitForSingleObject(handle, 45000)
        acquired = result in (0, 0x80)
        if not acquired:
            raise RuntimeError('另一个启动或清理操作尚未结束，请稍后重试。')
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def instance():
    path = DATA / 'instance.json'
    state = load_json(path, {})
    if state.get('root') != str(ROOT):
        state = {'root': str(ROOT), 'instance_id': str(uuid.uuid4())}
        write_json(path, state)
        (DATA / 'api.key').unlink(missing_ok=True)
        (DATA / 'ports.json').unlink(missing_ok=True)
        (DATA / 'services.json').unlink(missing_ok=True)
    uuid.UUID(state['instance_id'])
    return state


def ps_processes():
    command = ['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
               '-File', str(ROOT / 'tools' / 'Process-Info.ps1'), '-Root', str(ROOT)]
    result = subprocess.run(command, capture_output=True, creationflags=CREATE_HIDDEN)
    if result.returncode:
        raise RuntimeError('无法检查本包进程；为避免误停其他程序，已取消操作。')
    value = json.loads(result.stdout.decode('utf-8-sig') or '[]')
    return value if isinstance(value, list) else [value]


def process_arguments(process):
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    shell.CommandLineToArgvW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = (wintypes.HLOCAL,)
    count = ctypes.c_int()
    pointer = shell.CommandLineToArgvW(process.get('command', ''), ctypes.byref(count))
    if not pointer:
        return []
    try:
        return [pointer[index] for index in range(count.value)]
    finally:
        kernel.LocalFree(pointer)


def role_of(process):
    arguments = process_arguments(process)
    executable = Path(process.get('executable', ''))
    if executable == ROOT / 'runtime' / 'ollama' / 'ollama.exe' and len(arguments) > 1 and arguments[1] == 'serve':
        return 'ollama'
    if executable == ROOT / 'runtime' / 'python' / 'python.exe':
        index = 1
        while index < len(arguments) and arguments[index] in ('-u', '-B', '-I', '-E', '-s', '-S', '-P', '-q', '-O', '-OO'):
            index += 1
        if index + 1 < len(arguments) and arguments[index:index + 2] == ['-m', 'cidaren._runner']:
            return 'runner'
        if index < len(arguments) and Path(arguments[index]).is_absolute() and Path(arguments[index]).resolve() == ROOT / 'tools' / 'service.py':
            tail = arguments[index + 1:]
            if len(tail) == 4:
                options = dict(zip(tail[::2], tail[1::2]))
                target = Path(options.get('--root', ''))
                if set(options) == {'--role', '--root'} and target.is_absolute() and target.resolve() == ROOT:
                    if options['--role'] in ('web', 'gateway'):
                        return options['--role']
    if executable.is_relative_to(ROOT / 'runtime' / 'ollama') and '--model' in arguments:
        index = arguments.index('--model') + 1
        if index < len(arguments) and Path(arguments[index]).resolve().is_relative_to(ROOT / 'models'):
            return 'ollama_runner'
    return None


def owned_processes(web_only=False, roles=None):
    processes = [p for p in ps_processes() if p['pid'] != os.getpid()]
    roles = roles or (('web', 'runner') if web_only else ('ollama', 'ollama_runner', 'gateway', 'web', 'runner'))
    owned = {p['pid'] for p in processes if role_of(p) in roles}
    changed = True
    while changed:
        children = {p['pid'] for p in processes if p['parent'] in owned}
        changed = not children <= owned
        owned.update(children)
    return [p for p in processes if p['pid'] in owned]


def stop(web_only=False, roles=None):
    processes = owned_processes(web_only, roles)
    remaining = list(processes)
    while remaining:
        parents = {p['parent'] for p in remaining}
        leaves = [p for p in remaining if p['pid'] not in parents]
        if not leaves:
            raise RuntimeError('进程归属关系异常，未继续停止进程。')
        for process in leaves:
            command = ['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                       '-File', str(ROOT / 'tools' / 'Process-Info.ps1'), '-Root', str(ROOT), '-Action', 'Stop',
                       '-TargetId', str(process['pid']), '-StartedTicks', process['started_ticks'],
                       '-ExpectedCommandHash', process['command_hash']]
            result = subprocess.run(command, capture_output=True, creationflags=CREATE_HIDDEN)
            if result.returncode:
                raise RuntimeError('进程身份已变化，已停止清理操作，未停止其他程序。')
            remaining.remove(process)
    deadline = time.monotonic() + 12
    while owned_processes(web_only, roles):
        if time.monotonic() >= deadline:
            raise RuntimeError('本包后台程序尚未完全退出，请稍后重试。')
        time.sleep(0.25)
    if not web_only and roles is None and any(p['pid'] != os.getpid() for p in ps_processes()):
        raise RuntimeError('本包目录内还有手动启动的程序。请关闭它后重试，尚未清理文件。')
    say('本包控制台和答题进程已停止。' if web_only else '本包模型、接口、控制台和答题进程已停止。')


def available(port):
    with socket.socket() as listener:
        try:
            listener.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def choose_ports():
    previous = load_json(DATA / 'ports.json', {})
    processes = owned_processes()
    result = {}
    for role, default in (('ollama', 21435), ('gateway', 22435), ('web', 25001)):
        old = previous.get(role)
        if old and any(role_of(p) == role and old in p.get('listening_ports', []) for p in processes):
            result[role] = old
            continue
        choices = ([old] if isinstance(old, int) else []) + list(range(default, default + 100))
        port = next((p for p in choices if p not in result.values() and available(p)), None)
        if port is None:
            raise RuntimeError('没有可用的本地端口，请关闭占用端口的程序后重试。')
        result[role] = port
    return result


def request_json(url, data=None, key=None, timeout=10):
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    body = json.dumps(data).encode('utf-8') if data is not None else None
    request = urllib.request.Request(url, data=body, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def verify_payload():
    metadata = load_json(ROOT / 'integrity.json')
    if not isinstance(metadata, dict) or not isinstance(metadata.get('files'), dict):
        raise RuntimeError('缺少完整性清单，请重新解压完整发行包。')
    say('正在校验模型与便携运行环境……')
    for name, record in metadata['files'].items():
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts:
            raise RuntimeError('完整性清单路径异常。')
        path = ROOT / relative
        if not path.is_file() or path.stat().st_size != record['size']:
            raise RuntimeError(f'文件缺失或大小不正确：{name}')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != record['sha256']:
            raise RuntimeError(f'文件校验失败：{name}')
    say(f'完整性校验通过：{len(metadata["files"])} 个文件。')


def check_system(deep=True):
    if sys.platform != 'win32' or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError('本包仅支持 Windows 10/11 64 位。')
    version = sys.getwindowsversion()
    if version.major < 10 or version.build < 19045:
        raise RuntimeError('请使用 Windows 10 22H2（19045）或更新的 Windows 11。')
    say('系统检查通过：Windows 64 位。无需管理员权限，无需全局安装 Python/Ollama。')
    import flask, requests, certifi, waitress, sqlite3
    if not Path(certifi.where()).is_file():
        raise RuntimeError('缺少 HTTPS 根证书文件。')
    if deep:
        verify_payload()
    from self_check import run_checks
    run_checks(ROOT)


def configure(ports):
    path = DATA / 'api.key'
    if not path.is_file():
        path.write_text('ct-' + secrets.token_hex(32), encoding='ascii')
    key = path.read_text(encoding='ascii').strip()
    if len(key) < 32 or not key.isprintable():
        raise RuntimeError('本包接口密钥文件异常，请检查 data/api.key。')
    for field in FIELDS:
        os.environ.pop(field, None)
    os.environ['CIDAREN_ENV_FILE'] = str(DATA / 'settings.env')
    os.environ['CIDAREN_HISTORY_FILE'] = str(DATA / 'task_history.sqlite3')
    os.environ['CIDAREN_BANK_FILE'] = str(DATA / 'bank.json')
    from cidaren.config import set_env_file, save_runtime_config
    set_env_file(DATA / 'settings.env')
    saved = save_runtime_config({'LLM_URL': f'http://127.0.0.1:{ports["gateway"]}/v1',
                                 'LLM_MODEL': MODEL, 'LLM_KEY': key})
    return key, saved


def child_environment(ports):
    environment = os.environ.copy()
    for field in FIELDS:
        environment.pop(field, None)
    environment.update(CIDAREN_ENV_FILE=str(DATA / 'settings.env'),
                       CIDAREN_HISTORY_FILE=str(DATA / 'task_history.sqlite3'),
                       CIDAREN_BANK_FILE=str(DATA / 'bank.json'), PYTHONUTF8='1',
                       OLLAMA_MODELS=str(ROOT / 'models'), OLLAMA_HOST=f'127.0.0.1:{ports["ollama"]}',
                       OLLAMA_NO_CLOUD='1', OLLAMA_NOPRUNE='1', OLLAMA_CONTEXT_LENGTH='8192')
    return environment


def native_ollama_path(path):
    # Ollama's native glob-based discovery treats brackets in a long path as a pattern.
    # Use Windows' existing short-name alias, without creating links or external files.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetShortPathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    kernel.GetShortPathNameW.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetShortPathNameW(str(path), buffer, len(buffer))
    result = buffer.value if 0 < length < len(buffer) else str(path)
    if any(character in result for character in '[]*?'):
        raise RuntimeError('此磁盘没有可用的短路径别名。请将包移到不含方括号的目录后再启动。')
    return result


def launch(role, ports):
    environment = child_environment(ports)
    if role == 'ollama':
        # Only this child gets a private Windows profile; the user's environment is not changed.
        profile = DATA / 'ollama-profile'
        temporary = DATA / 'tmp'
        for directory in (profile, profile / 'AppData' / 'Local', profile / 'AppData' / 'Roaming', temporary):
            directory.mkdir(parents=True, exist_ok=True)
        environment.update(USERPROFILE=native_ollama_path(profile), LOCALAPPDATA=native_ollama_path(profile / 'AppData' / 'Local'),
                           APPDATA=native_ollama_path(profile / 'AppData' / 'Roaming'),
                           TEMP=native_ollama_path(temporary), TMP=native_ollama_path(temporary),
                           OLLAMA_MODELS=native_ollama_path(ROOT / 'models'))
        command = [native_ollama_path(ROOT / 'runtime' / 'ollama' / 'ollama.exe'), 'serve']
    else:
        command = [sys.executable, '-u', str(ROOT / 'tools' / 'service.py'), '--role', role, '--root', str(ROOT)]
    with (LOGS / f'{role}.out.log').open('ab') as out, (LOGS / f'{role}.err.log').open('ab') as err:
        process = subprocess.Popen(command, cwd=str(ROOT / 'app'), env=environment,
                                   stdout=out, stderr=err, stdin=subprocess.DEVNULL, creationflags=CREATE_HIDDEN)
    return process


def ensure_service(role, ports, state):
    if role == 'ollama':
        url = f'http://127.0.0.1:{ports[role]}/api/version'
    else:
        url = f'http://127.0.0.1:{ports[role]}' + ('/health' if role == 'gateway' else '/bundle/health')
    existing = [p for p in owned_processes() if role_of(p) == role]
    if not existing:
        if not available(ports[role]):
            raise RuntimeError(f'{role} 端口被其他程序占用，未停止或复用该程序。')
        process = launch(role, ports)
    else:
        process = None
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f'{role} 启动失败，请查看 logs/{role}.err.log。')
        try:
            reply = request_json(url, timeout=2)
            listening_owned = any(role_of(p) == role and ports[role] in p.get('listening_ports', [])
                                  for p in owned_processes())
            if role == 'ollama' and reply.get('version') and listening_owned:
                break
            if reply.get('instance') == state['instance_id'] and listening_owned:
                break
        except (OSError, ValueError):
            pass
        if process is not None and process.poll() is not None:
            raise RuntimeError(f'{role} 启动失败，请查看 logs/{role}.err.log。')
        time.sleep(0.25)
    else:
        raise RuntimeError(f'{role} 未能及时启动，请查看 logs/{role}.err.log。')
    say(f'{role} 服务已就绪：127.0.0.1:{ports[role]}')


def smoke_model(ports, key):
    say('正在首次加载 4B 模型并做本地调用测试，CPU 可能需要几分钟……')
    response = request_json(f'http://127.0.0.1:{ports["gateway"]}/v1/chat/completions', {
        'model': MODEL, 'messages': [{'role': 'user', 'content': 'Return the English word hello only.'}],
        'max_tokens': 32, 'temperature': 0,
    }, key=key, timeout=240)
    answer = response.get('choices', [{}])[0].get('message', {}).get('content', '')
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError('模型服务未返回有效文本，请查看模型日志。')
    say('4B 模型实际调用成功。')
    processes = request_json(f'http://127.0.0.1:{ports["ollama"]}/api/ps')
    using_gpu = any(item.get('size_vram', 0) > 0 for item in processes.get('models', []))
    say('当前使用显卡加速。' if using_gpu else '当前使用 CPU 运行模型。')
    if not using_gpu and '[' in str(ROOT):
        say('路径中的方括号会限制此版 Ollama 的显卡发现；如需显卡加速，请先停止服务再移到不含方括号的路径。')


def start(no_browser=False, skip_verify=False):
    state = instance()
    for field in FIELDS:
        os.environ.pop(field, None)
    os.environ.update(CIDAREN_ENV_FILE=str(DATA / 'settings.env'),
                      CIDAREN_HISTORY_FILE=str(DATA / 'task_history.sqlite3'),
                      CIDAREN_BANK_FILE=str(DATA / 'bank.json'))
    check_system(deep=not skip_verify)
    previous_ports = load_json(DATA / 'ports.json', {})
    ports = choose_ports()
    if previous_ports and previous_ports.get('ollama') != ports['ollama']:
        stop(roles=('gateway', 'web', 'runner'))
    elif previous_ports and previous_ports.get('gateway') != ports['gateway']:
        stop(web_only=True)
    write_json(DATA / 'ports.json', ports)
    key, saved = configure(ports)
    for role in ('ollama', 'gateway'):
        ensure_service(role, ports, state)
    tags = request_json(f'http://127.0.0.1:{ports["ollama"]}/api/tags')
    if MODEL not in [item.get('name') for item in tags.get('models', [])]:
        raise RuntimeError('离线模型清单缺失，请重新完整解压发行包。')
    smoke_model(ports, key)
    ensure_service('web', ports, state)
    endpoint = f'http://127.0.0.1:{ports["web"]}'
    current = request_json(endpoint + '/api/config').get('config', {})
    if any(current.get(field) != saved.get(field) for field in ('LLM_URL', 'LLM_MODEL', 'LLM_KEY')):
        raise RuntimeError('控制台中的模型配置与本包服务不一致。')
    write_json(DATA / 'services.json', {'root': str(ROOT), 'instance_id': state['instance_id'],
                                      'processes': owned_processes()})
    (DATA / '本机模型接口.txt').write_text(
        f'LLM_URL=http://127.0.0.1:{ports["gateway"]}/v1\nLLM_MODEL={MODEL}\nLLM_KEY={key}\n', encoding='utf-8')
    say(f'模型 URL、MODEL、KEY 已自动写入控制台。\n词达人控制台：{endpoint}')
    say('请在控制台填写老师自己的 USERTOKEN、ABC、AUTH_V；本包不附带任何人的账号会话。')
    if not no_browser:
        webbrowser.open(endpoint)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('start', 'check', 'stop'))
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--skip-verify', action='store_true')
    parser.add_argument('--web-only', action='store_true')
    parser.add_argument('--external-lock', action='store_true')
    args = parser.parse_args()
    validate_root()
    with management_lock(args.external_lock):
        if args.action == 'stop':
            stop(args.web_only)
        elif args.action == 'check':
            check_system(deep=not args.skip_verify)
        else:
            start(args.no_browser, args.skip_verify)


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        say(f'操作未完成：{exc}')
        raise SystemExit(1)
