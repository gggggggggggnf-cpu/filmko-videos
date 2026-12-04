import { fsToken, sealDec } from './fs.mjs';
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const base = `https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents`;
const r = await (await fetch(`${base}/titles?pageSize=100`, { headers: { Authorization: `Bearer ${token}` } })).json();
for (const d of r.documents || []) {
  const id = d.name.split('/').pop(); if (d.fields?.published?.booleanValue !== true) continue;
  let t = {}; try { t = sealDec(process.env.SEAL_KEY, id, d.fields._c.stringValue); } catch {}
  console.log('T', id, JSON.stringify(t.name), t.type, t.section, t.year, 'sec=' + t.section);
}
