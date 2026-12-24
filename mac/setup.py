"""Private first-run binding. No service probes, login or application launch."""
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import sys
import tempfile
from datetime import datetime, timezone
import warnings

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luo import bridge, controls, liveconfig, owner
from mac import links

GATEWAY = 'http://127.0.0.1:18766/v1'
DEFAULT_URL = 'ws://127.0.0.1:3001/'


def _yes(question):
    while True:
        answer = input(question + ' [y/N] ').strip().lower()
        if answer in ('是', 'y', 'yes'):
            return True
        if answer in ('', '否', 'n', 'no'):
            return False
        print('请输入是或否。')


def _ask(question, parse, hint):
    """One wrong answer costs one question, not the whole form."""
    while True:
        try:
            return parse(input(question).strip())
        except ValueError:
            print(hint)


def _hidden(question, taken=''):
    # getpass normally falls back to echoing input without a terminal.
    while True:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            value = getpass.getpass(question)
        try:
            value = bridge._token(value, optional=True)
        except ValueError:
            print('不能有空格、中文或全角符号，请重新输入。')
            continue
        if value and value == taken:
            print('不能和 OneBot 令牌相同，请重新输入。')
            continue
        return value


def _groups(value):
    rooms, aliases = [], {}
    for part in re.split('[,，、]', value):
        pieces = re.split(r'[：:\s]+', part.strip(), maxsplit=1)
        room = bridge._account(pieces[0])
        if room not in rooms:
            rooms.append(room)
        if len(pieces) == 2 and pieces[1]:
            if not pieces[1].isprintable() or len(pieces[1]) > 48:
                raise ValueError
            aliases[room] = pieces[1]
    if len(rooms) > liveconfig.MAX_ROOMS:
        raise ValueError
    return rooms, aliases


def collect(*, compose=False):
    number = '请只填数字，不要空格和其他字符。'
    bot = _ask('她的 QQ 号（小号）：', bridge._account, number)

    def someone_else(value):
        if bridge._account(value) == bot:
            raise ValueError
        return value
    account = _ask('你的 QQ 号（她只认这个号是主人）：', someone_else, number + '也不能和她的 QQ 号相同。')

    def called(value):
        value = value or owner.DEFAULT_NAME
        owner.validate(value, owner.DEFAULT_PRONOUN)
        return value

    def referred(value):
        value = value or owner.DEFAULT_PRONOUN
        owner.validate(display, value)
        return value

    def groups(value):
        found = _groups(value)
        bridge.validate(DEFAULT_URL, '', bot, found[0])
        return found
    display = _ask('她怎么称呼你（默认机主）：', called, '称呼不能超过 12 个字，且不能包含括号、引号或“管理员”等身份词。')
    pronoun = _ask('提到你时用哪个字（她、他、TA，默认 TA）：', referred, '请填她、他或 TA。')
    rooms, aliases = _ask('她要去的群号。群号后可以加空格和昵称，多个群用逗号分隔：', groups,
                          '没看懂。例子：123456 朋友群，234567。昵称最多 48 个字，有些表情不能用。')
    default = 'ws://127.0.0.1:18767/' if compose else DEFAULT_URL

    def address(value):
        value = value or default
        port, path = bridge.parse_url(value)
        if compose and port != 18767 or path.rstrip('/').lower().endswith(('/event', '/api')):
            raise ValueError
        return value
    url = _ask(f'OneBot 正向 WebSocket 地址（默认 {default}）：', address,
               ('已启用 SSH 隧道，请使用本机隧道端口 18767。' if compose else '只支持这台 Mac 上的地址，格式是 ws://127.0.0.1:端口/。')
               + '结尾不能是 /event 或 /api。')
    access = _hidden('OneBot 令牌（隐藏输入，未设可留空）：')

    def lane(value):
        if value not in ('1', '2'):
            raise ValueError
        return value
    choice = _ask('模型线路（1 为 ChatGPT 订阅，2 为本机 OpenAI 兼容接口）：', lane, '请填 1 或 2。')
    if choice == '1':
        provider = dict(lane='local', base=GATEWAY, model=liveconfig.MODELS['terra'], consent=True)
        key = secrets.token_urlsafe(32)  # local gateway authentication only
    else:
        def endpoint(value):
            found = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/?', value)
            if value.rstrip('/') == GATEWAY or not found or int(found[1]) > 65535:
                raise ValueError
            return value

        def filled(value):
            if not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,120}', value):
                raise ValueError
            return value
        base = _ask('接口地址（http://127.0.0.1:端口/v1）：', endpoint, '只支持这台 Mac 上的地址，格式是 http://127.0.0.1:端口/v1，不能用 18766 端口。')
        model = _ask('模型名：', filled, '请填模型名，只能用字母、数字和 _ . : / -，中间不能有空格。')
        key = _hidden('API 密钥（隐藏输入，可留空）：', access)
        provider = dict(lane='local', base=base, model=model, consent=True)
    if access and access == key:
        raise ValueError
    files = {}
    if key:
        provider['key'] = {'file': 'model.secret'}
        files['model.secret'] = key.encode('ascii')
    doc = dict(enabled=True, send=True, old_sender_stopped=False, bot=bot, owner=account,
               owner_name=display, owner_pronoun=pronoun, rooms=rooms, aliases=aliases,
               url=url, provider=provider)
    if access:
        doc['access'] = {'file': 'snowluma.secret'}
        files['snowluma.secret'] = access.encode('ascii')
    liveconfig._validate(doc)
    print('旧发送端未停时，新版会保持等待，避免重复发消息。')
    doc['old_sender_stopped'] = _yes('旧机器人及自动重启任务已停止，或从未使用过旧版吗？')
    summary = f'机器人 {bot}，机主 {account}（{display}，{pronoun}），授权群 ' + '、'.join(
        room + (' ' + aliases[room] if room in aliases else '') for room in rooms)
    summary += f'。\nOneBot {url}。' + ('已确认交接。' if doc['old_sender_stopped'] else '等待旧版停止。')
    if choice == '2':
        summary += f'\n本机 OpenAI 兼容 API {base}，模型 {model}。'
    for secret in (access, key):
        if secret:
            summary = summary.replace(secret, '（已隐藏）')
    print(summary)
    if choice == '1':
        print('仅使用 ChatGPT 订阅，启动后请在工作台登录。已保存的付费线路将停用。')
        print('要用 API 密钥的话，启动后在「设置 → 模型」里填好密钥，再把模型线路选成「仅使用付费接口」。')
    print('确认后，启用时会回复消息，并允许所选模型处理聊天内容和图片，可能产生费用。')
    files['live.json'] = (json.dumps(doc, ensure_ascii=False, indent=2) + '\n').encode()
    return files


