// Requests to the local service. Errors carry words the owner can act on, never a code.
const SLOW = {'model-options': 12000, 'browse-refresh': 45000, browse: 12000, 'chat-choices': 20000, 'chat-groups': 20000, 'chat-friend': 20000, 'chat-owner': 20000, reconnect: 20000, authorize: 20000,
  'profile-test': 26000, 'profile-models': 26000, 'lookup-check': 26000, 'forge-qq': 3500, 'phone-pair': 25000,
  'setup-connect': 25000, 'setup-probe': 20000, 'setup-save': 20000, 'update-check': 20000};
const POLL = new Set(['state', 'persons', 'ws-state', 'ws-chat']);
const REVISION = 'X-ALuo-Revision';
const CODES = {budget: '今日额度已用完。', timeout: '模型响应超时。请重试。', transport: '无法连接模型服务。', not_configured: '尚未设置模型。'};

/** Keys and sign-ins stay on the Mac. A phone's connection is not encrypted, so they are not even sent. */
export const MAC = '请在电脑上完成此操作';
const kept = (route, body) => route.startsWith('setup-') || ['authorize', 'api-profile', 'profile-models', 'profile-test'].includes(route) || Object.keys(body.credentials || {}).length > 0;

export class ApiError extends Error {
  constructor(message, status = 0) { super(message); this.status = status; }
}

export function words(message, status) {
  if (CODES[message]) return CODES[message];
  // A sentence for the owner may carry something a provider or the system said. That part stays out.
  if (/[\u4e00-\u9fff]/.test(message || '') && message.length < 160 && !/sk-\w|https?:|traceback|[\\/][\w.-]+[\\/]|(?:\b[a-z]{2,}\b\W+){2}[a-z]{2,}/i.test(message)) return message;
  return status >= 500 ? '工作台暂时没有响应。请稍后重试。' : '操作失败。请重试。';
}

/** held(): is there something on screen that a reload would lose? */
export function transport(token, {held = () => false, phone = false} = {}) {
  const snapshots = new Map();
  let behind = false; // She restarted while someone was writing. The page reloads once that is saved.
  async function api(route, body = {}, {timeout} = {}) {
    if (phone && kept(route, body)) throw new ApiError(MAC, 403);
    if (behind && !held()) reopen();
    const signal = AbortSignal.timeout(timeout || SLOW[route] || 10000);
    const used = token;
    const key = JSON.stringify(body), poll = POLL.has(route);
    const cached = snapshots.get(route);
    const headers = {'X-ALuo': used, 'Content-Type': 'application/json'};
    if (poll) headers[REVISION] = cached?.revision || '0';
    let res;
    try {
      res = await fetch('/api/' + route, {method: 'POST', cache: 'no-store',
        headers, body: key, signal});
    } catch (e) {
      // Safari only says it was aborted. Why is in the signal.
      throw new ApiError([e.name, signal.reason?.name].includes('TimeoutError') ? '请求超时。请重试。' : '无法连接工作台，可能正在重新启动。');
    }
    const out = await res.json().catch(() => null);
    if (phone && res.status === 401) location.replace('/pair'); // Removed on the Mac, or not used for a long time.
    if (out?.error === '登录已过期，请重新登录。' && !held()) location.replace('/'); // Only in Docker, see docker/console_proxy.py.
    if (res.status === 403 && out?.error === '请重新打开工作台') {
      const next = held() || !reopen() ? await renew() : '';
      if (next && next !== used) { snapshots.clear(); token = next; behind = true; return api(route, body, {timeout}); }
    }
    if (!res.ok || !out) { snapshots.delete(route); throw new ApiError(words(out?.error, res.status), res.status); }
    if (poll) {
      const revision = res.headers?.get(REVISION);
      if (out.unchanged === true && revision && revision === cached?.revision) {
        const value = structuredClone(cached.value);
        if (Object.hasOwn(out, 'now')) value.now = out.now;
        return value;
      }
      if (revision && /^[a-f0-9]{64}$/.test(revision)) snapshots.set(route, {revision, value: structuredClone(out)});
      else snapshots.delete(route);
    }
    return out;
  }
  /** One file as it is. Only XMLHttpRequest tells how much has arrived. */
  api.upload = async (file, name, {signal, progress = () => {}, to = 'ws-upload'} = {}) => {
    const once = () => new Promise((done, fail) => {
      const req = new XMLHttpRequest();
      req.open('POST', '/api/' + to);
      req.setRequestHeader('X-ALuo', token);
      req.setRequestHeader('Content-Type', 'application/octet-stream');
      req.setRequestHeader('X-File-Name', encodeURIComponent(name));
      req.upload.onprogress = e => { if (e.lengthComputable) progress(e.loaded / e.total); };
      req.onload = () => { let out = null; try { out = JSON.parse(req.responseText); } catch { /* said below */ } done({status: req.status, out}); };
      req.onerror = () => fail(new ApiError('上传中断。请移除后重新添加。'));
      req.onabort = () => fail(new ApiError('已取消上传。'));
      signal?.addEventListener('abort', () => req.abort(), {once: true});
      if (signal?.aborted) return fail(new ApiError('已取消上传。'));
      req.send(file);
    });
    let {status, out} = await once();
    if (status === 403 && out?.error === '请重新打开工作台') {
      const next = await renew();
      if (next && next !== token) { snapshots.clear(); token = next; behind = true; ({status, out} = await once()); }
    }
    if (phone && status === 401) location.replace('/pair');
    if (status !== 200 || !out) throw new ApiError(words(out?.error, status), status);
    return out;
  };
  return api;
}

/** The token changes when the service restarts. The page she serves now carries the new one. */
async function renew() {
  try { return (await (await fetch('/', {cache: 'no-store'})).text()).match(/<meta name="token" content="([^"]+)"/)?.[1]; } catch { return ''; }
}
/** Reload once, at most every 30 s. Says whether it does. */
function reopen() {
  try {
    const key = 'dfy.lastReload';
    if (Date.now() - Number(sessionStorage.getItem(key) || 0) < 30000) return;
    sessionStorage.setItem(key, String(Date.now()));
    location.reload();
    return true;
  } catch { /* private mode: the error text stays on screen */ }
}
