"""Direct loopback by default. Only a private links.json enables the compose tunnel."""
from pathlib import Path
import ipaddress
import json
import os
import re
import signal
import shutil
import stat
import socket
import subprocess
import time

BASE = Path.home() / 'Library/Application Support/ALuo'
LIVE = BASE / 'data-live'
REPO = SSH = DOCKER = None
GATEWAY = Path(__file__).resolve().parent.parent / 'web/plan.mjs'
_PATH = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
ENV = dict(HOME=str(Path.home()), PATH=_PATH)
NOIO = dict(env=ENV,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
NODE_MISSING = '找不到 Node.js，ChatGPT 订阅不可用。可安装 Node.js 或在设置向导选择本机 API。'
GATEWAY_GRACE = 35  # plan.mjs allows 31 seconds for a renewal, then saves the new login.


def find_node(explicit=None):
    if explicit is not None:
        return shutil.which(explicit)
    for folder in ('/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', os.environ.get('PATH', '')):
        found = shutil.which('node', path=folder)
        if found and os.path.isabs(found):
            return found
    return None


NODE = find_node()


def _unique(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError
    return doc


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == os.getuid() and info.st_nlink == 1 and 0 < info.st_size <= 65536):
            raise ValueError
        raw = stream.read(65537)
        if len(raw) != info.st_size:
            raise ValueError
    doc = json.loads(raw.decode('utf8'), object_pairs_hook=_unique)
    if type(doc) is not dict:
        raise ValueError
    return doc


def load(root):
    """Only ENOENT means direct. A dangling symlink fails O_NOFOLLOW."""
    try:
        doc = _read(Path(root) / 'links.json')
        required = {'kind', 'repo', 'ssh_config', 'docker_socket', 'docker'}
        if not required <= doc.keys() <= required | {'node'} or doc['kind'] != 'compose-tunnel':
            raise ValueError
        for key in doc.keys() - {'kind'}:
            path = doc[key]
            if not (type(path) is str and path.isprintable() and os.path.isabs(path)
                    and '..' not in Path(path).parts and Path(path).name):
                raise ValueError
        return doc
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        raise ValueError('links.json 无效，请检查文件归属、权限、字段和绝对路径。') from None


def configure(root):
    """Called by the launcher, never on import or from a sandboxed release."""
    global BASE, LIVE, REPO, SSH, DOCKER, NODE
    doc = load(root)
    BASE = Path(root)
    LIVE = BASE / 'data-live'
    NODE = find_node(doc.get('node'))
    REPO = SSH = DOCKER = None
    ENV.pop('DOCKER_HOST', None)
    if doc:
        REPO = Path(doc['repo'])
        SSH = Path(doc['ssh_config'])
        DOCKER = doc['docker']
        ENV['DOCKER_HOST'] = 'unix://' + doc['docker_socket']


def binding_ports(home):
    """Project loopback ports from a binding, or only the draft QQ port before setup."""
    try:
        try:
            doc = _read(Path(home) / 'live.json')
        except FileNotFoundError:
            doc = {'url': _read(Path(home) / 'setup.json').get('url')}
        else:
            if not all(doc.get(k) is True for k in ('enabled', 'send', 'old_sender_stopped')):
                return ()
    except (OSError, ValueError, RecursionError):
        return ()
    ports = []
    url = doc.get('url')
    addr = re.fullmatch(r'ws://127[.]0[.]0[.]1:([1-9][0-9]{0,4})(/[a-zA-Z0-9_./~-]{0,160})?', url) if type(url) is str else None
    if not addr or '..' in url or (addr[2] or '').startswith('//'):
        return ()
    ports.append(int(addr[1]))
    provider = doc.get('provider')
    if type(provider) is dict and provider.get('lane') == 'local':
        base = provider.get('base')
        model = re.fullmatch(r'http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})/v1/?', base) if type(base) is str else None
        if model:
            ports.append(int(model[1]))
    return tuple(p for p in ports if 1 <= p <= 65535 and p not in (18765, 18766, 18767, 18768))


def need(ok):
    if not ok: raise RuntimeError('local service unavailable')
def _query(args, timeout, cancelled):
    if cancelled is None:
        return subprocess.check_output(args, timeout=timeout, **NOIO)
    need(not cancelled())
    proc = subprocess.Popen(args, start_new_session=True, stdout=subprocess.PIPE, **NOIO)
    deadline = time.monotonic() + timeout
    try:
        while not cancelled() and time.monotonic() < deadline:
            try:
                data, _ = proc.communicate(timeout=.1)
            except subprocess.TimeoutExpired:
                continue
            need(proc.returncode == 0)
            return data
        raise RuntimeError('local service unavailable')
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):  # It ended by itself just now.
                pass
            proc.wait()
        proc.stdout.close()


