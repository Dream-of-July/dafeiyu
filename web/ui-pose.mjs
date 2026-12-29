// Puts her on the page: who she is, which picture of her is true, and the look of the place she lives in.
import {dress, inUse, look, portrait, worn} from './ui-sea.mjs';

/** A new picture is fetched first, so she never blinks out while it loads. trial: somebody the page only tries on. */
export function poser(app) {
  let last;
  return (S, trial) => {
    const who = trial || inUse(S), next = trial ? '' : look(S), files = ['her', 'face'].map(kind => portrait(kind, next, who));
    const want = JSON.stringify([who.id, who.theme, next, files]);
    if (want === last) return;
    const wear = () => { dress(who); app.look = next; const tab = document.querySelector('link[rel=icon]'); if (tab) tab.href = portrait('face', '', inUse(app.S)); };
    if (last === undefined) wear();
    last = want;
    Promise.all(files.map(src => Object.assign(new Image(), {src}).decode())).catch(() => who.id === worn().id).then(same => { if (last === want && same !== true) { wear(); app.draw(); } });
  };
}
