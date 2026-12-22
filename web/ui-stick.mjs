// Keeps a chat on its newest message while lines and pictures arrive, until someone scrolls up to read.
export function sticker(scroller, body) {
  // left: how far above the end someone stopped. room: how far there was to scroll at that time.
  // stick: what the last line is, or nothing for a page that opens at its top.
  let sticky = false, low = false, left = 0, room = 0;
  const depth = el => el.scrollHeight - el.clientHeight;
  // Safari reports a scroll of its own when something above grows. Only a scroll without growth is someone reading back.
  const measure = () => {
    const el = scroller(), now = depth(el);
    if (!low || now <= room) { left = now - el.scrollTop; low = left < 80; }
    room = now;
  };
  const down = () => { const el = scroller(); low = true; left = 0; room = depth(el); el.scrollTop = el.scrollHeight; };
  document.addEventListener('scroll', measure, true);
  const follow = () => { if (sticky && low && (left < 3 || depth(scroller()) > room)) down(); };
  // A picture that loads after the page was drawn makes it taller without another draw, and so does a window that gets lower.
  const watch = new ResizeObserver(follow);
  watch.observe(body); watch.observe(body.parentElement);
  return {
    /** Before drawing: was it at the end? */
    measure,
    /** After drawing. fresh: the page was just opened. */
    land(stick, fresh) {
      // A full record loses its oldest line for every new one, so its height alone does not tell.
      const news = low && sticky && stick && stick !== sticky;
      sticky = stick;
      if (sticky && (fresh || news)) down();
      else if (!fresh) follow();
      else { scroller().scrollTop = 0; low = false; }
    },
  };
}
