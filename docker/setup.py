"""Headless setup/status helpers run inside the container.

Usage (from the host): ``docker compose exec dafeiyu python3 docker/setup.py status``
Commands: setup, status, show-token, rollback, smoke.
"""
import getpass
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DATA = Path(os.environ.get('DAFEIYU_DATA') or '/data')
HOME = DATA / 'data-live'


def _private(path, data):
    tmp = path.with_name('.' + path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.geteuid() == 0:
        os.chown(tmp, 10001, 10001)
    os.replace(tmp, path)


def _ask(prompt, env_name='', secret=False):
    value = os.environ.get(env_name, '') if env_name else ''
    if value:
        return value
    return (getpass.getpass(prompt) if secret else input(prompt)).strip()


def cmd_setup():
    HOME.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(HOME, 10001, 10002)
        os.chmod(HOME, 0o710)
    bot = _ask('机器人 QQ 号：', 'DAFEIYU_BOT_QQ')
    owner = _ask('主人 QQ 号：', 'DAFEIYU_OWNER_QQ')
    rooms_raw = _ask('授权群号（逗号分隔）：', 'DAFEIYU_ROOMS')
    rooms = [r.strip() for r in rooms_raw.split(',') if r.strip()]
    if not bot or not owner or not rooms:
        print('配置不完整，未写入。')
        return 2
    lane = _ask('模型线路（local/terra/claude，订阅选 terra）：', 'DAFEIYU_MODEL_LANE') or 'local'
    models = {'terra': 'gpt-6.1-terra', 'claude': 'claude-sonnet-5-5'}
    if lane == 'local':
        provider = {'lane': 'local', 'model': os.environ.get('DAFEIYU_MODEL_NAME') or 'local',
                    'base': 'http://127.0.0.1:11434/v1', 'consent': True}
    else:
        provider = {'lane': lane, 'model': models.get(lane, lane), 'consent': True}
    key = _ask('模型密钥（可留空）：', 'DAFEIYU_MODEL_KEY', secret=True)
    if key:
        provider['key'] = {'file': 'model.secret'}
        _private(HOME / 'model.secret', (key + '\n').encode())
    access = _ask('OneBot 口令（可留空）：', 'DAFEIYU_ONEBOT_TOKEN', secret=True)
    doc = {'enabled': True, 'send': True, 'old_sender_stopped': True,
           'bot': bot, 'owner': owner, 'rooms': rooms,
           'url': 'ws://127.0.0.1:3001', 'provider': provider}
    if access:
        doc['access'] = {'file': 'snowluma.secret'}
        _private(HOME / 'snowluma.secret', (access + '\n').encode())
    _private(HOME / 'live.json', json.dumps(doc, ensure_ascii=False).encode())
    print('已写入配置。重启容器后生效：docker compose restart')
    return 0


def cmd_status():
    live = HOME / 'live.json'
    token = DATA / '.console.token'
    print('数据目录：' + str(DATA))
    print('已配置：' + ('是' if live.is_file() else '否（请先运行 setup 或挂载 /config）'))
    print('控制台口令：' + ('已生成' if token.is_file() else '未生成（启动时生成）'))
    if not os.environ.get('DAFEIYU_LAN_ADVERTISE_IP') and Path('/.dockerenv').exists():
        print('手机扫码：当前是 bridge 模式且未设 DAFEIYU_LAN_ADVERTISE_IP，扫码不可用。')
        print('请设置 DAFEIYU_LAN_ADVERTISE_IP=局域网IP/前缀 并映射 18768 端口，或改用 host 网络。')
    return 0


def cmd_show_token():
    path = DATA / '.console.token'
    if not path.is_file():
        print('尚未生成口令。')
        return 1
    print(path.read_text().strip())
    return 0


def cmd_rollback():
    from docker.manager import Manager
    manager = Manager(DATA)
    stack = manager.stack()
    if len(stack) < 2:
        print('没有更早的版本。')
        return 1
    trial = manager.pending()
    if trial:
        manager.write(manager.UNHEALTHY, dict(patch_id=trial.get('patch_id'),
                                              reason='容器内手动回滚', at=__import__('time').time()))
        print('试用中的新版本将被回滚，Supervisor 会自动重启旧版本。')
        return 0
    manager.save_stack(stack[:-1])
    print(f'已回退到 {stack[-2]}。重启容器后生效：docker compose restart')
    return 0


def cmd_smoke():
    import http.client
    port = int(os.environ.get('DAFEIYU_PORT') or 18765)
    try:
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        conn.request('GET', '/healthz')
        response = conn.getresponse()
        body = response.read()
        conn.close()
        print(body.decode('utf8', 'replace'))
        return 0 if response.status == 200 else 1
    except OSError as error:
        print(f'未就绪：{type(error).__name__}。容器是否在运行？')
        return 1


COMMANDS = {'setup': cmd_setup, 'status': cmd_status, 'show-token': cmd_show_token,
            'rollback': cmd_rollback, 'smoke': cmd_smoke}


def main(argv):
    if len(argv) != 2 or argv[1] not in COMMANDS:
        print('用法：setup|status|show-token|rollback|smoke')
        return 2
    return COMMANDS[argv[1]]()


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
