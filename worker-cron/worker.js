// Filmko cron worker. No secrets in this file. Secrets (set on the Worker, encrypted by Cloudflare):
//   GH_TOKEN (workflow dispatch + read), FIREBASE_SA (service account JSON, datastore read only),
//   SEAL_KEY (opens the app's sealed secrets docs), TG_BOTS / TG_TOKEN (fallback bot list),

// ---- /resolve?ref=tg://|kd://|mf://... : server-side ref resolution (tokens live only as Worker secrets) ----
async function sha1hex(s) {
  const b = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(s));
  return [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
}
function b64url(b) { return btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); }
function b64urlDec(s) { s = s.replace(/-/g, "+").replace(/_/g, "/"); while (s.length % 4) s += "="; return Uint8Array.from(atob(s), c => c.charCodeAt(0)); }
// ---- app-user check: verify a Firebase ID token against Google's public JWKS ----
// The key set is cached in memory per isolate with a TTL. Authentication never reads KV: a stale,
// missing or malformed KV value must not be able to turn into a permanent 401. If the verifier
// itself is unavailable we throw, and the caller answers 502 with a reason. 401 means one thing only:
// this token is not a valid, unexpired app user token.
const JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com";
const JWKS_TTL = 10 * 60 * 1000;
let JWKS = { at: 0, keys: [] };
async function jwks(force) {
  const now = Date.now();
  if (!force && JWKS.keys.length && now - JWKS.at < JWKS_TTL) return JWKS.keys;
  const r = await fetch(JWKS_URL, { cf: { cacheTtl: 600, cacheEverything: true } });
  if (!r.ok) throw new Error("jwks HTTP " + r.status);
  const j = await r.json().catch(() => null);
  if (!j || !Array.isArray(j.keys) || j.keys.length === 0) throw new Error("jwks empty");
  JWKS = { at: now, keys: j.keys };
  return JWKS.keys;
}
async function verifySig(keys, h, p, sig) {
  let head;
  try { head = JSON.parse(new TextDecoder().decode(b64urlDec(h))); } catch { return "bad"; }
  const jwk = keys.find(k => k.kid === head.kid);
  if (!jwk) return "nokid";
  const key = await crypto.subtle.importKey("jwk", { kty: jwk.kty, n: jwk.n, e: jwk.e, alg: "RS256", ext: true }, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, b64urlDec(sig), new TextEncoder().encode(h + "." + p));
  return ok ? "ok" : "bad";
}
// "ok" | "bad". Throws only when the verifier itself cannot run.
async function checkUser(t) {
  const [h, p, sig] = (t || "").split(".");
  if (!h || !p || !sig) return "bad";
  let v = await verifySig(await jwks(false), h, p, sig);
  if (v === "nokid") v = await verifySig(await jwks(true), h, p, sig); // key rotation: refetch once
  if (v !== "ok") return "bad";
  let c;
  try { c = JSON.parse(new TextDecoder().decode(b64urlDec(p))); } catch { return "bad"; }
  const now = Math.floor(Date.now() / 1000);
  // devices may be on the primary project or, after a pointer switch, on the alternate: both are ours
  const PROJ = ["filmko-main", "filmko-alt"];
  if (!PROJ.includes(c.aud) || c.iss !== "https://securetoken.google.com/" + c.aud || !(c.exp > now)) return "bad";
  return "ok";
}
function deny(reason, status) {
  return new Response(JSON.stringify({ error: reason }), { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });
}

// A multi-part Telegram ref is tg://<chat>/m:<manifest file id>. The manifest is a small JSON document
// uploaded after the parts; it lists each part's file id, size and sha256.
// Serving: the app must never see a Telegram URL (it carries the bot token) and must never need the file
// to fit in one message. /s presents the whole file - one document or many parts - as a single byte range.
//
// Several bots and channels are a configuration, not code. The list is read from the app's own sealed
// docs, so a bot the user adds is live here within a minute - no deploy, no secret edit:
//   secrets/jobsecrets  {TG_BOT_TOKEN, TG_CHAT_ID, TG_ON}      - the System tab's Telegram channel
//   secrets/exttargets  {rows:[{provider,name,cred,base,on}]}  - external targets, telegram rows
// The Worker's own TG_BOTS / TG_TOKEN secrets stay first-class as a fallback: a Firestore outage can
// never take playback down. Every bot is a separate 20-messages-a-minute bucket and its own file ids.
function envBots(env) {
  let list = [];
  if (env.TG_BOTS) {
    try {
      const a = JSON.parse(env.TG_BOTS);
      if (Array.isArray(a)) list = a.map((x, i) => ({ name: String((x && x.name) || ("b" + i)), token: String((x && x.token) || ""), chat: String((x && x.chat) || "") })).filter((x) => x.token);
    } catch (e) { list = []; }
  }
  if (env.TG_TOKEN && !list.some((x) => x.token === env.TG_TOKEN)) list.push({ name: "b0", token: env.TG_TOKEN, chat: String(env.TG_CHAT || "") });
  return list;
}

