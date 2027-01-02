// Stand-in for the local service in scripts/ui_preview.py. It only changes the synthetic state in memory.
const wait = ms => new Promise(r => setTimeout(r, ms));
export function createApi(data) {
  data.owner_name ??= '小满'; data.owner_pronoun ??= '她'; data.owner ??= {tail: '1000', avatar: ''};
  const {inbox, record, visits} = privateChats(data);
  const w = data.responses['ws-state'], reply = data.responses;
  const other = room => ({...data.current, moderation: orderElsewhere(data, room), ...data.rooms.find(r => r.room === room), lines: reply.lines?.[room] || data.current.lines, room});
  // As in the service, the current group carries no name or picture of its own.
  const state = room => ({...structuredClone({...data, cast: undefined}), now: data.now, current: data.current && structuredClone(room && room !== data.current.room ? other(room) : data.current)});
  // Rhythm, stickers and reading need more than the shared state file holds: all phases and zones, 57 stickers, seven sources.
  data.phases = {sleep: '睡觉', wake: '刚醒', focus: '专注', free: '休息', chat: '闲聊', late: '准备休息'};
  data.zones = [...new Set([...data.zones, ...Intl.supportedValuesOf('timeZone')])].sort();
  const intents = '会心一笑 得意 无语 困 惊讶 疑惑 委屈 期待 加油 赞同 害羞 围观 庆祝 打招呼 感谢 可爱'.split(' ');
  const album = Array.from({length: 57}, (_, i) => {
    const state = i % 14 === 6 ? 'disabled' : i % 7 === 3 ? 'pending' : 'approved', waits = state === 'pending' && i % 2 > 0, from = [['group:synthetic-room', 'private:1'][+(i % 9 === 4)], ...(i % 5 ? [] : ['group:synthetic-second'])];
    return {id: 's' + i, url: `/demo-icon/${i * 5 % 7}.svg`, state, intent: state === 'pending' ? '' : intents[i * 3 % 16], from, created: data.now - i * 9000, usable: state === 'approved', note: state === 'approved' && i % 3 ? '小猫探头，凑热闹的时候发' : '', mine: i % 3 > 0,
      reason: waits ? '已收藏，等待识别情绪' : state === 'pending' ? '没有确认合适的情绪，仅收藏' : state === 'disabled' ? '由本人设置' : '已根据画面识别情绪', still: i % 11 === 0, removed: false, locked: false, auto_reviewable: waits};
  });
  const count = test => album.filter(x => !x.removed && test(x)).length;
  const news = {'B 站热门': ['用一张纸折出会走路的小狗', '凌晨四点的菜市场在卖什么', '把老相机修到能拍照为止', '这只猫学会了按电梯', '六个人合奏一首下课铃'], '少数派': ['把手账搬回纸上的三个月', '给通勤包减重一公斤', '一个人的周末菜单'], '爱范儿': ['新一代折叠屏的铰链有多薄', '耳机为什么越来越像首饰'], '机核游戏文化': ['像素海面是怎么画出来的', '独立游戏里的雨声', '桌游店老板的一天'], 'IT之家': ['系统更新后续航变化实测', '开源字体新增两千个汉字']};
  const items = Object.entries(news).flatMap(([source, titles]) => titles.map((title, i) => ({source, title, url: 'https://example.com/read/' + encodeURIComponent(title), summary: i ? '' : '合成示例的摘要，说明这篇大概讲了什么，长度和真实内容差不多，会折成两行左右。', ts: data.now - 1500})));
  if (reply.browse.channels.length) reply.browse = {updated: data.now - 1500, refreshing: false, items, channels: ['B 站热门', '小红书公开笔记', 'IT之家', '少数派', '爱范儿', 'B 站番剧更新', '机核游戏文化'].map((name, i) => ({id: ['bilibili', 'xiaohongshu', 'ithome', 'sspai', 'ifanr', 'bangumi', 'gcores'][i], name, enabled: true, count: news[name]?.length || 0, status: i === 1 ? '仅公开笔记链接' : i === 5 ? 'failed' : 'ok'}))};
  const own = {
    state: p => state(p.room), 'forge-qq': () => ({qq: data.forge.qq}),
    pause: p => { data.paused = p.paused; return state(p.room); },
    mode: p => { data.rooms.find(r => r.room === p.room).mode = p.mode; if (data.current.room === p.room) data.current.mode = p.mode; return state(p.room); },
    settings: p => { const {moderation, ...rest} = p.patch; Object.assign(data.settings, rest); Object.assign(data.settings.moderation, moderation); data.usage.daily_calls = data.settings.daily; data.usage.daily_tokens = data.settings.tokens; if ('usd' in rest) { data.usage.daily_usd = rest.usd; data.usage.share = Math.max(data.usage.usd / rest.usd, data.usage.calls / data.usage.daily_calls); } return state(p.room); },
    'fatigue-reset': p => { Object.assign(data.fatigue, {value: 0, resting: false, until: 0}); return state(p.room); },
    'online-override': p => { data.onlineOverride.until = p.hours ? data.now + (p.hours === 'next' ? 7200 : p.hours * 3600) : 0; return state(p.room); },
    'failures-seen': p => { data.recent = data.recent.filter(r => r.status !== 'failed' || p.room && r.room !== p.room); return state(p.room); },
    'forge-search': p => { data.forge.autonomy.search = p.enabled; return state(); },
    'forge-config': p => { Object.assign(data.forge, p); return state(); },
    'forge-poke-mode': p => { data.forge.extension.mode = p.mode; return state(); },
    'media-pause': p => { data.mediaPaused = p.paused; return state(); },
    learn: p => { const l = data.current.learning; if (p.mode === 'rollback') l.canRollback = false; else l.mode = p.mode; return state(p.room); },
    govern: p => { data.current.moderation.enabled = p.enabled; return state(p.room); },
    'ws-overlay': p => { w.overlay = p.text; return w; }, 'ws-dev-config': ({open, ...p}) => { Object.assign(w.settings, p); return w; },
    'ws-limits': p => { Object.assign(w.limits.values, p.patch); return w; }, 'ws-bonus': p => { w.budget.bonus = p.tokens; return w; },
    'ws-patch': p => w.updates.pending.find(x => x.id === p.id) || {diff: ''},
    'ws-submit': p => { w.jobs.push({goal: p.goal, id: 'demo-' + w.jobs.length, state: 'queued', label: '排队中', updated_at: data.now, created_at: data.now}); return w; },
    'ws-update-approve': p => { w.updates.pending = w.updates.pending.filter(x => x.id !== p.patch_id); return w; },
    'ws-repair': p => { w.repairs = w.repairs.filter(x => x.signature !== p.signature); w.needs_human = w.repairs.filter(x => x.needs_human); return w; },
    'forge-qq-confirm': p => { const r = w.qq.requests.find(x => x.id === p.id); w.qq.requests = w.qq.requests.filter(x => x !== r); if (p.allow) w.qq.grants.push({action: r.action, title: r.title, scope: p.scope || r.scope_id, scope_label: p.scope ? '全部会话' : r.scope, at: data.now}); data.forge.qq = w.qq; return state(p.room); },
    'forge-qq-revoke': p => { w.qq.grants = w.qq.grants.filter(x => x.action !== p.action || x.scope !== p.scope); data.forge.qq = w.qq; return state(p.room); },
    'private-visit': p => { visits[p.id] = p.on; return inbox(); },
    'private-switch': p => { reply.inbox.accepting = p.enabled; return inbox(); },
    mind: ({id}) => THOUGHTS[id] || null,
    inbox: () => inbox(), private: p => {
      const out = record(p.id), person = {'demo-dm-1': 'person-1', 'demo-dm-2': 'person-7'}[out.contact.id];
      if (person) Object.assign(out.contact, {person, ai: own.person({id: person}).ai});
      return out;
    },
    'diary-clear': p => { data.current.notes.diary = []; return state(p.room); },
    'browse-refresh': () => reply.browse,
    'browse-toggle': p => { const c = reply.browse.channels.find(x => x.id === p.id); Object.assign(c, {enabled: p.enabled, count: 0, status: 'idle'}); reply.browse.items = reply.browse.items.filter(x => x.source !== c.name); return reply.browse; },
    album: p => { const here = album.filter(x => !x.removed && (!p.from || p.from === 'all' || x.from.includes(p.from))), rows = here.filter(x => p.state === 'all' || x.state === p.state), at = p.offset || 0, n = state => here.filter(x => x.state === state).length;
      const places = [['group:synthetic-room', data.rooms[0]?.alias || '海边放映室'], ['group:synthetic-second', data.rooms[1]?.alias || '周末散步社'], ['private:1', '小满']].map(([id, name]) => ({id, name, count: album.filter(x => !x.removed && x.from.includes(id)).length}));
      return {items: rows.slice(at, at + 24), total: rows.length, offset: at, intents, places, stats: {total: here.length, approved: n('approved'), pending: n('pending'), disabled: n('disabled'), collecting: true, auto_reviewable: count(x => x.auto_reviewable), bytes: 355e6, space: w.limits.values.sticker_space_mb * 1e6}, reviews: w.limits.values.sticker_reviews_per_day}; },
    'review-sticker': p => { const x = album.find(s => s.id === p.key); if (p.state === 'approved' && (!p.intent || x.locked)) throw Error('请检查参数格式');
      Object.assign(x, {state: p.state === 'removed' ? 'disabled' : p.state, removed: p.state === 'removed', intent: p.intent || x.intent, note: p.note ?? x.note, usable: p.state === 'approved', auto_reviewable: false, reason: '由本人设置'}); const {url, ...rest} = x; return rest; },
    ...personRoutes(data, reply),
    ...settingsRoutes(data, w, state),
    ...toolRoutes(data, w, state),
    ...phoneRoutes(data),
    ...chatRoutes(data, reply),
    ...firstRoutes(data),
    ...characters(data),
  };
  return Object.assign(async (route, body = {}) => {
    (window.sent ||= []).push([route, structuredClone(body)]);
    await wait(route === 'state' ? 20 : 120);
    if (window.failNext) { const text = window.failNext; window.failNext = ''; throw Error(text); }
    const make = own[route] || (reply[route] && (() => reply[route]));
    if (!make) throw Error('合成预览不执行这个操作。');
    const out = structuredClone(make(body));
    if (route === 'state') await wait(0);
    return out;
  }, {upload: own.upload});
}

