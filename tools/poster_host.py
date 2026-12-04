import json,os,sys,time,gzip,hashlib,urllib.request
exec(open("tools/hosting_redirect.py").read().split("v=api(")[0].replace('dest=os.environ["DEST"]',''))
man=json.load(open("work/manifest.json")); ids=[k for k,v in man.items() if v.get("src")]
if not ids: print("nothing to host"); sys.exit(0)
v=api("GET",f"sites/{site}/releases?pageSize=1")["releases"][0]["version"]
files={}; blobs={}
for i in ids:
    gz=gzip.compress(open(f"work/p/{i}.jpg","rb").read(),9); h=hashlib.sha256(gz).hexdigest(); files[f"/p/{i}.jpg"]=h; blobs[h]=gz
op=api("POST",f"projects/-/sites/{site}/versions:clone",{"sourceVersion":v["name"],"finalize":False})
for _ in range(30):
    if op.get("done"): break
    time.sleep(3); op=api("GET",op["name"])
nv=op["response"]["name"]
pf=api("POST",nv+":populateFiles",{"files":files}); url=pf.get("uploadUrl")
for h in pf.get("uploadRequiredHashes") or []:
    rq=urllib.request.Request(f"{url}/{h}",data=blobs[h],method="POST",headers={"Authorization":"Bearer "+tok,"Content-Type":"application/octet-stream"}); urllib.request.urlopen(rq,timeout=120)
api("PATCH",f"{nv}?updateMask=status",{"status":"FINALIZED"})
print("released",api("POST",f"sites/{site}/releases?versionName={nv}",{}).get("name"),"files",len(files))
