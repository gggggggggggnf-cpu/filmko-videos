#!/usr/bin/env python3
"""Server-side trigger for the external move (no phone needed).
Finds titles/episodes whose play links still point at an encrypted GitHub release (v-<id>/<name>.flk)
and dispatches publish_ext.yml for each such id. Idempotent. Env: FIREBASE_SA, GH_TOKEN, REPO. Flags: --dry (print only).
Safety: only ids whose v-<id> release still exists; only releases older than MIN_AGE_MIN (the app gets the first chance);
skips ids with a run queued/in progress, or with >= 3 failed runs. Never touches vmirrors/vkeys or any title not pointing at a GitHub release."""
import os, sys, re, json, time, subprocess, urllib.request, urllib.parse
DRY = "--dry" in sys.argv
REPO = os.environ.get("REPO", "")
MIN_AGE_MIN = int(os.environ.get("MIN_AGE_MIN", "20"))
RX = re.compile(r"/releases/download/v-([a-z0-9]+)/[A-Za-z0-9._-]+\.flk$")
Q = ("144","240","360","480","720","1080")
def sa_token():
    import jwt
    k = json.loads(os.environ["FIREBASE_SA"]); now = int(time.time())
    a = jwt.encode({"iss": k["client_email"], "scope": "https://www.googleapis.com/auth/datastore",
                    "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3000}, k["private_key"], algorithm="RS256")
    d = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": a}).encode()
    return json.load(urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", d)))["access_token"], k["project_id"]
def fs(url, t):
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": "Bearer " + t})))
def docs(base, t):
    out, tok = [], ""
    while True:
        d = fs(base + "?pageSize=300" + (f"&pageToken={tok}" if tok else ""), t)
        out += d.get("documents", []); tok = d.get("nextPageToken", "")
        if not tok: return out
def ids_of(doc):
    f = doc.get("fields", {}); found = set()
    for k in ["main"] + ["play" + q for q in Q] + ["dl" + q for q in Q]:
        s = f.get(k, {}).get("stringValue", "")
        m = RX.search(s)
        if m: found.add(m.group(1))
    return found
_RD = [t for t in (os.environ.get("GH_RD1", ""), os.environ.get("GH_RD2", "")) if t]
_RDN = [0]
def gh(*a):
    # reads (release/run/api GET) go round-robin over the read-only tokens of the other accounts; writes and fallbacks use GH_TOKEN
    if _RD and len(a) >= 2 and (a[0], a[1]) in (("release", "view"), ("release", "list"), ("run", "list"), ("run", "view"), ("release", "download")) :
        _RDN[0] += 1
        env = dict(os.environ, GH_TOKEN=_RD[_RDN[0] % len(_RD)])
        r = subprocess.run(["gh", *a], capture_output=True, text=True, env=env)
        if r.returncode == 0 or "rate limit" not in (r.stderr or "").lower():
            return r
    return subprocess.run(["gh", *a], capture_output=True, text=True)
def main():
    t, pid = sa_token()
    base = f"https://firestore.googleapis.com/v1/projects/{pid}/databases/(default)/documents"
    server_items = set()  # server-owned jobs: no app 'first chance' wait
    work = {}  # id -> (title_id, doc_path or "")
    # Firestore reads are a daily quota: look only at works that have a release on GitHub (free to list). No release, no reads.
    try: _rl = json.loads(gh("release", "list", "-R", REPO, "-L", "200", "--json", "tagName").stdout or "[]")
    except Exception: _rl = []
    ids = {r["tagName"][2:] for r in _rl if r.get("tagName", "").startswith("v-")}
    _EPRX = re.compile(r"^(ak[a-z0-9]{10})(s[0-9]{2}e[0-9]{3})$"); _FILM = re.compile(r"^ak[a-z0-9]{10}$")
    other = sorted(i for i in ids if not _EPRX.match(i) and not _FILM.match(i))
    if other:
      try:
        for td in docs(base + "/titles", t):
            tid = td["name"].split("/")[-1]
            for i in ids_of(td): work.setdefault(i, (tid, ""))
            if tid.startswith("ak"): continue
            for ed in docs(base + f"/titles/{tid}/episodes", t):
                for i in ids_of(ed): work.setdefault(i, (tid, f"titles/{tid}/episodes/" + ed["name"].split("/")[-1]))
      except Exception as e: print("titles scan skipped (quota?):", e)
    try:
        _api = json.loads(gh("api", f"repos/{REPO}/releases?per_page=100", "--jq", "[.[]|{t:.tag_name,a:[.assets[].name]}]").stdout or "[]")
    except Exception: _api = []
    if not isinstance(_api, list): print("releases api unexpected:", str(_api)[:120]); _api = []
    _ASSETS = {x["t"]: x["a"] for x in _api if isinstance(x, dict)}; _TAGS = set(_ASSETS) | {r.get("tagName", "") for r in _rl}
    print('releases v-*:', len(ids), 'episodes:', sum(1 for x in ids if _EPRX.match(x)), 'films:', sum(1 for x in ids if _FILM.match(x)))
    for i in sorted(ids):
        if i in work: continue
        if _FILM.match(i):
            try: fs(base + "/titles/" + i, t)
            except Exception as _e:
                # قراءة واقفة (429): فيلم من الحارس عدّى بوابة TMDb وقت الإنشاء (release pg-<id>) يتنشر من غير قراءة
                if "429" in str(_e) and ("pg-" + i) in _TAGS:
                    print(i, "write-only publish (pregated)")
                else: continue
            work[i] = (i, ""); server_items.add(i)
        elif _EPRX.match(i):
            try: f = fs(base + "/pjstatus/" + i, t).get("fields", {})
            except Exception as _e:
                if "429" in str(_e) and any(a.endswith(".key2") for a in _ASSETS.get("v-" + i, [])):
                    f = {"stage": {"stringValue": "fetch"}, "state": {"stringValue": "ok"}}
                else: continue
            if f.get("stage", {}).get("stringValue") == "fetch" and f.get("state", {}).get("stringValue") == "ok":
                m = _EPRX.match(i); work.setdefault(i, (m.group(1), "titles/%s/episodes/%s" % (m.group(1), m.group(2)))); server_items.add(i)
    # server-owned queue jobs: fetch finished ok -> publish even if no phone linked the title (phone-independent)
    try:
        _pds = []
        for _i in other:
            try: _pds.append(fs(base + "/pjstatus/" + _i, t))
            except Exception: pass
        for pd in _pds:
            f = pd.get("fields", {}); item = pd["name"].split("/")[-1]
            if f.get("stage", {}).get("stringValue") != "fetch" or f.get("state", {}).get("stringValue") != "ok": continue
            jid = f.get("jobId", {}).get("stringValue", "")
            if not jid:
                # حلقة مسلسل جاية من الحارس مباشرة: مفيش pqueue job، فمستند الحلقة نفسه هو اللي بنيبه من الـid
                # (من غير ده الحلقة بتخلص fetch ومحدش بينشرها فما بتظهرش في التطبيق)
                m = re.match(r"^(ak[a-z0-9]{10})(s[0-9]{2}e[0-9]{3})$", item)
                if m:
                    work.setdefault(item, (m.group(1), "titles/%s/episodes/%s" % (m.group(1), m.group(2))))
                    server_items.add(item)
                continue
            jd = fs(base + "/pqueue/" + jid, t)
            jf = jd.get("fields", {}) if jd else {}
            if jf.get("owner", {}).get("stringValue") != "server": continue
            tid = jf.get("titleId", {}).get("stringValue", "")
            if tid:
                work.setdefault(item, (tid, f.get("docPath", {}).get("stringValue", "")))
                server_items.add(item)
    except Exception as e:
        print("pqueue scan skipped:", e)
    # app-owned jobs (added in the admin Tasks tab): the app mirrors its job list to hub/pjobs. When the app is closed nothing
    # finalised them, so the server does it here: fetch ok + job auto + title doc exists -> publish_ext (links, key, mirrors).
    pj_series = []
    try:
        pj = fs(base + "/hub/pjobs", t)
        jobs = json.loads(pj.get("fields", {}).get("json", {}).get("stringValue", "[]") or "[]")
        for job in jobs:
            tid = job.get("titleId", "")
            if not tid or not job.get("auto") or job.get("metaState") != "done": continue
            if not any(it.get("id", "") in ids for it in job.get("items", [])): continue
            try: fs(base + "/titles/" + tid, t)
            except Exception: continue
            for it in job.get("items", []):
                item = it.get("id", "")
                if not item or it.get("ext") == "done": continue
                # one missing status doc must not take the whole app-jobs scan down with it
                try:
                    st = fs(base + "/pjstatus/" + item, t).get("fields", {}) if item else {}
                except Exception as e:
                    print(f"  pjstatus {item} unreadable ({e}); treating it as no status")
                    continue
                if st.get("stage", {}).get("stringValue") not in ("fetch", "enc") or st.get("state", {}).get("stringValue") != "ok":
                    # enc/ok or fetch/ok both mean the encrypted release is ready
                    if not (st.get("stage", {}).get("stringValue") == "enc" and st.get("state", {}).get("stringValue") == "running"): continue
                path = ""
                if job.get("type") == "series":
                    path = f"titles/{tid}/episodes/s{int(it.get('season',1)):02d}e{int(it.get('number',1)):03d}"
                    pj_series.append((tid, path))
                work.setdefault(item, (tid, path)); server_items.add(item)
    except Exception as e:
        print("app-jobs scan skipped (hub/pjobs):", e)
    print("candidates:", sorted(work))
    runs = json.loads(gh("run", "list", "-R", REPO, "-w", "publish_ext.yml", "-L", "100", "--json", "displayTitle,status,conclusion,createdAt").stdout or "[]")
    PUB_CAP = 6  # max concurrent publish-ext runs (queued+running) so they never take all jobs slots
    ready = []
    _live = [r for r in runs if r["status"] in ("queued", "in_progress", "waiting", "pending")]
    _EP = re.compile(r"\bak[0-9a-f]+s\d+e\d+\b")
    active_ep = sum(1 for r in _live if _EP.search(r.get("displayTitle", "")))   # series episodes: their own reserved slots
    active = len(_live) - active_ep                                                # big films
    EP_CAP = 6
    for vid, (tid, path) in sorted(work.items()):
        rel = gh("release", "view", f"v-{vid}", "-R", REPO, "--json", "publishedAt,createdAt,body")
        if rel.returncode != 0: print(vid, "skip: release gone"); continue
        ts = json.loads(rel.stdout).get("createdAt", "")
        import calendar
        age = (time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))) / 60 if ts else 0
        if age < MIN_AGE_MIN and vid not in server_items: print(vid, f"skip: release {age:.0f} min old (< {MIN_AGE_MIN})"); continue
        mine = [r for r in runs if vid in r.get("displayTitle", "")]
        if any(r["status"] in ("queued", "in_progress", "waiting", "pending") for r in mine): print(vid, "skip: run in progress"); continue
        if sum(1 for r in mine if r.get("conclusion") == "failure" and (time.time() - __import__("calendar").timegm(time.strptime(r.get("createdAt", "1970-01-01T00:00:00Z"), "%Y-%m-%dT%H:%M:%SZ"))) < 7200) >= 3: print(vid, "skip: 3 failed runs in the last 2h, retried automatically later"); continue
        cmd = ["workflow", "run", "publish_ext.yml", "-R", REPO, "-f", f"id={vid}", "-f", f"title_id={tid}", "-f", "dry_run=false", "-f", "min_copies=1"]
        if path: cmd += ["-f", f"doc_path={path}"]
        ready.append((-1 if "prio" in (json.loads(rel.stdout).get("body") or "") else (1 if path else (0 if age < 300 else 2)), age, vid, cmd))
    # tier 0: freshly merged films (release < 300 min old, e.g. detached films), tier 1: series episodes, tier 2: the rest; FIFO inside a tier; only PUB_CAP publishes run at once
    for _p, _a, vid, cmd in sorted(ready, key=lambda x: (x[0], 0 if x[0] == 1 else (x[1] if x[0] == 0 else -x[1]), x[2] if x[0] == 1 else "")):
        is_ep = "doc_path=" in " ".join(cmd)
        if is_ep and active_ep >= EP_CAP: print(vid, f"deferred: {active_ep} episode publishes active (episode cap {EP_CAP})"); continue
        if not is_ep and active >= PUB_CAP: print(vid, f"deferred: {active} film publishes active (cap {PUB_CAP})"); continue
        if DRY: print(vid, "DRY would dispatch:", " ".join(cmd[3:])); continue
        if is_ep: active_ep += 1
        else: active += 1
        r = gh(*cmd); print(vid, "dispatched" if r.returncode == 0 else "dispatch failed: " + r.stderr[:200])
def sweep_orphans():
    """temporary part-<id> releases (parallel slices) are deleted by fetch right after use; drop any left > 3h (failed run)"""
    try:
        rels = json.loads(gh("release", "list", "-R", REPO, "-L", "100", "--json", "tagName,createdAt").stdout or "[]")
        import calendar
        for r in rels:
            tg = r.get("tagName", "")
            if not tg.startswith("part-"): continue
            ts = r.get("createdAt", ""); age = (time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))) / 60 if ts else 999
            if age > 180:
                print("orphan", tg, f"{age:.0f} min old:", "DRY" if DRY else ("deleted" if gh("release", "delete", tg, "-R", REPO, "--cleanup-tag", "-y").returncode == 0 else "delete failed"))
    except Exception as e: print("orphan sweep skipped:", e)