/** 认识的人. One person per QQ number: in several groups, in private only, with a shared nickname, switched off, held back, and the owner. */
function personRoutes(data, reply) {
  const [here, there] = data.rooms, note = {background: reply.member.biography.background, recent: []};
  const label = n => n >= 60 ? '很熟' : n >= 35 ? '常聊' : '有过接触';
  const own = (r, speaker, name, card = {}, more = {}) => ({room: r.room, alias: r.alias, speaker, name, role: '成员', affinity: {}, topics: [], memories: [], recent: [], stats: {messages: 3, last: data.now}, biography: {background: [], recent: []}, ...more,
    card: {into: [], jokes: [], with_her: '', now: '', note: '', hidden: false, updated: data.now - 4000, ...card}});
  const all = !here ? [] : [
    {name: '小满', owner: true, avatar: 1, score: 86, dm: ['demo-dm-0', [['address', '小七']]], groups: [own(here, 'demo-0', '小满', {into: ['拼图', '独立游戏'], jokes: ['欠我一座纸桥'], with_her: '爱逗她，经常互损', now: '在挑手柄', note: '别拿加班开玩笑'}, {role: '群主', biography: note})]},
    {name: '木棉', avatar: 2, score: 54, names: ['棉棉', '木木'], dm: ['demo-dm-1', [['style', '说话直接一点']]], groups: [own(here, 'demo-1', '木棉', {into: ['跑步', '摄影'], jokes: ['三天找一块'], with_her: '会给她撑腰', note: '怕狗'}, {role: '管理员', topics: [{label: '胶片相机', ts: data.now - 9000}]}),
      own(there || here, 'demo-11', '周末也要早起的木棉花', {into: ['摄影', '减肥餐'], jokes: ['路线永远绕远'], now: '在准备搬家', note: '喜欢安静的地方'})]},
    {name: '星河', avatar: 3, score: 40, bot: true, groups: [own(here, 'demo-2', '星河', {into: ['天文', '睡觉'], jokes: ['汪'], with_her: '老被她抓包', now: '早睡计划第三天'})]},
    {name: '青柠', avatar: 4, score: 31, held: true, groups: [own(here, 'demo-3', '青柠', {into: ['烘焙']}), own(there || here, 'demo-13', '青柠', {into: ['桌游']})]},
    {name: '小葵', avatar: 5, score: 22, groups: [own(here, 'demo-4', '小葵', {into: ['养花'], with_her: '管她叫笨鱼'})]},
    {name: '小葵', avatar: 0, score: 12, groups: [own(there || here, 'demo-14', '小葵', {jokes: ['另一位小葵']})]},
    {name: '南风', avatar: 6, score: 18, off: true, groups: [own(here, 'demo-5', '南风', {into: ['露营'], hidden: true})]},
    {name: '一个名字特别特别长的朋友', avatar: 5, score: null, dm: ['demo-dm-2', [['pacing', '慢慢回就行']]], groups: []},
  ].map((x, i) => ({id: 'person-' + i, label: '', call: '', ...x, name: '', nick: x.name, names: x.owner ? ['小七'] : x.names || [], ai: 'auto'}));
  const LOCAL = /减肥/, pack = (texts, max = Infinity) => [...new Set(texts)].slice(0, max);
  const spread = x => pack(x.held ? [] : x.groups.flatMap(g => g.card.into).filter(t => !LOCAL.test(t)), 3);
  const holds = (x, field, text) => x.groups.filter(g => g.card[field].includes(text)).map(g => g.alias);
  const find = p => { const x = all.find(x => p.id ? x.id === p.id : x.groups.some(g => g.room === p.room && g.speaker === p.speaker)); if (!x) throw Error('这份资料已更新，请重新打开'); return x; };
  const affinity = x => x.score == null ? {} : {score: x.score, label: label(x.score)};
  const avatar = x => x.avatar == null ? null : `/demo-icon/${x.avatar}.svg`;
  const contact = x => x.dm && {id: reply.inbox?.contacts.find(c => c.id === x.dm[0])?.id || reply.inbox?.contacts[0]?.id || x.dm[0], name: x.nick, last: data.now - 4000, items: x.dm[1].map(([kind, text]) => ({kind, text, ts: data.now - 90000}))};
  const full = x => ({id: x.id, name: x.name || x.nick, is_owner: !!x.owner, avatar: avatar(x), use: !x.off, in_chats: true,
    names: [...x.groups.map(g => ({name: g.name, where: g.alias, kind: 'group'})), ...(x.name ? [{name: x.nick, where: '', kind: 'nick'}] : [])],
    shared: {affinity: affinity(x), into: {items: spread(x).map(text => ({text, from: holds(x, 'into', text)})), owned: false, held: !!x.held, draft: pack(x.groups.flatMap(g => g.card.into).filter(t => !LOCAL.test(t)), 3)},
      note: {value: pack(x.groups.map(g => g.card.note).filter(Boolean)).join('；'), sources: pack(x.groups.map(g => g.card.note).filter(Boolean)).map(text => ({text, from: holds(x, 'note', text)}))}, call: x.call, name: x.name, nicknames: x.groups.length ? x.names : null, called: x.names[0] || x.groups[0]?.name || ''},
    groups: x.groups.map(g => ({...g, affinity: affinity(x)})), private: contact(x) || null, can: ['drop', 'hide', 'edit', 'forget', ...(x.owner ? [] : ['ai'])], ...(x.owner ? {no_call: true} : {ai: aiOf(x)})});
  const aiOf = x => { const by = x.ai === 'yes' ? 'you' : x.ai === 'auto' && x.bot ? 'her' : ''; return {choice: x.ai, is: !!by, by, since: by ? data.now - 4000 : 0}; };
  const line = x => { const d = full(x), each = field => x.groups.flatMap(g => [g.card[field]].flat().filter(Boolean).map(text => ({text, alias: g.alias})));
    return {id: x.id, name: d.name, is_owner: d.is_owner, avatar: d.avatar, affection: x.score, label: x.score == null ? '' : label(x.score), updated: data.now - 4000, use: d.use, into: spread(x), note: d.shared.note.value,
      into_local: each('into').filter(i => !spread(x).includes(i.text)), jokes: each('jokes'), with_her: each('with_her'), now: each('now')[0] || null, rooms: x.groups.map(({room, alias, speaker, name}) => ({room, alias, speaker, name})), private: !!x.dm}; };
  const drop = (g, field, value) => { g.card[field] = Array.isArray(g.card[field]) ? g.card[field].filter(v => v !== value) : g.card[field] === value ? '' : g.card[field]; };
  const wide = field => ['into', 'note'].includes(field);
  return {
    persons: ({q = ''} = {}) => all.map(x => ({x, row: line(x)})).filter(({x, row}) => q ? JSON.stringify([row, x.call, x.nick]).includes(q) : !x.off)
      .map(({x, row}) => { const g = q && !row.name.includes(q) && x.groups.find(g => g.name.includes(q)); return g ? {...row, match: {text: g.name, where: g.alias}} : row; }),
    person: p => full(find(p)),
    'person-card': p => { const x = find(p);
      if (p.op === 'drop') x.groups.forEach(g => drop(g, p.field, p.value));
      if (p.op === 'name-add') { const y = all.find(y => y !== x && (y.nick === p.value || y.names.includes(p.value))); if (y) throw Error(`“${p.value}”已经是“${y.nick}”的名字。如果不对，请先在 TA 的资料中删除`); x.names.push(p.value); }
      if (p.op === 'name-use') x.names = [p.value, ...x.names.filter(n => n !== p.value)];
      if (p.op === 'name-drop') x.names = x.names.filter(n => n !== p.value);
      if (p.op === 'hide' || p.op === 'show') { x.off = p.op === 'hide'; x.groups.forEach(g => { g.card.hidden = x.off; }); }
      if (p.op === 'edit') { if (p.card.into?.some(t => LOCAL.test(t))) throw Error('“爱好”里有健康、感情、工作单位一类的内容，或别的群友和群的名字，不能用在所有聊天里。可以只写在某个群的资料里');
        for (const k of ['name', 'call']) if (k in p.card) x[k] = p.card[k];
        if (p.card.into) x.held = false;
        x.groups.forEach(g => { if (p.card.into) g.card.into = [...p.card.into, ...g.card.into.filter(t => LOCAL.test(t))].slice(0, 3); if ('note' in p.card) g.card.note = p.card.note; }); }
      if (p.op === 'ai') { x.ai = p.value; if (p.value === 'auto') x.bot = false; }
      if (p.op === 'forget') { Object.assign(x, {score: null, call: '', held: false}); if (x.dm) x.dm[1] = []; x.groups.forEach(g => { Object.assign(g.card, {into: [], jokes: [], with_her: '', now: '', note: ''}); g.biography = {background: [], recent: []}; g.topics = []; }); }
      return full(x); },
    card: p => { const x = find(p), g = x.groups.find(g => g.room === p.room); if (p.op === 'edit') Object.assign(g.card, p.card); if (p.op === 'drop') (wide(p.field) ? x.groups : [g]).forEach(g => drop(g, p.field, p.value)); return g; },
    forget: p => { const g = find(p).groups.find(g => g.room === p.room); g.biography = {background: [], recent: []}; return g; },
  };
}

