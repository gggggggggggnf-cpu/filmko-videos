// tools/tg_bots.mjs - telegram upload targets taken from the admin app's upload tab.
// secrets/exttargets holds {"v":1,"rows":[{provider,name,cred,base,on}]} sealed with SEAL_KEY
// (AES-256-GCM, AAD = doc id). Prints one line per enabled telegram row in EXT_TARGETS shape:
//   telegram|<name>|<token,token,...>|<chat id>
// The adapter turns every token into its own 20-docs-a-minute bucket and upload stream, so adding a
// bot in the app adds a lane here with no secret edit and no code change.
import { fsToken, fsClient, extRows } from './fs.mjs';

const sa = process.env.FIREBASE_SA, key = process.env.SEAL_KEY;
if (!sa || !key) process.exit(0);
try {
  const { token, project } = await fsToken(sa);
  const db = fsClient(token, project);
  const doc = await db.getDoc('secrets/exttargets');
  if (!doc) process.exit(0);
  const rows = extRows(doc, key);
  const out = [];
  // all enabled bots that post into the same chat become ONE upload target, in the app's row order, so
  // a film's parts are spread over every bot (part n goes to bot n mod N, recorded per part in the
  // manifest) and the worker reads each part back with the bot that uploaded it. Rows with a
  // different chat stay separate targets.
  const byChat = new Map();
  for (const r of rows) {
    if (String(r.provider || '').toLowerCase() !== 'telegram') continue;
    if (!(r.on === true || r.on === 'true')) continue;
    const toks = String(r.cred || '').split(',').map((s) => s.trim()).filter(Boolean);
    const chat = String(r.base || '').trim();
    if (!toks.length || !chat) continue;
    const name = (String(r.name || 'tg').replace(/[^A-Za-z0-9_-]+/g, '_') || 'tg');
    const g = byChat.get(chat) || { name, toks: [] };
    for (const t of toks) if (!g.toks.includes(t)) g.toks.push(t);
    byChat.set(chat, g);
  }
  for (const [chat, g] of byChat) out.push(`telegram|${g.name}|${g.toks.join(',')}|${chat}`);
  process.stdout.write(out.join('\n') + (out.length ? '\n' : ''));
} catch (e) {
  process.exit(0); // never break a publish because the app list could not be read
}
