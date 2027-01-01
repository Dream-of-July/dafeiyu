"""The model gateway belongs to studio. Only the supervisor owns the QQ tunnel."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import threading

from . import outside

_spec = importlib.util.spec_from_file_location('aluo_links', Path(__file__).resolve().parents[1] / 'mac/links.py')
_local = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_local)
LIVE, NODE, GATEWAY = _local.LIVE, _local.NODE, _local.GATEWAY
need, stop = _local.need, _local.stop


def for_binding(home, session):
    """The supervisor passes only the executable and the mode through the fence."""
    global LIVE, NODE
    if outside.enabled():
        NODE = os.environ.get('ALUO_NODE', '') or None
        compose = os.environ.get('ALUO_TUNNEL') == '1'
    else:
        _local.configure(home.parent)
        NODE = _local.NODE
        compose = _local.REPO is not None
    LIVE = home
    bundled = session.get('base') == 'http://127.0.0.1:18766/v1'
    if bundled or compose:
        return Links(session.get('key', '') if bundled else None, compose=compose)


def gateway():
    if not NODE:
        raise RuntimeError(_local.NODE_MISSING)
    args = [NODE, str(GATEWAY), 'serve', str(LIVE)]
    if not outside.enabled():
        return _local.launch(args, 18766)
    # No docker environment or broker descriptor in the gateway.
    return _local.launch(args, 18766, gateway_env={
        k: os.environ[k] for k in ('HOME', 'PATH', 'TMPDIR', 'LANG') if k in os.environ})


class Links:
    def __init__(self,key,*,compose=False):
        self.key=key
        self.compose=compose
        self.model=self.qq=None
        self.cleared=False
        self.lock=threading.RLock()
        self.closed=False
        self._valid=True
    def handover_valid(self):
        if not self.compose:return True
        if outside.enabled():
            # A False here ends the QQ side for good, so it must be an answer, not a failed question.
            try:
                self._valid=outside.call('qq', action='status')['valid']
            except (OSError, ValueError):
                pass
            return self._valid
        return _local.REPO is None or (_local.REPO/'runtime/supervisor.owner-stop').is_file()
    def down(self):
        """Her own gateway is not running, so whatever answers on its port is another program."""
        return self.key is not None and (self.model is None or self.model.poll() is not None)
    def rpc(self,route='health'):
        need(self.model is not None and self.model.poll() is None)
        c=http.client.HTTPConnection('127.0.0.1',18766,timeout=10 if route=='model-options' or route.startswith('profile-models/') else 1)
        try:
            c.request('GET' if route=='health' else 'POST','/'+route,headers={'Authorization':'Bearer '+self.key})
            r=c.getresponse()
            need(r.status==200)
            return json.loads(r.read(65536 if route=='model-options' or route.startswith('profile-models/') else 16384))
        finally:c.close()
    def status(self):
        if self.key is None:return None
        if not NODE:return dict(available=False,status='node_missing',message=_local.NODE_MISSING)
        try:
            info=self.rpc()
            need(info['service']=='DafeiyuModel')
            return dict(available=True,subscription=info['subscription'],authorized=info['authorized'],
                        status=info['status'],last=info['last'],issue=info.get('issue'),
                        route=info.get('route','auto'),selected=info.get('selected'),activeModel=info.get('activeModel'),
                        paidIssue=info.get('paidIssue'))
        except Exception:return dict(available=False)
    def ensure(self,live):
        with self.lock:
            need(not self.closed)
            if self.key is not None and NODE:
                if self.model is None or self.model.poll() is not None:
                    self.model=gateway()
                need(self.status()['available'])
            if not self.compose:return
            if live and outside.enabled():
                outside.call('qq', action='ensure')
            elif live and (self.qq is None or self.qq.poll() is not None):
                _local.check_cutover()
                self.qq=_local.tunnel()
            self.cleared=self.cleared or live
    def renew(self):
        """Look up QQ's address again. This cuts the tunnel, so only call it while disconnected."""
        with self.lock:
            self.ensure(False)  # Without her model gateway the tunnel would not come back.
            if self.compose and outside.enabled():
                outside.call('qq', action='close')
            else:
                stop(self.qq)
                self.qq=None
            self.ensure(True)
    def close(self):
        with self.lock:
            self.closed=True
            try:
                if self.compose and outside.enabled():
                    outside.call('qq', action='close')
                else:
                    stop(self.qq)
            finally:
                stop(self.model)