/** 和谁聊. Eleven groups and fourteen friends, all made up. A new choice of groups is there at once. */
function chatRoutes(data, reply) {
  const extra = '周末桌游局 夜跑小分队 猫片交流 胶片摄影 旧书交换 拼图互助会 阳台种菜 城市散步'.split(' ');
  const groups = [...data.rooms.map((r, i) => ({id: r.room, name: r.alias, members: 42 + i * 37, on: true, gone: false, avatar: r.avatar})),
    ...extra.map((name, i) => ({id: String(90100 + i), name, members: 12 + i * 61, on: false, gone: false, avatar: ''}))];
  if (data.rooms.length > 2) groups[2].gone = true;
  const names = '小满 蓝莓大王 半糖 山风 阿树 纸飞机 薄荷 海盐 星期八 豆包 晚风 栗子 云朵 青提'.split(' ');
  const friends = names.map((name, i) => ({id: 'f' + i, name, nick: i % 3 === 1 ? '昵称' + i : '', tail: String(1000 + i * 617), on: i !== 5, owner: i === 0, avatar: ''}));
  const p = {others: true, partial: false, ...data.chatAccess};
  return {
    'chat-choices': ({kind}) => { if (data.connected === false) throw Error('未连接 QQ。请连接后重试。'); return kind === 'groups' ? {groups, max: 128} : {friends, others: p.others, partial: p.partial, accepting: reply.inbox?.accepting !== false}; },
    'chat-groups': ({chosen}) => { const was = groups.filter(g => g.on).map(g => g.id); groups.forEach(g => { g.on = chosen.includes(g.id); }); return {restarting: was.join() !== groups.filter(g => g.on).map(g => g.id).join()}; },
    'chat-owner': ({id, name, pronoun}) => { const f = id ? friends.find(x => x.id === id) : friends.find(x => x.owner); friends.forEach(x => { x.owner = x === f; }); Object.assign(data, {owner_name: name, owner_pronoun: pronoun, owner: {tail: f.tail, avatar: ''}}); return {restarting: true}; },
    'chat-friend': ({id, on, others}) => { if (others !== undefined) p.others = others; else friends.find(f => f.id === id).on = on; return {friends, others: p.others, partial: false, accepting: reply.inbox?.accepting !== false}; },
  };
}

/** 手机. A phone comes in 9 s after its code was shown, as if someone had scanned it. The code leads nowhere. */
function phoneRoutes(data) {
  const QR = '1fd12ee47f 1044b58b41 17480f0d5d 1759f7cc5d 175e774e5d 1050248541 1fd555557f 114e8f00 117744eef9 2a39b2396 1d48d1f230 1c1b4c87ce 1a496733fb 11063e5df8 1b5ba578dc 15b7b20644 86a31540d c30cea6f6 10416a7e70 b3bf2556 10c8c9b40c 178f649581 16d7a9d9bf 17a99c8c2d 15cb05e6e4 15325b3914 253505aa0 95cc891e 1e562a69f7 17ef9910 1fd927d95f 1045122519 175f3119f4 1744cf3e21 174a637732 10457c8efe 1fd7877587'.split(' ').map(x => parseInt(x.slice(0, -6) || '0', 16).toString(2).concat(parseInt(x.slice(-6), 16).toString(2).padStart(24, '0')).padStart(37, '0').slice(-37));
  const address = 'http://192.168.0.2:18768', now = () => Date.now() / 1000;
  const p = {viewer: 'mac', on: false, state: 'off', address: '', limit: 10, phones: [], pairing: null, ...data.phoneAccess};
  const told = () => {
    if (p.pairing && now() > p.pairing.shown + 9 && !data.phoneAccess?.hold) { p.phones.unshift({id: 'p' + p.phones.length, name: 'iPhone', added: data.now, seen: data.now, stale: false}); p.pairing = null; }
    data.phones = {on: p.on, state: p.state, count: p.phones.filter(x => !x.stale).length};
    return p;
  };
  told();
  return {
    'phone-state': () => data.viewer === 'phone' ? {viewer: 'phone', name: 'iPhone', added: data.now - 7200, address} : told(),
    'phone-switch': ({on}) => { Object.assign(p, {on, state: on ? 'open' : 'off', address: on ? address : '', pairing: null}); return told(); },
    'phone-pair': () => { p.pairing = {shown: now(), expires: now() + 300, url: address + '/pair#sample', code: '204816', codeDead: false, qr: QR}; return told(); },
    'phone-remove': ({id}) => { p.phones = p.phones.filter(x => x.id !== id); return told(); },
    'phone-leave': () => ({ok: true}),
  };
}

