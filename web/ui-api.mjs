// Requests to the local service. Errors carry words the owner can act on, never a code.
const SLOW = {'model-options': 12000, 'browse-refresh': 45000, browse: 12000, 'chat-choices': 20000, 'chat-groups': 20000, 'chat-friend': 20000, reconnect: 20000, authorize: 20000,
  'profile-test': 26000, 'profile-models': 26000, 'lookup-check': 26000, 'forge-qq': 3500, 'phone-pair': 25000};
const CODES = {budget: '今天的额度用完了。', timeout: '模型没有及时回应，请再试一次。', transport: '没连上模型服务。', not_configured: '还没有接好模型。'};

/** Keys and sign-ins stay on the Mac. A phone's connection is not encrypted, so they are not even sent. */
export const MAC = '这一步要在 Mac 上操作';
const kept = (route, body) => ['authorize', 'api-profile', 'profile-models', 'profile-test'].includes(route) || Object.keys(body.credentials || {}).length > 0;

export class ApiError extends Error {
  constructor(message, status = 0) { super(message); this.status = status; }
}

export function words(message, status) {
  if (CODES[message]) return CODES[message];
  // A sentence for the owner may carry something a provider or the system said. That part stays out.
  if (/[\u4e00-\u9fff]/.test(message || '') && message.length < 160 && !/sk-\w|https?:|traceback|[\\/][\w.-]+[\\/]|(?:\b[a-z]{2,}\b\W+){2}[a-z]{2,}/i.test(message)) return message;
  return status >= 500 ? '工作台暂时没有回应，请稍后再试。' : '没有成功，请再试一次。';
}

/** held(): is there something on screen that a reload would lose? */
export function transport(token, {held = () => false, phone = false} = {}) {
  let behind = false; // She restarted while someone was writing. The page reloads once that is saved.
  return async function api(route, body = {}, {timeout} = {}) {
    if (phone && kept(route, body)) throw new ApiError(MAC, 403);
    if (behind && !held()) reopen();
    const signal = AbortSignal.timeout(timeout || SLOW[route] || 10000);
    let res;
    try {
      res = await fetch('/api/' + route, {method: 'POST', cache: 'no-store',
        headers: {'X-ALuo': token, 'Content-Type': 'application/json'}, body: JSON.stringify(body), signal});
    } catch (e) {
      // Safari only says it was aborted. Why is in the signal.
      throw new ApiError([e.name, signal.reason?.name].includes('TimeoutError') ? '等了太久没有回应，请再试一次。' : '没连上工作台，她可能正在重启。');
    }
    const out = await res.json().catch(() => null);
    if (phone && res.status === 401) location.replace('/pair'); // Removed on the Mac, or not used for a long time.
    if (res.status === 403 && out?.error === '请重新打开工作台') {
      const next = held() ? await renew() : reopen();
      if (next && next !== token) { token = next; behind = true; return api(route, body, {timeout}); }
    }
    if (!res.ok || !out) throw new ApiError(words(out?.error, res.status), res.status);
    return out;
  };
}

/** The token changes when the service restarts. The page she serves now carries the new one. */
async function renew() {
  try { return (await (await fetch('/', {cache: 'no-store'})).text()).match(/<meta name="token" content="([^"]+)"/)?.[1]; } catch { return ''; }
}
/** Reload once, at most every 30 s. */
function reopen() {
  try {
    const key = 'dfy.lastReload';
    if (Date.now() - Number(sessionStorage.getItem(key) || 0) < 30000) return;
    sessionStorage.setItem(key, String(Date.now()));
    location.reload();
  } catch { /* private mode: the error text stays on screen */ }
}
