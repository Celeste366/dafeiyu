"""Volume multi-version releases for the Docker runtime.

Mirrors ``mac/manager.py`` state files but rooted at ``/data`` and owned by
the supervisor (root). ``contents``/``fingerprint`` are reused from the
trusted base copy of ``mac/manager.py`` so the Docker release and the macOS
release always agree on what ships; ``docker/`` was added to its ``TYPES``.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

NAME = re.compile(r'(?:0\.[345]|1\.0)-[0-9a-f]{20}')
LIMITS = dict(probation_seconds=600, health_seconds=60, ready_seconds=120)


class Failure(Exception):
    pass


def _load_mac_manager(base):
    path = Path(base) / 'mac/manager.py'
    spec = importlib.util.spec_from_file_location('dafeiyu_mac_manager', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Manager:
    def __init__(self, data):
        self.ROOT = Path(data)
        self.RELEASES = self.ROOT / 'releases'
        self.HOME = self.ROOT / 'data-live'
        self.STATE = self.ROOT / 'releases.json'
        self.LIVE = self.ROOT / 'server.json'
        self.MARKER = self.ROOT / '.aluo-managed'
        self.PENDING = self.ROOT / 'pending_update.json'
        self.RESULT = self.HOME / 'selfupdate-result.json'
        self.UNHEALTHY = self.HOME / 'selfupdate-unhealthy.json'
        self.BASE_RECORD = self.ROOT / 'base_release.json'
        self.mac = None

    # -- tiny 0600 root JSON state (supervisor is the only writer) ----------
    def write(self, path, value):
        path = Path(path)
        if path.is_symlink():
            raise Failure('控制文件异常，已中止。')
        body = json.dumps(value).encode()
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix='.state-')
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, body)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(name, path)

    def read(self, path):
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise Failure('找不到有效的本机状态，请先安装。')
        return json.loads(path.read_text(encoding='utf8'))

    def read_or(self, path, default):
        try:
            return self.read(path)
        except Exception:
            return default

    def stack(self):
        value = self.read_or(self.STATE, [])
        return value if isinstance(value, list) and all(isinstance(x, str) for x in value) else []

    def save_stack(self, stack):
        self.write(self.STATE, stack)

    # -- releases ------------------------------------------------------------
    def contents(self, base):
        if self.mac is None:
            self.mac = _load_mac_manager(base)
        return self.mac.contents(Path(base), version='1.0')

    def fingerprint(self, base):
        if self.mac is None:
            self.mac = _load_mac_manager(base)
        return self.mac.fingerprint(Path(base), version='1.0')

    def release_path(self, name):
        if not NAME.fullmatch(name or ''):
            raise Failure('无效的版本记录。')
        target = self.RELEASES / name
        if target.is_symlink():
            raise Failure('版本路径不能使用链接。')
        return target

    def stage(self, source, sdk_local=None):
        """Copy the distribution files of ``source`` into a fresh release dir."""
        self.RELEASES.mkdir(mode=0o755, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.RELEASES) as folder:
            temp = Path(folder) / 'files'
            for rel in self.contents(source):
                dest = temp / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((Path(source) / rel).read_bytes())
            if sdk_local:
                src = Path(sdk_local)
                if src.is_file() and not src.is_symlink():
                    dest = temp / 'luo/_sdk_local.json'
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(src.read_bytes())
            name = self.fingerprint(temp)
            target = self.RELEASES / name
            if not target.exists():
                os.replace(temp, target)
            return name, target

    def install_tree(self, source, note='', *, sdk_local=None, cancelled=None):
        name, target = self.stage(source, sdk_local=sdk_local)
        stack = self.stack()
        if name in stack:
            stack.remove(name)
        stack.append(name)
        self.save_stack(stack)
        return name

    def current_release(self):
        stack = self.stack()
        return stack[-1] if stack else None

    def pending(self):
        try:
            if self.PENDING.is_symlink():
                return None
            value = json.loads(self.PENDING.read_text(encoding='utf8'))
        except (OSError, ValueError):
            return None
        names = [value.get(k) for k in ('from_release', 'to_release')] if isinstance(value, dict) else []
        if len(names) != 2 or names[0] == names[1]:
            return None
        if not all(isinstance(n, str) and NAME.fullmatch(n) for n in names):
            return None
        return value

    def settle(self, trial, outcome, reason):
        try:
            self.write(self.RESULT, dict(patch_id=trial.get('patch_id'), outcome=outcome,
                                         reason=reason, at=time.time(),
                                         from_release=trial['from_release'],
                                         to_release=trial['to_release']))
        except Exception:
            pass
        for path in (self.PENDING, self.UNHEALTHY):
            try:
                path.unlink()
            except OSError:
                pass

    def complaint(self, trial):
        try:
            value = json.loads(self.UNHEALTHY.read_text(encoding='utf8'))
        except (OSError, ValueError):
            return ''
        if isinstance(value, dict) and value.get('patch_id') == trial.get('patch_id'):
            reason = value.get('reason')
            return '新版本自报异常：' + (reason[:300] if isinstance(reason, str) else '')
        return ''
