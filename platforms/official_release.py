"""Read the public release feed. Shared by the trusted Mac host and standalone clients."""
import json
import queue
import re
import ssl
import threading
import time
from urllib import request, parse as urlparse, error

API = 'https://api.github.com/repos/Dream-of-July/dafeiyu/releases/latest'
RELEASES = 'https://github.com/Dream-of-July/dafeiyu/releases/'
LIMIT = 64 << 20
NUMBER = r'(?:0|[1-9][0-9]{0,8})'
VERSION = rf'({NUMBER})\.({NUMBER})\.({NUMBER})(?:-beta\.([1-9][0-9]{{0,2}}))?'
NETWORK = '连接 GitHub 失败，请检查网络后重试。'


class Invalid(ValueError):
    pass


def version_key(version):
    parts = re.fullmatch(VERSION, version) if type(version) is str else None
    if not parts:
        raise Invalid('版本号无效，请重新检查更新。')
    return *map(int, parts.groups()[:3]), int(parts[4] or 1000)  # A beta comes before its release.


def parse(data, current, *, windows=False, beta=False):
    if not isinstance(data, dict) or data.get('draft') or (data.get('prerelease') and not beta):
        raise Invalid('没有找到正式发布的版本。')
    if beta and (data.get('draft') is not False or type(data.get('prerelease')) is not bool
                 or not isinstance(data.get('assets'), list)):
        raise Invalid('没有找到正式发布的版本。')
    tag = data.get('tag_name')
    if not isinstance(tag, str) or not tag.startswith('v'):
        raise Invalid('没有找到正式发布的版本。')
    version = tag[1:]
    newer = version_key(version) > version_key(current)
    if '-' in version and not data.get('prerelease'):
        raise Invalid('没有找到正式发布的版本。')
    names = {f'dafeiyu-{version}.zip', f'dafeiyu-{version.removesuffix(".0")}.zip'}
    if windows:
        if (data.get('draft') is not False or (not beta and data.get('prerelease') is not False)
                or version.startswith('1.0.') or current.startswith('1.0.')):
            raise Invalid('没有找到正式发布的版本。')
        names = {name[:-4] + '-windows-x64-preview.zip' for name in names}
    assets = [a for a in data.get('assets') or [] if isinstance(a, dict) and isinstance(a.get('name'), str)
              and a['name'] in names]
    if len(assets) != 1:
        raise Invalid('找不到对应的 Windows 安装包。' if windows else '找不到对应的 Mac 安装包。')
    asset, url = assets[0], RELEASES + 'tag/' + tag
    download = RELEASES + 'download/' + tag + '/' + asset['name']
    if asset.get('browser_download_url') != download or data.get('html_url') != url:
        raise Invalid('发布地址不正确，请稍后重试。')
    size, digest = asset.get('size'), asset.get('digest')
    if windows:
        from windows.package import MAX_TOTAL
        if type(size) is not int or not 0 < size <= MAX_TOTAL:
            raise Invalid('安装包大小异常或超过 256 MB。')
    elif type(size) is not int or not 0 < size <= LIMIT:
        raise Invalid('安装包大小异常或超过 64 MB。')
    if not isinstance(digest, str) or not re.fullmatch('sha256:[0-9a-fA-F]{64}', digest):
        raise Invalid('安装包缺少有效的校验信息。')
    return dict(version=version, current=current, newer=newer, beta=bool(data.get('prerelease')), url=url, size=size,
                title=str(data.get('name') or tag)[:512], notes=str(data.get('body') or '')[:20000],
                published_at=str(data.get('published_at') or '')[:64], download=download, digest=digest.lower())


def validate_url(url):
    parts = urlparse.urlsplit(url)
    host = parts.hostname or ''
    if (parts.scheme != 'https' or parts.netloc.lower() not in (host, host + ':443')
            or not (host in ('github.com', 'api.github.com')
                    or re.fullmatch(r'(?:[a-z0-9-]+\.)+githubusercontent\.com', host))):
        raise Invalid('更新地址不安全，已停止下载。')


