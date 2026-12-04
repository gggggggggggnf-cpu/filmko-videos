#!/usr/bin/env python3
"""Daily sweep of leftovers on every GitHub account (main repo + fleet). Deletes only what is provably unused,
otherwise defers with the reason. Writes sweep/log/<date>.json + sweep/status.json (git, permanent).
env: GH_MAIN_TOKEN, FS_TOKEN, FS_PROJECT, MAIN_REPO. stdin: fleet lines owner/repo|token."""
import os, sys, json, time, datetime, urllib.request, urllib.error, urllib.parse

MAIN = os.environ["MAIN_REPO"]; FS = os.environ.get("FS_TOKEN", ""); PROJ = os.environ.get("FS_PROJECT", "")
NOW = datetime.datetime.now(datetime.timezone.utc)
def age_h(ts): return (NOW - datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds() / 3600

def gh(tok, m, p, d=None):
    r = urllib.request.Request("https://api.github.com/" + p, method=m, data=json.dumps(d).encode() if d is not None else None,
        headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(r, timeout=40) as f:
            b = f.read(); return f.status, (json.loads(b) if b else {})
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read() or b"{}")
        except Exception: return e.code, {}
    except Exception: return 0, {}

def fs_get(path):
    if not FS: return None  # unknown -> caller defers
    r = urllib.request.Request(f"https://firestore.googleapis.com/v1/projects/{PROJ}/databases/(default)/documents/{path}", headers={"Authorization": "Bearer " + FS})
    try:
        with urllib.request.urlopen(r, timeout=30) as f: return json.load(f)
    except urllib.error.HTTPError as e:
        return {} if e.code == 404 else None
    except Exception: return None

claims_txt = None
def claims_text():
    global claims_txt
    if claims_txt is None:
        d = fs_get("claims?pageSize=300")
        claims_txt = json.dumps(d) if d is not None else None
    return claims_txt

deleted, deferred = [], []
def rec(lst, **k): lst.append(k)

def busy(tok, repo):
    n = 0
    for st in ("in_progress", "queued"):
        s, r = gh(tok, "GET", f"repos/{repo}/actions/runs?status={st}&per_page=30")
        if s != 200: return None
        n += len([x for x in r.get("workflow_runs", []) if not x.get("name", "").startswith(("sweep",))])
    return n

def sweep_repo(tok, repo):
    s, rel = gh(tok, "GET", f"repos/{repo}/releases?per_page=100")
    if s != 200: rec(deferred, repo=repo, name="*", why=f"cannot list releases ({s})"); return
    b = busy(tok, repo)
    for r in rel:
        tag = r["tag_name"]; size = sum(a["size"] for a in r.get("assets", [])); a = age_h(r["created_at"])
        item = dict(repo=repo, name=tag, size=size)
        if tag.startswith("v-"):
            i = tag[2:]
            if repo != MAIN: continue
            if a < 24: rec(deferred, **item, why="younger than 24h"); continue
            if b is None or b > 0: rec(deferred, **item, why="a workflow run is active"); continue
            checks = {}
            for p in (f"titles/{i}", f"pjstatus/{i}", f"vmirrors/{i}"):
                d = fs_get(p); checks[p] = d
            if any(v is None for v in checks.values()): rec(deferred, **item, why="Firestore not readable"); continue
            hit = [p for p, v in checks.items() if v]
            if hit: rec(deferred, **item, why="still referenced: " + ",".join(hit)); continue
            ct = claims_text()
            if ct is None: rec(deferred, **item, why="claims not readable"); continue
            if i in ct: rec(deferred, **item, why="a claim refers to it"); continue
            reason = "orphan: no title, status, mirror or claim, older than 24h"
        elif tag.startswith("part-") or "tst" in tag:
            if a < 24: rec(deferred, **item, why="younger than 24h"); continue
            if b is None or b > 0: rec(deferred, **item, why="a workflow run is active"); continue
            reason = "slice/test leftover older than 24h"
        else: continue
        c, _ = gh(tok, "DELETE", f"repos/{repo}/releases/{r['id']}")
        gh(tok, "DELETE", f"repos/{repo}/git/refs/tags/{urllib.parse.quote(tag)}")
        if c in (200, 204): rec(deleted, **item, type="release", why=reason)
        else: rec(deferred, **item, why=f"delete failed ({c})")
    s, ar = gh(tok, "GET", f"repos/{repo}/actions/artifacts?per_page=100")
    for x in (ar.get("artifacts", []) if s == 200 else []):
        if age_h(x["created_at"]) >= 24:
            c, _ = gh(tok, "DELETE", f"repos/{repo}/actions/artifacts/{x['id']}")
            if c in (200, 204): rec(deleted, repo=repo, name=x["name"], size=x["size_in_bytes"], type="artifact", why="older than 1 day")

sweep_repo(os.environ["GH_MAIN_TOKEN"], MAIN)
for line in sys.stdin:
    if "|" in line:
        repo, tok = line.strip().split("|", 1)
        try: sweep_repo(tok, repo)
        except Exception as e: rec(deferred, repo=repo, name="*", why=f"error {type(e).__name__}")


# manual deletions done by hand (passed in by a dispatch) go into the same log
try:
    for m in json.loads(os.environ.get("MANUAL", "") or "[]"):
        rec(deleted, repo=m["repo"], name=m["name"], size=int(m["size"]), type="release", why=m.get("why", "تنظيف يدوي بموافقة المستخدم"))
except Exception as e: print("manual list ignored", type(e).__name__)
AR = {"orphan: no title, status, mirror or claim, older than 24h": "يتيم بلا عمل ولا حالة ولا مرايا، أقدم من 24 ساعة",
      "slice/test leftover older than 24h": "بقايا شريحة/اختبار أقدم من 24 ساعة", "older than 1 day": "أقدم من يوم",
      "younger than 24h": "أصغر من 24 ساعة", "a workflow run is active": "فيه تشغيل شغال", "Firestore not readable": "قاعدة البيانات مش مقروءة",
      "claims not readable": "الـclaims مش مقروءة", "a claim refers to it": "فيه claim بيشير له"}
def ar(w):
    if w.startswith("still referenced"): return "لسه مربوط بعمل: " + w.split(": ", 1)[1]
    return AR.get(w, w)
def mb(n): return f"{n/1073741824:.2f}GB" if n >= 1073741824 else f"{n/1048576:.1f}MB"
def pj(i, text):
    """one line in the admin app's Log tab: it lists pjstatus docs (stage text, state, time), newest first."""
    if not FS: return
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    body = {"fields": {"stage": {"stringValue": text}, "state": {"stringValue": "ok"}, "reason": {"stringValue": ""}, "reasonAr": {"stringValue": ""}, "at": {"timestampValue": at}}}
    m = "updateMask.fieldPaths=stage&updateMask.fieldPaths=state&updateMask.fieldPaths=reason&updateMask.fieldPaths=reasonAr&updateMask.fieldPaths=at"
    r = urllib.request.Request(f"https://firestore.googleapis.com/v1/projects/{PROJ}/databases/(default)/documents/pjstatus/{i}?{m}", method="PATCH",
        data=json.dumps(body).encode(), headers={"Authorization": "Bearer " + FS, "Content-Type": "application/json"})
    try: urllib.request.urlopen(r, timeout=30).read()
    except Exception as e: print("log line failed", i, type(e).__name__)
_dk = NOW.strftime("%Y%m%d")
pj(f"sweep-{_dk}-00", f"المسح اليومي: اتمسح {len(deleted)} ، حرّر {mb(sum(d['size'] for d in deleted))} ، اتأجل {len(deferred)}")
for n, d in enumerate(deleted, 1): pj(f"sweep-{_dk}-{n:02d}", f"اتمسح: {d['name']} ({d['type']}) {mb(d['size'])} على {d['repo'].split('/')[0]} — {ar(d['why'])}")
for n, d in enumerate([x for x in deferred if x['name'] != '*'][:10], 1): pj(f"sweep-{_dk}-d{n:02d}", f"مؤجل: {d['name']} {mb(d.get('size', 0))} — {ar(d['why'])}")
freed = sum(d["size"] for d in deleted)
day = NOW.strftime("%Y-%m-%d")
os.makedirs("sweep/log", exist_ok=True)
json.dump({"day": day, "at": NOW.isoformat(), "deleted": deleted, "deferred": deferred, "freed_bytes": freed}, open(f"sweep/log/{day}.json", "w"), ensure_ascii=False, indent=1)
try: st = json.load(open("sweep/status.json"))
except Exception: st = {"freed_total": 0, "deleted_total": 0}
st.update({"last": NOW.isoformat(), "last_deleted": len(deleted), "last_deferred": len(deferred), "last_freed": freed,
           "freed_total": st.get("freed_total", 0) + freed, "deleted_total": st.get("deleted_total", 0) + len(deleted)})
json.dump(st, open("sweep/status.json", "w"), indent=1)
print(f"deleted={len(deleted)} freed={freed} deferred={len(deferred)}")
for d in deferred: print("deferred:", d["repo"], d["name"], d["why"])
