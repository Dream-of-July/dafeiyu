// Keep the number of a send until its reply arrives, even when the connection is lost.
export async function send(app, key, body) {
  const pending = app.talkSends ||= new Map(), signature = JSON.stringify(body);
  let entry = pending.get(key);
  if (entry?.signature !== signature) {
    const request_id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
    entry = {signature, request_id, body};
    pending.set(key, entry);
  }
  const out = await app.api('ws-chat-send', {...entry.body, request_id: entry.request_id});
  if (pending.get(key) === entry) pending.delete(key);
  return out;
}
