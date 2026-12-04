// tools/ep_fix.mjs <titleId> '<json patch for episode docs>'  - merge into every sealed episode doc of a title (null deletes a key).
// Always prints a proof: the decrypted plain fields of the title (no links) and of each episode. Env: FIREBASE_SA, SEAL_KEY.
import { fsToken, fsClient, sealEnc, sealDec, sv, iv } from './fs.mjs';
const [tid, patchJson] = process.argv.slice(2);
const patch = JSON.parse(patchJson || '{}');
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const fs = fsClient(token, project);
const t = await fs.getDoc(`titles/${tid}`);
if (!t) { console.log('missing title'); process.exit(1); }
const tp = t.fields?._c?.stringValue ? sealDec(process.env.SEAL_KEY, tid, t.fields._c.stringValue) : {};
const pub = t.fields?.published?.booleanValue;
console.log('TITLE', JSON.stringify({ id: tid, published: pub, type: tp.type, section: tp.section, name: tp.name, year: tp.year, poster: tp.poster, genre: tp.genre, country: tp.country, language: tp.language, rating: tp.rating, seasons: tp.seasons, tmdb: tp.tmdb, cast: (tp.cast || []).length, story: (tp.story || '').slice(0, 60) }));
for (const d of await fs.listDocs(`titles/${tid}/episodes`)) {
  const id = d.name.split('/').pop();
  const sealed = d.fields?._c?.stringValue;
  if (!sealed) { console.log('EP', id, 'no sealed part'); continue; }
  const plain = sealDec(process.env.SEAL_KEY, id, sealed);
  if (Object.keys(patch).length) {
    for (const [k, v] of Object.entries(patch)) { if (v === null) delete plain[k]; else plain[k] = v; }
    const created = Number(d.fields?.createdAt?.integerValue || plain.createdAt || Date.now());
    plain.createdAt = created;
    await fs.patchDoc(`titles/${tid}/episodes/${id}`, { _c: sv(sealEnc(process.env.SEAL_KEY, id, plain)), createdAt: iv(created) }, ['_c', 'createdAt']);
  }
  const keys = Object.keys(d.fields || {}).filter((k) => /^(play|dl)/.test(k));
  console.log('EP', id, JSON.stringify({ name: plain.name, season: plain.season, number: plain.number }), 'links:', keys.join(',') || 'none');
}
