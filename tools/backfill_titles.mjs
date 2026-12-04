// tools/backfill_titles.mjs - fill TMDb data (poster, story, cast + cast ids + actor profiles, genre, country, language,
// year, rating, section, seasons) into titles that already exist. It only FILLS what is empty or wrong: it never deletes a
// title, never creates one, never overwrites a non-empty value, and writes an actors/<id> doc only when it does not exist yet.
// Env: FIREBASE_SA, SEAL_KEY, TMDB_KEY.  Output has counts only.
import { fsToken, fsClient, sealEnc, sealDec, sv, iv } from './fs.mjs';
const K = process.env.TMDB_KEY;
if (!K) { console.log('no TMDB_KEY'); process.exit(0); }
const T = async (path, q = {}) => {
  const u = new URL('https://api.themoviedb.org/3' + path);
  for (const [k, v] of Object.entries({ ...q, api_key: K })) u.searchParams.set(k, v);
  try { const r = await fetch(u); return r.ok ? await r.json() : {}; } catch { return {}; }
};
const LANGS = { ar: 'العربية', en: 'الإنجليزية', hi: 'الهندية', tr: 'التركية', ko: 'الكورية', ja: 'اليابانية', fr: 'الفرنسية', es: 'الإسبانية', de: 'الألمانية', it: 'الإيطالية', zh: 'الصينية', ru: 'الروسية', pt: 'البرتغالية', fa: 'الفارسية', ur: 'الأردية' };
const region = (c) => { try { return new Intl.DisplayNames(['ar'], { type: 'region' }).of(c) || c; } catch { return c; } };
const norm = (s) => String(s || '').toLowerCase().replace(/[\u064B-\u0652\u0640]/g, '').replace(/[^0-9a-z\u0621-\u064A]+/g, '');
const latin = (t) => { const a = [...String(t || '')].filter((c) => /\p{L}/u.test(c)); return a.length > 0 && a.filter((c) => c.charCodeAt(0) < 0x250).length >= a.length * 0.6; };
const empty = (v) => v == null || v === '' || v === 0 || (Array.isArray(v) && v.length === 0);

async function find(name, year, tv) {
  const q = String(name || '').replace(/\b(19|20)\d{2}\b/g, '').trim();
  if (!q) return null;
  let best = null, bs = -1;
  for (const lg of ['ar', 'en-US']) {
    const d = await T('/search/' + (tv ? 'tv' : 'movie'), { language: lg, query: q });
    for (const h of (d.results || []).slice(0, 8)) {
      const nm = h.title || h.name || '', on = h.original_title || h.original_name || '';
      const hy = (h.release_date || h.first_air_date || '').slice(0, 4);
      let sc = 0;
      if ([norm(nm), norm(on)].includes(norm(q))) sc += 5; else if (norm(q) && (norm(nm).includes(norm(q)) || norm(on).includes(norm(q)))) sc += 2;
      if (year && hy === String(year)) sc += 3; else if (year && hy && Math.abs(+hy - +year) <= 1) sc += 1;
      sc += Math.min(1, (h.popularity || 0) / 50);
      if (sc > bs) { best = h; bs = sc; }
    }
    if (best && bs >= 5) break;
  }
  return best && bs >= 4 ? best.id : null; // strict: a wrong match is worse than an empty field
}

const { token, project } = await fsToken(process.env.FIREBASE_SA);
const db = fsClient(token, project);
const base = `https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents`;
const H = { Authorization: `Bearer ${token}` };
let page = '', docs = [];
do {
  const r = await fetch(`${base}/titles?pageSize=100${page ? '&pageToken=' + page : ''}`, { headers: H });
  const j = r.ok ? await r.json() : {};
  docs = docs.concat(j.documents || []);
  page = j.nextPageToken || '';
} while (page && docs.length < 2000);

