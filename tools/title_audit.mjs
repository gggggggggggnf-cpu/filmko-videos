// tools/title_audit.mjs - list published titles that lack TMDb data (poster, name, year, type). HIDE=1 sets the plain
// `published` flag to false on those only (the title doc and its video are never deleted). Output: counts and short lines.
import { fsToken, fsClient, sealDec, sealEnc, sv, iv } from './fs.mjs';
const FIX = process.env.FIX === '1', TK = process.env.TMDB_KEY || '';
// a poster counts only if the URL really downloads: HTTP 200, image content-type, body > 0
async function posterOk(u) {
  if (!/^https?:\/\//.test(String(u || ''))) return 'no-url';
  try {
    const r = await fetch(u, { signal: AbortSignal.timeout(20000) });
    if (!r.ok) return 'http' + r.status;
    const ct = r.headers.get('content-type') || ''; if (!/^image\//.test(ct)) return 'ctype:' + ct.slice(0, 20);
    const b = await r.arrayBuffer(); return b.byteLength > 1000 ? 'ok' : 'tiny' + b.byteLength;
  } catch (e) { return 'err:' + String(e.message || e).slice(0, 30); }
}
async function tmdbPoster(tmdb, tv) {
  if (!TK || !tmdb) return '';
  try {
    const d = await (await fetch(`https://api.themoviedb.org/3/${tv ? 'tv' : 'movie'}/${tmdb}?api_key=${TK}&language=ar`)).json();
    const cands = []; if (d.poster_path) cands.push(d.poster_path);
    const im = await (await fetch(`https://api.themoviedb.org/3/${tv ? 'tv' : 'movie'}/${tmdb}/images?api_key=${TK}`)).json();
    for (const x of (im.posters || []).slice(0, 5)) cands.push(x.file_path);
    for (const c of cands) { const u = 'https://image.tmdb.org/t/p/w500' + c; if (await posterOk(u) === 'ok') return u; }
  } catch {}
  return '';
}
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const base = `https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents`;
const H = { Authorization: `Bearer ${token}` };
const GATE = process.argv[2] === '--gate' ? process.argv[3] : '';
let page = '', docs = [];
if (GATE) { const r = await fetch(`${base}/titles/${GATE}`, { headers: H }); if (r.ok) docs = [await r.json()]; else { console.log('GATE REJECT', GATE, 'title doc missing'); process.exit(3); } }
else do {
  const r = await fetch(`${base}/titles?pageSize=100${page ? '&pageToken=' + page : ''}`, { headers: H });
  const j = r.ok ? await r.json() : {}; docs = docs.concat(j.documents || []); page = j.nextPageToken || '';
} while (page);
const db = fsClient(token, project);
let pub = 0, bad = 0, hid = 0, drafts = 0, fixed = 0;
for (const d of docs) {
  const id = d.name.split('/').pop();
  const isPub = GATE ? true : d.fields?.published?.booleanValue === true;
  if (!isPub) { drafts++; continue; }
  pub++;
  let t = {}; try { t = sealDec(process.env.SEAL_KEY, id, d.fields?._c?.stringValue || ''); } catch {}
  const miss = [];
  if (!String(t.name || '').trim()) miss.push('name');
  const pst = await posterOk(t.poster);
  if (pst !== 'ok') miss.push('poster');
  if (pst !== 'ok') console.log('POSTER', id, JSON.stringify(t.name || ''), pst, String(t.poster || '').slice(0, 60));
  if (!/^\d{4}$/.test(String(t.year || ''))) miss.push('year');
  if (!['movie', 'series'].includes(t.type)) miss.push('type');
  if (!Number(t.tmdb)) miss.push('tmdb');
  if (FIX && miss.includes('poster') && Number(t.tmdb)) {
    const u = await tmdbPoster(t.tmdb, t.type === 'series');
    if (u) { t.poster = u; const cr = Number(d.fields?.createdAt?.integerValue || t.createdAt || Date.now()); t.createdAt = cr; delete t.published;
      await db.patchDoc(`titles/${id}`, { _c: sv(sealEnc(process.env.SEAL_KEY, id, t)), createdAt: iv(cr) }, ['_c', 'createdAt']); fixed++; miss.splice(miss.indexOf('poster'), 1); console.log('  poster fixed', id); }
  }
  if (!miss.length) continue;
  bad++;
  if (GATE) { console.log('GATE REJECT', id, 'miss=' + miss.filter((m) => m !== 'tmdb').join(',')); if (miss.some((m) => m !== 'tmdb')) process.exit(3); process.exit(0); }
  console.log('MISSING', id, JSON.stringify(t.name || ''), t.type || '?', t.section || '?', 'miss=' + miss.join(','));
  if (process.env.HIDE === '1' && miss.some((m) => m !== 'tmdb')) {
    await db.patchDoc(`titles/${id}`, { published: { booleanValue: false } }, ['published']); hid++; console.log('  hidden from UI', id);
  }
}
if (GATE) { console.log('GATE OK', GATE); process.exit(0); }
console.log(`titles: ${docs.length}, published: ${pub}, drafts: ${drafts}, published-incomplete: ${bad}, poster-fixed: ${fixed}, hidden: ${hid}`);
