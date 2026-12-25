// One state for the whole app: polling, the chosen group, and saving a change the moment it is made.
const BUSY = '模型正在使用';
const at = (object, path) => path.split('.').reduce((o, k) => o?.[k], object);

/** The service names each group once, in the list. The open one gets its name, picture and mode from there. */
const named = S => { const room = S?.current && S.rooms?.find(r => r.room === S.current.room); return room ? {...S, current: {...room, ...S.current}} : S; };

export function createApp({api, phone = false, draw = () => {}, sleep = ms => new Promise(r => setTimeout(r, ms)), now = () => Date.now()}) {
  let state = null, ws = null, wsTurn = 0, turn = 0; // turn counts what changed here, so an answer asked for earlier is not taken
  const app = {
    get S() { return state; }, set S(value) { state = named(value); turn++; }, get ws() { return ws; }, set ws(value) { ws = value; wsTurn++; }, room: '', error: '', drafts: {}, about: null, lines: null, route: null, ui: {}, notes: new Map(), saving: 0,
    draw, api, phone, // phone: this page is open on a phone, where some steps are left to the Mac
    get zone() { return app.S?.settings?.timezone || 'Asia/Shanghai'; },
    get now() { return app.S?.now || now() / 1000; },
    /** 'settings.share', 'controls.stickers' or anything else in the state */
    get: path => at(app.S, path),
    note: key => app.notes.get(key) || {},
  };

  let polling = null, again = false;
  /** Read the state again. Calls that arrive meanwhile share one more read, so nobody gets an old answer. */
  app.refresh = async function refresh() {
    if (polling) { again = true; return polling; }
    polling = (async () => {
      do {
        again = false;
        const room = app.room, asked = turn;
        try {
          const S = await api('state', {room});
          if (app.saving) continue;
          if (asked !== turn) { again = true; continue; }
          if (room === app.room) { app.S = S; app.room = S.current?.room || room; }
          else again = true;
          app.error = '';
        } catch (e) {
          app.error = e.message;
          if (e.status === 409 && app.room) { app.room = ''; again = true; }
        }
      } while (again);
    })().finally(() => { polling = null; });
    await polling;
    app.draw();
  };
  app.workshop = async function workshop(open = '') {
    if (app.S?.unavailable?.includes('工具工坊')) return;
    try {
      let asked, out;
      do { asked = wsTurn; out = await api('ws-state', open ? {open} : {}); } while (asked !== wsTurn);
      ws = out; app.wsError = '';
    } catch (e) { app.wsError = e.message; }
    app.draw();
  };

  function mark(key, value, clear) {
    app.notes.set(key, value);
    app.draw();
    if (clear) setTimeout(() => { if (app.notes.get(key) === value) { app.notes.delete(key); app.draw(); } }, clear);
  }

  /** Run one action. Its progress, success and error stay next to the control that has this key. */
  app.run = async function run(key, work, done = '') {
    if (app.note(key).busy) return undefined;
    mark(key, {busy: true});
    try {
      const out = await work();
      mark(key, {done: done || ' '}, done ? 2600 : 1);
      return out === undefined ? true : out;
    } catch (e) {
      mark(key, {error: e.message});
      return undefined;
    }
  };

  let queue = Promise.resolve();
  const open = new Map(); // path: the value the service holds, and how many saves of it are still waiting
  const put = (path, value) => { const [area, name, sub] = path.split('.'); app.S[area][name] = sub ? {...app.S[area][name], [sub]: value} : value; };
  async function send(area, patch, key) {
    for (let waited = 0; ; waited += 1000) {
      try {
        if (area === 'settings') return await api('settings', {room: app.room, patch});
        const out = await api('controls', {room: app.room, version: app.S.controlVersion, controls: patch});
        app.S.controlVersion = out.version;
        return out;
      } catch (e) {
        if (e.message.includes('设置已被更新') && waited < 2000) {
          app.S.controlVersion = (await api('state', {room: app.room})).controlVersion;
        } else if (!e.message.includes(BUSY) || waited >= 20000) throw e;
        else { mark(key, {busy: true, wait: '将在当前回复完成后保存'}); await sleep(1000); }
      }
    }
  }
  /** Save one value at once. path is 'settings.x' or 'controls.x'. After the last save of it, the page shows what the service took. */
  app.save = function save(path, value) {
    const [area, name, sub] = path.split('.');
    if (JSON.stringify(app.get(path)) === JSON.stringify(value)) return Promise.resolve(true);
    const held = open.get(path) || {value: structuredClone(app.get(path)), left: 0};
    open.set(path, held).get(path).left++;
    put(path, value);
    const sent = sub && name === 'moderation' ? {[sub]: value} : app.S[area][name];
    const settle = () => { app.saving--; turn++; if (!--held.left) { open.delete(path); put(path, held.value); } };
    app.saving++; turn++;
    mark(path, {busy: true});
    const job = queue.then(async () => {
      try { await send(area, {[name]: sent}, path); } catch (e) {
        settle();
        mark(path, {error: e.message, tried: value});
        return false;
      }
      held.value = value;
      settle();
      mark(path, {done: '已保存'}, 2200);
      return true;
    });
    queue = job;
    return job;
  };
  return app;
}