// ---- Firestore: service account -> access token, then plain REST reads ----
const SA = { at: 0, tok: "", project: "" };
async function gcpToken(env) {
  const now = Math.floor(Date.now() / 1000);
  if (SA.tok && now - SA.at < 3000) return SA;
  if (!env.FIREBASE_SA) throw new Error("no FIREBASE_SA");
  const sa = JSON.parse(env.FIREBASE_SA);
  const hdr = b64url(new TextEncoder().encode(JSON.stringify({ alg: "RS256", typ: "JWT" })));
  const pay = b64url(new TextEncoder().encode(JSON.stringify({ iss: sa.client_email, scope: "https://www.googleapis.com/auth/datastore", aud: "https://oauth2.googleapis.com/token", iat: now, exp: now + 3600 })));
  const pem = String(sa.private_key || "").replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
  const key = await crypto.subtle.importKey("pkcs8", Uint8Array.from(atob(pem), (c) => c.charCodeAt(0)), { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(hdr + "." + pay));
  const r = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST", headers: { "content-type": "application/x-www-form-urlencoded" },
    body: "grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer&assertion=" + hdr + "." + pay + "." + b64url(sig),
  });
  const j = await r.json().catch(() => null);
  if (!j || !j.access_token) throw new Error("gcp token HTTP " + r.status);
  SA.tok = j.access_token; SA.at = now; SA.project = sa.project_id;
  return SA;
}
async function fsDoc(env, path) {
  const t = await gcpToken(env);
  const r = await fetch("https://firestore.googleapis.com/v1/projects/" + t.project + "/databases/(default)/documents/" + path, { headers: { authorization: "Bearer " + t.tok } });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error("fs " + path + " HTTP " + r.status);
  return r.json();
}
// "1.<kid>.<b64url(iv12 + ciphertext + tag16)>", AES-256-GCM, AAD = the doc path - the app's Seal format.
async function sealDec(keyB64, aad, sealed) {
  const raw = b64urlDec(sealed.split(".").slice(2).join("."));
  if (raw.length < 29) throw new Error("sealed too short");
  const iv = raw.subarray(0, 12), tag = raw.subarray(raw.length - 16), ct = raw.subarray(12, raw.length - 16);
  const body = new Uint8Array(ct.length + tag.length);
  body.set(ct, 0); body.set(tag, ct.length);
  const k = await crypto.subtle.importKey("raw", b64urlDec(keyB64), "AES-GCM", false, ["decrypt"]);
  const pt = await crypto.subtle.decrypt({ name: "AES-GCM", iv: iv, additionalData: new TextEncoder().encode(aad), tagLength: 128 }, k, body);
  return JSON.parse(new TextDecoder().decode(pt));
}
function plainFields(doc) {
  const o = {};
  for (const [k, v] of Object.entries((doc && doc.fields) || {})) {
    if (k === "_c") continue;
    o[k] = v.stringValue !== undefined ? v.stringValue : v.integerValue !== undefined ? v.integerValue : v.booleanValue !== undefined ? v.booleanValue : "";
  }
  return o;
}
// the app seals with AAD = "secrets/<doc>"; older writers used the bare doc name. Accept both, like tools/fs.mjs.
async function sealedObj(env, doc, name) {
  const plain = plainFields(doc);
  const sealed = doc && doc.fields && doc.fields._c && doc.fields._c.stringValue;
  if (!sealed || !env.SEAL_KEY) return plain;
  for (const aad of ["secrets/" + name, name]) {
    try { return Object.assign({}, plain, await sealDec(env.SEAL_KEY, aad, sealed)); } catch (e) {}
  }
  return plain;
}
const shortErr = (e) => String((e && e.message) || e).slice(0, 120);

// Every Telegram bot the app knows about. Never throws: a Firestore problem just leaves this list empty.
async function appBots(env) {
  const out = [];
  const notes = [];
  if (!env.FIREBASE_SA) return { list: out, err: "no_firestore_creds" };
  try {
    const js = await sealedObj(env, await fsDoc(env, "secrets/jobsecrets"), "jobsecrets");
    if (String(js.TG_ON !== undefined && js.TG_ON !== null ? js.TG_ON : "1") !== "0") {
      const chat = String(js.TG_CHAT_ID || "").trim();
      for (const t of String(js.TG_BOT_TOKEN || "").split(",").map((s) => s.trim()).filter(Boolean)) out.push({ name: "app", token: t, chat: chat });
    }
  } catch (e) { notes.push("jobsecrets: " + shortErr(e)); }
  try {
    const ext = await sealedObj(env, await fsDoc(env, "secrets/exttargets"), "exttargets");
    let rows = ext.rows;
    if (typeof ext._p === "string") { try { rows = JSON.parse(ext._p).rows; } catch (e) {} }
    for (const r of Array.isArray(rows) ? rows : []) {
      if (String(r.provider || "").toLowerCase() !== "telegram") continue;
      if (!(r.on === true || r.on === "true")) continue;
      const chat = String(r.base || "").trim();
      if (!chat) continue;
      const nm = String(r.name || "tg").replace(/[^A-Za-z0-9_-]+/g, "_") || "tg";
      for (const t of String(r.cred || "").split(",").map((s) => s.trim()).filter(Boolean)) out.push({ name: nm, token: t, chat: chat });
    }
  } catch (e) { notes.push("exttargets: " + shortErr(e)); }
  return { list: out, err: notes.join("; ") };
}

