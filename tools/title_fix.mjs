// tools/title_fix.mjs <id> '<json patch>'  - merge changes into the sealed part of titles/<id> (null deletes a key).
// Also makes sure the plain createdAt exists. Env: FIREBASE_SA, SEAL_KEY.
import { fsToken, fsClient, sealEnc, sealDec, sv, iv } from './fs.mjs';
const [id, patchJson] = process.argv.slice(2);
const patch = JSON.parse(patchJson || '{}');
const { token, project } = await fsToken(process.env.FIREBASE_SA);
const fs = fsClient(token, project);
const path = `titles/${id}`;
const cur = await fs.getDoc(path);
if (!cur) { console.log('missing', path); process.exit(1); }
const sealed = cur.fields?._c?.stringValue;
const plain = sealed ? sealDec(process.env.SEAL_KEY, id, sealed) : {};
for (const [k, v] of Object.entries(patch)) { if (v === null) delete plain[k]; else plain[k] = v; }
const created = Number(cur.fields?.createdAt?.integerValue || plain.createdAt || Date.now());
plain.createdAt = created;
await fs.patchDoc(path, { _c: sv(sealEnc(process.env.SEAL_KEY, id, plain)), createdAt: iv(created) }, ['_c', 'createdAt']);
console.log('fixed', path, Object.keys(plain).join(','));
