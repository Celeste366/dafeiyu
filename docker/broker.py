"""Broker compatible with ``luo/outside.py`` (ALUO_BROKER_FD) plus the media channel.

Runs inside the supervisor (root). ``tool``/``test`` drop to the workshop
user (UID 10002) with RLIMITs and a /proc memory watchdog; media decoding
runs as UID 10003 through a separate socketpair so it never blocks the
broker. ``bwrap`` is used automatically when the probe passes.
"""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

from . import fence as fence_mod
from .manager import Failure

MAX_MESSAGE = 65536
MAX_CALLS = 8
TEST_SECONDS = 600
TOOL_SECONDS = 900
GENERIC = '隔离服务拒绝了请求。'
SINGLE = 'docker-single-user 降级模式：工具工坊与自更新已禁用。'
OP_CODES = {'still': 0, 'video': 1, 'grid': 2}
CODE_OPS = {v: k for k, v in OP_CODES.items()}


class Refused(ValueError):
    pass


def require(condition, message=GENERIC):
    if not condition:
        raise Refused(message)


def send(sock, **value):
    data = json.dumps(value, ensure_ascii=False).encode()
    require(len(data) <= MAX_MESSAGE)
    sock.sendall(struct.pack('!I', len(data)) + data)


def receive(sock, fds):
    header, rights, flags, _ = socket.recv_fds(sock, 4, 5)
    fds.extend(rights)
    require(not flags & socket.MSG_CTRUNC and len(fds) <= 5)
    for fd in fds:
        os.set_inheritable(fd, False)
    deadline = time.monotonic() + 5

    def fill(data, n):
        while len(data) < n:
            require(time.monotonic() < deadline)
            chunk = sock.recv(n - len(data))
            require(chunk)
            data += chunk
        return data

    size, = struct.unpack('!I', fill(header, 4))
    require(0 < size <= MAX_MESSAGE)

    def unique(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs))
        return value

    request = json.loads(fill(b'', size), object_pairs_hook=unique)
    require(isinstance(request, dict) and type(request.get('op')) is str)
    return request


def protected(tree, *, commands=True):
    """Bytes of the install-only trees; releases must match to roll back."""
    tree = Path(tree)
    files = {}
    for name in ('mac', 'platforms', 'windows', 'docker'):
        folder = tree / name
        require(not folder.is_symlink())
        if not folder.is_dir():
            continue
        for path in folder.rglob('*'):
            require(not path.is_symlink())
            if path.is_file():
                files[path.relative_to(tree)] = path.read_bytes()
    limits = tree / 'luo/tool_runtime.py'
    require(not limits.is_symlink())
    if limits.exists():
        require(limits.is_file())
        files[limits.relative_to(tree)] = limits.read_bytes()
    if not commands:
        return files
    catalog = tree / 'luo/_sdk_local.json'
    require(not catalog.is_symlink())
    if catalog.exists():
        require(catalog.is_file())
        files[catalog.relative_to(tree)] = catalog.read_bytes()
    for path in tree.iterdir():
        if path.name.casefold().endswith('.command'):
            require(path.is_file() and not path.is_symlink())
            files[path.relative_to(tree)] = path.read_bytes()
    return files


