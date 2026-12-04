// tools/title_refresh.mjs - fill TMDb data into an EXISTING sealed titles/<id> doc.
// Only empty fields are filled; name, year, qrOff/dlOff, createdAt, published and everything already set stay untouched.
// stdin: {"id","poster","story","rating","genre","country","language","cast","castIds","seasons","tmdb"}
import { fsToken, fsClient, sealEnc, sealDec, sv, strField } from './fs.mjs';
const raw = await new Promise((res) => { let b = ''; process.stdin.on('data', (d) => (b += d)); process.stdin.on('end', () => res(b)); });
const w = JSON.parse(raw || '{}');
if (!/^[a-zA-Z0-9]+$/.test(w.id || '')) { console.error('bad id'); process.exit(1); }
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const fs = fsClient(token, project);
const path = `titles/${w.id}`;
const cur = await fs.getDoc(path).catch(() => null);
if (!cur) { console.log('no doc'); process.exit(2); }
const plain = sealDec(process.env.SEAL_KEY, w.id, strField(cur, '_c'));
const empty = (v) => v === undefined || v === null || v === '' || v === 0 || (Array.isArray(v) && v.length === 0);
let changed = [];
for (const k of ['poster', 'story', 'rating', 'genre', 'country', 'language', 'seasons', 'tmdb']) {
  if (empty(plain[k]) && !empty(w[k])) { plain[k] = w[k]; changed.push(k); }
}
for (const k of ['cast', 'castIds']) {
  if (empty(plain[k]) && !empty(w[k])) { plain[k] = w[k].slice(0, 12); changed.push(k); }
}
if (!changed.length) { console.log('nothing to fill'); process.exit(0); }
await fs.patchDoc(path, { _c: sv(sealEnc(process.env.SEAL_KEY, w.id, plain)) }, ['_c']);
console.log('refreshed ' + changed.join(','));