def docker(service, cancelled=None, *, gone=False):
    """Asks Docker alone and opens no file under REPO: in a folder such as Documents that would wait for a permission,
    asked of whatever program started this one, which may have quit long ago. More than one container, one-off runs included, is no answer."""
    labels=dict(service=service,**{'project.working_dir':REPO})
    ref=_query([DOCKER,'ps','--all','--quiet','--no-trunc',
                *(x for k,v in labels.items() for x in ('--filter',f'label=com.docker.compose.{k}={v}'))],5,cancelled).decode().strip()
    if gone and not ref:return None
    need(len(ref)==64 and ref.isalnum())
    fields='{{json .State.Status}} {{json .Config.Labels}} {{json .NetworkSettings.Networks}} {{json .HostConfig.RestartPolicy.Name}}'
    raw=_query([DOCKER,'inspect','--format',fields,ref],4,cancelled).decode()
    parts=[]
    for _ in range(4):
        value,n=json.JSONDecoder().raw_decode(raw.strip())
        parts.append(value);raw=raw.strip()[n:]
    state,labels,nets,restart=parts
    need(labels.get('com.docker.compose.project.working_dir')==str(REPO) and labels.get('com.docker.compose.service')==service)
    return state,nets,restart
def check_cutover(cancelled=None):
    if REPO is None:return
    need((REPO/'runtime/supervisor.owner-stop').is_file())
    old=docker('core',cancelled,gone=True)
    # A container that was removed cannot speak either. Docker failing to answer still raises.
    need(old is None or old[0]=='exited' and old[2]=='no')
def port_up(port):
    with socket.socket() as sock:
        sock.settimeout(.2)
        return sock.connect_ex(('127.0.0.1',port))==0

def tunnel_args(address):
    need(SSH is not None)
    need(address.is_private and not address.is_loopback and not address.is_unspecified)
    return ['/usr/bin/ssh','-F',str(SSH),'-S','none','-NT','-o','ControlMaster=no',
                   '-o','ControlPersist=no','-o','ExitOnForwardFailure=yes','-o','BatchMode=yes',
                   '-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3',
                   '-L',f'127.0.0.1:18767:{address}:3001','lima-colima-dafeiyu']


def matches_tunnel(command):
    if SSH is None:return False
    forward=re.search(r' -L 127\.0\.0\.1:18767:([0-9.]+):3001 ',command)
    if not forward:return False
    try:
        return command==' '.join(tunnel_args(ipaddress.IPv4Address(forward[1])))
    except (ValueError,RuntimeError):
        return False


def orphan_listener(port,executable):
    """Only an orphan of this user's managed install, never a live sibling."""
    def output(*args):
        return subprocess.check_output(args,timeout=2,text=True,**NOIO).rstrip('\n')
    listener=output('/usr/sbin/lsof','-nP',f'-iTCP:{port}','-sTCP:LISTEN','-Fp')
    match=re.fullmatch(r'p([1-9][0-9]*)(?:\nf[0-9]+)*',listener)
    if not match:return
    pid=match[1]
    identity=output('/bin/ps','-o','uid=,ppid=,comm=','-p',pid).split(None,2)
    if len(identity)!=3 or identity[:2]!=[str(os.getuid()),'1'] or Path(identity[2]).name!=executable:
        return
    command=output('/bin/ps','-ww','-o','command=','-p',pid)
    return int(pid),command


def stale_gateway(port):
    listener=orphan_listener(port,'node')
    if not listener:return
    pid,command=listener
    prefix=re.escape(str(BASE/'releases')+'/')
    suffix=re.escape('/web/plan.mjs serve '+str(LIVE))
    if re.fullmatch(r'(?:node|'+re.escape(NODE)+r') '+prefix+r'(?:0\.[345]|1\.0)-[0-9a-f]{20}'+suffix,command):
        return pid


def stale_tunnel(port):
    if port!=18767:return
    listener=orphan_listener(port,'ssh')
    if listener and matches_tunnel(listener[1]):return listener[0]


def reap(port,identify):
    try:
        pid=identify(port)
        if pid and identify(port)==pid:
            os.kill(pid,signal.SIGTERM)
            for _ in range(120):
                if not port_up(port):return
                time.sleep(.05)
            if identify(port)==pid:
                os.kill(pid,signal.SIGKILL)
                for _ in range(20):
                    if not port_up(port):return
                    time.sleep(.05)
    except (OSError,ValueError,subprocess.SubprocessError):
        pass


def reap_leftovers():
    if NODE:reap(18766,stale_gateway)
    if REPO is not None:reap(18767,stale_tunnel)


def launch(args,port,*,gateway_env=None,cancelled=None):
    if port_up(port):
        if gateway_env is None and args==[NODE,str(GATEWAY),'serve',str(LIVE)]:
            reap(port,stale_gateway)
        elif port==18767 and matches_tunnel(' '.join(args)):
            reap(port,stale_tunnel)
        if port_up(port):
            raise RuntimeError(f'local service unavailable: port {port} is in use')
    process=subprocess.Popen(args,stdout=subprocess.DEVNULL,**(NOIO if gateway_env is None else dict(NOIO,env=gateway_env)))
    for _ in range(42):
        if process.poll() is not None or (cancelled and cancelled()):break
        if port_up(port):return process
        time.sleep(.075)
    stop(process)
    raise RuntimeError('local service did not start')
def tunnel(cancelled=None):
    if REPO is None:return
    state,networks,_=docker('snowluma',cancelled)
    need(state=='running' and len(networks)==1)
    address=ipaddress.IPv4Address(next(iter(networks.values()))['IPAddress'])
    return launch(tunnel_args(address),18767,cancelled=cancelled)
def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:proc.wait(timeout=6 if proc.args[0]=='/usr/bin/ssh' else GATEWAY_GRACE)
        except subprocess.TimeoutExpired:
            proc.kill();proc.wait(timeout=1)