const ABOTS = { at: 0, list: [], err: "", ready: false };
const ABOTS_TTL = 60000; // one Firestore read a minute per isolate is plenty for a config list
async function refreshAppBots(env) {
  ABOTS.at = Date.now();
  try {
    const r = await appBots(env);
    ABOTS.list = r.list;
    ABOTS.err = r.err || "";
    if (!r.err) {
      const j = JSON.stringify(r.list);
      if (env.STATE && (await env.STATE.get("tg_app_bots")) !== j) await env.STATE.put("tg_app_bots", j); // write only on change
    }
  } catch (e) {
    ABOTS.err = shortErr(e);
    if (!ABOTS.ready && env.STATE) { try { const j = await env.STATE.get("tg_app_bots"); if (j) ABOTS.list = JSON.parse(j); } catch (_) {} }
  }
  ABOTS.ready = true;
}

// The whole list: the app's bots (the ones the user adds) then the Worker's own secrets, deduped by token.
let CTX = null;
let CURENV = null;
// Bot list: a cold isolate reads the last good list from KV (fast) instead of waiting on Firestore; the
// Firestore refresh then runs in the background (stale-while-revalidate), so a stream never waits on it.
async function tgBots(env) {
  if (!ABOTS.ready && env.STATE) {
    try { const j = await env.STATE.get("tg_app_bots"); if (j) { ABOTS.list = JSON.parse(j); ABOTS.ready = true; ABOTS.at = 0; } } catch (_) {}
  }
  if (Date.now() - ABOTS.at > ABOTS_TTL) {
    const p = refreshAppBots(env);
    if (ABOTS.ready && CTX) CTX.waitUntil(p); else await p;
  }
  const seen = new Set();
  const out = [];
  for (const b of ABOTS.list.concat(envBots(env))) {
    if (!b.token || seen.has(b.token)) continue;
    seen.add(b.token);
    out.push(b);
  }
  return out;
}
async function tgBot(env, i) {
  const l = await tgBots(env);
  if (!l.length) return null;
  const k = Number.isFinite(i) ? Math.min(Math.max(0, i | 0), l.length - 1) : 0;
  return l[k];
}

const TGCACHE = new Map(); // file id -> { at, url }: a Telegram file url is good for at least an hour,
                           // so resolving it again on every byte request only adds a round trip
const TGMAN = new Map();   // ref -> { at, man }: the parsed manifest, so a seek does not refetch it
const TGURL_TTL = 1800000; // 30 min, comfortably inside a file url's lifetime
// Cache API copy shared by every isolate in the data centre (memory alone is per isolate, so a new isolate paid full price)
async function cget(key) {
  try { const r = await caches.default.match(new Request("https://filmko.cache/" + encodeURIComponent(key))); return r ? await r.text() : null; } catch (_) { return null; }
}
async function cput(key, text) {
  try { await caches.default.put(new Request("https://filmko.cache/" + encodeURIComponent(key)), new Response(text, { headers: { "cache-control": "max-age=1500" } })); } catch (_) {}
}

async function tgUrl(env, fid, botIdx) {
  const k = (botIdx | 0) + ":" + fid;
  const hit = TGCACHE.get(k);
  if (hit && Date.now() - hit.at < TGURL_TTL) return hit.url;
  const c = await cget("u|" + k);
  if (c) { TGCACHE.set(k, { at: Date.now(), url: c }); return c; }
  const url = await resolveRef(env, "tg://" + fid, botIdx);
  if (url) { TGCACHE.set(k, { at: Date.now(), url }); if (CTX) CTX.waitUntil(cput("u|" + k, url)); else await cput("u|" + k, url); }
  return url;
}

// Resolving a file id costs one round trip to Telegram, and a long video has hundreds of parts. The
// stream resolves only the part it is about to send (plus the next one as a prefetch), so the first
// byte never waits for the whole manifest to be resolved.
async function tgFile(env, ref) {
  const tail = ref.split("/").pop() || "";
  if (tail.startsWith("m:")) {
    const man = await tgManifest(env, ref);
    if (!man) return null;
    return man.parts.map((p) => ({ i: p.i, fid: p.file_id, bot: p.bot || 0, size: p.size }));
  }
  const url = await resolveRef(env, ref);
  if (!url) return null;
  const r = await fetch(url, { headers: { Range: "bytes=0-0" } });
  if (!r.ok) return null;
  const cr = r.headers.get("content-range") || "";
  const total = Number((cr.split("/")[1] || "0"));
  return total > 0 ? [{ i: 0, url, size: total }] : null;
}


