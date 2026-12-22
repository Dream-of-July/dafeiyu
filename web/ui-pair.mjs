// A phone that is not let in yet: hand over the secret from the QR code, or the six digits someone typed.
const [head, line, form, code, go] = ['head', 'line', 'form', 'code', 'go'].map(id => globalThis.document?.getElementById(id));
let left = -1e4; // when the field last lost the keyboard
const digits = () => code.value.replace(/\D/g, '');

// Leaving while the keyboard still slides away makes iOS lay the next page out as if it were open.
async function keyboardGone() {
  const view = globalThis.visualViewport, typing = document.activeElement === code || performance.now() - left < 600;
  code.blur();
  if (!view || !typing) return;
  for (let i = 0, last = 0, still = 0; i < 15 && still < 3; i++) {
    await new Promise(done => setTimeout(done, 100));
    still = i > 2 && view.height === last ? still + 1 : 0;
    last = view.height;
  }
}

async function pair(body) {
  go.disabled = true;
  let out;
  try {
    const res = await fetch('/pair', {method: 'POST', cache: 'no-store', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body), signal: AbortSignal.timeout(10000)});
    out = await res.json();
    if (res.ok) { await keyboardGone(); return location.replace('/'); }
  } catch { out = null; }
  head.textContent = '没连上';
  line.textContent = out?.error || '找不到那台 Mac。看看手机和它是不是连着同一个 WiFi，Mac 有没有睡着。';
  line.className = 'bad';
  form.hidden = false;
  go.disabled = false;
  code.value = '';
}

function arrive() {
  const secret = location.hash.slice(1);
  if (!secret) return;
  history.replaceState(null, '', '/pair'); // It works once. It need not stay in the history.
  form.hidden = true;
  head.textContent = '正在连接…';
  line.textContent = '';
  pair({secret});
}

export function start() {
  form.addEventListener('submit', e => {
    e.preventDefault();
    if (digits().length === 6) pair({code: digits()});
    else code.focus();
  });
  code.addEventListener('input', () => { if (digits().length === 6 && !go.disabled) { code.blur(); pair({code: digits()}); } });
  code.addEventListener('blur', () => { left = performance.now(); });
  addEventListener('hashchange', arrive); // The camera may open a new code in a page that is already here.
  arrive();
}
if (form) start();
