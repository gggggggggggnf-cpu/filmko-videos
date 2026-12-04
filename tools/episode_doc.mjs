// tools/episode_doc.mjs — مستند حلقة للتطبيق: titles/<tid>/episodes/s##e###
// التطبيق بيقرا الحلقات من الsubcollection دي (Repo.episodes) ويرتبها بـseason ثم number.
// الحقول اللي بيقراها: season, number, name, thumb, quality, createdAt, links(play<q>/dl<q>/main).
// المستند مختوم زي مستند العمل، و AAD = رقم المستند نفسه (s01e003) — ده اللي Seal.open في التطبيق بيفك بيه.
// اللينكات بتتكتب وقت النشر (publish_ext) على نفس المسار.
// stdin: {"titleId","season","number","name","thumb","quality","duration"}
import { fsToken, fsClient, sealEnc, sv, iv } from './fs.mjs';

const raw = await new Promise((res) => {
  let b = '';
  process.stdin.on('data', (d) => (b += d));
  process.stdin.on('end', () => res(b));
});
const w = JSON.parse(raw || '{}');
const tid = String(w.titleId || '').trim();
const season = Number(w.season || 0);
const number = Number(w.number || 0);
if (!/^[a-zA-Z0-9]+$/.test(tid) || season < 1 || number < 1) {
  console.error('titleId, season and number are required');
  process.exit(1);
}
const epId = `s${String(season).padStart(2, '0')}e${String(number).padStart(3, '0')}`;
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const fs = fsClient(token, project);
const path = `titles/${tid}/episodes/${epId}`;
const cur = await fs.getDoc(path).catch(() => null);
if (cur) { console.log('exists ' + epId); process.exit(0); }

const plain = {
  season, number,
  name: String(w.name || ''),   // التطبيق بيكتب "الحلقة N" لوحده؛ الاسم فاضي = من غير تكرار
  thumb: String(w.thumb || ''),
  quality: String(w.quality || '1080p'),
  createdAt: Date.now(),
  duration: Number(w.duration || 0),
};
const sealed = sealEnc(process.env.SEAL_KEY, epId, plain);
await fs.patchDoc(path, { _c: sv(sealed), createdAt: iv(plain.createdAt) }, ['_c', 'createdAt']);
console.log('created ' + path);