/** What she thought: with the chain of a model that gives one, and without. */
const THOUGHTS = {
  1: {see: '小满在催我定时间，其实是想让我主动说一个。', ideas: ['那就周六下午', '你先说你几点醒', '我都行 别太早'],
    chain: '他们在商量周末拼图局的时间。小满问了两次，还没有人定下来。\n\n我可以直接给一个时间，这样大家好接。但是星河上次说周六上午要睡觉，所以放在下午比较稳。\n\n语气不用太正式，一句就够了。要不要提地点？还没人问，先不提。'},
  3: {steps: [
    {kind: 'think', lines: 18, see: '小满问新拼图哪天发售，我记不准，先查一下再说。', ideas: [], chain: '问的是日期，说错了会让人白跑一趟。\n\n上次聊到的是预售，不是正式发售。'},
    {kind: 'need', text: '星港系列新拼图的发售日期'},
    {kind: 'search', ok: true, query: '星港 拼图 发售日期', text: '官网写的是三月十二日，各家店同一天开卖。', pages: [
      {title: '星港系列新品公告', url: 'https://www.example.com/news/starport'}, {title: '三月新品一览', url: 'https://shop.example.org/march'}]},
    {kind: 'page', ok: true, pages: [{title: '星港系列新品公告', url: 'https://www.example.com/news/starport'}], text: '三月十二日上午十点开售，首批附赠海报。'},
    {kind: 'found', ok: true, text: '三月十二日上午十点开售，首批附赠海报。'},
    {kind: 'think', lines: 19, see: '日期有了，直接告诉小满，顺带提一句海报。', ideas: ['三月十二 早上十点', '十二号 首批送海报'], chain: ''}]},
  2: {see: '这句是木棉说给星河听的，没有叫我。', ideas: ['我也想去', '不插话'], chain: ''},
};

/** Private chats of the connected scenario: every state a message can end in. Other scenarios keep the small sample. */
function privateChats(data) {
  const box = data.responses.inbox, live = Boolean(data.responses.people), at = minutes => data.now - minutes * 60;
  const them = (text, minutes, status, ...basis) => ({side: 'human', text, ts: at(minutes), images: [], basis, status});
  const her = (text, minutes, ...basis) => ({side: 'self', text, ts: at(minutes) + 9, images: [], basis: [...basis, '已收到平台回执。'], status: 'sent'});
  const visits = {'demo-dm-2': false};
  const seen = new Set((data.current?.looks || []).map(l => l.mid));
  for (const l of data.current?.lines || []) if (l.kind !== 'history' && (l.side === 'self' || seen.has(l.mid))) l.mind = l.side === 'self' ? 3 : 2;
  if (live) { data.controls.visit ??= true; data.controls.errand ??= 'owner'; data.controls.fatigue ??= true; data.controls.beta ??= false; data.fatigue ??= {on: true, value: 42, resting: false, until: 0}; }
  const talks = {
    'demo-dm-0': {mood: '小满', is_july: true, name: '小满', avatar: '', items: [them('明天几点叫我', 190, 'sent'), her('八点 你自己说的', 190, '已发 1 条', '使用 6 行，模型 2210 毫秒'), them('改九点', 31, 'silent', '这次没有接话。'), them('算了还是八点', 30.7, 'sent'), {...her('行 八点\n别赖\n[表情：叉腰盯着你，催人时发]', 30.7, '已发 3 条', '使用 9 行，模型 3120 毫秒'), images: ['/demo-icon/3.svg']}], notes: [['本人指定的称呼', '小七', 5000]]},
    'demo-dm-1': {mood: '很亲近', name: '小满', avatar: '/demo-icon/1.svg', items: [them('周末见！', 1500, 'sent'), her('你先把拼图带上', 1500, '已发 1 条', '使用 4 行，模型 1890 毫秒'), them('[图片]', 66, 'silent', '这次没有接话。'), them('这个手柄咋样', 65.8, 'sent'), her('摇杆会飘的那款吧', 65.8, '刚才用了搜网页', '已发 1 条', '搜网页 · 已核对', '使用 12 行，模型 5400 毫秒'), them('那买哪个', 64, 'sent'), her('等周末去店里摸一下再说', 64, '回复无效：long', '已发 1 条', '使用 14 行，模型 2600 毫秒'), them('好', 63, 'silent', '已发 0 条', '使用 15 行，模型 1500 毫秒', '这次没有接话。'), her('手柄摸到了没\n摇杆飘不飘', 12, '想起：周末要去店里试手柄', '已发 2 条')], notes: [['本人指定的称呼', '满满', 8000], ['本人指定的语气', '直接一点', 8000]]},
    'demo-dm-2': {mood: '普通朋友', name: '一个名字特别特别长的朋友', avatar: '/demo-icon/5.svg', items: [them('在吗', 900, 'limit', '今天已达到私聊回复上限。'), them('帮我看看这个文件', 880, 'unsupported', '消息内容无法完整读取，未回复。'), them('别回我了', 870, 'stopped', '已遵守停止回复的请求。'), them('可以继续回复我了', 860, 'resumed', '对方已明确恢复私聊，自下一条新消息生效。'), them('海边今天风大吗', 850, 'failed', '模型失败：timeout', '处理失败，未再尝试。'), them('？', 840, 'skipped', '已停止或本次授权失效。'), them('那晚安', 830, 'unknown', '没有确认送达，不会重发。'), them('在忙啊', 0.2, 'thinking', '已核对发送者身份，正在处理新私信。')], notes: []},
  };
  const card = ([id, t]) => ({id, ...(live ? {visit: visits[id] ?? true} : {}), name: t.name, avatar: t.avatar, mood: t.mood, is_july: !!t.is_july, last: t.items.at(-1).ts, received: t.items.filter(x => x.side === 'human' && x.ts > at(720)).length, sent: t.items.filter(x => x.side === 'self' && x.ts > at(720)).length});
  if (live) box.contacts = Object.entries(talks).map(card).sort((a, b) => b.last - a.last);
  const inbox = () => ({...box, enabled: box.accepting && !data.paused && data.connected, limit: data.settings.privatePerPersonDaily, limitEnabled: data.settings.privateDailyLimit, limitExtended: false});
  const record = id => {
    const t = live ? talks[id] : null, small = data.responses.private;
    if (live && !t) throw Error('请检查参数格式');
    return t ? {contact: card([id, t]), items: t.items.map(x => x.side === 'self' ? {...x, mind: 1} : x), memories: [{title: '相处方式', text: t.mood, ts: 0}, ...t.notes.map(([title, text, ago]) => ({title, text, ts: data.now - ago}))]}
      : {...small, items: small.items.map(({body, ...x}) => ({text: body, status: 'sent', basis: ['已收到平台回执。'], images: [], ...x})), memories: []};
  };
  return {inbox, record, visits};
}

