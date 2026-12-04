// tools/poster_host.mjs fetch|apply - copy every published title's poster to our Firebase Hosting (/p/<id>.jpg) so the app
// does not depend on image.tmdb.org. fetch: download posters not yet hosted into work/p and write work/manifest.json.
// apply: after the hosting upload, verify each hosted URL really downloads (200, image, >1000 bytes) and only then write it
// to the sealed poster and the plain poster field. Never deletes anything; a title whose copy fails keeps its old poster.
import fs from 'node:fs';
import { fsToken, fsClient, sealDec, sealEnc, sv, iv } from './fs.mjs';
const mode = process.argv[2], ONLY = process.argv[3] || '';
const SITE = process.env.SITE || 'filmko-main', BASE = `https://${SITE}.web.app/p/`;
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const db = fsClient(token, project);
const list = await fetch(`https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents/titles?pageSize=300`, { headers: { Authorization: 'Bearer ' + token } }).then((r) => r.json());
async function dl(u, retries = 3) {
  for (let i = 0; i < retries; i++) {
    try { const r = await fetch(u, { signal: AbortSignal.timeout(25000) }); const ct = r.headers.get('content-type') || ''; const b = Buffer.from(await r.arrayBuffer());
      if (r.ok && /^image\//.test(ct) && b.length > 1000) return { b, ct }; } catch {}
    await new Promise((s) => setTimeout(s, 1500));
  }
  return null;
}
const docs = (list.documents || []).filter((d) => d.fields?.published?.booleanValue === true && (!ONLY || d.name.endsWith('/' + ONLY)));
if (mode === 'fetch') {
  fs.mkdirSync('work/p', { recursive: true }); const man = {}; let bytes = 0, fail = 0;
  for (const d of docs) {
    const id = d.name.split('/').pop(); let t; try { t = sealDec(process.env.SEAL_KEY, id, d.fields._c.stringValue); } catch { continue; }
    const cur = String(t.poster || ''), plain = d.fields.poster?.stringValue || '';
    if (cur.startsWith(BASE) && plain === cur) continue;
    const src = cur.startsWith(BASE) ? '' : cur;
    if (!src) { man[id] = { have: true }; continue; }
    const r = await dl(src); if (!r) { fail++; console.log('FAIL download', id); continue; }
    fs.writeFileSync(`work/p/${id}.jpg`, r.b); bytes += r.b.length; man[id] = { src };
  }
  fs.writeFileSync('work/manifest.json', JSON.stringify(man));
  console.log(`fetched ${Object.keys(man).filter((k) => man[k].src).length} posters, ${bytes} bytes, failed ${fail}`);
} else if (mode === 'apply') {
  const man = JSON.parse(fs.readFileSync('work/manifest.json', 'utf8')); let ok = 0, bad = 0, bytes = 0, sample = '';
  for (const d of docs) {
    const id = d.name.split('/').pop(); if (!man[id]) continue;
    const u = BASE + id + '.jpg'; const r = await dl(u, 5);
    if (!r) { bad++; console.log('NOT SERVED', id); continue; }
    let t = sealDec(process.env.SEAL_KEY, id, d.fields._c.stringValue); t.poster = u; delete t.published;
    const cr = Number(d.fields?.createdAt?.integerValue || t.createdAt || Date.now()); t.createdAt = cr;
    await db.patchDoc(`titles/${id}`, { _c: sv(sealEnc(process.env.SEAL_KEY, id, t)), createdAt: iv(cr), poster: sv(u) }, ['_c', 'createdAt', 'poster']);
    ok++; bytes += r.b.length; sample = sample || u;
  }
  console.log(`applied ${ok}, not served ${bad}, bytes ${bytes}, sample ${sample}`);
}
