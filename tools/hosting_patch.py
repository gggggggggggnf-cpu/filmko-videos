import json,os,sys,time,base64,subprocess,urllib.request,urllib.parse,gzip,hashlib,re
exec(open("tools/hosting_redirect.py").read().split("v=api(")[0])
v=api("GET",f"sites/{site}/releases?pageSize=1")["releases"][0]["version"]
html=urllib.request.urlopen(f"https://{site}.web.app/?nc={int(time.time())}").read().decode()
pairs=json.load(open("tools/index_patch.json"))
new=html
for old,nw in pairs:
    if nw in new: print("already applied:",old[:40]); continue
    assert old in new, "pattern missing: "+old[:60]
    new=new.replace(old,nw,1)
if new==html: print("nothing to change"); sys.exit(0)
gz=gzip.compress(new.encode(),9); hh=hashlib.sha256(gz).hexdigest()
op=api("POST",f"projects/-/sites/{site}/versions:clone",{"sourceVersion":v["name"],"finalize":False})
for _ in range(30):
    if op.get("done"): break
    time.sleep(3); op=api("GET",op["name"])
nv=op["response"]["name"]
pf=api("POST",nv+":populateFiles",{"files":{"/index.html":hh}})
url=pf.get("uploadUrl")
if url and pf.get("uploadRequiredHashes"):
    rq=urllib.request.Request(f"{url}/{hh}",data=gz,method="POST",headers={"Authorization":"Bearer "+tok,"Content-Type":"application/octet-stream"}); print("upload",urllib.request.urlopen(rq,timeout=120).status)
api("PATCH",f"{nv}?updateMask=status",{"status":"FINALIZED"})
print("released",api("POST",f"sites/{site}/releases?versionName={nv}",{}).get("name"))