const HEADLEN = 1048576;
async function headGet(env, ref) {
  if (!env.STATE) return null;
  try {
    const r = await env.STATE.getWithMetadata("h|" + ref, { type: "arrayBuffer" });
    if (!r || !r.value || !r.metadata || !r.metadata.total) return null;
    return { bytes: new Uint8Array(r.value), total: r.metadata.total };
  } catch (_) { return null; }
}
// store the first 1 MB of a file in KV (one write per file, only when missing), so the first request needs no Telegram call
async function headFill(env, ref, partsPromise) {
  if (!env.STATE) return;
  const ex = await env.STATE.getWithMetadata("h|" + ref, { type: "stream" }).catch(() => null);
  if (ex && ex.value) { try { await ex.value.cancel(); } catch (_) {} return; }
  const parts = await partsPromise;
  if (!parts || !parts.length) return;
  const total = parts.reduce((a, p) => a + p.size, 0);
  const n = Math.min(HEADLEN, total);
  const rd = sliceStream(env, parts, 0, n - 1).getReader();
  const buf = new Uint8Array(n); let off = 0;
  for (;;) { const r = await rd.read(); if (r.done) break; buf.set(r.value.subarray(0, n - off), off); off += Math.min(r.value.length, n - off); if (off >= n) break; }
  if (off === n) await env.STATE.put("h|" + ref, buf, { metadata: { total } });
}

async function tgManifest(env, ref) {
  const hit = TGMAN.get(ref);
  if (hit && Date.now() - hit.at < TGURL_TTL) return hit.man;
  const c = await cget("m|" + ref);
  if (c) { try { const man = JSON.parse(c); TGMAN.set(ref, { at: Date.now(), man }); return man; } catch (_) {} }
  const man = await partsOf(env, ref, false);
  if (man) { TGMAN.set(ref, { at: Date.now(), man }); if (CTX) CTX.waitUntil(cput("m|" + ref, JSON.stringify(man))); }
  return man;
}


// A failed or short read from Telegram is retried (up to 3 tries, 0.3s/0.8s apart) and the file url is resolved again
// on the retry, so a hiccup mid-stream never reaches the player as an error.
async function getBytes(part, url, range, i) {
  let u = url, err = "";
  for (let a = 0; a < 3; a++) {
    try {
      const r = await fetch(u, range ? { headers: { Range: range } } : undefined);
      if (r.ok) return new Uint8Array(await r.arrayBuffer());
      err = "HTTP " + r.status;
    } catch (e) { err = String((e && e.message) || e); }
    await new Promise((res) => setTimeout(res, a ? 800 : 300));
    if (part && part.fid) {
      for (const k of [...TGCACHE.keys()]) if (k.endsWith(":" + part.fid)) TGCACHE.delete(k);
      try { const nu = await tgUrl(CURENV, part.fid, part.bot); if (nu) u = nu; } catch (_) {}
    }
  }
  throw new Error("part " + i + " " + err);
}

// Streaming a file that is spread over several Telegram documents must feel like one file: the first
// bytes go out immediately, the next part is already downloading before the playhead reaches the end of
// the current one, and the part boundary is never visible to the client.
function sliceStream(env, parts, start, end) {
  let idx = 0, skip = start;
  while (idx < parts.length - 1 && skip >= parts[idx].size) { skip -= parts[idx].size; idx++; }
  // A single connection used to read one 4MB chunk at a time, so its speed was capped by Telegram's
  // per-request latency (about 10MB/s here) no matter how fast the client was. Chunks are now fetched
  // PAR ahead in parallel and handed out in order: one connection gets the speed of several, and the
  // first chunk is still small so playback starts just as fast.
  const CH = 4194304, FIRST = 1048576, PAR = 4;
  const urls = new Map();
  const urlOf = async (i) => {
    if (!urls.has(i)) urls.set(i, parts[i].url || tgUrl(env, parts[i].fid, parts[i].bot));
    return urls.get(i);
  };
  let planIdx = idx, planPos = skip, budget = end - start + 1, firstChunk = true;
  const q = [];
  const plan = () => {
    if (budget <= 0) return null;
    while (planIdx < parts.length && planPos >= parts[planIdx].size) { planIdx++; planPos = 0; }
    if (planIdx >= parts.length) return null;
    const p = parts[planIdx], i = planIdx, from = planPos;
    const want = Math.min(budget, p.size - from, firstChunk ? FIRST : CH);
    planPos += want; budget -= want; firstChunk = false;
    const job = (async () => getBytes(p, await urlOf(i), `bytes=${from}-${from + want - 1}`, i))();
    job.catch(() => {});
    return job;
  };
  const fill = () => { while (q.length < PAR) { const j = plan(); if (!j) break; q.push(j); } };
  return new ReadableStream({
    async pull(ctrl) {
      try {
        fill();
        if (!q.length) { ctrl.close(); return; }
        const bytes = await q.shift();
        fill();
        if (!bytes || !bytes.length) { ctrl.close(); return; }
        ctrl.enqueue(bytes);
      } catch (e) { ctrl.error(e); }
    },
    cancel() { q.length = 0; },
  });
}