/** Model, usage and upkeep: what the settings pages send. No key is kept, only that there is one. */
function settingsRoutes(data, w, state) {
  const reply = data.responses, updates = w.updates;
  const range = (name, value, minimum, maximum) => { w.limits.values[name] ??= value; return {name, default: value, minimum, maximum}; };
  w.limits.ranges = [range('model_calls_per_turn', 8, 1, 16), range('tool_steps_per_turn', 24, 1, 64), range('turn_seconds', 90, 10, 300), range('tool_call_chars', 4000, 200, 16000),
    range('tool_results_bytes', 48000, 8000, 200000), range('calls_per_lookup', 6, 1, 8), range('message_age_seconds', 180, 30, 900), range('reply_chars', 560, 40, 2000),
    range('sticker_reviews_per_day', 10, 0, 5000), range('sticker_space_mb', 1000, 100, 20480)];
  reply['usage-history'] ||= {resets_hour_utc: 0, days: Array.from({length: 14}, (_, i) => ({day: new Date((data.now - (13 - i) * 86400) * 1000).toISOString().slice(0, 10), calls: 0, tokens: 0, chat: 0, notes: 0, other: 0}))};
  if (data.responses.people) { // The connected scenario pays by the token. Its first five days are from before prices were kept.
    const usd = tokens => Math.round(tokens * .42) / 1e6;
    reply['usage-history'].days = reply['usage-history'].days.map((d, i) => i < 5 ? {...d, usd: null, usd_chat: null, usd_notes: null, usd_other: null} : {...d, usd: usd(d.tokens), usd_chat: usd(d.chat), usd_notes: usd(d.notes), usd_other: usd(d.other), unpriced: i === 8 ? 42000 : 0, cached: Math.round(d.tokens * (.6 + i * .02)), cacheable: d.tokens});
    const today = reply['usage-history'].days.at(-1).usd;
    Object.assign(data.usage, {mode: 'usd', usd: today, daily_usd: 10, usd_reserved: 0, unpriced_tokens: 0, estimated_usd: .01, share: Math.max(today / 10, data.usage.calls / data.usage.daily_calls), rate: {model: 'deepseek-flash', period: 'peak', until: data.now + 5400}});
  }
  const check = (ok, text) => { if (!ok) throw Error(text); };
  const fresh = p => check(p.version === data.controlVersion, '设置已被更新，请刷新后再改。');
  const own = id => data.apiProfiles.find(x => x.id === id);
  const link = () => {
    const m = data.modelLink, c = data.controls, profile = own(c.apiProfile);
    if (!m?.available) return;
    const ready = c.apiProfile ? profile?.configured : data.providers[c.apiProvider];
    m.route = c.route;
    m.selected = ready && c.route === 'auto' && c.paidFirst ? 'api' : c.route !== 'api' && m.authorized && !m.status ? 'subscription' : c.route !== 'subscription' && ready && (c.route === 'api' || c.retry) ? 'api' : 'blocked';
    m.activeModel = m.selected === 'subscription' ? c.channelModel : profile?.model || (c.apiProvider === 'anthropic' ? c.claudeModel : c.apiModel);
  };
  const restarted = extra => { const {patch_id: id, ...rest} = data.restart?.waiting || {}; data.restart = {...data.restart, waiting: null, busy: false, ...(id ? {probation: {patch_id: id, release: rest.release, restarted_at: data.now, seconds: 600, running: true}} : {}), ...extra}; updates.restart = data.restart; return w; };
  return {
    controls: p => {
      fresh(p);
      const next = {...data.controls, ...p.controls}, keys = p.credentials || {};
      check(next.route !== 'api' || next.apiProfile || data.providers[next.apiProvider] || keys[next.apiProvider], '请先填写所选 API 的密钥。');
      Object.assign(data.controls, p.controls);
      for (const name of Object.keys(keys)) data.providers[name] = true;
      link();
      return {saved: true, version: ++data.controlVersion};
    },
    'api-profile': p => {
      fresh(p);
      if (p.op === 'remove') { check(data.controls.apiProfile !== p.id, '这套配置正在使用，请先切换到别的。'); data.apiProfiles = data.apiProfiles.filter(x => x.id !== p.id); return {saved: true, version: ++data.controlVersion}; }
      const {key, id: given, ...rest} = p.profile, id = given || 'demo-' + (data.apiProfiles.length + 1), old = own(id);
      if (old) Object.assign(old, rest, {configured: old.configured || !!key}); else data.apiProfiles.push({...rest, id, configured: !!key});
      link();
      return {saved: true, version: ++data.controlVersion, id};
    },
    'profile-models': p => ({models: [own(p.id).model, 'demo-large', 'demo-small']}),
    'profile-test': () => ({ok: true, category: 'ok', status: 200, latency: 840, message: '连接正常', reply: '在的'}),
    reconnect: p => state(p.room), authorize: () => ({url: 'https://auth.openai.com/api/accounts/authorize?preview=1'}),
    'ws-restart': () => ({...restarted(), message: '正在重启，约半分钟后恢复'}),
    'ws-rollback': () => { check(data.restart?.previous, '没有更早的 1.0 版本可以回退'); return {...restarted({probation: null, previous: ''}), message: '正在退回上一版，约半分钟后恢复'}; },
    'bio-run': p => { Object.assign(data.current.backgroundStats, {state: 'working', canRun: false, canStop: true}); return state(p.room); },
    'bio-stop': p => { Object.assign(data.current.backgroundStats, {state: 'stopped', canRun: true, canStop: false}); return state(p.room); },
    'forge-bonus': p => { data.forge.extension.studio.bonus = p.ceiling ? p.ceiling - data.forge.limit : 0; return state(); },
  };
}

/** Who keeps order in the other groups: she is not an administrator everywhere, and nobody is muted there. */
const orderElsewhere = (data, room) => ({...data.current.moderation, role: ['owner', 'member', 'admin'][data.rooms.findIndex(r => r.room === room) % 3], active: [], recent: []});

