// tools/fs.mjs - Firestore REST + seal (AES-256-GCM) helpers for filmko pipelines.
// Node 20+ (global fetch, node:crypto). No dependencies.
import crypto from 'node:crypto';

const b64url = (buf) => Buffer.from(buf).toString('base64url');
const unb64url = (s) => Buffer.from(s, 'base64url');

// ---------- Firestore auth (service account JWT -> access token) ----------
export async function fsToken(saJson) {
  const sa = typeof saJson === 'string' ? JSON.parse(saJson) : saJson;
  const now = Math.floor(Date.now() / 1000);
  const hdr = b64url(JSON.stringify({ alg: 'RS256', typ: 'JWT' }));
  const pay = b64url(JSON.stringify({
    iss: sa.client_email,
    scope: 'https://www.googleapis.com/auth/datastore',
    aud: 'https://oauth2.googleapis.com/token',
    iat: now, exp: now + 3600,
  }));
  const sig = crypto.sign('sha256', Buffer.from(`${hdr}.${pay}`), sa.private_key);
  const res = await fetch('https://oauth2.googleapis.com/token', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: `grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer&assertion=${hdr}.${pay}.${b64url(sig)}`,
  });
  const j = await res.json();
  if (!j.access_token) throw new Error('firebase auth failed');
  return { token: j.access_token, project: sa.project_id };
}

export function fsClient(token, project) {
  const base = `https://firestore.googleapis.com/v1/projects/${project}/databases/(default)/documents`;
  const H = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' };
  return {
    async getDoc(path) {
      const r = await fetch(`${base}/${path}`, { headers: H });
      if (r.status === 404) return null;
      if (!r.ok) throw new Error(`fs get ${path}: ${r.status}`);
      return r.json();
    },
    async createDoc(collPath, docId, fields) {
      if (collPath === 'titles') { const { assertTitleComplete } = await import('./schema.mjs'); assertTitleComplete(fields, docId); }
      const r = await fetch(`${base}/${collPath}?documentId=${encodeURIComponent(docId)}`, {
        method: 'POST', headers: H, body: JSON.stringify({ fields }),
      });
      if (!r.ok) throw new Error(`fs create ${collPath}/${docId}: ${r.status} ${await r.text()}`);
      return r.json();
    },
    async patchDoc(path, fields, maskPaths) {
      const mask = (maskPaths || Object.keys(fields)).map((p) => `updateMask.fieldPaths=${encodeURIComponent(p)}`).join('&');
      const r = await fetch(`${base}/${path}?${mask}`, {
        method: 'PATCH', headers: H, body: JSON.stringify({ fields }),
      });
      if (!r.ok) throw new Error(`fs patch ${path}: ${r.status} ${await r.text()}`);
      return r.json();
    },
    async deleteDoc(path) {
      const r = await fetch(`${base}/${path}`, { method: 'DELETE', headers: H });
      if (r.status === 404) return true;
      if (!r.ok) throw new Error(`fs delete ${path}: ${r.status} ${await r.text()}`);
      return true;
    },
    async listDocs(collPath, pageSize = 100) {
      const r = await fetch(`${base}/${collPath}?pageSize=${pageSize}`, { headers: H });
      if (r.status === 404) return [];
      if (!r.ok) throw new Error(`fs list ${collPath}: ${r.status}`);
      const j = await r.json();
      return j.documents || [];
    },
  };
}

// Firestore value helpers
export const sv = (s) => ({ stringValue: String(s) });
export const iv = (n) => ({ integerValue: String(n) });
export const bv = (b) => ({ booleanValue: !!b });
export const tv = (d) => ({ timestampValue: new Date(d).toISOString() });
// A secret doc may hold plain fields (legacy) or one sealed "_c" blob. Readers accept both,
// so sealing a secret never breaks a running pipeline.
export function secretMap(docId, doc, keyB64) {
  const plain = {};
  for (const [k, v] of Object.entries(doc?.fields || {})) {
    if (k === '_c') continue;
    plain[k] = v.stringValue ?? v.integerValue ?? v.booleanValue ?? null;
  }
  const sealed = doc?.fields?._c?.stringValue;
  if (!sealed || !keyB64) return plain;
  try { return { ...plain, ...sealDec(keyB64, docId, sealed) }; } catch { return plain; }
}

export const strField = (doc, name) => doc?.fields?.[name]?.stringValue ?? null;
export const intField = (doc, name) => {
  const v = doc?.fields?.[name]?.integerValue;
  return v == null ? null : Number(v);
};

// ---------- seal: "1.1." + b64url_nopad(iv12 + ciphertext + tag16), AES-256-GCM ----------
// AAD = the msg doc id. key = base64 of the 32-byte AES key (SEAL_KEY).
export function sealEnc(keyB64, aad, plainObj) {
  const key = Buffer.from(keyB64, 'base64');
  const ivv = crypto.randomBytes(12);
  const c = crypto.createCipheriv('aes-256-gcm', key, ivv);
  c.setAAD(Buffer.from(aad, 'utf8'));
  const ct = Buffer.concat([c.update(JSON.stringify(plainObj), 'utf8'), c.final()]);
  const tag = c.getAuthTag();
  return '1.1.' + b64url(Buffer.concat([ivv, ct, tag]));
}

export function sealDec(keyB64, aad, sealed) {
  if (!sealed || !sealed.startsWith('1.1.')) throw new Error('not a 1.1 sealed value');
  const raw = unb64url(sealed.slice(4));
  const ivv = raw.subarray(0, 12);
  const tag = raw.subarray(raw.length - 16);
  const ct = raw.subarray(12, raw.length - 16);
  const d = crypto.createDecipheriv('aes-256-gcm', Buffer.from(keyB64, 'base64'), ivv);
  d.setAAD(Buffer.from(aad, 'utf8'));
  d.setAuthTag(tag);
  const pt = Buffer.concat([d.update(ct), d.final()]);
  return JSON.parse(pt.toString('utf8'));
}

// secrets/exttargets as the admin app writes it: sealed with AAD = "secrets/exttargets" (the full doc path)
// and the payload inside as {"_p": "<json string {v,rows}>"}. Older/other writers used AAD = "exttargets"
// and a plain {rows}. Accept every shape; returns the rows array and a short note on what matched.
export function extRows(doc, keyB64, note) {
  const sealed = doc?.fields?._c?.stringValue;
  const tried = [];
  if (sealed && keyB64) {
    for (const aad of ['secrets/exttargets', 'exttargets']) {
      try {
        const o = sealDec(keyB64, aad, sealed);
        let obj = o;
        if (typeof o?._p === 'string') obj = JSON.parse(o._p);
        if (Array.isArray(obj?.rows)) { if (note) note.push('aad=' + aad + (typeof o?._p === 'string' ? ' payload=_p' : ' payload=direct')); return obj.rows; }
        tried.push(aad + ':no rows key (' + Object.keys(o || {}).join(',') + ')');
      } catch (e) { tried.push(aad + ':' + String(e.message || e).slice(0, 40)); }
    }
  }
  if (note) note.push('no rows; ' + (sealed ? tried.join(' | ') : 'doc has no _c') + '; fields=' + Object.keys(doc?.fields || {}).join(','));
  const plain = secretMap('exttargets', doc, keyB64) || {};
  return Array.isArray(plain.rows) ? plain.rows : [];
}