// withUrls: /parts hands the client a URL per part so it can fetch them itself. The stream does not
// need them up front, so it asks for the manifest only.
async function partsOf(env, ref, withUrls, origin, tok) {
  const tail = ref.split("/").pop() || "";
  if (!tail.startsWith("m:")) return null;
  const chat = (ref.split("/")[2] || "");
  const manUrl = await tgUrl(env, tail.slice(2), 0);
  if (!manUrl) throw new Error("manifest not resolvable");
  const r = await fetch(manUrl);
  if (!r.ok) throw new Error("manifest HTTP " + r.status);
  const man = await r.json().catch(() => null);
  if (!man || !Array.isArray(man.parts) || man.parts.length === 0) throw new Error("manifest malformed");
  const parts = [];
  for (const p of man.parts) {
    const o = { i: p.i, file_id: p.file_id, bot: p.bot || 0, size: p.size, sha256: p.sha256 };
    if (withUrls) {
      // Hand back a URL on this worker that resolves lazily, one getFile per part when the player asks
      // for that part. Resolving every part here costs one subrequest each and a big file (76+ parts)
      // blows the per-invocation subrequest limit, which takes playback down for every large video.
      if (origin && tok) {
        o.url = origin + "/s?ref=" + encodeURIComponent("tg://" + chat + "/" + p.file_id) +
          "&t=" + encodeURIComponent(tok);
      } else {
        const u = await tgUrl(env, p.file_id, p.bot || 0);
        if (!u) throw new Error("part " + p.i + " not resolvable");
        o.url = u;
      }
    }
    parts.push(o);
  }
  return { v: man.v || 1, name: man.name || "", size: man.size || 0, part: man.part || 0, sha256: man.sha256 || "", parts };
}

async function resolveRef(env, ref, botIdx) {
  if (ref.startsWith("tg://")) {
    // a file id is only readable by the bot that uploaded it: try the indexed bot first, then every other
    // configured bot (TG_BOTS entries and the legacy TG_TOKEN), so a re-ordered list never breaks reads
    const fid = ref.split("/").pop();
    const list = (await tgBots(env)).map((b) => b.token);
    if (!list.length) return null;
    const k = Number.isFinite(botIdx) ? Math.min(Math.max(0, botIdx | 0), list.length - 1) : 0;
    const order = [list[k], ...list.filter((_, i) => i !== k)];
    for (const tk of order) {
      try {
        const j = await (await fetch(`https://api.telegram.org/bot${tk}/getFile?file_id=${encodeURIComponent(fid)}`)).json();
        if (j.ok) return `https://api.telegram.org/file/bot${tk}/${j.result.file_path}`;
      } catch (e) {}
    }
    return null;
  }
  if (ref.startsWith("kd://")) {
    const [, drive, fid] = ref.match(/^kd:\/\/(\d+)\/(\d+)$/) || [];
    if (!drive) return null;
    const r = await fetch(`https://api.infomaniak.com/2/drive/${drive}/files/${fid}/download`, { headers: { Authorization: "Bearer " + env.KD_TOKEN }, redirect: "manual" });
    return r.headers.get("location") || null;
  }
  if (ref.startsWith("mf://")) {
    const em = env.MF_EMAIL, aid = env.MF_APPID, key = env.MF_KEY, pw = env.MF_PW;
    const sig = await sha1hex(em + pw + aid + key);
    const qs = new URLSearchParams({ email: em, password: pw, application_id: aid, signature: sig, token_version: "1", response_format: "json" });
    const j1 = await (await fetch("https://www.mediafire.com/api/1.5/user/get_session_token.php?" + qs)).json();
    const st = j1.response && j1.response.session_token; if (!st) return null;
    const j2 = await (await fetch(`https://www.mediafire.com/api/1.5/file/get_links.php?link_type=direct_download&session_token=${st}&quick_key=${ref.slice(5)}&response_format=json`)).json();
    return j2.response && j2.response.links && j2.response.links[0] && j2.response.links[0].direct_download || null;
  }
  return null;
}

// Crons: "* * * * *" health + failover status, "*/5 * * * *" backup trigger on publish events only.
// Crons: "* * * * *" health + failover status, "*/5 * * * *" backup trigger on publish events only.
const HOSTS = ["https://filmko-main.web.app/", "https://filmko-alt.web.app/"];