/** What she learns, can do and may do. The connected scenario gets a workshop that has been in use for a while. */
function toolRoutes(data, w, state) {
  const now = data.now, ago = h => now - Math.round(h * 3600), iso = h => new Date(ago(h) * 1000).toISOString().replace('.000', '');
  const live = Boolean(data.responses.people), rooms = data.rooms.map(r => r.room), order = data.current?.moderation;
  if (live) {
    const versions = (...hours) => hours.map((h, i) => ({version: i + 1, at: iso(h), active: i === hours.length - 1}));
    const step = (n, thought, tool, result, ok = true) => ({n, at: ago(.4 - n * .03), thought, tool, args: '{"path": "tools/demo.py"}', result, ok, tokens: 900});
    Object.assign(w.settings, {dev_tokens: 2000000, dev_max_steps: 40});
    w.budget = {used: 640000, calls: 41, limit: 2000000, bonus: 0, remaining: 1360000};
    w.jobs = [
      {id: 'd1', kind: 'build', goal: '帮大家记住谁答应过什么。有人说过「下次我请」之类的话，过几天可以拿出来提醒。', state: 'published', created_at: ago(52), updated_at: ago(51), step: 18, steps_total: 18, steps: [], summary: '能记下谁答应了什么，到日子会提醒。试了三种说法都认得出来。'},
      {id: 'd2', kind: 'build', goal: '看到有人发番剧截图，认出是哪一部的第几集', state: 'failed', created_at: ago(9), updated_at: ago(7), step: 40, steps_total: 40, steps: [step(39, '换了两种办法比对画面，还是经常认错相邻的两集。', 'run_tests', '4 failed', false)], needs: '用完了 40 步还没做完，任务已停下，可以重试或调高每个任务的步数上限'},
      {id: 'd3', kind: 'build', goal: '学会算拼图局怎么分组：人数、谁和谁不能一组、每组多少块，最后给一句能直接发到群里的话。', state: 'running', label: '进行中', created_at: ago(1), updated_at: ago(.02), step: 12, steps_total: 5, steps: [
        step(1, '先看看以前拼图局是怎么分的。', 'search_chat', '找到 6 条'), step(2, '人数是单数的时候，要有一组多一个人。', 'write_file', 'ok'), step(3, '「不能一组」的两个人撞在一起了，换个分法。', 'run_tests', '1 failed', false),
        step(4, '改成先排不能一组的，再放剩下的人。', 'write_file', 'ok'), step(5, '七个人、两对不能一组，这次分对了，再试试只有三个人的时候。', 'run_tests', '5 passed')]},
      {id: 'd4', kind: 'build', goal: '每周日晚上问一圈大家这周看了什么', state: 'queued', label: '排队中', needs: '前面还有 1 个任务在排队或进行', created_at: ago(.5), updated_at: ago(.5), step: 0, steps_total: 0, steps: []},
    ];
    w.tools = [
      {name: 'promises', title: '记着谁答应过什么', description: '有人说「下次我请」这类话就记下来，到日子提醒一声。', params: [], active: true, version: 2, dirty: false, path: 'tools/promises.py', history: versions(120, 51)},
      {name: 'calendar', title: '放映日历', description: '按日期整理场次，跨月的单独放一页。', params: [], active: true, version: 3, dirty: true, path: 'tools/calendar.py', history: versions(400, 200, 74)},
      {name: 'dice', title: '掷骰子', description: '群里拿不定主意的时候帮忙选一个，会带上她的点评。', params: [], active: true, version: 1, path: 'tools/dice.py', history: versions(620)},
      {name: 'weather', title: '看天气', description: '出门散步前看一眼会不会下雨。', params: [], active: false, version: 0, path: 'tools/weather.py', history: versions(300).map(h => ({...h, active: false}))},
    ];
    w.hooks = [{name: 'after_reply', about: '太长的回复会拆短一点再发。', active: true, version: 2, at: ago(30), path: 'hooks/after_reply.py', history: versions(90, 30)}];
    w.incidents = [{id: 'f1', tool: 'calendar', version: 3, at: iso(5), error: 'KeyError: date', args: '{"title": "晚场"}'}];
    w.repairs = [{signature: 'r2', incidents: ['f1'], tool: 'calendar', attempts: 1, error: 'KeyError: date', updated_at: ago(.3)}];
    w.needs_human = [];
    w.updates.history = [{patch_id: 'u1', outcome: 'kept', at: ago(30), reason: '回消息前先看一眼对方是不是还在打字'}, {patch_id: 'u2', outcome: 'rolled_back', at: ago(76), reason: '把长回复拆成两条发'}];
    const grant = (title, action, scope, h) => ({title, action, scope, scope_label: scope, at: ago(h)});
    w.qq.grants = [grant('发群公告', 'send_group_notice', rooms[0], 60), grant('设置精华消息', 'set_essence_msg', rooms[0], 190), grant('给消息贴表情', 'set_msg_emoji_like', 'all', 260), grant('改自己的群名片', 'set_group_card', rooms[1], 40)];
    w.qq.receipts = [{title: '给消息贴表情', status: 'confirmed', at: ago(1.2), note: '收到成功回执'}, {title: '发群公告', status: 'unknown', at: ago(6), note: '回执未核实，不重试'}];
    w.qq.catalog = {total: 227, free: 150, grant: 60, sealed: 17};
    data.forge.qq = w.qq;
    Object.assign(data.forge, {enabled: true, reason: '', used: 3, limit: 8});
    data.forge.tools = [{id: 't1', key: 'custom_notes', title: '整理观影笔记', spec: '按片名把大家的短评归到一起，去掉重复的。', kind: 'text', version: 3, previous: 2, time: ago(90), passed: 5, calls: 7, scope: '全部会话', status: 'live'},
      {id: 't2', key: 'reader_example', title: '读放映表网页', spec: '有人贴放映表链接时，把场次读出来。', kind: 'reader', action: 'example.com', version: 5, previous: 0, time: ago(22), passed: 8, calls: 12, scope: '全部会话', status: 'live',
        route: {access: 'gated', granted: true, compiled: true, receipt: 'demo', scope: '获准会话中出现该域名时', notice: '访问当前消息中 example.com 的公开 HTTPS 页面，网站可见本机公网地址和页面路径。'}}];
    data.forge.autonomy.repairs = [{title: '整理观影笔记', version: 2, replacement: 3, reason: '片名里带书名号时分错了组', status: 'fixed', at: ago(90), checks: 5, replayed: true}];
    const did = (id, action, status, reason, h, seconds = 0) => ({id, at: ago(h), action, status, reason, seconds});
    Object.assign(order, {role: 'admin', active: [{id: 'm1', name: '蓝莓大王', until: now + 95, seconds: 120, can_release: true, reason: '已核实本次禁言来源'}],
      recent: [did('a1', 'mute', 'sent', '持续辱骂', .01, 120), did('a2', 'recall', 'sent', '恶意刷屏', 3), did('a3', 'release', 'sent', '本人道歉', 20), did('a4', 'mute', 'blocked', '权限、时效、额度或目标核验未通过', 26)]});
  }
  data.forge.jobs.forEach(j => { j.source ??= '工作台'; j.scope ??= '全部会话'; });
  const check = (ok, text) => { if (!ok) throw Error(text); return ok; };
  const job = id => check(w.jobs.find(j => j.id === id), '没有这个任务'), built = id => check(data.forge.jobs.find(j => j.id === id), '没有这次开发记录');
  const moved = (row, change) => { Object.assign(row, change, {updated_at: now, time: now}); };
  const workshop = (p = {}) => ({...w, jobs: w.jobs.map(j => ({...j, steps: p.open?.includes(j.id) ? j.steps || [] : []}))});
  return {
    'ws-state': workshop, ...talkRoutes(data, w),
    'ws-cancel': p => { moved(job(p.id), {state: 'cancelled', label: '已取消', needs: '已取消'}); return workshop(p); },
    'ws-retry': p => { moved(job(p.id), {state: 'queued', label: '排队中', not_before: 0, needs: '等开发线程开工'}); return workshop(p); },
    'ws-incident': p => { w.incidents = w.incidents.filter(x => x.id !== p.id); return workshop(p); },
    'ws-revert': p => { const t = w[p.kind + 's'].find(x => x.name === p.name); t.history.forEach(h => { h.active = h.version === p.version; }); Object.assign(t, {active: p.version > 0, version: p.version}); return workshop(p); },
    'ws-enable': p => { const t = w[p.kind + 's'].find(x => x.name === p.name), v = t.history.at(-1).version; t.history.forEach(h => { h.active = h.version === v; }); Object.assign(t, {active: true, version: v}); return workshop(p); },
    'ws-all': p => { data.forge.enabled = p.on; w.settings.dev_enabled = p.on; if (p.on && data.controls.lookup === 'off') data.controls.lookup = 'adaptive'; if (!p.on) w.jobs.filter(j => ['queued', 'running', 'waiting_grant'].includes(j.state)).forEach(j => { j.state = 'cancelled'; }); return workshop(p); },
    'ws-file': p => ({path: p.path, text: '# 合成示例\ndef run(args, ctx):\n    return {"ok": True}\n', clipped: false}),
    'ws-update-request': p => { const x = w.updates.patches.find(x => x.id === p.patch_id); x.busy = 'testing'; return workshop(p); },
    'ws-update-deploy': p => { w.updates.patches.find(x => x.id === p.patch_id).state = 'restarting'; return workshop(p); },
    'ws-revoke': p => { w.qq.grants = w.qq.grants.filter(x => x.action !== p.action || x.scope !== p.scope); return workshop(p); },
    'forge-detail': p => { const j = built(p.id); return {code: 'def run(text):\n    return text.strip()\n', tests: [{input: '夜航船 9 分', expected: '夜航船：9 分'}, {input: '', expected: ''}], logs: [{time: j.time - 200, note: '第 1 次编写函数和自测'}, {time: j.time, note: j.note}], mend: j.mend || false, guide: ''}; },
    'forge-mend': p => { moved(built(p.id), {status: 'live', note: '通过 5 项检查，已上线'}); return state(p.room); }, 'forge-retest': p => { moved(built(p.id), {status: 'testing', note: '使用原代码和全部原样例重新验收，不调用模型'}); return state(p.room); },
    'forge-cancel': p => { moved(built(p.id), {status: 'stopped', note: '小满手动取消，未上线'}); return state(p.room); }, 'forge-now': p => { moved(built(p.id), {waiting_until: 0}); return state(p.room); },
    'forge-run': p => ({output: '试跑结果：' + p.text}),
    'forge-revert': p => { const list = data.forge.tools, t = check(list.find(x => x.key === p.key && x.version === p.version), '工具已更新或已下架，请刷新'); if (t.candidate || !t.previous) list.splice(list.indexOf(t), 1); else Object.assign(t, {version: t.previous, previous: 0}); return state(p.room); },
    'forge-grant': p => { const t = check(data.forge.tools.find(x => p.parent ? x.id === p.parent : x.action === p.action), '工具已更新或已下架，请刷新'); t.route.granted = p.enabled; return state(p.room); },
    'release-mute': p => { check(order.active.some(x => x.id === p.id), '归属或权限已改变，未提交解除。'); setTimeout(() => { order.active = order.active.filter(x => x.id !== p.id); }, 700); return state(p.room); },
  };
}

