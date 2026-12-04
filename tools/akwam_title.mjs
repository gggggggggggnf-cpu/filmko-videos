// tools/akwam_title.mjs - create the app entry (sealed titles/<id> doc) for a work the guard picked.
// The app reads titles as sealed docs, so a work can only show up if this doc exists before publish.
// stdin: {"id","name","year","type","section","poster","story","rating","genre","country","language","cast","qn"}
// Env: FIREBASE_SA, SEAL_KEY
import { fsToken, fsClient, sealEnc, sv, iv, strField } from './fs.mjs';

const raw = await new Promise((res) => {
  let b = '';
  process.stdin.on('data', (d) => (b += d));
  process.stdin.on('end', () => res(b));
});
const w = JSON.parse(raw || '{}');
if (!w.id || !w.name) { console.error('id and name required'); process.exit(1); }

const { token, project } = await fsToken(process.env.FIREBASE_SA);
const fs = fsClient(token, project);
const path = `titles/${w.id}`;
const cur = await fs.getDoc(path).catch(() => null);
if (cur) { console.log('exists'); process.exit(0); }

const plain = {
  type: w.type === 'series' ? 'series' : 'movie',
  section: w.section || '',
  name: w.name,
  poster: w.poster || '',
  year: String(w.year || ''),
  story: w.story || '',
  rating: Number(w.rating || 0),
  genre: w.genre || '',
  country: w.country || '',
  language: w.language || '',
  cast: Array.isArray(w.cast) ? w.cast.slice(0, 12) : [],
  castIds: Array.isArray(w.castIds) ? w.castIds.slice(0, 12).map(Number) : [],
  quality: w.quality || '1080p',
  seasons: Number(w.seasons || 0),
  qrOff: false,
  dlOff: false,
  tmdb: Number(w.tmdb || 0),
  createdAt: Date.now(),
  src: 'akwam',
  qn: Number(w.qn || 0),
};
const sealed = sealEnc(process.env.SEAL_KEY, w.id, plain);
// createdAt and published must also be PLAIN fields: the app orders the list by plain createdAt and a sealed-only doc never shows up.
// `published` is deliberately not inside the sealed blob, so the plain value (flipped by publish) is the only one.
await fs.patchDoc(path, { _c: sv(sealed), createdAt: iv(plain.createdAt), published: { booleanValue: false } }, ['_c', 'createdAt', 'published']);
console.log('created', path);