def _private_dir(path):
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077):
        raise ValueError


def _existing(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.getuid() and info.st_nlink == 1):
        raise ValueError
    return info.st_dev, info.st_ino, info.st_ctime_ns


def _publish(home, files, previous):
    """Stage all files first. Link private backups and publish live.json last."""
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    with tempfile.TemporaryDirectory(dir=home, prefix='.setup-') as folder:
        stage = Path(folder)
        for name, body in files.items():
            with os.fdopen(os.open(stage / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
        if _existing(home / 'live.json') != previous:
            raise ValueError
        backups = {}
        try:
            for name in files:
                target = home / name
                if _existing(target):
                    backup = home / f'{name}.{stamp}.bak'
                    os.link(target, backup, follow_symlinks=False)
                    backups[target] = backup
                    os.replace(stage / name, target)
                else:
                    # Never clobber a file created since confirmation.
                    os.link(stage / name, target)
                    backups[target] = None
        except BaseException:
            for target, backup in reversed(backups.items()):
                if backup is None:
                    target.unlink()
                elif target.samefile(backup):
                    backup.unlink()
                else:
                    os.replace(backup, target)
            raise


def save(root, files):
    home = root / 'data-live'
    if root.exists() or root.is_symlink():
        _private_dir(root)
    if home.exists() or home.is_symlink():
        _private_dir(home)
    previous = _existing(home / 'live.json')
    if not _yes('确认保存这份设置吗？'):
        return False
    if previous and not _yes('已有 live.json，是否备份后覆盖原配置和相关凭证？'):
        return False
    # Defer a terminal interrupt during the short publication transaction only.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private_dir(root)
        if not (root / '.aluo-managed').exists():
            from mac import manager
            if not manager.unfinished(root, ('data-live',)):
                raise ValueError
            manager.initialize_empty(root)
        home.mkdir(mode=0o700, exist_ok=True)
        _private_dir(home)
        fd = os.open(home / 'runtime.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if json.loads(files['live.json'])['provider']['base'] == GATEWAY:
                # Keep unrelated settings and profile slots. Never opt into a paid fallback.
                options = controls.load(home)
                if options['route'] != 'subscription':
                    options = {k: v for k, v in options.items() if k not in controls.APART}
                    options['route'] = 'subscription'
                    files = {'controls.json': json.dumps(options, ensure_ascii=False).encode(), **files}
            _publish(home, files, previous)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    return True


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    check = args == ['--check']
    if args and not check:
        print('invalid')
        return 2
    root = Path(os.environ.get('ALUO_ROOT', Path.home() / 'Library/Application Support/ALuo'))
    try:
        if not root.is_absolute():
            raise ValueError
        home = root / 'data-live'
        for path in (root, home):
            if path.is_symlink() or path.exists():
                _private_dir(path)
        try:
            config = links.load(root)
        except ValueError:
            print('links_invalid' if check else 'links.json 无效，请检查归属、权限、字段和路径。')
            return 1
        if check:
            status, plan = liveconfig.load(home) if home.exists() else ('missing', None)
            if plan and config and bridge.parse_url(plan['url'])[0] != 18767:
                status = 'invalid'
            elif plan and plan['provider'].get('base') == GATEWAY and not links.find_node(config.get('node')):
                if not controls.api_profiles.paid_route(home, controls.load(home)):
                    status = 'node_missing'
            print(status)
            return 0 if status == 'ready' else 1
        lock = home / 'runtime.lock'
        if lock.exists():  # Say it before the first question. save() looks once more.
            with os.fdopen(os.open(lock, os.O_RDWR | os.O_NOFOLLOW), 'r+b') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        files = collect(compose=bool(config))
        if not links.find_node(config.get('node')):
            print(links.NODE_MISSING)
        if save(root, files):
            print('已保存。首次使用请运行 sh Install.command，已安装请运行 sh Open.command。')
            return 0
        print('已取消，未写入。')
        return 1
    except (KeyboardInterrupt, EOFError):
        print('cancelled' if check else '\n已取消。')
        return 130
    except BlockingIOError:
        print('busy' if check else '工作台正在运行，请先停止再设置。')
    except (ValueError, OSError, getpass.GetPassWarning):
        print('invalid' if check else '未能保存。请检查输入格式、目录权限和终端是否支持隐藏输入。')
    return 1


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main())
