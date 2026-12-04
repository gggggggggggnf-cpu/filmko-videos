#!/usr/bin/env python3
"""Verification APK build on whichever GitHub account has a free runner.
stdin: lines "owner/repo|token" (public repos, first = preferred). env: BUILD_SSH_KEY, PACK_PASS, REF.
For each candidate: make sure tools/fleet_build/fleet_build.yml and the two secrets are in the repo, dispatch it,
wait up to START_WAIT s for the job to really start; if it does not (queued / account dead / repo archived), cancel
it and go to the next account. Prints the winning "repo run_id". Tokens are never printed."""
import sys, os, json, time, base64, urllib.request, urllib.error
START_WAIT = int(os.environ.get("START_WAIT", "75"))
REF = os.environ.get("REF", "wip-app-parts")
WF = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fleet_build", "fleet_build.yml"), "rb").read()

def api(tok, m, p, d=None):
    r = urllib.request.Request("https://api.github.com/" + p, method=m, data=json.dumps(d).encode() if d is not None else None,
                               headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(r, timeout=30) as f:
            b = f.read(); return f.status, (json.loads(b) if b else {})
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read() or b"{}")
        except Exception: return e.code, {}
    except Exception:
        return 0, {}

def put_secret(tok, repo, name, val):
    from nacl import encoding, public
    s, k = api(tok, "GET", f"repos/{repo}/actions/secrets/public-key")
    if s != 200: return False
    box = public.SealedBox(public.PublicKey(k["key"].encode(), encoding.Base64Encoder()))
    e = base64.b64encode(box.encrypt(val.encode())).decode()
    return api(tok, "PUT", f"repos/{repo}/actions/secrets/{name}", {"encrypted_value": e, "key_id": k["key_id"]})[0] in (201, 204)

def ensure(tok, repo):
    s, r = api(tok, "GET", f"repos/{repo}")
    if s != 200 or r.get("archived") or r.get("private"): return False  # public + live only (private minutes run out)
    path = ".github/workflows/fleet_build.yml"
    s, f = api(tok, "GET", f"repos/{repo}/contents/{path}")
    cur = base64.b64decode(f["content"]) if s == 200 else b""
    if cur != WF:
        d = {"message": "ci", "content": base64.b64encode(WF).decode()}
        if s == 200: d["sha"] = f["sha"]
        if api(tok, "PUT", f"repos/{repo}/contents/{path}", d)[0] not in (200, 201): return False
        time.sleep(3)
    ok = put_secret(tok, repo, "BUILD_SSH_KEY", os.environ["BUILD_SSH_KEY"]) and put_secret(tok, repo, "PACK_PASS", os.environ["PACK_PASS"])
    # مفتاح الإصدار + مفتاح الختم: لازم يكونوا في مستودع البناء عشان التوقيع الصح
    for _n in ("KS_B64", "KS_PASS", "SEAL_KEY"):
        _v = os.environ.get(_n)
        if _v: ok = put_secret(tok, repo, _n, _v) and ok
    return ok

def try_repo(tok, repo):
    if not ensure(tok, repo): print(f"skip {repo}: not ready", file=sys.stderr); return None
    t0 = time.time()
    for _ in range(4):
        s, _ = api(tok, "POST", f"repos/{repo}/actions/workflows/fleet_build.yml/dispatches", {"ref": "main", "inputs": {"ref": REF}})
        if s == 204: break
        time.sleep(4)
    else: return None
    time.sleep(6)
    s, r = api(tok, "GET", f"repos/{repo}/actions/workflows/fleet_build.yml/runs?event=workflow_dispatch&per_page=3")
    runs = [x for x in r.get("workflow_runs", []) if x["created_at"] >= time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0 - 5))]
    if not runs: return None
    rid = runs[0]["id"]
    while time.time() - t0 < START_WAIT:
        s, j = api(tok, "GET", f"repos/{repo}/actions/runs/{rid}/jobs")
        if any(x.get("status") == "in_progress" or x.get("status") == "completed" for x in j.get("jobs", [])): return rid
        time.sleep(5)
    api(tok, "POST", f"repos/{repo}/actions/runs/{rid}/cancel")
    print(f"skip {repo}: no runner started in {START_WAIT}s", file=sys.stderr)
    return None

for line in sys.stdin:
    line = line.strip()
    if "|" not in line: continue
    repo, tok = line.split("|", 1)
    rid = try_repo(tok, repo)
    if rid: print(repo, rid); sys.exit(0)
print("no account had a free runner", file=sys.stderr); sys.exit(1)
