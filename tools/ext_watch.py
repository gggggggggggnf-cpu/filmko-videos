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
def gh(*a):
    return subprocess.run(["gh", *a], capture_output=True, text=True)
def main():
    t, pid = sa_token()
    base = f"https://firestore.googleapis.com/v1/projects/{pid}/databases/(default)/documents"
    server_items = set()  # server-owned jobs: no app 'first chance' wait
    work = {}  # id -> (title_id, doc_path or "")
    title_ids = []
    for td in docs(base + "/titles", t):
        tid = td["name"].split("/")[-1]
        title_ids.append(tid)
        for i in ids_of(td): work.setdefault(i, (tid, ""))
        for ed in docs(base + f"/titles/{tid}/episodes", t):
            for i in ids_of(ed): work.setdefault(i, (tid, f"titles/{tid}/episodes/" + ed["name"].split("/")[-1]))
    # works the guards take by themselves (akwam etc.): no queue job and no app job owns them, and their
    # sealed title doc carries no plain id, so the readiness signal is the encrypted release v-<title id>
    # the fetch job just created. Without this a guard's download never reaches the app.
    for tid in title_ids:
        if tid in work: continue
        if gh("release", "view", f"v-{tid}", "-R", REPO, "--json", "createdAt").returncode == 0:
            work[tid] = (tid, "")
            server_items.add(tid)
    # server-owned queue jobs: fetch finished ok -> publish even if no phone linked the title (phone-independent)
    try:
        for pd in docs(base + "/pjstatus", t):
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
    runs = json.loads(gh("run", "list", "-R", REPO, "-w", "publish_ext.yml", "-L", "100", "--json", "displayTitle,status,conclusion").stdout or "[]")
    PUB_CAP = 4  # max concurrent publish-ext runs (queued+running) so they never take all jobs slots
    ready = []
    active = sum(1 for r in runs if r["status"] in ("queued", "in_progress", "waiting", "pending"))
    for vid, (tid, path) in sorted(work.items()):
        rel = gh("release", "view", f"v-{vid}", "-R", REPO, "--json", "publishedAt,createdAt,body")
        if rel.returncode != 0: print(vid, "skip: release gone"); continue
        ts = json.loads(rel.stdout).get("createdAt", "")
        import calendar
        age = (time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))) / 60 if ts else 0
        if age < MIN_AGE_MIN and vid not in server_items: print(vid, f"skip: release {age:.0f} min old (< {MIN_AGE_MIN})"); continue
        mine = [r for r in runs if vid in r.get("displayTitle", "")]
        if any(r["status"] in ("queued", "in_progress", "waiting", "pending") for r in mine): print(vid, "skip: run in progress"); continue
        if sum(1 for r in mine if r.get("conclusion") == "failure") >= 3: print(vid, "skip: 3 failed runs, needs a human"); continue
        cmd = ["workflow", "run", "publish_ext.yml", "-R", REPO, "-f", f"id={vid}", "-f", f"title_id={tid}", "-f", "dry_run=false", "-f", "min_copies=1"]
        if path: cmd += ["-f", f"doc_path={path}"]
        ready.append((-1 if "prio" in (json.loads(rel.stdout).get("body") or "") else (1 if path else (0 if age < 300 else 2)), age, vid, cmd))
    # tier 0: freshly merged films (release < 300 min old, e.g. detached films), tier 1: series episodes, tier 2: the rest; FIFO inside a tier; only PUB_CAP publishes run at once
    for _p, _a, vid, cmd in sorted(ready, key=lambda x: (x[0], x[1] if x[0] == 0 else -x[1])):
        if active >= PUB_CAP + (2 if _p == -1 else 0): print(vid, f"deferred: {active} publish-ext already active (cap {PUB_CAP})"); continue
        if DRY: print(vid, "DRY would dispatch:", " ".join(cmd[3:])); continue
        active += 1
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