def finalize_series():
    """series title stays unpublished until an episode has links; once one does (publish_ext wrote it), publish the title (auto jobs only)."""
    try:
        t, pid = sa_token()
        base = f"https://firestore.googleapis.com/v1/projects/{pid}/databases/(default)/documents"
        pj = fs(base + "/hub/pjobs", t)
        jobs = json.loads(pj.get("fields", {}).get("json", {}).get("stringValue", "[]") or "[]")
        for job in jobs:
            tid = job.get("titleId", "")
            if job.get("type") != "series" or not job.get("auto") or not tid: continue
            try: td = fs(base + "/titles/" + tid, t)
            except Exception: continue
            if td.get("fields", {}).get("published", {}).get("booleanValue"): continue
            ok = False
            for ed in docs(base + f"/titles/{tid}/episodes", t):
                if ed.get("fields", {}).get("main", {}).get("stringValue"): ok = True; break
            if not ok: continue
            if DRY: print("series", tid, "DRY would publish"); continue
            body = json.dumps({"fields": {"published": {"booleanValue": True}}}).encode()
            req = urllib.request.Request(base + "/titles/" + tid + "?updateMask.fieldPaths=published", body, {"Authorization": "Bearer " + t, "Content-Type": "application/json"}, method="PATCH")
            urllib.request.urlopen(req); print("series", tid, "published (episode has links)")
    except Exception as e: print("series finalize skipped:", e)
main()
finalize_series()
sweep_orphans()
