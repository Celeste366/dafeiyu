"""UID-drop and optional bubblewrap fences for the Docker runtime.

The supervisor (root) spawns three unprivileged users: ``dafeiyu`` (10001,
the workbench), ``workshop`` (10002, workshop tools and update tests) and
``media`` (10003, untrusted QQ media decoding, no data-directory access).
"""
import ctypes
import os
import resource
import shutil
import signal
import subprocess
import time

USERS = {'dafeiyu': (10001, 10001), 'workshop': (10002, 10002), 'media': (10003, 10003)}
PROTECTED = ('.git', '.runtime', 'published', 'active.json', 'incidents.jsonl', 'prompt_overlay.md')
_PR_SET_NO_NEW_PRIVS = 38


def ids(name):
    return USERS[name]


def drop_to(uid, gid):
    """preexec helper: shed groups, set gid/uid, deny privilege escalation."""
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    libc = ctypes.CDLL('libc.so.6', use_errno=True)
    libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)


def limits(cpu=120, nofile=256, nproc=64, fsize=32 * 1024 * 1024):
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
    resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))


def preexec_for(name, *, with_limits=True):
    uid, gid = USERS[name]

    def apply():
        drop_to(uid, gid)
        if with_limits:
            limits()

    return apply


def check_bwrap():
    binary = shutil.which('bwrap')
    if not binary:
        return False
    try:
        done = subprocess.run([binary, '--ro-bind', '/', '/', '--unshare-pid',
                               '--unshare-ipc', '--die-with-parent', '/bin/true'],
                              capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def bwrap_wrap(bwrap, *, workspace=None, protected_ro=(), network=True, tmp=None):
    """Wrap a command so the data directory is hidden but the workspace is writable."""
    args = [bwrap, '--ro-bind', '/usr', '/usr', '--ro-bind', '/bin', '/bin',
            '--ro-bind', '/lib', '/lib', '--ro-bind', '/lib64', '/lib64',
            '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
            '--unshare-pid', '--unshare-ipc', '--die-with-parent']
    if not network:
        args.append('--unshare-net')
    if workspace:
        args += ['--bind', str(workspace), str(workspace)]
        for name in protected_ro:
            target = os.path.join(str(workspace), name)
            args += ['--ro-bind', target, target]
    args += ['--chdir', str(workspace or '/tmp')]
    return args


def sweep_uid(uid):
    """Kill leftover processes of a dropped user (setsid escapees included)."""
    for name in os.listdir('/proc') if os.path.isdir('/proc') else []:
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            if os.stat(f'/proc/{name}').st_uid != uid:
                continue
            os.kill(int(name), signal.SIGKILL)
        except (OSError, ValueError):
            continue


def kill_group(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def group_rss(pid):
    try:
        from platforms.linux import process_group_rss
        return process_group_rss(pid)
    except Exception:
        return 0


def watch_memory(child, memory_mb, cancelled=lambda: False, deadline_seconds=900):
    """Poll /proc every 250 ms; return True when the tree was killed for memory."""
    deadline = time.monotonic() + deadline_seconds
    limit = memory_mb * 1024 * 1024 if memory_mb else 0
    while child.poll() is None and not cancelled() and time.monotonic() < deadline:
        if limit and group_rss(child.pid) > limit:
            return True
        time.sleep(.25)
    return False
