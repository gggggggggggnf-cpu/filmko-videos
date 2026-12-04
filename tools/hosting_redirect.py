import json,os,sys,time,base64,subprocess,urllib.request,urllib.parse
sa=json.loads(os.environ["FIREBASE_SA"]); site=os.environ.get("SITE","filmko-main"); dest=os.environ["DEST"]
def b(x): return base64.urlsafe_b64encode(x).rstrip(b"=")
now=int(time.time()); h=b(b'{"alg":"RS256","typ":"JWT"}')
p=b(json.dumps({"iss":sa["client_email"],"scope":"https://www.googleapis.com/auth/firebase https://www.googleapis.com/auth/cloud-platform","aud":"https://oauth2.googleapis.com/token","iat":now,"exp":now+3600}).encode())
open("/tmp/k.pem","w").write(sa["private_key"])
sig=b(subprocess.check_output(["openssl","dgst","-sha256","-sign","/tmp/k.pem"],input=h+b"."+p)); os.remove("/tmp/k.pem")
tok=json.load(urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token",urllib.parse.urlencode({"grant_type":"urn:ietf:params:oauth:grant-type:jwt-bearer","assertion":(h+b"."+p+b"."+sig).decode()}).encode())))["access_token"]
def api(m,u,d=None):
    q=urllib.request.Request("https://firebasehosting.googleapis.com/v1beta1/"+u,data=(json.dumps(d).encode() if d is not None else None),method=m,headers={"Authorization":"Bearer "+tok,"Content-Type":"application/json"})
    try: return json.load(urllib.request.urlopen(q))
    except urllib.error.HTTPError as e: print("HTTP",e.code,e.read()[:300]); sys.exit(1)
v=api("GET",f"sites/{site}/releases?pageSize=1")["releases"][0]["version"]
cfg=v.get("config") or {}
print("current redirects:",json.dumps(cfg.get("redirects")))
red=cfg.get("redirects") or []
n=0
for r in red:
    if "filmko.apk" in r.get("glob","")+r.get("regex",""): r["location"]=dest; n+=1
if n==0: red.append({"glob":"/filmko.apk","statusCode":302,"location":dest}); cfg["redirects"]=red
print("changed",n)
op=api("POST",f"projects/-/sites/{site}/versions:clone",{"sourceVersion":v["name"],"finalize":False})
for _ in range(30):
    if op.get("done"): break
    time.sleep(3); op=api("GET",op["name"])
nv=op["response"]["name"] if "response" in op else None
print("clone",nv, op.get("error"))
api("PATCH",f"{nv}?updateMask=config",{"config":cfg})
api("PATCH",f"{nv}?updateMask=status",{"status":"FINALIZED"})
r=api("POST",f"sites/{site}/releases?versionName={nv}",{})
print("released",r.get("name"))
