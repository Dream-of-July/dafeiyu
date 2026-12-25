// Saying it instead of typing it. The words land in the message field; nothing is sent by itself.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {text} from './ui-kit.mjs';
import {id} from './ui-talk-log.mjs';

const MOST = 120, RATE = 16000; // DeepSeek takes two minutes at most, and WAV is what every service reads.
const page = globalThis;
/** Browsers only give the microphone to a page on this computer or behind https. */
const can = app => Boolean(!app.phone && page.isSecureContext && page.navigator?.mediaDevices?.getUserMedia && page.AudioWorkletNode);
/** Elsewhere a phone's own keyboard can listen. */
const keyboard = app => app.phone || page.matchMedia?.('(pointer: coarse)').matches;
const service = app => app.S?.hearing?.find(s => s.id === app.S.controls?.hearing);
const clock = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;

export function mic(app, off) {
  const now = app.voice?.state;
  if (!can(app) && !keyboard(app)) return '';
  if (now === 'on') return html`<button type="button" class="round mic on" data-do="voice" aria-label="说完了" title="说完了"><i></i></button>`;
  return html`<button type="button" class="round mic" data-do="voice" aria-label="语音输入" title="语音输入"${attr('disabled', off || now === 'asking' || now === 'reading')}>${now === 'reading' ? html`<i class="spin"></i>` : icon('mic')}</button>`;
}
export function heard(app) {
  const v = app.voice;
  if (!v || v.state === 'keys' && app.drafts[id(app)]) return '';
  const line = {
    asking: () => '请允许使用麦克风。',
    on: () => html`<span aria-hidden="true">${clock(v.seconds)}　</span>正在听，说完后由 ${v.name} 转成文字。${text('取消', 'voice-off')}`,
    reading: () => '正在转成文字…',
    keys: () => '点键盘上的麦克风，说的话会变成文字。',
    none: () => html`请先选择语音识别服务。<a class="text" href="#settings/model">打开“模型”</a>`,
    failed: () => html`${v.error}${v.sound ? text('重试', 'voice-again') : ''}`,
  }[v.state]();
  return html`<p class="sub file-note" data-key="voice"${attr('role', true, v.state === 'failed' ? 'alert' : 'status')}>${line}</p>`;
}

/** What was heard, at the lower rate speech needs, as a WAV file. */
export function wav(parts, rate) {
  const all = new Float32Array(parts.reduce((n, p) => n + p.length, 0)), step = rate / RATE, size = Math.floor(all.length / step);
  parts.reduce((at, p) => (all.set(p, at), at + p.length), 0);
  const out = new DataView(new ArrayBuffer(44 + size * 2)), word = (at, w) => [...w].forEach((c, i) => out.setUint8(at + i, c.charCodeAt(0)));
  word(0, 'RIFF'); out.setUint32(4, 36 + size * 2, true); word(8, 'WAVEfmt '); out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, 1, true);
  out.setUint32(24, RATE, true); out.setUint32(28, RATE * 2, true); out.setUint16(32, 2, true); out.setUint16(34, 16, true); word(36, 'data'); out.setUint32(40, size * 2, true);
  let loudest = 0;
  for (let i = 0; i < size; i++) {
    const from = Math.floor(i * step), to = Math.max(from + 1, Math.floor((i + 1) * step));
    let sum = 0;
    for (let j = from; j < to; j++) sum += all[j];
    const x = Math.max(-1, Math.min(1, sum / (to - from)));
    loudest = Math.max(loudest, Math.abs(x));
    out.setInt16(44 + i * 2, Math.round(x * 32767), true);
  }
  return {bytes: out.buffer, seconds: size / RATE, loudest};
}

function quiet(v) {
  clearInterval(v.timer);
  v.stream?.getTracks().forEach(t => t.stop());
  v.context?.close().catch(() => {});
  v.stream = v.context = null;
}
function off(app) {
  const v = app.voice;
  app.voice = null;
  if (v) quiet(v);
  app.draw();
}
const fail = (app, v, error) => { quiet(v); if (app.voice !== v) return; Object.assign(v, {state: 'failed', error}); app.draw(); };

async function listen(app) {
  const s = service(app), v = app.voice = {state: s ? 'asking' : 'none', cid: id(app), parts: [], name: s?.name, seconds: 0};
  app.draw();
  if (!s) return;
  try {
    v.context = new AudioContext(); // Before anything is waited for: Safari ties it to the press.
    v.stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}});
    await v.context.audioWorklet.addModule('/ui-talk-mic.mjs');
    await v.context.resume();
    if (app.voice !== v) return quiet(v);
    const node = new AudioWorkletNode(v.context, 'mic');
    node.port.onmessage = e => v.parts.push(e.data);
    v.context.createMediaStreamSource(v.stream).connect(node).connect(v.context.destination);
  } catch (e) {
    return fail(app, v, {NotAllowedError: '没有麦克风权限。请在浏览器的网站设置中允许。', NotFoundError: '没有找到麦克风。'}[e.name] || '麦克风暂时无法使用。请重试。');
  }
  const began = Date.now();
  v.state = 'on';
  v.timer = setInterval(() => {
    if (app.route.part !== 'chat' || id(app) !== v.cid) return off(app); // She does not go on listening to another page.
    const now = Math.floor((Date.now() - began) / 1000);
    if (now >= MOST) return done(app);
    if (now !== v.seconds) { v.seconds = now; app.draw(); }
  }, 200);
  app.draw();
}
function done(app) {
  const v = app.voice, out = wav(v.parts, v.context.sampleRate);
  quiet(v);
  v.parts = [];
  if (out.seconds < .4 || out.loudest < .004) return fail(app, v, '没有听到声音。请检查麦克风后重试。');
  v.sound = new Blob([out.bytes], {type: 'audio/wav'});
  return send(app);
}
async function send(app) {
  const v = app.voice;
  v.state = 'reading';
  app.draw();
  let words = '';
  try { words = (await app.api.upload(v.sound, 'voice.wav', {to: 'ws-hear'})).text; } catch (e) { return fail(app, v, e.status ? e.message : '录音没有发出去。'); }
  if (app.voice !== v) return;
  if (!words) { v.sound = null; return fail(app, v, '没有听清。请再说一遍。'); }
  app.voice = null;
  const had = app.drafts[v.cid] || '', all = app.drafts[v.cid] = had + (/[\w.,!?]$/.test(had) && /^\w/.test(words) ? ' ' : '') + words;
  const area = app.route.part === 'chat' && id(app) === v.cid && page.document?.querySelector('.composer textarea');
  if (area) { area.value = area.defaultValue = all; area.focus(); area.setSelectionRange?.(all.length, all.length); }
  app.draw();
}

export const voiceActions = {
  voice(app) {
    if (app.voice?.state === 'on') return done(app);
    if (['asking', 'reading'].includes(app.voice?.state)) return;
    if (can(app)) return listen(app);
    page.document?.querySelector('.composer textarea')?.focus(); // The keyboard only opens straight from the press.
    app.voice = {state: 'keys'};
    app.draw();
  },
  'voice-off': off,
  'voice-again': app => send(app),
};
