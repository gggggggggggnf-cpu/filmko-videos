"""manual link upload guard: exit 10 when this link/work is already published in the library.
usage: PJS_TOK/PJS_PROJECT in env; dupcheck.py <url> <id>   (prints the existing title id)"""
import os, sys
os.environ.setdefault("MODE", "auto")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import akwam as A

url, vid = sys.argv[1], sys.argv[2]
def published(tid):
    d = A.fs_get_fields("titles/" + tid)
    return bool(d) and str(d.get("published")).lower() == "true"
if published(vid):
    print(vid); sys.exit(10)
src, ident = A.src_key(url)
if ident:
    prev = A.fs_get_fields(A.srckey_path(src, ident))
    tid = str(prev.get("titleId") or "")
    if tid and published(tid):
        print(tid); sys.exit(10)
sys.exit(0)