// stable download URL: /app.apk resolves to whichever mirror answers, so the published link never
// has to change when a host does. The app and the QR page both use this one URL.
const APK_MIRRORS = [
  "https://huggingface.co/datasets/maser0000000/filmko-storage/resolve/main/filmko.apk",
  "https://github.com/mostafaahmed-gif/filmko-mirror/releases/download/app-latest/filmko.apk",
];
async function pickApk(env) {
  // The mirror that answered last is remembered for 5 minutes: /app.apk is hit by every new install,
  // and a HEAD to GitHub on each one added a third of a second to a plain redirect.
  try {
    if (env && env.STATE) {
      const c = await env.STATE.get("apk_pick");
      if (c) { const j = JSON.parse(c); if (Date.now() - j.at < 300000 && APK_MIRRORS.includes(j.url)) return j.url; }
    }
  } catch (e) {}
  for (const m of APK_MIRRORS) {
    try {
      const r = await fetch(m, { method: "HEAD", redirect: "follow" });
      if (r.ok) { try { if (env && env.STATE) await env.STATE.put("apk_pick", JSON.stringify({ at: Date.now(), url: m })); } catch (e) {} return m; }
    } catch {}
  }
  return APK_MIRRORS[0];
}
// The publish signal lives where publish_ext actually runs. The backup itself lives in its own repo,
// because the pipeline repo has no backup workflow: pointing the trigger at the pipeline was a silent
// no-op for every publish. BACKUP_REPO overrides the backup target without a code change.
const REPO = "aaaaaaaaaaaaaana-tech/filmko-jobs";
const BACKUP_REPO_DEFAULT = "aaaaaaaaaaaaaana-tech/filmko-backup-4";
const backupRepo = (env) => String(env.BACKUP_REPO || BACKUP_REPO_DEFAULT);

async function up(u) {
  try { const r = await fetch(u, { method: "GET", headers: { Range: "bytes=0-0" } }); return r.status >= 200 && r.status < 400; } catch { return false; }
}

async function health(env) {
  const res = await Promise.all(HOSTS.map(up));
  return { at: Date.now(), main: res[0], alt: res[1] };
}

// publish/video-add event: a successful publish run on the pipeline repo newer than the last backup mark.
// Returns the run time to back up, or null. Every failure is recorded, never swallowed.
async function setBackupState(env, o) {
  try { await env.STATE.put("backup_state", JSON.stringify(o)); } catch (e) {}
}
async function needBackup(env) {
  const h = { Authorization: "Bearer " + env.GH_TOKEN, "User-Agent": "filmko-cron", Accept: "application/vnd.github+json" };
  const r = await fetch(`https://api.github.com/repos/${REPO}/actions/runs?status=success&per_page=10`, { headers: h });
  if (!r.ok) { await setBackupState(env, { at: Date.now(), ok: false, stage: "runs", err: "HTTP " + r.status, repo: REPO }); return null; }
  const runs = (await r.json()).workflow_runs || [];
  const pub = runs.find(x => /publish/i.test(x.name || ""));
  if (!pub) return null;
  const last = Number(await env.STATE.get("last_pub") || 0);
  const t = Date.parse(pub.updated_at);
  if (!(t > last)) return null;
  return t;
}

async function triggerBackup(env, t) {
  const repo = backupRepo(env);
  const h = { Authorization: "Bearer " + env.GH_TOKEN, "User-Agent": "filmko-cron", Accept: "application/vnd.github+json" };
  const wf = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/backup.yml`, { headers: h });
  if (!wf.ok) {
    // visible, not silent: /status shows it and the same publish is retried on the next tick
    await setBackupState(env, { at: Date.now(), ok: false, stage: "workflow", err: "backup.yml HTTP " + wf.status, repo, pub: t });
    return;
  }
  const d = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/backup.yml/dispatches`, {
    method: "POST", headers: h, body: JSON.stringify({ ref: "main", inputs: { force: "false" } }),
  });
  const ok = d.status === 204 || d.status === 201;
  const body = ok ? "" : String(await d.text()).slice(0, 200);
  await setBackupState(env, { at: Date.now(), ok, stage: "dispatch", status: d.status, err: body, repo, pub: t });
  if (ok) await env.STATE.put("last_pub", String(t)); // only advance when the backup really started
}


