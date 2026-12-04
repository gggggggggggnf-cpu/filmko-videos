"""tools/source_api.py — واجهة المصادر الموحّدة.

كل مصدر (أكوام، أو أي مصدر تاني) بيتمثل بـadapter واحد ورا واجهتين:
    get_item(url)       -> {"name","year","kind","section","poster","story","cast","source"}
    resolve_direct(url) -> رابط ملف مباشر طازج (أو فراغ)

التنزيل نفسه (aria2 + إعادة بدون تحقق شهادة + فحص فيديو بـffprobe) مش هنا: هو في
tools/dl.sh المشترك لكل المصادر. الإعدادات (دومينات، مضيفين ميديا، امتدادات، عناوين الفحص)
في tools/sources.json — تتعدل من غير نشر كود.

CLI:
    python3 tools/source_api.py item <url>
    python3 tools/source_api.py resolve <url> [referer]
    python3 tools/source_api.py fetch <url> <out> [referer]
"""
import json, os, re, ssl, subprocess, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CFG = os.environ.get("SRC_CFG", os.path.join(HERE, "sources.json"))
UA = os.environ.get("SRC_UA", "filmko-fetch/1.0")


def cfg():
    with open(CFG, encoding="utf-8") as f:
        return json.load(f)


def fetch_html(url, referer=""):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": referer or cfg().get("referer", ""),
        "Accept-Language": "ar,en;q=0.8"})
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # بعض المضيفين بيبعتوا سلسلة شهادات ناقصة
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
            return r.read().decode("utf-8", "ignore")
    except Exception as e:
        print("source_api: fetch failed %s: %s" % (url[:80], e), file=sys.stderr)
        return ""


def adapter_for(url):
    host = re.sub(r"^https?://([^/]+).*$", r"\1", url)
    for a in cfg().get("adapters", []):
        for h in a.get("hosts", []):
            if h == "*" or h in host:
                return a
    return {"id": "generic", "module": "adapters.generic"}


def get_item(url):
    a = adapter_for(url)
    mod = __import__(a["module"], fromlist=["get_item"])
    item = mod.get_item(url, fetch_html, cfg()) or {}
    item.setdefault("source", a["id"])
    return item


def resolve_direct(url, referer=""):
    r = subprocess.run(["bash", "-c", '. tools/dl.sh; src_direct "$1" "$2"', "--",
                        url, referer or ""], cwd=ROOT, text=True, capture_output=True)
    return r.stdout.strip()


def fetch_video(url, out, referer=""):
    r = subprocess.run(["bash", "-c", '. tools/dl.sh; dl_get_video "$1" "$2" "$3"', "--",
                        out, referer or "", url], cwd=ROOT, text=True, capture_output=True)
    return r.returncode == 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "item":
        print(json.dumps(get_item(sys.argv[2]), ensure_ascii=False))
    elif cmd == "resolve":
        print(resolve_direct(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else ""))
    elif cmd == "fetch":
        ok = fetch_video(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
        print("ok" if ok else "failed")
        sys.exit(0 if ok else 1)
    else:
        print(__doc__)
        sys.exit(2)
