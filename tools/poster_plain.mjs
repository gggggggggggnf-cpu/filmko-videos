// tools/poster_plain.mjs - copy the public TMDb poster URL of PUBLISHED works into a plain `poster` field.
// The QR / download page (filmko-main.web.app/<n>.jpg) reads plain `poster` (and `name`) from titles/<id> by qn,
// but titles are sealed, so the page showed an empty placeholder. Only the poster image URL is exposed (it is a
// public TMDb image link); the name stays sealed. Drafts get nothing (published must be true).
// usage: node tools/poster_plain.mjs [titleId]   (no id = every published title)
import { fsToken, fsClient, sealDec, sv } from './fs.mjs';

const sa = process.env.FIREBASE_SA, key = process.env.SEAL_KEY;
if (!sa || !key) { console.log('poster_plain: no creds'); process.exit(0); }
const { token, project } = await fsToken(sa);
const db = fsClient(token, project);
const only = process.argv[2];
let docs = [];
if (only) { const d = await db.getDoc('titles/' + only); if (d) docs = [d]; }
else docs = await db.listDocs('titles', 300);
for (const d of docs) {
  const id = d.name.split('/').pop();
  const f = d.fields || {};
  if (f.published?.booleanValue !== true) { console.log(id, 'skip: not published'); continue; }
  let plain = {};
  try { plain = sealDec(key, id, f._c?.stringValue || ''); } catch { console.log(id, 'skip: cannot open seal'); continue; }
  const p = String(plain.poster || '').trim();
  if (!p.startsWith('https://')) { console.log(id, 'skip: no https poster in doc'); continue; }
  if (f.poster?.stringValue === p) { console.log(id, 'poster already set'); continue; }
  await db.patchDoc('titles/' + id, { poster: sv(p) }, ['poster']);
  console.log(id, 'poster written (' + p.replace(/^(https:\/\/[^/]+\/[^/]+\/[^/]+\/).*/, '$1') + '...)');
}