// آخر نسخة احتياطية: عمرها بالساعات + علامة تعطل، من status.json في مستودع النسخ نفسه.
// لو النسخ وقفت (سر ناقص، حساب مقفول، جدولة متوقفة) بيبان في /status بدل ما يفضل صامت.
async function backupFresh(env) {
  const repo = backupRepo(env);
  const c = await env.STATE.get("backup_fresh2");
  if (c) { try { const j = JSON.parse(c); if (Date.now() - j.at < (j.ok ? 600000 : 60000)) return j; } catch (e) {} }
  const h = { Authorization: "Bearer " + env.GH_TOKEN, "User-Agent": "filmko-cron", Accept: "application/vnd.github+json" };
  const o = { at: Date.now(), repo, ok: false };
  try {
    const r = await fetch(`https://api.github.com/repos/${repo}/contents/backups/status.json`, { headers: h });
    if (!r.ok) { o.err = "status.json HTTP " + r.status; }
    else {
      const j = await r.json();
      const s = JSON.parse(new TextDecoder().decode(b64urlDec(String(j.content || "").replace(/\n/g, ""))));
      const t = Number(s.at || s.lastUpload || 0);
      o.name = s.name || "";
      o.dest = Object.keys(s.dest || {});
      if (t) { o.last = t; o.age_h = Math.round((Date.now() - t) / 36000) / 100; }
      o.ok = !!s.ok && !!t && (Date.now() - t) < 26 * 3600000;
      if (s.err) o.err = String(s.err).slice(0, 200);
      if (o.ok === false && !o.err) o.err = t ? "قديمة أكتر من 26 ساعة" : "مفيش وقت في status.json";
    }
  } catch (e) { o.err = String((e && e.message) || e).slice(0, 200); }
  try { await env.STATE.put("backup_fresh2", JSON.stringify(o)); } catch (e) {}
  return o;
}

