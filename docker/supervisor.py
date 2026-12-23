"""Container PID 1: directories, config import, releases, bridges, workers.

Tier selection:
- root + bwrap probe passes      -> docker-bwrap
- root without bwrap             -> docker-uid (UID drop + RLIMITs)
- non-root without bwrap         -> refuse, unless DAFEIYU_ALLOW_SINGLE_USER=1
                                    (docker-single-user: no workshop/selfupdate)
"""
import hashlib
import http.client
import json
import os
import secrets
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docker import fence as fence_mod
from docker.broker import Broker, MediaServer
from docker.console_proxy import Facade, serve as serve_facade
from docker.manager import Manager
from docker.netbridge import start_bridges

DATA = Path(os.environ.get('DAFEIYU_DATA') or '/data')
BASE = Path(os.environ.get('DAFEIYU_BASE') or '/opt/dafeiyu-base')
CONFIG = Path(os.environ.get('DAFEIYU_CONFIG') or '/config')
STOP = threading.Event()
WORKER = {'proc': None}
RESTART = threading.Event()


def log(message):
    print(f'dafeiyu: {message}', flush=True)


def _env_port(name, default):
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def _secret_from_env(*names):
    for name in names:
        file_value = os.environ.get(name + '_FILE')
        if file_value:
            try:
                return Path(file_value).read_text().strip()
            except OSError:
                pass
        if os.environ.get(name):
            return os.environ[name]
    return ''


def _atomic_private(path, data, uid=10001, gid=10001):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.' + secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.geteuid() == 0:
        os.chown(tmp, uid, gid)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _chown(path, uid, gid, mode=None):
    if os.geteuid() != 0:
        return
    try:
        os.chown(path, uid, gid)
        if mode is not None:
            os.chmod(path, mode)
    except OSError:
        pass


def init_dirs(manager, single):
    DATA.mkdir(parents=True, exist_ok=True)
    _chown(DATA, 0, 0, 0o711)
    (DATA / 'staging').mkdir(mode=0o700, exist_ok=True)
    _chown(DATA / 'staging', 0, 0, 0o700)
    (DATA / 'releases').mkdir(mode=0o755, exist_ok=True)
    _chown(DATA / 'releases', 0, 0, 0o755)
    run_tmp = DATA / 'run/tmp'
    run_tmp.mkdir(parents=True, mode=0o700, exist_ok=True)
    _chown(run_tmp, 10001, 10001, 0o700)
    _chown(DATA / 'run', 0, 0, 0o755)
    home = manager.HOME
    home.mkdir(mode=0o710, parents=True, exist_ok=True)
    _chown(home, 10001, 10002, 0o710)
    workshop = home / 'workshop'
    workshop.mkdir(mode=0o750, exist_ok=True)
    _chown(workshop, 10001, 10002, 0o750)
    manager.MARKER.touch(mode=0o600, exist_ok=True)
    _chown(manager.MARKER, 0, 0, 0o600)


