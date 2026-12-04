// tools/gh_fleet.mjs - extra GitHub accounts from the admin app's upload tab (secrets/exttargets).
// Prints one line per enabled github row:  owner/repo|token   (the caller masks the token before use).
import { fsToken, fsClient, extRows, sealDec } from './fs.mjs';

const sa = process.env.FIREBASE_SA, key = process.env.SEAL_KEY;
if (!sa || !key) process.exit(0);
try {
  const { token, project } = await fsToken(sa);
  const db = fsClient(token, project);
  const doc = await db.getDoc('secrets/exttargets');
  const rows = doc ? extRows(doc, key) : [];
  const seen = new Set(), out = [];
  for (const r of rows) {
    if (String(r.provider || '').toLowerCase() !== 'github') continue;
    if (!(r.on === true || r.on === 'true')) continue;
    const repo = String(r.base || '').trim().replace(/^https?:\/\/github\.com\//, '').replace(/\.git$/, '');
    const tok = String(r.cred || '').split(',')[0].trim();
    if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo) || !tok || seen.has(repo.toLowerCase())) continue;
    seen.add(repo.toLowerCase());
    out.push(`${repo}|${tok}`);
  }
  // the app's "video upload" source chain (secrets/src_video): items {id,name,key=token,enabled,extra:{repo}}.
  // Written by the app sealed with AAD "secrets/src_video". Every enabled item is a fleet account.
  try {
    const sv = await db.getDoc('secrets/src_video');
    const sealed = sv?.fields?._c?.stringValue;
    let data = null;
    if (sealed) { for (const aad of ['secrets/src_video', 'src_video']) { try { data = sealDec(key, aad, sealed); break; } catch {} } }
    const items = Array.isArray(data?.items) ? data.items : [];
    for (const it of items) {
      if (it.enabled === false || it.enabled === 'false') continue; // missing = on (a new token is enabled by default)
      const repo = String(it.extra?.repo || '').trim().replace(/^https?:\/\/github\.com\//, '').replace(/\.git$/, '');
      const tok = String(it.key || '').split(',')[0].trim();
      if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo) || !tok || seen.has(repo.toLowerCase())) continue;
      seen.add(repo.toLowerCase());
      out.push(`${repo}|${tok}`);
    }
  } catch {}
  // one GitHub account has one runner quota: keep a single repo per owner, and none for the main repo's owner
  const mainOwner = String(process.env.GITHUB_REPOSITORY || '').split('/')[0].toLowerCase();
  const owners = new Set(mainOwner ? [mainOwner] : []);
  const uniq = [];
  for (const line of out) {
    const o = line.split('/')[0].toLowerCase();
    if (owners.has(o)) continue;
    owners.add(o); uniq.push(line);
  }
  out.length = 0; out.push(...uniq);
  process.stdout.write(out.join('\n') + (out.length ? '\n' : ''));
} catch (e) {
  process.exit(0);
}