export default {
  async scheduled(ev, env) {
    if (ev.cron === "* * * * *") {
      const s = await health(env);
      const prev = await env.STATE.get("health");
      const j = JSON.stringify({ main: s.main, alt: s.alt });
      if (prev !== j) await env.STATE.put("health", JSON.stringify({ ...s })); // write only on change
    } else {
      const t = await needBackup(env);
      if (t) await triggerBackup(env, t);
    }
  },
  async fetch(req, env, ctx) {
    CTX = ctx; CURENV = env;
    const u = new URL(req.url);
    if (u.pathname === "/app.apk") return Response.redirect(await pickApk(env), 302);
    if (u.pathname === "/status") {
      const h = (await env.STATE.get("health")) || "{}";
      const t5 = (await env.STATE.get("tick5")) || "0";
      const o = JSON.parse(h);
      o.tick5 = Number(t5);
      const bl = await tgBots(env);
      o.tg = { bots: bl.length, names: bl.map((x) => x.name), chats: bl.map((x) => x.chat), app: ABOTS.list.length, src: ABOTS.err ? "env_only" : "app+env" };
      if (ABOTS.err) o.tg.err = ABOTS.err;
      o.backup = JSON.parse((await env.STATE.get("backup_state")) || "{}");
      o.last_pub = Number((await env.STATE.get("last_pub")) || 0);
      o.backup_repo = backupRepo(env);
      o.backup_check = await backupFresh(env);
      return new Response(JSON.stringify(o), { headers: { "content-type": "application/json" } });
    }
    if (u.pathname === "/whoami") { // diagnostic: reports only what is wrong with the caller's own token
      const t = u.searchParams.get("t") || "";
      const [h, p, sig] = t.split(".");
      if (!h || !p || !sig) return deny("malformed", 400);
      try {
        const keys = await jwks(false);
        const v = await verifySig(keys, h, p, sig);
        let c = null;
        try { c = JSON.parse(new TextDecoder().decode(b64urlDec(p))); } catch (e) { c = null; }
        let hk = null;
        try { hk = JSON.parse(new TextDecoder().decode(b64urlDec(h))).kid || null; } catch (e) {}
        return new Response(JSON.stringify({ verdict: v, keys: keys.length, kids: keys.map(k => k.kid), head_kid: hk,
          aud: c && c.aud, iss: c && c.iss, exp_ok: c ? c.exp > Math.floor(Date.now() / 1000) : null }),
          { headers: { "content-type": "application/json", "cache-control": "no-store" } });
      } catch (e) { return deny("verifier_unavailable: " + String((e && e.message) || e), 502); }
    }
    if (u.pathname === "/parts") { // multi-part Telegram refs: the app assembles them into one stream
      const ref = u.searchParams.get("ref") || "";
      if (!ref.startsWith("tg://")) return new Response("bad ref", { status: 400 });
      let who;
      try { who = await checkUser(u.searchParams.get("t")); }
      catch (e) { return deny("verifier_unavailable: " + String((e && e.message) || e), 502); }
      if (who !== "ok") return new Response("unauthorized", { status: 401 });
      try {
        const out = await partsOf(env, ref, true, u.origin, u.searchParams.get("t") || "");
        if (!out) return deny("not_a_parts_ref", 409);
        return new Response(JSON.stringify(out), { headers: { "content-type": "application/json", "cache-control": "no-store" } });
      } catch (e) { return deny("parts_failed: " + String((e && e.message) || e), 502); }
    }
    if (u.pathname === "/s") { // stream a Telegram file or part-set as one byte range; the token stays here
      const ref = u.searchParams.get("ref") || "";
      if (!ref.startsWith("tg://")) return new Response("bad ref", { status: 400 });
      let who;
      const T0 = Date.now();
      let partsP = null;
      const getParts = () => partsP || (partsP = tgFile(env, ref));
      const headP = headGet(env, ref);       // KV: first 1 MB of the file, so playback starts with no Telegram call
      try { who = await checkUser(u.searchParams.get("t")); }
      catch (e) { return deny("verifier_unavailable: " + String((e && e.message) || e), 502); }
      if (who !== "ok") return new Response("unauthorized", { status: 401 });
      const tAuth = Date.now() - T0;
      try {
        const head = await headP;
        const tHead = Date.now() - T0;
        let parts = null, total;
        if (head) total = head.total;
        else {
          getParts().catch(() => {});
          parts = await getParts();
          if (!parts || !parts.length) return deny("not_found", 404);
          if (!parts[0].url) { try { await tgUrl(env, parts[0].fid, parts[0].bot); } catch (_) {} }
          total = parts.reduce((a, p) => a + p.size, 0);
        }
        const tParts = Date.now() - T0;
        let start = Number(u.searchParams.get("pos") || 0) || 0;
        if (start < 0 || start >= total) return deny("bad_pos", 416);
        const rng = req.headers.get("range");
        let end = total - 1;
        if (rng) {
          const m = /bytes=(\d*)-(\d*)/.exec(rng);
          if (m) {
            if (m[1]) start = Math.min(Number(m[1]), total - 1);
            if (m[2]) end = Math.min(Number(m[2]), total - 1);
            if (end < start) end = total - 1;
          }
        }
        // one Worker request may only make so many subrequests, so never promise more than it can deliver:
        // cap the window and let the client ask for the next one (players do this naturally).
        if (end - start + 1 > 402653184) end = start + 402653184 - 1;
        const len = end - start + 1;
        let body, src = "tg";
        if (head && start < head.bytes.length) {
          src = "kv";
          const hs = head.bytes.subarray(start, Math.min(end + 1, head.bytes.length));
          if (end < head.bytes.length) body = hs;
          else {
            const HL = head.bytes.length;
            let rest = null;
            body = new ReadableStream({
              start(ctrl) { ctrl.enqueue(hs); },
              async pull(ctrl) {
                try {
                  if (!rest) { const ps = await getParts(); if (!ps || !ps.length) throw new Error("no parts"); rest = sliceStream(env, ps, HL, end).getReader(); }
                  const r = await rest.read();
                  if (r.done) ctrl.close(); else ctrl.enqueue(r.value);
                } catch (e) { ctrl.error(e); }
              },
            });
          }
        } else {
          if (!parts) { parts = await getParts(); if (!parts || !parts.length) return deny("not_found", 404); }
          body = sliceStream(env, parts, start, end);
          if (!head && start === 0 && CTX) CTX.waitUntil(headFill(env, ref, getParts()).catch(() => {}));
        }
        return new Response(body, {
          status: rng ? 206 : 200,
          headers: {
            "content-type": "application/octet-stream",
            "content-length": String(len),
            "accept-ranges": "bytes",
            "content-range": `bytes ${start}-${end}/${total}`,
            "cache-control": "no-store",
            "server-timing": `auth;dur=${tAuth}, head;dur=${tHead}, parts;dur=${tParts}, src;desc=${src}`,
            "x-fk-timing": `auth=${tAuth} head=${tHead} parts=${tParts} src=${src}`,
          },
        });
      } catch (e) { return deny("stream_failed: " + String((e && e.message) || e), 502); }
    }
    if (u.pathname === "/resolve") {
      const ref = u.searchParams.get("ref") || "";
      try {
        if (!(ref.startsWith("tg://") || ref.startsWith("kd://") || ref.startsWith("mf://"))) return new Response("bad ref", { status: 400 });
        let who;
        try { who = await checkUser(u.searchParams.get("t")); }
        catch (e) { return deny("verifier_unavailable: " + String((e && e.message) || e), 502); }
        if (who !== "ok") return new Response("unauthorized", { status: 401 });
        // A manifest ref has no single upstream URL, and a player that only knows how to open one URL
        // must still get one: hand it /s, which streams the whole part-set as a single file with its own
        // 206 and Content-Range, so seeking and ranges keep working across part boundaries. /parts stays
        // for clients that want to assemble the parts themselves.
        if (ref.startsWith("tg://") && (ref.split("/").pop() || "").startsWith("m:")) {
          if (CTX) CTX.waitUntil(headFill(env, ref, tgFile(env, ref)).catch(() => {}));
          return Response.redirect(u.origin + "/s?ref=" + encodeURIComponent(ref) + "&t=" + encodeURIComponent(u.searchParams.get("t") || ""), 302);
        }
        const direct = await resolveRef(env, ref);
        return direct ? Response.redirect(direct, 302) : new Response("resolve failed", { status: 502 });
      } catch { return new Response("resolve error", { status: 502 }); }
    }
    return new Response("ok");
  },
};