def import_config(manager):
    home = manager.HOME
    sdk = None
    if CONFIG.is_dir():
        for source in sorted(CONFIG.iterdir()):
            if source.name == '_sdk_local.json':
                sdk = source
                continue
            if source.name == 'live.json' or source.name.endswith('.secret'):
                if source.is_file() and not source.is_symlink() and source.stat().st_size <= 65536:
                    try:
                        doc = source.read_bytes()
                        if source.name == 'live.json':
                            json.loads(doc)
                        _atomic_private(home / source.name, doc)
                    except (OSError, ValueError):
                        log(f'配置导入失败：{source.name}，已跳过。')
    if (home / 'live.json').exists():
        return sdk
    bot = os.environ.get('DAFEIYU_BOT_QQ', '')
    owner = os.environ.get('DAFEIYU_OWNER_QQ', '')
    rooms = [r.strip() for r in os.environ.get('DAFEIYU_ROOMS', '').split(',') if r.strip()]
    if not bot or not owner or not rooms:
        log('尚未配置：请挂载 /config、运行 setup，或设置 DAFEIYU_ 环境变量。')
        return sdk
    lane = os.environ.get('DAFEIYU_MODEL_LANE') or 'local'
    models = {'terra': 'gpt-6.1-terra', 'claude': 'claude-sonnet-5-5'}
    if lane == 'local':
        provider = {'lane': 'local', 'model': os.environ.get('DAFEIYU_MODEL_NAME') or 'local',
                    'base': f"http://127.0.0.1:{_env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434)}/v1",
                    'consent': True}
    else:
        provider = {'lane': lane, 'model': os.environ.get('DAFEIYU_MODEL_NAME') or models.get(lane, lane),
                    'consent': True}
    model_key = _secret_from_env('DAFEIYU_MODEL_KEY') or os.environ.get('DAFEIYU_MODEL_KEY', '')
    if model_key:
        provider['key'] = {'file': 'model.secret'}
        _atomic_private(home / 'model.secret', (model_key.strip() + '\n').encode())
    access = _secret_from_env('DAFEIYU_ONEBOT_TOKEN')
    doc = {'enabled': True, 'send': True, 'old_sender_stopped': True,
           'bot': bot, 'owner': owner, 'rooms': rooms,
           'url': f"ws://127.0.0.1:{_env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)}",
           'provider': provider}
    if os.environ.get('DAFEIYU_OWNER_NAME'):
        doc['owner_name'] = os.environ['DAFEIYU_OWNER_NAME']
    if os.environ.get('DAFEIYU_OWNER_PRONOUN'):
        doc['owner_pronoun'] = os.environ['DAFEIYU_OWNER_PRONOUN']
    if access:
        doc['access'] = {'file': 'snowluma.secret'}
        _atomic_private(home / 'snowluma.secret', (access.strip() + '\n').encode())
    _atomic_private(home / 'live.json', json.dumps(doc, ensure_ascii=False).encode())
    log('已从环境变量生成配置。')
    return sdk


def console_token():
    value = _secret_from_env('DAFEIYU_CONSOLE_TOKEN')
    if value:
        return value
    path = DATA / '.console.token'
    if path.is_file() and not path.is_symlink():
        try:
            return path.read_text().strip()
        except OSError:
            pass
    token = secrets.token_hex(32)
    _atomic_private(path, (token + '\n').encode(), uid=0, gid=0)
    log('已生成控制台口令，请用 show-token 查看。')
    return token


def probe_internal(port, secret):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        conn.request('GET', '/health', headers={
            'X-Dafeiyu-Internal': secret, 'X-ALuo-Probe': 'readiness',
            'Host': f'127.0.0.1:{port}'})
        response = conn.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read(16384))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
    finally:
        conn.close()


def phone_mode(manager):
    raw = os.environ.get('DAFEIYU_LAN_ADVERTISE_IP', '')
    if raw:
        ip, _, prefix = raw.partition('/')
        try:
            return 'bridge', [ip, int(prefix or 24)]
        except ValueError:
            log('DAFEIYU_LAN_ADVERTISE_IP 格式不对，已忽略。')
    if (Path('/.dockerenv').exists()
            and os.environ.get('DAFEIYU_NETWORK_MODE') != 'host'):
        # Bridge without an advertised LAN address: do not expose eth0.
        return 'bridge', None
    return 'host', None


def spawn_worker(manager, release, tier, broker, media, internal_port):
    home = manager.HOME
    home.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_hex(32)
    mode, advertise = phone_mode(manager)
    packet = {'internal_secret': secret, 'internal_port': internal_port,
              'home': str(home), 'phone_port': _env_port('DAFEIYU_PHONE_PORT', 18768),
              'tier': tier, 'advertise': advertise, 'phone_mode': mode,
              'media_fd': media.client.fileno()}
    env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(home),
           'TMPDIR': str(DATA / 'run/tmp'), 'LANG': 'en_US.UTF-8',
           'PYTHONDONTWRITEBYTECODE': '1',
           'ALUO_BROKER_FD': str(broker.client.fileno()),
           'ALUO_MEDIA_FD': str(media.client.fileno())}
    proc = subprocess.Popen(
        [sys.executable, '-I', '-B', str(Path(release) / 'docker/worker.py')],
        stdin=subprocess.PIPE, stdout=None, stderr=None, cwd=str(home), env=env,
        start_new_session=True, pass_fds=(broker.client.fileno(), media.client.fileno()),
        preexec_fn=None if tier == 'docker-single-user' else fence_mod.preexec_for('dafeiyu', with_limits=False))
    body = json.dumps(packet).encode()
    proc.stdin.write(struct.pack('!I', len(body)) + body)
    proc.stdin.flush()
    WORKER['proc'] = proc
    return proc, secret


