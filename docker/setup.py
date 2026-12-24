"""Headless setup/status helpers run inside the container.

Usage (from the host): ``docker compose exec dafeiyu python3 docker/setup.py status``
Commands: setup, status, show-token, rollback, smoke.
"""
import getpass
import http.client
import json
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DATA = Path(os.environ.get('DAFEIYU_DATA') or '/data')
HOME = DATA / 'data-live'


def _private(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.' + secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.geteuid() == 0:
        os.chown(tmp, 10001, 10001)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _ask(prompt, env_name='', secret=False):
    value = os.environ.get(env_name, '') if env_name else ''
    if value:
        return value
    return (getpass.getpass(prompt) if secret else input(prompt)).strip()


def _env_port(name, default):
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def _probe_healthz():
    port = _env_port('DAFEIYU_PORT', 18765)
    try:
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        conn.request('GET', '/healthz')
        response = conn.getresponse()
        body = json.loads(response.read(4096))
        conn.close()
        return response.status, body
    except Exception:
        return None, None


def cmd_setup():
    HOME.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(HOME, 10001, 10001)
        os.chmod(HOME, 0o700)
    bot = _ask('机器人 QQ 号：', 'DAFEIYU_BOT_QQ')
    owner = _ask('主人 QQ 号：', 'DAFEIYU_OWNER_QQ')
    rooms_raw = _ask('授权群号（逗号分隔）：', 'DAFEIYU_ROOMS')
    rooms = [r.strip() for r in rooms_raw.split(',') if r.strip()]
    if not bot or not owner or not rooms:
        print('配置不完整，未写入。')
        return 2
    onebot_port = _env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)
    model_port = _env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434)
    lane = _ask('模型线路（local/subscription/terra/claude，ChatGPT 订阅选 subscription）：', 'DAFEIYU_MODEL_LANE') or 'local'
    models = {'terra': 'gpt-6.1-terra', 'claude': 'claude-sonnet-5-5'}
    if lane == 'subscription':
        provider = {'lane': 'local', 'model': models['terra'],
                    'base': 'http://127.0.0.1:18766/v1', 'consent': True}
    elif lane == 'local':
        provider = {'lane': 'local', 'model': os.environ.get('DAFEIYU_MODEL_NAME') or 'local',
                    'base': f'http://127.0.0.1:{model_port}/v1', 'consent': True}
    else:
        provider = {'lane': lane, 'model': os.environ.get('DAFEIYU_MODEL_NAME') or models.get(lane, lane),
                    'consent': True}
    key = _ask('模型密钥（直连 terra/claude 必填，订阅/本机可留空）：', 'DAFEIYU_MODEL_KEY', secret=True)
    if lane in models and not key:
        print(f'线路 {lane} 需要模型密钥，未写入。')
        return 2
    if key:
        provider['key'] = {'file': 'model.secret'}
        _private(HOME / 'model.secret', (key + '\n').encode())
    access = _ask('OneBot 口令（可留空）：', 'DAFEIYU_ONEBOT_TOKEN', secret=True)
    doc = {'enabled': True, 'send': True, 'old_sender_stopped': True,
           'bot': bot, 'owner': owner, 'rooms': rooms,
           'url': f'ws://127.0.0.1:{onebot_port}/', 'provider': provider}
    if access:
        doc['access'] = {'file': 'snowluma.secret'}
        _private(HOME / 'snowluma.secret', (access + '\n').encode())
    _private(HOME / 'live.json', json.dumps(doc, ensure_ascii=False).encode())
    print('已写入配置。重启容器后生效：docker compose restart')
    return 0


def cmd_status():
    from docker.manager import Manager
    live = HOME / 'live.json'
    token = DATA / '.console.token'
    manager = Manager(DATA)
    code, health = _probe_healthz()
    print('数据目录：' + str(DATA))
    print('已配置：' + ('是' if live.is_file() else '否（请先运行 setup 或挂载 /config）'))
    print('控制台口令：' + ('已生成' if token.is_file() else '未生成（启动时生成）'))
    if isinstance(health, dict):
        print(f'运行档位：{health.get("tier", "unknown")}（健康状态：{code}）')
    else:
        print('运行档位：未运行或无法探测 /healthz')
    print('当前版本：' + (manager.current_release() or '无'))
    trial = manager.pending()
    if trial:
        print(f'试用中自更新：{trial.get("patch_id")} -> {trial.get("to_release")}')
    if os.environ.get('DAFEIYU_ONEBOT_UPSTREAM'):
        print('OneBot 桥接：127.0.0.1:' + str(_env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001))
              + ' -> ' + os.environ['DAFEIYU_ONEBOT_UPSTREAM'])
    if os.environ.get('DAFEIYU_MODEL_UPSTREAM'):
        print('模型桥接：127.0.0.1:' + str(_env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434))
              + ' -> ' + os.environ['DAFEIYU_MODEL_UPSTREAM'])
    if os.environ.get('DAFEIYU_NETWORK_MODE') == 'host':
        print('手机扫码：host 模式')
    elif os.environ.get('DAFEIYU_LAN_ADVERTISE_IP'):
        print('手机扫码：bridge 模式（广播地址 ' + os.environ['DAFEIYU_LAN_ADVERTISE_IP'] + '）')
    elif Path('/.dockerenv').exists():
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
    from docker.broker import protected
    from docker.manager import Manager
    manager = Manager(DATA)
    stack = manager.stack()
    if len(stack) < 2:
        print('没有更早的版本。')
        return 1
    current_name, previous_name = stack[-1], stack[-2]
    current_tree = manager.release_path(current_name)
    previous_tree = manager.release_path(previous_name)
    if (not previous_name.startswith('1.0-')
            or not (previous_tree / 'docker/broker.py').is_file()
            or manager.fingerprint(previous_tree) != previous_name
            or protected(previous_tree, commands=False) != protected(current_tree, commands=False)):
        print('上一个版本与当前镜像的隔离层不一致，请通过回退旧 Docker 镜像 tag 恢复。')
        return 1
    trial = manager.pending()
    if trial:
        manager.write(manager.UNHEALTHY, dict(patch_id=trial.get('patch_id'),
                                              reason='容器内手动回滚', at=time.time()))
        print('试用中的新版本将被回滚，Supervisor 会自动重启旧版本。')
        return 0
    manager.save_stack(stack[:-1])
    print(f'已回退到 {previous_name}。重启容器后生效：docker compose restart')
    return 0


def cmd_smoke():
    code, body = _probe_healthz()
    if body is not None:
        print(json.dumps(body, ensure_ascii=False))
        return 0 if code == 200 and body.get('ok') is True else 1
    print('未就绪。容器是否在运行？')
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
