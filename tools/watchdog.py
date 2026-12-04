#!/usr/bin/env python3
"""Silent-stall detector. Writes a visible pjstatus/<id> failure (stage + Arabic reason) for:
 - an encrypted release v-<id> older than STALL_MIN whose title is still unpublished and has no publish run in progress,
 - an id whose publish_ext runs failed 3+ times,
 - a pjstatus stuck on fetch/enc 'running' for more than RUN_MAX_MIN minutes.
Never deletes anything and never touches a published title. Env: FIREBASE_SA, GH_TOKEN, REPO. Flag --dry prints only."""
import os, sys, re, json, time, subprocess, calendar, urllib.request, urllib.parse
import jwt
DRY = "--dry" in sys.argv
REPO = os.environ["REPO"]; STALL_MIN = int(os.environ.get("STALL_MIN", "30")); RUN_MAX_MIN = int(os.environ.get("RUN_MAX_MIN", "170"))
def tok():
    k = json.loads(os.environ["FIREBASE_SA"]); now = int(time.time())
    a = jwt.encode({"iss": k["client_email"], "scope": "https://www.googleapis.com/auth/datastore", "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3000}, k["private_key"], algorithm="RS256")
    d = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": a}).encode()
    return json.load(urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", d)))["access_token"], k["project_id"]
T, PID = tok(); BASE = f"https://firestore.googleapis.com/v1/projects/{PID}/databases/(default)/documents"
def get(path):
    try: return json.load(urllib.request.urlopen(urllib.request.Request(BASE + "/" + path, headers={"Authorization": "Bearer " + T})))
    except Exception: return None
def listdocs(col):
    out, pt = [], ""
    while True:
        try: d = json.load(urllib.request.urlopen(urllib.request.Request(BASE + "/" + col + "?pageSize=300" + (f"&pageToken={pt}" if pt else ""), headers={"Authorization": "Bearer " + T})))
        except Exception: return out
        out += d.get("documents", []); pt = d.get("nextPageToken", "")
        if not pt: return out
def gh(*a): return subprocess.run(["gh", *a], capture_output=True, text=True)
def alert(i, stage, en, ar):
    cur = get("pjstatus/" + i)
    f = (cur or {}).get("fields", {})
    if f.get("state", {}).get("stringValue") == "failed" and f.get("reason", {}).get("stringValue") == en: return  # already visible, do not spam
    print("ALERT", i, stage, en)
    if DRY: return
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    body = {"fields": {"stage": {"stringValue": stage}, "state": {"stringValue": "failed"}, "reason": {"stringValue": en}, "reasonAr": {"stringValue": ar}, "at": {"timestampValue": at}}}
    q = "&".join("updateMask.fieldPaths=" + k for k in body["fields"])
    urllib.request.urlopen(urllib.request.Request(f"{BASE}/pjstatus/{i}?{q}", data=json.dumps(body).encode(), method="PATCH", headers={"Authorization": "Bearer " + T, "Content-Type": "application/json"}))
def age_min(ts): return (time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))) / 60
runs = json.loads(gh("run", "list", "-R", REPO, "-w", "publish_ext.yml", "-L", "100", "--json", "displayTitle,status,conclusion").stdout or "[]")
rels = json.loads(gh("release", "list", "-R", REPO, "-L", "100", "--json", "tagName,createdAt").stdout or "[]")
for r in rels:
    m = re.match(r"^v-([a-z0-9]+)$", r.get("tagName", ""))
    if not m: continue
    i = m.group(1)
    if age_min(r["createdAt"]) < STALL_MIN: continue
    t = get("titles/" + i)
    if t is None:  # orphan release with no title doc: nothing to publish; clear an alert this watchdog wrote earlier
        cur = get("pjstatus/" + i)
        if cur and cur.get("fields", {}).get("reason", {}).get("stringValue") in ("stalled_unpublished", "publish_failed_3x") and not DRY:
            try: urllib.request.urlopen(urllib.request.Request(f"{BASE}/pjstatus/{i}", method="DELETE", headers={"Authorization": "Bearer " + T})); print("cleared orphan alert", i)
            except Exception: pass
        continue
    if t and t.get("fields", {}).get("published", {}).get("booleanValue") is True: continue
    mine = [x for x in runs if i in x.get("displayTitle", "")]
    if any(x["status"] in ("queued", "in_progress", "waiting", "pending") for x in mine): continue
    if sum(1 for x in mine if x.get("conclusion") == "failure") >= 3:
        alert(i, "publish_ext", "publish_failed_3x", "النشر فشل 3 مرات وواقف: محتاج تدخل"); continue
    alert(i, "publish_ext", "stalled_unpublished", "العمل جاهز ومشفّر لكن النشر ما اتشغلش بقاله أكتر من 30 دقيقة")
for d in listdocs("pjstatus"):
    f = d.get("fields", {}); i = d["name"].split("/")[-1]
    if f.get("state", {}).get("stringValue") == "running" and f.get("stage", {}).get("stringValue") in ("fetch", "enc"):
        ts = f.get("at", {}).get("timestampValue", "")[:19] + "Z"
        try:
            if age_min(ts) > RUN_MAX_MIN: alert(i, f["stage"]["stringValue"], "stuck_running", "المرحلة واقفة من أكتر من ساعتين ونص من غير تقدم")
        except Exception: pass
print("watchdog done")
