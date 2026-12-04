// tools/warm_heads.mjs [ids...] - ask the worker to cache the first 1 MB of every Telegram-stored file (vmirrors refs), so playback
// starts with no Telegram call. Idempotent (the worker writes KV only when missing). No ids = all vmirrors. Env: FIREBASE_SA, WORKER, WEB_KEY.
import { fsToken } from './fs.mjs';
const W = process.env.WORKER || 'https://filmko-cron.maser0000000.workers.dev';
const K = process.env.WEB_KEY || 'AIzaSyDlEh6-H-kMIFcMGPmw-KTml1LMVAy1-FU';
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const H = { Authorization: 'Bearer ' + token };
let ids = process.argv.slice(2);
if (!ids.length) { let pt = ''; do { const r = await (await fetch(`https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents/vmirrors?pageSize=300${pt ? '&pageToken=' + pt : ''}`, { headers: H })).json(); ids.push(...(r.documents || []).map((d) => d.name.split('/').pop())); pt = r.nextPageToken || ''; } while (pt); }
const au = await (await fetch('https://identitytoolkit.googleapis.com/v1/accounts:signUp?key=' + K, { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{"returnSecureToken":true}' })).json();
let n = 0, ok = 0;
for (const id of ids) {
  const d = await (await fetch(`https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents/vmirrors/${id}`, { headers: H })).json();
  for (const v of Object.values(d.fields || {})) for (const x of v.arrayValue?.values || []) {
    const ref = x.stringValue || ''; if (!/^tg:\/\/[^/]+\/m:/.test(ref)) continue;
    n++;
    try { const r = await fetch(`${W}/resolve?ref=${encodeURIComponent(ref)}&t=${encodeURIComponent(au.idToken)}`, { redirect: 'manual', headers: { 'user-agent': 'Mozilla/5.0' } }); if (r.status === 302) ok++; } catch {}
  }
}
console.log('warm requested for', n, 'tg files in', ids.length, 'titles; accepted', ok);