/** Conversations about what she can do. A sent message gets a short made-up answer a moment later. */
function talkRoutes(data, w) {
  const now = data.now, ago = m => now - m * 60, cid = n => String(n).padStart(24, '0'), fail = text => { throw Error(text); };
  const paid = {route: 'anthropic', model: 'claude-sonnet-5-6'};
  const step = (n, m, thought, tool, result, ok = true) => ({n, at: ago(m), thought, tool, args: {path: 'tools/weather.py'}, result, ok});
  const you = (n, m, text, more) => ({n, at: ago(m), who: 'you', text, via: 'mac', steps: [], published: [], ask: false, grant: '', pending: false, ...more});
  const her = (n, m, text, more) => ({...you(n, m, text), who: 'her', via: '', ...more});
  const chat = (n, title, state, m, more) => ({id: cid(n), title, state, activity: '', updated_at: ago(m), unread: false, line: null, model: 'gpt-6.1-terra', about: null, ...more});
  const tool = w.tools[0], about = tool && {kind: 'tool', name: tool.name, title: tool.title};
  const logs = {
    [cid(1)]: [you(1, 60, '下雨的时候，顺便提醒群里带伞'), her(4, 58, '小雨也要提醒吗？还是下得大一点再说？', {ask: true}), you(5, 50, '中雨以上再提醒，早上八点说一次就好'),
      her(12, 44, '改好了，现在就能用。\n\n- 每天 `8:00` 看一次当天的天气\n- **中雨以上**才会提醒，小雨不说\n- 一天最多说一次', {steps: [step(1, 49, '先看看现在的天气工具是怎么写的。', 'read_file', 'def run(args, ctx): …'), step(2, 47, '加上雨量判断，中雨从 10 毫米算起。', 'edit_file', 'ok'), step(3, 46, '有一项测试没过，零点前后的日期算错了。', 'run_tests', '1 failed', false), step(4, 45, '改用当地时间，这次都过了。', 'run_tests', '6 passed')], published: about ? [{...about, version: 2}] : []}),
      {...you(13, 44, '已整理较早的对话'), who: 'note', via: ''}, you(14, 1, '周末改成十点再说'), you(17, .2, '节假日也算周末', {pending: true}), her(18, 0, '', {started: ago(1.3), steps: [step(1, .6, '看一下现在定时是在哪里设的。', 'read_file', 'SCHEDULE = "0 8 * * *"'), step(2, .3, '周末和平时要分开写，先改时间表。', 'edit_file', 'ok')]})],
    [cid(2)]: [you(1, 300, '帮大家记住谁答应过请客'), her(3, 290, '', {ask: true, started: ago(290.4), steps: [step(1, 290.2, '先看有没有现成的。', 'list_tools', '[]')], questions: [{question: '在哪个群里记？', options: [{label: '周末开黑群'}, {label: '画画练习群'}, {label: '两个都要', detail: '分开记，不会混在一起'}]}, {question: '到时间怎么提醒？', multiple: true, options: [{label: '在群里 @ 他'}, {label: '私聊告诉他'}, {label: '只在有人问的时候说'}]}]})],
    [cid(3)]: [you(1, 3000, '你怎么知道一张图是哪部动画的？'), her(2, 2999, '我先看画面里的人和字，再上网对一下。认不准的时候会直说。')],
  };
  const queued = {[cid(1)]: [{n: 16, at: ago(.5), text: '做完以后把这个能力的名字改成“带伞”', via: 'mac'}]};
  w.chats = [chat(1, '下雨提醒带伞', 'working', .3, {activity: '正在继续', about}), chat(2, '记住谁答应请客', 'waiting', 290, {unread: true}), chat(3, '认动画截图', 'ready', 2999)];
  w.spend = {day: '2026-12-19', cap: 2, talk: {usd: .42, tokens: 210000, unpriced: 0}, auto: {usd: .8, tokens: 400000, unpriced: 0, cap_usd: 2, cap_tokens: 2000000, left: .6}, subscription: false};
  w.files = {available: true};
  const held = new Map(), kind = name => ({pdf: 'pdf', docx: 'word', xlsx: 'sheet', csv: 'sheet', pptx: 'slides', png: 'image', jpg: 'image', heic: 'image', zip: 'archive', mp4: 'video'})[name.split('.').pop().toLowerCase()] || 'text';
  logs[cid(3)].unshift(you(0, 3001, '这张图是哪部动画？', {files: [{id: 'a', name: '截图.png', kind: 'image', size: 240000, summary: '1 张图片'}]}));
  const find = p => w.chats.find(c => c.id === p.id) || fail('找不到这段对话');
  return {
    'ws-chat': p => { const c = find(p); c.unread = false; return {chat: {...c}, items: structuredClone(logs[c.id]), queued: structuredClone(queued[c.id] || []), more: false}; },
    'ws-chat-queue': p => {
      const rows = logs[p.id], wait = queued[p.id] ||= [], from = p.op === 'now' ? wait : [wait, rows].find(a => a.some(x => x.n === p.n)), at = from?.findIndex(x => x.n === p.n) ?? -1;
      if (at < 0) fail('她已经看到这条了。');
      const [x] = from.splice(at, 1);
      if (p.op === 'later') wait.push({n: x.n, at: x.at, text: x.text, via: x.via});
      if (p.op === 'now') rows.splice(-1, 0, you(x.n, 0, x.text, {pending: true}));
      return {ok: true, text: x.text};
    },
    'ws-chat-lines': () => ({lines: [{line: null, same: {route: 'subscription', model: 'gpt-6.1-terra'}, label: 'gpt-6.1-terra', provider: 'OpenAI', paid: false, to: '内容会发给OpenAI', context: 400000, compact_at: 240000, images: true, priced: true}, ...['gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna'].map(model => ({line: {route: 'subscription', model}, label: model, provider: 'OpenAI', paid: false, to: '', context: 400000, compact_at: 240000, images: true, priced: true})), {line: paid, label: 'Claude Sonnet 5.6', provider: 'Anthropic', paid: true, to: '内容会发给Anthropic', context: 1000000, compact_at: 367000, images: true, priced: true}]}),
    'ws-chat-open': p => ({id: w.chats.find(c => c.about?.name === p.about.name)?.id || ''}),
    'ws-chat-send': p => {
      let c = p.id && find(p);
      if (!c) { c = chat(w.chats.length + 10, (p.text || held.get(p.files?.[0])?.name || '').slice(0, 20), 'ready', 0, {line: p.line ?? null, about: p.about || null}); logs[c.id] = []; w.chats.unshift(c); }
      const rows = logs[c.id], n = (rows.at(-1)?.n || 0) + 1;
      rows.push(you(n, 0, p.text, {pending: c.state === 'working', files: (p.files || []).map(x => held.get(x))}));
      if (c.state !== 'working') { Object.assign(c, {state: 'working', activity: '正在看你的话', updated_at: now}); rows.push(her(n + 1, 0, '')); setTimeout(() => { Object.assign(rows.at(-1), {text: '好，记下了。'}); Object.assign(c, {state: 'ready', activity: ''}); }, 1200); }
      return {id: c.id, n};
    },
    /** Nothing is read here: a file becomes ready a moment later, and one called 加密 cannot be opened. */
    upload: async (file, name, {progress = () => {}, signal, to} = {}) => {
      if (to === 'ws-hear') return new Promise(done => setTimeout(() => done({text: '下雨的时候，提醒大家带伞。'}), 900));
      for (let i = 1; i <= 8; i++) { await new Promise(r => setTimeout(r, 90)); if (signal?.aborted) fail('已取消上传。'); progress(i / 8); }
      const id = 'up' + (held.size + 1), what = kind(name);
      held.set(id, {id, name, size: file.size, state: 'converting', kind: what, summary: '', notes: []});
      setTimeout(() => Object.assign(held.get(id), name.includes('加密') ? {state: 'failed', message: '这个文件有密码，去掉密码再传。'} : {state: 'ready', summary: {pdf: '共 86 页', sheet: '3 张表', image: '1 张图片'}[what] || '', notes: what === 'pdf' ? ['有 3 页是扫描的，她会直接看页面'] : []}), 900);
      return {id, name, size: file.size, state: 'converting'};
    },
    'ws-upload-state': p => ({items: p.ids.map(x => held.get(x)).filter(Boolean)}), 'ws-upload-drop': p => { held.delete(p.id); return {ok: true}; },
    'ws-chat-stop': p => { const c = find(p); Object.assign(c, {state: 'stopped', activity: ''}); logs[c.id].push({...you(99, 0, '已停止'), who: 'note'}); return {ok: true}; },
    'ws-chat-rename': p => { find(p).title = p.title; return {ok: true}; }, 'ws-chat-line': p => { find(p).line = p.line; return {ok: true}; },
    'ws-chat-delete': p => { w.chats = w.chats.filter(c => c !== find(p)); return {ok: true}; },
    'ws-spend-cap': p => { Object.assign(w.spend, {cap: p.usd}); w.spend.auto.cap_usd = p.usd; w.spend.auto.left = p.usd ? Math.max(0, 1 - w.spend.auto.usd / p.usd) : 0; return {ok: true}; },
    'ws-spend-more': () => { w.spend.auto.cap_usd *= 2; w.spend.auto.left = .5; return {ok: true}; },
  };
}