let filled = 0, skipped = 0, nomatch = 0, actorsNew = 0;
const ONLY = process.argv[2] || '';
for (const d of docs) {
  const id = d.name.split('/').pop();
  if (ONLY && id !== ONLY) continue;
  const sealed = d.fields?._c?.stringValue;
  if (!sealed) { skipped++; continue; }
  let t; try { t = sealDec(process.env.SEAL_KEY, id, sealed); } catch { skipped++; continue; }
  const tv = t.type === 'series';
  const need = empty(t.poster) || empty(t.story) || empty(t.cast) || empty(t.castIds) || empty(t.genre) || empty(t.country) || empty(t.language) || empty(t.year) || !['ar_movie', 'fo_movie', 'ar_series', 'fo_series'].includes(t.section);
  if (!need) { skipped++; continue; }
  const tid = Number(t.tmdb) || await find(t.name, t.year, tv);
  if (!tid) { nomatch++; console.log('no confident TMDb match for', id); continue; }
  const det = await T(`/${tv ? 'tv' : 'movie'}/${tid}`, { language: 'ar', append_to_response: 'credits' });
  if (!det.id) { nomatch++; continue; }
  const lc = det.original_language || '';
  const imgs = await T(`/${tv ? 'tv' : 'movie'}/${tid}/images`, { include_image_language: `ar,en,${lc || 'en'},null` });
  const pick = (langs) => { for (const lg of langs) { const c = (imgs.posters || []).filter((x) => x.iso_639_1 === lg).sort((a, b) => (b.vote_average || 0) - (a.vote_average || 0)); if (c[0]) return c[0].file_path; } return ''; };
  const poster = lc === 'ar' ? (pick(['ar', 'en']) || det.poster_path) : (pick([lc, 'en']) || det.poster_path);
  const orig = tv ? det.original_name : det.original_title, arn = tv ? det.name : det.title;
  const name = lc === 'ar' ? (arn || orig) : (latin(orig) ? orig : (await T(`/${tv ? 'tv' : 'movie'}/${tid}`, { language: 'en-US' }))[tv ? 'name' : 'title'] || orig || arn);
  let story = det.overview || ''; if (!story) story = (await T(`/${tv ? 'tv' : 'movie'}/${tid}`, { language: 'en-US' })).overview || '';
  const crew = ((det.credits || {}).cast || []).filter((c) => c.name && c.id).slice(0, 12);
  const codes = tv ? (det.origin_country || []) : (det.production_countries || []).map((c) => c.iso_3166_1);
  const yr = ((tv ? det.first_air_date : det.release_date) || '').slice(0, 4);
  const fill = {
    name: name, poster: poster ? 'https://image.tmdb.org/t/p/w500' + poster : '', story,
    year: yr, rating: Math.round((det.vote_average || 0) * 10) / 10,
    genre: (det.genres || []).map((g) => g.name).filter(Boolean).join('، '),
    country: codes.filter(Boolean).slice(0, 2).map(region).join('، '),
    language: LANGS[lc] || lc, cast: crew.map((c) => c.name), castIds: crew.map((c) => c.id),
    seasons: tv ? (det.number_of_seasons || 0) : 0, tmdb: det.id,
  };
  // fill only empties; the section is corrected when it is not one of the four valid values
  for (const [k, v] of Object.entries(fill)) if (empty(t[k]) && !empty(v)) t[k] = v;
  if (!['ar_movie', 'fo_movie', 'ar_series', 'fo_series'].includes(t.section)) t.section = (lc === 'ar' ? 'ar' : 'fo') + (tv ? '_series' : '_movie');
  if (t.qrOff === undefined) t.qrOff = false;
  if (t.dlOff === undefined) t.dlOff = false;
  delete t.published; // the plain `published` field is the only source
  const created = Number(d.fields?.createdAt?.integerValue || t.createdAt || Date.now());
  t.createdAt = created;
  for (const c of crew) {
    const ex = await fetch(`${base}/actors/${c.id}`, { headers: H });
    if (ex.status !== 404) continue;
    const pr = await T(`/person/${c.id}`, { language: 'ar' });
    if (!pr.id) continue;
    const bio = pr.biography || (await T(`/person/${c.id}`, { language: 'en-US' })).biography || '';
    const f = { name: sv(pr.name || ''), photo: sv(pr.profile_path ? 'https://image.tmdb.org/t/p/w185' + pr.profile_path : ''), bio: sv(bio.slice(0, 1500)), birth: sv(pr.birthday || ''), place: sv(pr.place_of_birth || ''), death: sv(pr.deathday || '') };
    const w = await fetch(`${base}/actors/${c.id}?currentDocument.exists=false`, { method: 'PATCH', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ fields: f }) });
    if (w.ok) actorsNew++;
  }
  await db.patchDoc(`titles/${id}`, { _c: sv(sealEnc(process.env.SEAL_KEY, id, t)), createdAt: iv(created) }, ['_c', 'createdAt']);
  filled++;
  console.log('filled', id, JSON.stringify(t.name));
}
console.log(`titles: ${docs.length}, filled: ${filled}, already complete/unsealed: ${skipped}, no confident match: ${nomatch}, new actor profiles: ${actorsNew}`);