def copy_request(tmp, source, dest, cancelled):
    tmp = Path(tmp)
    require(type(source) is str and len(source) <= 4096 and '\0' not in source)
    parts = Path(source).relative_to(tmp).parts
    require(0 < len(parts) <= 8 and '..' not in parts)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    count = [4096]
    remaining = [64 * 1024 * 1024]

    def take():
        count[0] -= 1
        require(count[0] >= 0 and not cancelled())

    def copy(directory, out, depth):
        require(depth <= 24)
        out.mkdir(mode=0o700)
        with os.scandir(directory) as entries:
            for entry in entries:
                take()
                name = entry.name
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                fd = os.open(name, flags, dir_fd=directory)
                try:
                    info = os.fstat(fd)
                    if stat.S_ISDIR(info.st_mode):
                        copy(fd, out / name, depth + 1)
                        continue
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                            and info.st_uid in (os.getuid(), 10001)
                            and info.st_size <= remaining[0])
                    with (out / name).open('xb') as target:
                        while chunk := os.read(fd, 65536):
                            remaining[0] -= len(chunk)
                            require(remaining[0] >= 0 and not cancelled())
                            target.write(chunk)
                finally:
                    os.close(fd)

    directory = os.open(tmp, flags | os.O_DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        copy(directory, dest, 0)
    finally:
        os.close(directory)


class Broker:
    def __init__(self, manager, release, *, single_user=False, use_bwrap=False,
                 on_restart=None, qq_status=None):
        self.m = manager
        self.release = Path(release)
        self.single_user = single_user
        self.use_bwrap = use_bwrap and not single_user
        self.bwrap = shutil.which('bwrap') if self.use_bwrap else None
        self.on_restart = on_restart or (lambda: None)
        self.qq_status = qq_status or (lambda: dict(running=False, valid=True))
        self.control, self.client = socket.socketpair()
        self.done = threading.Event()
        self.slots = threading.BoundedSemaphore(MAX_CALLS)
        self.update = threading.Lock()
        self.tickets = {}
        self.active = 0
        self.active_lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve, daemon=True, name='dafeiyu-broker')

    @property
    def client_fd(self):
        return self.client.fileno()

    def start(self):
        self.thread.start()

    def close(self):
        self.done.set()
        try:
            self.client.close()
        except OSError:
            pass
        try:
            self.control.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self.thread.ident is not None:
            self.thread.join(2)
        for folder in self.tickets.values():
            folder.cleanup()

    def serve(self):
        while not self.done.is_set():
            fds = []
            try:
                tag, fds, flags, _ = socket.recv_fds(self.control, 1, 1)
                if not tag:
                    return
                if tag != b'+' or flags & socket.MSG_CTRUNC or len(fds) != 1:
                    continue
                require(stat.S_ISSOCK(os.fstat(fds[0]).st_mode))
                sock = socket.socket(fileno=fds.pop())
                try:
                    sock.set_inheritable(False)
                    require(sock.family == socket.AF_UNIX and sock.type == socket.SOCK_STREAM
                            and not sock.getpeername() and not sock.getsockname())
                    sock.settimeout(5)
                    if not self.slots.acquire(False):
                        send(sock, error='隔离服务正忙。')
                        continue
                    threading.Thread(target=self.handle, args=(sock,), daemon=True).start()
                    sock = None
                finally:
                    if sock is not None:
                        sock.close()
            except Exception:
                if self.done.is_set():
                    return
            finally:
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def handle(self, sock):
        fds = []
        try:
            with sock:
                try:
                    send(sock, ready=True)
                    req = receive(sock, fds)
                    import select

                    def cancelled():
                        return self.done.is_set() or bool(select.select([sock], [], [], 0)[0])

                    send(sock, **self.dispatch(req, fds, cancelled))
                except Exception as exc:
                    try:
                        send(sock, error=str(exc)[:500] if isinstance(exc, (Refused, Failure)) else GENERIC)
                    except OSError:
                        pass
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.slots.release()

    def dispatch(self, req, fds, cancelled):
        op = req.pop('op')
        if op in ('tool', 'test', 'install', 'restart', 'rollback') and self.single_user:
            raise Refused(SINGLE)
        if op == 'tool':
            require(set(req) == {'memory_mb'} and len(fds) in (4, 5))
            return self.tool(fds, req['memory_mb'], cancelled)
        require(not fds)
        if op == 'test':
            require(set(req) == {'folder'})
            return self.test(req['folder'], cancelled)
        if op == 'qq':
            require(set(req) == {'action'})
            return self.qq(req['action'])
        if op == 'state':
            require(not req)
            stack = self.m.stack()
            return dict(previous=stack[-2] if len(stack) > 1 else None,
                        marker=self.m.pending(), ports=())
        with self.update:
            require(not cancelled())
            if op == 'install':
                require(set(req) == {'ticket', 'patch_id'})
                return self.install(req['ticket'], req['patch_id'], cancelled)
            if op == 'rollback':
                display = req.pop('owner_name', '机主')
                require(not req and type(display) is str and 1 <= len(display) <= 12 and display.isprintable())
                return self.rollback(cancelled, display)
            require(not req)
            if op == 'restart':
                self.on_restart()
                return {}
        raise Refused(GENERIC)

    def _fix_workshop_perms(self, workspace):
        """Root-side repair before a dropped run: workshop reads its working
        files (0660, setgid dirs) and only reads protected entries (0640)."""
        if self.single_user:
            return

        def fix(path, mode):
            try:
                if path.is_symlink():
                    return
                os.chown(path, -1, 10002, follow_symlinks=False)
                os.chmod(path, mode, follow_symlinks=False)
            except OSError:
                pass

        def walk(path, dir_mode, file_mode):
            fix(path, dir_mode)
            try:
                entries = list(os.scandir(path))
            except OSError:
                return
            for entry in entries:
                child = Path(entry.path)
                if child.is_symlink():
                    continue
                if child.is_dir():
                    walk(child, dir_mode, file_mode)
                else:
                    fix(child, file_mode)

        fix(workspace, 0o750)
        for name in fence_mod.PROTECTED:
            target = workspace / name
            if target.exists():
                if target.is_dir():
                    walk(target, 0o750, 0o640)
                else:
                    fix(target, 0o640)
        for name in ('tools', 'tests', 'hooks', 'notes', 'state'):
            target = workspace / name
            if target.is_dir():
                walk(target, 0o2770, 0o660)
        runtime = workspace / '.runtime'
        if runtime.is_dir():
            walk(runtime, 0o750, 0o640)

    def _note(self, delta):
        with self.active_lock:
            self.active += delta
            left = self.active
        if left == 0 and delta < 0 and not self.single_user:
            fence_mod.sweep_uid(10002)

    def tool(self, fds, memory, cancelled):
        import fcntl
        require(type(memory) is int and 0 <= memory <= 65536)
        for fd, access in zip(fds, (1, 1, 1, 0, 0)):
            require(stat.S_ISFIFO(os.fstat(fd).st_mode)
                    and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == access)
        out, err, rpc_out, rpc_in, *stdin = fds
        workspace = (self.m.HOME / 'workshop').resolve()
        self._fix_workshop_perms(workspace)
        stub = workspace / '.runtime/workshop_stub.py'
        require(stub.is_file() and not stub.is_symlink())
        command = [sys.executable, '-I', '-B', str(stub), str(rpc_out), str(rpc_in)]
        if self.bwrap:
            command = fence_mod.bwrap_wrap(self.bwrap, workspace=workspace,
                                           protected_ro=fence_mod.PROTECTED) + command
        env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(workspace),
               'TMPDIR': str(workspace / 'state/tmp'), 'LANG': 'en_US.UTF-8',
               'PYTHONDONTWRITEBYTECODE': '1'}
        require(not cancelled())
        self._note(1)
        child = None
        try:
            child = subprocess.Popen(command, cwd=workspace, env=env, start_new_session=True,
                                     pass_fds=tuple(dict.fromkeys([rpc_out, rpc_in] + stdin)),
                                     stdin=stdin[0] if stdin else subprocess.DEVNULL,
                                     stdout=out, stderr=err,
                                     preexec_fn=fence_mod.preexec_for('workshop'))
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
        over = False
        try:
            over = fence_mod.watch_memory(child, memory, cancelled, TOOL_SECONDS)
        finally:
            fence_mod.kill_group(child)
            self._note(-1)
        return dict(exit=child.returncode, over_memory=over)

    def test(self, source, cancelled):
        tmp_root = self.m.ROOT / 'run/tmp'
        tmp_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = self.m.ROOT / 'staging'
        staging.mkdir(mode=0o700, exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=staging)
        try:
            base = Path(folder.name)
            snapshot = base / 'files'
            copy_request(tmp_root, source, snapshot, cancelled)
            require(protected(snapshot) == protected(self.release),
                    '隔离用的文件只能随安装包更新。')
            extra = {p.relative_to(snapshot) for p in snapshot.rglob('*') if p.is_file()} \
                - set(self.m.contents(snapshot))
            require(not extra, '这个文件不会被安装：' + str(min(extra, default=''))[:200])
            with tempfile.TemporaryDirectory(dir=staging) as work_name:
                work = Path(work_name)
                try:
                    ok, passed, failed, output = run_tests(snapshot, work, cancelled,
                                                           use_bwrap=bool(self.bwrap))
                except subprocess.TimeoutExpired:
                    ok, passed, failed, output = False, 0, 1, '测试超过 600 秒，已中止。'
            result = dict(ok=ok, passed=passed, failed=failed, output_tail=output[-6000:])
            if ok:
                with self.update:
                    require(not cancelled())
                    if len(self.tickets) >= MAX_CALLS:
                        self.tickets.pop(next(iter(self.tickets))).cleanup()
                    ticket = secrets.token_hex(32)
                    self.tickets[ticket] = folder
                    folder = None
                    result['ticket'] = ticket
            return result
        finally:
            if folder:
                folder.cleanup()

    def install(self, ticket, patch_id, cancelled):
        require(type(ticket) is str and ticket in self.tickets and type(patch_id) is str
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', patch_id))
        if self.m.PENDING.exists():
            return dict(busy=True)
        with self.tickets.pop(ticket) as folder:
            name = self.m.install_tree(Path(folder) / 'files', 'selfupdate ' + patch_id,
                                       cancelled=cancelled)
        if name != self.release.name:
            self.m.write(self.m.PENDING, dict(
                from_release=self.release.name, to_release=name, patch_id=patch_id,
                at=time.time(), **{'probation_seconds': 600, 'health_seconds': 60,
                                   'ready_seconds': 120}))
        return dict(release=name)

    def rollback(self, cancelled, display):
        trial = self.m.pending()
        probation = trial and trial['to_release'] == self.release.name
        stack = self.m.stack()
        previous = trial['from_release'] if probation else stack[-2] if len(stack) > 1 else None
        require(previous, '没有更早的版本可以回退')
        tree = self.m.release_path(previous)
        require(previous.startswith('1.0-')
                and (tree / 'docker/broker.py').is_file()
                and protected(tree, commands=False) == protected(self.release, commands=False),
                '上一个版本和现在不一样，要退回去请换回旧镜像。')
        require(not cancelled())
        if probation:
            self.m.write(self.m.UNHEALTHY, dict(patch_id=trial['patch_id'],
                                                reason=display + '手动回滚', at=time.time()))
            self.on_restart()
            return dict(mode='probation', to=previous)
        self.m.save_stack(stack[:-1])
        self.on_restart()
        return dict(mode='stack', to=previous)

    def qq(self, action):
        require(action in ('ensure', 'status', 'close'))
        return self.qq_status()


def run_tests(snapshot, work, cancelled=lambda: False, use_bwrap=False):
    snapshot = Path(snapshot)
    tree = Path(work) / 'run'
    shutil.copytree(snapshot, tree)
    scratch = Path(work) / 'scratch'
    scratch.mkdir()
    try:
        os.chown(scratch, 10002, 10002)
        os.chown(tree, 10002, 10002)
    except OSError:
        pass
    tests = tree / 'tests'
    if not any(tests.glob('test_*.py')):
        return False, 0, 0, '这个版本里没有 tests/，无法验证补丁。'
    env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(scratch),
           'TMPDIR': str(scratch), 'ALUO_ROOT': str(scratch / 'ALuo'),
           'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'en_US.UTF-8',
           'PYTHONPATH': os.pathsep.join((str(tree), str(tests)))}
    command = [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py']
    if use_bwrap:
        bwrap = shutil.which('bwrap')
        if bwrap:
            command = fence_mod.bwrap_wrap(bwrap, workspace=tree, network=False) + command
    deadline = time.monotonic() + TEST_SECONDS
    child = subprocess.Popen(command, cwd=tree, env=env, start_new_session=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             preexec_fn=fence_mod.preexec_for('workshop'))
    try:
        output = b''
        while True:
            require(not cancelled())
            try:
                chunk = child.stdout.read1(65536) if hasattr(child.stdout, 'read1') else b''
            except (OSError, ValueError):
                chunk = b''
            if chunk:
                output = (output + chunk)[-32768:]
                continue
            if child.poll() is not None:
                break
            if time.monotonic() > deadline:
                raise subprocess.TimeoutExpired(command[0], TEST_SECONDS)
            time.sleep(.05)
    finally:
        fence_mod.kill_group(child)
    text = output.decode('utf8', 'replace')
    match = re.search(r'^Ran (\d+) tests? in', text, re.M)
    total = int(match[1]) if match else 0
    if child.returncode or not total:
        failed = sum(int(n) for n in re.findall(r'(?:failures|errors|unexpected successes)=(\d+)', text)) or 1
        return False, max(0, total - failed), failed, text
    node = shutil.which('node')
    cases = sorted((snapshot / 'tests').glob('test_*.mjs'))
    if cases:
        if not node:
            return False, total, 1, '找不到 Node.js，无法完成前端测试。'
        for test in cases:
            done = subprocess.run([node, str(test.relative_to(snapshot))], cwd=tree, env=env,
                                  capture_output=True, timeout=max(1, deadline - time.monotonic()),
                                  preexec_fn=fence_mod.preexec_for('workshop'))
            if done.returncode:
                return False, total, 1, text + '\n' + test.name + ' 失败\n' + done.stdout.decode('utf8', 'replace')
            total += 1
    fence_mod.sweep_uid(10002)
    return True, total, 0, text


class MediaServer:
    """ALUO_MEDIA_FD channel: [4B len][1B op][data] -> [4B len][result]."""

    def __init__(self, release, *, single_user=False, use_bwrap=False):
        self.release = Path(release)
        self.single_user = single_user
        self.helper = self.release / 'docker/media_helper.py'
        self.bwrap = shutil.which('bwrap') if use_bwrap and not single_user else None
        self.control, self.client = socket.socketpair()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True, name='dafeiyu-media')

    def start(self):
        self.thread.start()

    def close(self):
        self.done.set()
        for sock in (self.control, self.client):
            try:
                sock.close()
            except OSError:
                pass

    def _read_exact(self, sock, count):
        data = bytearray()
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise OSError('media channel closed')
            data.extend(chunk)
        return bytes(data)

    def _serve(self):
        control = self.control
        control.settimeout(.5)
        while not self.done.is_set():
            try:
                size = struct.unpack('!I', self._read_exact(control, 4))[0]
                if not 1 < size <= 24 * 1024 * 1024 + 1:
                    raise ValueError('invalid media input')
                payload = self._read_exact(control, size)
                operation = CODE_OPS.get(payload[0])
                result = self.decode(operation, payload[1:]) if operation else b''
                control.sendall(struct.pack('!I', len(result)) + result)
            except (socket.timeout, TimeoutError):
                continue
            except (OSError, ValueError):
                if self.done.is_set():
                    return

    def decode(self, operation, data):
        if self.single_user:
            sys.path.insert(0, str(self.release))
            try:
                from platforms.linux import _local_decode
                return _local_decode(operation, data, 20)
            except Exception:
                return b''
            finally:
                try:
                    sys.path.remove(str(self.release))
                except ValueError:
                    pass
        command = [sys.executable, '-I', '-B', str(self.helper), operation]
        if self.bwrap:
            command = fence_mod.bwrap_wrap(self.bwrap, network=False) + command
        try:
            done = subprocess.run(command, input=data, capture_output=True, timeout=25,
                                  cwd='/nonexistent' if os.path.isdir('/nonexistent') else '/',
                                  env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/nonexistent',
                                       'TMPDIR': '/tmp', 'LANG': 'C'},
                                  preexec_fn=fence_mod.preexec_for('media', with_limits=False))
        except (OSError, subprocess.SubprocessError):
            return b''
        result = done.stdout if done.returncode == 0 else b''
        return result if len(result) <= 16 * 1024 * 1024 else b''
