#!/usr/bin/env python3
"""Provision every enabled GitHub account row: repo exists, tree pushed, Actions secrets set.
Input: /tmp/fleet.txt lines "owner/repo|token". Secrets come from the env (never printed)."""
import base64, json, os, subprocess, sys, urllib.request, urllib.error, tempfile, shutil

def api(tok, method, path, body=None):
    r = urllib.request.Request("https://api.github.com" + path, method=method,
        data=(json.dumps(body).encode() if body is not None else None),
        headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=40) as f:
            t = f.read().decode()
            return f.status, (json.loads(t) if t else {})
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode())
        except Exception: return e.code, {}
    except Exception:
        return -1, {}

def enc(pubkey_b64, value):
    from nacl import public, encoding
    pk = public.PublicKey(pubkey_b64.encode(), encoding.Base64Encoder())
    return base64.b64encode(public.SealedBox(pk).encrypt(value.encode())).decode()

SECS = ["FIREBASE_SA", "SEAL_KEY", "TMDB_KEY", "BUILD_SSH_KEY", "PACK_PASS"]
rows = [l.strip().split("|", 1) for l in open("/tmp/fleet.txt") if "|" in l]
ok_all = True
for repo, tok in rows:
    owner, name = repo.split("/", 1)
    if repo.lower() == os.environ.get("GITHUB_REPOSITORY","").lower() or name.lower() == "filmko-jobs":
        print(f"[{repo}] is the main repo - never overwritten, skipped"); continue
    s, u = api(tok, "GET", "/user")
    if s != 200:
        print(f"[{repo}] token not valid ({s}) - skipped"); ok_all = False; continue
    if u.get("login", "").lower() != owner.lower():
        print(f"[{repo}] token belongs to another account than the repo owner - skipped"); ok_all = False; continue
    s, _ = api(tok, "GET", f"/repos/{repo}")
    if s == 404:
        s, _ = api(tok, "POST", "/user/repos", {"name": name, "private": False, "auto_init": False, "description": "filmko worker"})
        print(f"[{repo}] created ({s})")
        if s not in (200, 201): ok_all = False; continue
    elif s != 200:
        print(f"[{repo}] cannot read repo ({s})"); ok_all = False; continue
    # push the current tree (one orphan commit, force) so the workflows match filmko-jobs exactly
    d = tempfile.mkdtemp()
    try:
        subprocess.run(["bash", "-c", f"cp -r . {d}/t && rm -rf {d}/t/.git"], check=True)
        t = d + "/t"
        # every copy carries the whole pipeline but stays inert: schedules are stripped, and standby.yml
        # (the only scheduled file) runs the guard from here when the primary repo stops answering.
        wd = t + "/.github/workflows"
        for fn in os.listdir(wd):
            if fn in ("acct_sync.yml", "app_build.yml"): os.remove(wd + "/" + fn); continue
            lines = open(wd + "/" + fn).read().split("\n"); out = []; skip = False
            for ln in lines:
                if ln.startswith("  schedule:"): skip = True; continue
                if skip and (ln.startswith("    ") or ln.strip() == ""): continue
                skip = False; out.append(ln)
            txt = "\n".join(out)
            if "workflow_dispatch" not in txt.split("jobs:")[0]:
                txt = txt.replace("\non:\n", "\non:\n  workflow_dispatch:\n", 1)
            open(wd + "/" + fn, "w").write(txt)
        shutil.copy(t + "/tools/fleet_build/fleet_build.yml", wd + "/fleet_build.yml")  # a new token can build right away
        shutil.copy(t + "/tools/standby/standby.yml", wd + "/standby.yml")
        open(t + "/tools/primary_repo.txt", "w").write(os.environ.get("GITHUB_REPOSITORY", "") + "\n")
        open(t + "/tools/fleet_repos.txt", "w").write("\n".join(sorted(r for r, _ in rows)) + "\n")
        env = dict(os.environ, GIT_AUTHOR_NAME="filmko", GIT_AUTHOR_EMAIL="f@f", GIT_COMMITTER_NAME="filmko", GIT_COMMITTER_EMAIL="f@f")
        run = lambda *a: subprocess.run(a, cwd=t, env=env, capture_output=True, text=True)
        run("git", "init", "-q", "-b", "main"); run("git", "add", "-A"); run("git", "commit", "-qm", "sync from filmko-jobs")
        run("git", "remote", "add", "o", f"https://x-access-token:{tok}@github.com/{repo}.git")
        p = run("git", "push", "-q", "-f", "o", "main")
        if p.returncode != 0:
            print(f"[{repo}] push failed (token needs repo + workflow scopes?)"); ok_all = False; continue
        print(f"[{repo}] tree pushed")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    s, pk = api(tok, "GET", f"/repos/{repo}/actions/secrets/public-key")
    if s != 200: print(f"[{repo}] no secrets key ({s})"); ok_all = False; continue
    for k in SECS:
        v = os.environ.get(k, "")
        if not v: print(f"[{repo}] {k} empty here - not set"); continue
        s, _ = api(tok, "PUT", f"/repos/{repo}/actions/secrets/{k}", {"encrypted_value": enc(pk["key"], v), "key_id": pk["key_id"]})
        print(f"[{repo}] secret {k}: {s}")
    api(tok, "PUT", f"/repos/{repo}/actions/permissions", {"enabled": True, "allowed_actions": "all"})
    for wf in ("fetch.yml", "encode_seg.yml"):
        s, _ = api(tok, "GET", f"/repos/{repo}/actions/workflows/{wf}")
        print(f"[{repo}] {wf}: {'present' if s == 200 else 'MISSING (%s)' % s}")
        if s != 200: ok_all = False
print("fleet rows:", len(rows), "all ok" if ok_all else "some need attention")
