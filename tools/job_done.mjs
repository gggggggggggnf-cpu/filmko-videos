// tools/job_done.mjs <item_id> - after a terminal pjstatus write: roll item state up
// into pqueue and post the result line into the support chat (sealed).
// Env: FIREBASE_SA, SEAL_KEY.
import { fsToken, fsClient, sealEnc, sv, iv, strField } from './fs.mjs';

const itemId = process.argv[2];
if (!itemId) process.exit(0);

const { token, project } = await fsToken(process.env.FIREBASE_SA);
const fs = fsClient(token, project);

const st = await fs.getDoc(`pjstatus/${itemId}`).catch(() => null);
if (!st) process.exit(0);
const jobId = strField(st, 'jobId');
if (!jobId) process.exit(0);
const state = strField(st, 'state');
const stage = strField(st, 'stage');
const reasonAr = strField(st, 'reasonAr') || 'حصل خطأ غير متوقع';

const job = await fs.getDoc(`pqueue/${jobId}`).catch(() => null);
if (!job) process.exit(0);
const items = (job.fields?.items?.arrayValue?.values || []).map((v) => strField({ fields: v.mapValue.fields }, 'id'));

const newId = (p) => p + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
const docId = (d) => String(d.name || '').split('/').pop();
async function postChat(text) {
  const id = newId('m');
  await fs.createDoc('adminsupport/main/msgs', id, {
    from: sv('assistant'), at: iv(Date.now()),
    _c: sv(sealEnc(process.env.SEAL_KEY, id, { from: 'assistant', text, diag: false, att: [], confirm: '' })),
  }).catch(() => {});
}

if (state === 'failed') {
  // قرار المستخدم: حلقة فشلت بعد المحاولات تفضل معلقة هي بس مع السبب في سجل الوظيفة/التهيئة،
  // والباقي يكمل ويتنشر. ممنوع فشل صامت وممنوع تعطيل الوظيفة كلها بسبب حلقة واحدة.
  const logId = newId('l');
  await fs.createDoc(`pqueue/${jobId}/log`, logId, { item: sv(itemId), reason: sv(reasonAr), at: iv(Date.now()) }).catch(() => {});
  const pjs = await fs.listDocs('prepjobs', 100).catch(() => []);
  const pj = pjs.find((d) => strField(d, 'jobId') === jobId);
  if (pj) {
    const prev = strField(pj, 'log') || '';
    const line = `حلقة ${itemId}: ${reasonAr}`;
    await fs.patchDoc(`prepjobs/${docId(pj)}`, { log: sv((prev ? prev + ' | ' : '') + line) }, ['log']).catch(() => {});
  }
  const states = await Promise.all(items.map((i) => fs.getDoc(`pjstatus/${i}`).catch(() => null)));
  const okN = states.filter((x) => x && strField(x, 'stage') === 'done' && strField(x, 'state') === 'ok').length;
  const failedN = states.filter((x) => x && strField(x, 'state') === 'failed').length;
  const stillPending = states.filter((x) => x && strField(x, 'state') !== 'failed' && !(strField(x, 'stage') === 'done' && strField(x, 'state') === 'ok')).length;
  const next = stillPending ? 'running' : (okN ? 'done' : 'failed');
  await fs.patchDoc(`pqueue/${jobId}`, { state: sv(next), failedCount: iv(failedN) }, ['state', 'failedCount']).catch(() => {});
  await postChat(`حلقة واقفة: ${reasonAr} — باقي الحلقات مكملة (${okN} خلصوا، ${failedN} واقفين).`);
  console.log(`job ${jobId}: item ${itemId} failed (${reasonAr}); job state -> ${next}`);
  process.exit(0);
}
if (stage === 'done' && state === 'ok') {
  if (strField(job, 'type') === 'series' && strField(job, 'titleId')) await fs.patchDoc(`titles/${strField(job, 'titleId')}`, { published: { booleanValue: true } }, ['published']).catch(() => {});
  // all items done?
  const states = await Promise.all(items.map((i) => fs.getDoc(`pjstatus/${i}`).catch(() => null)));
  const allDone = states.every((s) => s && strField(s, 'stage') === 'done' && strField(s, 'state') === 'ok');
  if (allDone) {
    await fs.patchDoc(`pqueue/${jobId}`, { state: sv('done') }, ['state']).catch(() => {});
    // تنظيف: صفوف التهيئة وسجلاتها بتتمسح بعد ما الوظيفة تخلص — مش بتتحفظ كتاريخ
    try {
      const pjs = await fs.listDocs('prepjobs', 200).catch(() => []);
      const mine = pjs.filter((d) => strField(d, 'jobId') === jobId);
      for (const d of mine) await fs.deleteDoc(`prepjobs/${docId(d)}`).catch(() => {});
      if (mine.length) console.log(`cleaned ${mine.length} prepjob row(s) for job ${jobId}`);
    } catch (e) { console.log('prepjob cleanup skipped: ' + String(e && e.message || e).slice(0, 120)); }
    await postChat('تم ✅');
    console.log(`job ${jobId} done`);
  } else {
    console.log(`job ${jobId}: item ${itemId} done, others pending`);
  }
}
