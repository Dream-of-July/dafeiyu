// Run the real gateway's idle renewal and SIGTERM handler without opening a port.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';

const [data, delay] = process.argv.slice(2);
fs.writeFileSync(path.join(data, 'model.secret'), 'fixture', {mode: 0o600});
fs.writeFileSync(path.join(data, 'subscription.json'), JSON.stringify({
  eligible: true, scope: 'resource.invoke chatgpt.tokens.use.direct', expires: 1,
  access_token: 'fixture', refresh_token: 'fixture-1', client_id: 'local'
}), {mode: 0o600});
http.createServer = () => ({listen() {}});
globalThis.fetch = async () => {
  console.log('accepted');
  await new Promise(done => setTimeout(done, Number(delay)));
  return Response.json({access_token: 'fresh', refresh_token: 'fixture-2', expires_in: 3600});
};
let tend;
const every = globalThis.setInterval;
globalThis.setInterval = (fn, ms) => { tend = fn; return every(fn, ms); };
process.argv = [process.execPath, 'plan.mjs', 'serve', data];
await import('../../web/plan.mjs');
globalThis.setInterval = every;
if (!tend) throw Error('gateway did not start');
setTimeout(() => process.exit(1), 12000);
if (delay === 'idle') console.log('idle');
else await tend();