/** The first visit and official releases. Friends, groups and the release are made up. */
function firstRoutes(data) {
  const names = ['小满', '木棉', '星河', '青柠', '小葵', '南风', '阿禾', '一个名字特别特别长的朋友', '橘子', '冬至'], places = ['海边放映室', '周末散步社', '桌游局', '夜跑小分队', '猫片交流', '胶片摄影', '旧书交换', '拼图互助会', '城市散步'];
  let run = 1;
  const setup = {step: 'qq', url: '', saved_token: false, bot: null, error: null}, job = {phase: 'idle', received: 0, total: 5e6, version: '', reason: ''};
  const news = {available: Boolean(data.news), installable: !data.unavailable?.includes('自我更新'), current: data.version, version: '9.1.0', title: '大肥鱼 9.1', url: 'https://github.com/Dream-of-July/dafeiyu/releases', size: 5e6, modified: false, beta: Boolean(data.news && data.controls?.beta), channels: true, error: '', checked_at: data.now,
    notes: '## 新增\n- 在工作台里直接更新\n- 首次设置改为在网页里完成\n\n## 修复\n- 分享网页时发送卡片'};
  let timer;
  return {
    'setup-state': () => ({setup: data.setup ? setup : null, run}),
    'setup-connect': p => { if (p.token === 'wrong') throw Error('口令不正确。'); Object.assign(setup, {url: p.url, saved_token: Boolean(p.token)}); return {restarting: false}; },
    'setup-probe': () => { Object.assign(setup, {step: 'people', bot: {name: '大肥鱼', id: '10001'}}); return {bot: setup.bot, friends: names.map((name, i) => ({id: 'friend-' + i, name, tail: String(1000 + i * 37)})), groups: places.map((name, i) => ({id: String(80001 + i), name, members: 18 + i * 23}))}; },
    'setup-save': () => { Object.assign(setup, {step: 'model'}); setTimeout(() => { run++; }, 1500); return {restarting: true}; },
    'setup-finish': () => { data.setup = false; return {}; }, 'setup-reset': () => { Object.assign(setup, {step: 'qq', url: '', saved_token: false, bot: null}); return {}; },
    'update-check': () => news, 'update-state': () => job,
    'update-start': p => { Object.assign(job, {phase: 'downloading', version: p.version, received: 0}); clearInterval(timer);
      timer = setInterval(() => { if (job.phase === 'downloading') { job.received = Math.min(job.total, job.received + 1e6); if (job.received === job.total) job.phase = 'installing'; } else { job.phase = 'done'; clearInterval(timer); news.available = false; } }, 700); return job; },
  };
}

/** The characters, as luo/character.py keeps them. Pictures that are added stay the ones they were copied with. */
function characters(data) {
  const list = data.cast || [], cast = {active: data.character?.id || list[0]?.id || '', limit: 20, health: '', characters: list};
  const fields = ['persona', 'relationship', 'tastes'], at = id => { const c = list.find(x => x.id === id); if (!c) throw Error('请检查填写的内容'); return c; };
  const first = structuredClone(list);
  const told = more => {
    const c = list.find(x => x.id === cast.active);
    if (c) data.character = structuredClone({id: c.id, name: c.name, theme: c.theme, pictures: c.pictures});
    return structuredClone({...cast, ...more});
  };
  const own = list.find(x => x.id === cast.active);
  if (own) for (const f of fields) own[f] = data.settings[f] ?? own[f];
  told();
  const wear = c => { for (const f of fields) data.settings[f] = structuredClone(c[f]); };
  let made = 0, synced = {phase: 'idle', avatar: '', nickname: '', cards: {total: 0, done: 0, failed: 0}, error: ''};
  return {
    characters: () => { const c = list.find(x => x.id === cast.active); if (c) for (const f of fields) c[f] = structuredClone(data.settings[f]); return told(); },
    'character-activate': ({id}) => { wear(at(id)); cast.active = id; return told(); },
    'character-create': ({id, patch = {}}) => { const c = {...structuredClone(at(id)), ...patch, id: String(++made).padStart(32, '0'), builtin: false, uploaded: {her: [], face: [], qq: []}}; list.push(c); return told({created: c.id}); },
    'character-save': ({id, patch}) => { const c = Object.assign(at(id), structuredClone(patch)); if (id === cast.active) wear(c); return told(); },
    'character-delete': ({id}) => { list.splice(list.indexOf(at(id)), 1); return told(); },
    'character-restore': ({id}) => { Object.assign(at(id), structuredClone(first.find(x => x.id === id))); if (id === cast.active) wear(at(id)); return told(); },
    'character-to-qq': ({avatar}) => !data.connected ? Promise.reject(Error('尚未连接 QQ，连接后再同步。')) : (synced = {phase: 'done', avatar: avatar ? 'done' : '', nickname: 'done', cards: {total: 3, done: 3, failed: 0}, error: ''}, {...synced, phase: 'running'}),
    'character-qq-state': () => synced,
    'character-put-picture': ({id, kind, state, data: file}) => { const c = at(id); (c.pictures[kind] ||= {})[state] = 'data:image/webp;base64,' + file; c.uploaded[kind] = [...new Set([...c.uploaded[kind] || [], state])]; return told(); },
    'character-remove-picture': ({id, kind, state}) => { const c = at(id); if (kind === 'qq') c.pictures.qq = {}; else c.pictures[kind][state] = first[0].pictures[kind][state]; c.uploaded[kind] = c.uploaded[kind].filter(x => x !== state); return told(); },
  };
}