def wait_ready(port, secret, proc, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not STOP.is_set() and not RESTART.is_set():
        if proc.poll() is not None:
            return None
        data = probe_internal(port, secret)
        if data and data.get('starting') is not True and data.get('app') == 'ALuo':
            return data
        time.sleep(.25)
    return None


def stop_worker(proc, grace=8):
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=5)


def oauth_proxy(port):
    server_holder = {}

    class Handler(socket.socketserver.BaseRequestHandler):
        pass

    import http.server
    import socketserver

    class OAuth(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.split('?')[0] != '/auth/callback':
                body = b'not found\n'
                self.send_response(404)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            conn = http.client.HTTPConnection('127.0.0.1', 18766, timeout=15)
            try:
                conn.request('GET', self.path, headers={'Host': '127.0.0.1:18766'})
                response = conn.getresponse()
                data = response.read()
                status = response.status
                headers = [(k, v) for k, v in response.getheaders()
                           if k.lower() not in ('transfer-encoding', 'connection', 'content-length')]
            except (OSError, http.client.HTTPException):
                body = b'bad gateway\n'
                self.send_response(502)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            finally:
                conn.close()
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(('0.0.0.0', port), OAuth)
    server_holder['server'] = server
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    os.umask(0o077)
    single_env = os.environ.get('DAFEIYU_ALLOW_SINGLE_USER') == '1'
    use_bwrap = fence_mod.check_bwrap() if os.path.exists('/usr/bin/bwrap') or fence_mod.shutil.which('bwrap') else False
    if os.geteuid() != 0 and not use_bwrap and not single_env:
        log('当前不是 root 且 bwrap 不可用：已拒绝启动。需要三用户隔离，或显式设置 DAFEIYU_ALLOW_SINGLE_USER=1。')
        return 2
    tier = ('docker-bwrap' if use_bwrap and os.geteuid() == 0 else
            'docker-uid' if os.geteuid() == 0 else 'docker-single-user')
    single = tier == 'docker-single-user'
    log(f'启动档位：{tier}')

    manager = Manager(DATA)
    init_dirs(manager, single)
    sdk = import_config(manager)

    # Base release sync / image upgrade settlement.
    pin = os.environ.get('DAFEIYU_PIN_RELEASE') == '1'
    previous_stack = manager.stack()
    current = manager.current_release()
    if not current or not (manager.RELEASES / current).is_dir():
        name = manager.install_tree(BASE, sdk_local=sdk)
        manager.write(manager.BASE_RECORD, {'release': name})
        log(f'已装入基础版本 {name}。')
    else:
        staged_name, _target = manager.stage(BASE, sdk_local=sdk)
        recorded = (manager.read_or(manager.BASE_RECORD, {}) or {}).get('release')
        if staged_name != recorded and not pin:
            trial = manager.pending()
            if trial:
                manager.settle(trial, 'aborted', '镜像升级取代试用中的自更新')
                log('试用中的自更新已结算为 aborted。')
            if staged_name in manager.stack():
                pass
            else:
                stack = manager.stack()
                stack.append(staged_name)
                manager.save_stack(stack)
            manager.write(manager.BASE_RECORD, {'release': staged_name})
            log(f'镜像基底已升级：{staged_name}。')
    release_name = manager.current_release()
    release = manager.release_path(release_name)

    def on_restart():
        RESTART.set()

    def qq_status():
        return {'running': any(b.local_port == _env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)
                               for b in bridges), 'valid': True}

    bridges = start_bridges([
        (os.environ.get('DAFEIYU_ONEBOT_UPSTREAM', ''), _env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)),
        (os.environ.get('DAFEIYU_MODEL_UPSTREAM', ''), _env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434)),
    ])
    broker = Broker(manager, release, single_user=single, use_bwrap=use_bwrap,
                    on_restart=on_restart, qq_status=qq_status)
    broker.start()
    media = MediaServer(release, single_user=single, use_bwrap=use_bwrap)
    media.start()

    internal_port = _env_port('DAFEIYU_INTERNAL_PORT', 18770)
    public_port = _env_port('DAFEIYU_PORT', 18765)
    token = console_token() if not single else (console_token())
    facade = Facade(token, internal_port, tier,
                    allowed_hosts=[h.strip() for h in os.environ.get('DAFEIYU_ALLOWED_HOSTS', '').split(',') if h.strip()],
                    behind_https=os.environ.get('DAFEIYU_BEHIND_HTTPS') == '1')
    facade_server = serve_facade(facade, public_port, '')  # secret patched per worker below
    oauth_server = None
    if os.environ.get('DAFEIYU_OAUTH_CALLBACK_PROXY') == '1':
        oauth_server = oauth_proxy(_env_port('DAFEIYU_OAUTH_PROXY_PORT', 18769))

    def handle(signum, frame):
        STOP.set()
        RESTART.set()
    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)

    # We need the facade to inject the per-worker secret; spawn installs it via closure.
    worker_secret = {'value': ''}
    # Patch: console_proxy reads the secret argument captured at serve time.
    facade_server.RequestHandlerClass = type(facade_server.RequestHandlerClass)
    # spawn one worker now and rebuild facade handler with its secret
    proc, secret = spawn_worker(manager, release, tier, broker, media, internal_port)
    worker_secret['value'] = secret
    facade_server.shutdown()
    facade_server.server_close()
    facade_server = serve_facade(facade, public_port, secret)

    try:
        while not STOP.is_set():
            RESTART.clear()
            ready = wait_ready(internal_port, secret, proc)
            if ready is None:
                if proc.poll() is not None:
                    log(f'工作进程已退出（{proc.returncode}）。')
                trial = manager.pending()
                if trial and time.monotonic() - trial.get('at', 0) < 86400:
                    manager.settle(trial, 'rolled_back', '新版本启动未就绪')
                    stack = manager.stack()
                    if stack and stack[-1] == trial['to_release']:
                        manager.save_stack(stack[:-1])
                    release_name = manager.current_release() or trial['from_release']
                    release = manager.release_path(release_name)
                    log(f'已回滚到 {release_name}。')
                    proc, secret = spawn_worker(manager, release, tier, broker, media, internal_port)
                    facade_server.shutdown(); facade_server.server_close()
                    facade_server = serve_facade(facade, public_port, secret)
                    continue
                time.sleep(1)
                if proc.poll() is not None and not STOP.is_set():
                    proc, secret = spawn_worker(manager, release, tier, broker, media, internal_port)
                    facade_server.shutdown(); facade_server.server_close()
                    facade_server = serve_facade(facade, public_port, secret)
                continue
            log('工作台已就绪。')
            trial = manager.pending()
            deadline = time.monotonic() + 600 if trial else None
            while not STOP.is_set() and not RESTART.is_set():
                if proc.poll() is not None:
                    break
                if trial:
                    complaint = manager.complaint(trial)
                    if complaint:
                        manager.write(manager.UNHEALTHY_CHECK if hasattr(manager, 'UNHEALTHY_CHECK') else manager.ROOT / 'selfupdate-unhealthy.seen', {})
                        RESTART.set()
                        break
                    if time.monotonic() > deadline:
                        manager.settle(trial, 'kept', '试用期通过')
                        log('自更新试用期通过。')
                        trial = None
                        deadline = None
                STOP.wait(.5)
            if STOP.is_set():
                break
            stop_worker(proc)
            trial = manager.pending()
            if trial:
                complaint = manager.complaint(trial)
                reason = complaint or ('新版本已退出' if proc.poll() is not None else '收到重启/回滚请求')
                # A manual restart during probation keeps watching the same release;
                # a crash/complaint rolls back.
                if complaint or proc.poll() is not None:
                    stack = manager.stack()
                    manager.settle(trial, 'rolled_back', reason)
                    if stack and stack[-1] == trial['to_release']:
                        manager.save_stack(stack[:-1])
                    release_name = manager.current_release() or trial['from_release']
                    release = manager.release_path(release_name)
                    broker.release = release
                    media.release = release
                    media.helper = release / 'docker/media_helper.py'
                    log(f'已回滚到 {release_name}。')
                else:
                    release = manager.release_path(trial['to_release'])
            else:
                release = manager.release_path(manager.current_release())
                broker.release = release
                media.release = release
                media.helper = release / 'docker/media_helper.py'
            proc, secret = spawn_worker(manager, release, tier, broker, media, internal_port)
            facade_server.shutdown(); facade_server.server_close()
            facade_server = serve_facade(facade, public_port, secret)
    finally:
        stop_worker(proc)
        media.close()
        broker.close()
        for bridge in bridges:
            bridge.close()
        facade_server.shutdown()
        if oauth_server:
            oauth_server.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
