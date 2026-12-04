import json,os,sys,time,base64,subprocess,urllib.request,urllib.parse,gzip,hashlib,re
exec(open("tools/hosting_redirect.py").read().split("v=api(")[0])
dest=os.environ["DEST"]
v=api("GET",f"sites/{site}/releases?pageSize=1")["releases"][0]["version"]
files=api("GET",v["name"]+"/files?pageSize=300").get("files",[])
print("files:",[f["path"] for f in files])
html=urllib.request.urlopen(f"https://{site}.web.app/?nc={int(time.time())}").read().decode()
new=re.sub(r'const APK_PRIMARY = "[^"]*";','const APK_PRIMARY = "%s";'%dest,html)
assert new!=html or dest in html
gz=gzip.compress(new.encode(),9); hh=hashlib.sha256(gz).hexdigest()
op=api("POST",f"projects/-/sites/{site}/versions:clone",{"sourceVersion":v["name"],"finalize":False})
for _ in range(30):
    if op.get("done"): break
    time.sleep(3); op=api("GET",op["name"])
nv=op["response"]["name"]
pf=api("POST",nv+":populateFiles",{"files":{"/index.html":hh}})
url=pf.get("uploadUrl")
if url and pf.get("uploadRequiredHashes"):
    rq=urllib.request.Request(f"{url}/{hh}",data=gz,method="POST",headers={"Authorization":"Bearer "+tok,"Content-Type":"application/octet-stream"}); print("upload",urllib.request.urlopen(rq).status)
api("PATCH",f"{nv}?updateMask=status",{"status":"FINALIZED"})
print("released",api("POST",f"sites/{site}/releases?versionName={nv}",{}).get("name"))