class _Redirect(request.HTTPRedirectHandler):
    # urllib normally drains the entire redirect body. Close it without reading.
    def http_error_302(self, req, fp, code, msg, headers):
        fp.close()
        target = urlparse.urljoin(req.full_url, headers.get('Location', ''))
        validate_url(target)
        raise _Moved(target)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class _Moved(Exception):
    pass


def _open(url, certificates):
    validate_url(url)
    for bundle in (None, *certificates):
        try:
            context = ssl.create_default_context(cafile=bundle) if bundle else ssl.create_default_context()
            if not bundle and certificates and not context.cert_store_stats()['x509_ca']:
                continue
        except OSError:
            continue
        try:
            return _request(url, context)
        except error.URLError as exc:
            # An otherwise valid chain may be missing its issuer in this Python's trust store.
            if not isinstance(exc.reason, ssl.SSLCertVerificationError) or getattr(exc.reason, 'verify_code', None) not in (20, 21):
                raise
    raise Invalid('无法验证更新服务器的证书，请检查系统证书。')


def _request(url, context):
    # ProxyHandler reads the environment and system proxy settings.
    opener = request.build_opener(request.ProxyHandler(), _Redirect(), request.HTTPSHandler(context=context))
    for _ in range(6):
        try:
            response = opener.open(request.Request(url, headers={'User-Agent': 'Release-Updater/1.0'}), timeout=20)
        except _Moved as moved:
            url = moved.args[0]
            continue
        except error.HTTPError as exc:
            exc.close()
            raise
        if response.status == 200:
            return response
        response.close()
        raise Invalid(NETWORK)
    raise Invalid('下载跳转次数过多，请稍后重试。')


def chunks(url, certificates, cancelled, seconds):
    """Bound even DNS and slow HTTP headers. The I/O thread never touches staging files."""
    if cancelled():
        raise Invalid('更新已取消。')
    messages = queue.Queue(2)
    stop = threading.Event()
    deadline = time.monotonic() + seconds

    def send(item):
        while not stop.is_set():
            try:
                messages.put(item, timeout=.2)
                return
            except queue.Full:
                pass

    def read():
        try:
            with _open(url, certificates) as response:
                while not stop.is_set():
                    chunk = response.read1(65536)
                    send(chunk)
                    if not chunk:
                        return
        except Exception as exc:
            send(exc if isinstance(exc, Invalid) else Invalid(NETWORK))

    threading.Thread(target=read, daemon=True).start()
    try:
        while True:
            if cancelled():
                raise Invalid('更新已取消。')
            left = deadline - time.monotonic()
            if left <= 0:
                raise Invalid('连接超时，请稍后重试。')
            try:
                chunk = messages.get(timeout=min(.2, left))
            except queue.Empty:
                continue
            if isinstance(chunk, Exception):
                raise chunk
            if not chunk:
                return
            yield chunk
    finally:
        stop.set()


def latest(current, certificates=(), cancelled=lambda: False, *, windows=False, beta=False):
    body = bytearray()
    url = API.removesuffix('/latest') + '?per_page=30' if beta else API
    for chunk in chunks(url, certificates, cancelled, 15 if windows else 60):
        body.extend(chunk)
        if len(body) > 2 << 20:
            raise Invalid('发布信息过大，请稍后重试。')
    data = json.loads(body)
    if not beta:
        return parse(data, current, windows=True) if windows else parse(data, current)
    version_key(current)
    selected = None
    if isinstance(data, list):
        for release in data:
            try:
                info = parse(release, current, windows=windows, beta=True)
            except Invalid:
                continue
            if selected is None or version_key(info['version']) > version_key(selected['version']):
                selected = info
    if selected is None:
        raise Invalid('没有找到正式发布的版本。')
    return selected


def public(info):
    return {key: value for key, value in info.items() if key not in ('download', 'digest')}
