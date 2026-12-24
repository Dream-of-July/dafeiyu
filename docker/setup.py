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


def binding(*, bot, owner, rooms, lane, key='', access='', model='', owner_name='', owner_pronoun=''):
    """live.json and its key files as {name: bytes}, live.json last. Raises ValueError in plain words."""
    from luo import liveconfig
    if lane == 'subscription':
        key = secrets.token_urlsafe(32)  # local gateway authentication only, as in mac/setup.py
        provider = dict(lane='local', model=liveconfig.MODELS['terra'], base='http://127.0.0.1:18766/v1')
    elif lane == 'local':
        provider = dict(lane=lane, model=model or 'local',
                        base=f"http://127.0.0.1:{_env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434)}/v1")
    elif lane in liveconfig.MODELS:
        provider = dict(lane=lane, model=liveconfig.MODELS[lane])
        if not key:
            raise ValueError(f'线路 {lane} 需要模型密钥。')
    else:
        raise ValueError('模型线路只能填 subscription、terra、claude 或 local。')
    provider['consent'] = True
    doc = dict(enabled=True, send=True, old_sender_stopped=True, bot=bot.strip(), owner=owner.strip(),
               rooms=[r.strip() for r in rooms.replace('，', ',').split(',') if r.strip()],
               url=f"ws://127.0.0.1:{_env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)}/", provider=provider)
    files = {}
    for name, value, place, field in (('model.secret', key, provider, 'key'), ('snowluma.secret', access, doc, 'access')):
        value = value.strip()
        if value:
            if not (value.isascii() and value.isprintable() and ' ' not in value and len(value) <= 4096):
                raise ValueError('密钥和口令只能用英文、数字和符号，不能有空格。')
            place[field] = {'file': name}
            files[name] = (value + '\n').encode()
    if key.strip() and key.strip() == access.strip():
        raise ValueError('模型密钥和 OneBot 口令不能相同。')
    doc.update({k: v for k, v in (('owner_name', owner_name), ('owner_pronoun', owner_pronoun)) if v})
    try:
        liveconfig._validate(doc)
    except (ValueError, TypeError):
        raise ValueError('请检查 QQ 号和群号。机器人和主人不能是同一个号，群号不能重复。') from None
    files['live.json'] = json.dumps(doc, ensure_ascii=False).encode()
    return files


def cmd_setup():
    answers = dict(
        bot=_ask('机器人的 QQ 号：', 'DAFEIYU_BOT_QQ'),
        owner=_ask('你自己的 QQ 号：', 'DAFEIYU_OWNER_QQ'),
        rooms=_ask('她要去的群号（多个用逗号分开）：', 'DAFEIYU_ROOMS'),
        lane=_ask('模型线路。用 ChatGPT 订阅填 subscription，用 OpenAI 密钥填 terra，用 Claude 密钥填 claude，用自己的本机模型填 local：',
                  'DAFEIYU_MODEL_LANE') or 'local')
    if answers['lane'] != 'subscription':
        answers['key'] = _ask('模型密钥（local 没有就直接回车）：', 'DAFEIYU_MODEL_KEY', secret=True)
    answers['access'] = _ask('OneBot 口令（没有就直接回车）：', 'DAFEIYU_ONEBOT_TOKEN', secret=True)
    try:
        files = binding(model=os.environ.get('DAFEIYU_MODEL_NAME', ''), **answers)
    except ValueError as error:
        print(f'{error} 没有写入任何内容，请重新运行。')
        return 2
    HOME.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(HOME, 10001, 10001)
        os.chmod(HOME, 0o700)
    for name, data in files.items():
        _private(HOME / name, data)
    print('已保存。运行 docker compose up -d --force-recreate 后生效。')
    return 0


def cmd_status():
    from docker.manager import Manager
    code, health = _probe_healthz()
    print('设置：' + ('已完成' if (HOME / 'live.json').is_file() else '还没有。请运行 docker compose run --rm dafeiyu setup。'))
    print('工作台：' + ('已就绪' if code == 200 else '正在启动或出了问题' if isinstance(health, dict)
                     else '没有运行。请运行 docker compose logs dafeiyu 查看原因。'))
    print('版本：' + (Manager(DATA).current_release() or '无'))
    for name, variable in (('QQ 连接', 'DAFEIYU_ONEBOT_UPSTREAM'), ('本机模型', 'DAFEIYU_MODEL_UPSTREAM')):
        if os.environ.get(variable):
            print(f'{name}：转到 {os.environ[variable]}')
    if os.environ.get('DAFEIYU_LAN_ADVERTISE_IP'):
        print('手机访问：用 ' + os.environ['DAFEIYU_LAN_ADVERTISE_IP'])
    elif os.environ.get('DAFEIYU_NETWORK_MODE') != 'host':
        print('手机访问：还没有设置局域网地址，步骤见 docs/DOCKER.md。')
    return 0


def cmd_show_token():
    path = DATA / '.console.token'
    for _ in range(60):  # right after the first start
        if path.is_file():
            break
        time.sleep(.5)
    else:
        print('尚未生成口令。请运行 docker compose logs dafeiyu 查看原因。')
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
    print('还没有就绪。')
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
