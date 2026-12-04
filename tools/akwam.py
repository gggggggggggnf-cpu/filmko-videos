#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""حارس أكوام — بيلف على الأقسام الأربعة، بيقفل كل عمل في كتالوج واحد قبل أي تنزيل،
بيجيب أعلى جودة، بيتأكد إن اللينك فيه ملف فعلاً، وبعد كده بيدّي المهمة لخط الأنابيب نفسه.

الأوضاع (env MODE):
  auto  — الجديد: أول صفحات كل قسم مفعّل (config/akwam.on)
  old   — القديم: بيكمّل من حيث وقف، صفحة صفحة لكل قسم (config/akwam.oldOn)
  name  — بالاسم: بياخد config/akwam.nameReq ويدور عليه في الأقسام
التكرار ممنوع: مفتاح الكتالوج = sha1(اسم مُطبَّع|سنة|نوع) وأول حاجة بتتكتب هي اللي بتكسب،
فالحارس الأول والتالت بيتشاركوا نفس المفتاح — اللي اتنزّل مرة مش هيتنزّل تاني.
"""
import json, os, re, ssl, subprocess, sys, time, hashlib, urllib.request, urllib.error, urllib.parse, unicodedata

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Accept-Language": "ar,en;q=0.8"}
SEC = {"am": "/movies?section=29", "fm": "/movies?section=30",
       "as": "/series?section=29", "fs": "/series?section=30"}

def _series_on():
    """أقسام المسلسلات بتتفتح وتتقفل من tools/sources.json من غير نشر كود.
    مقفولة لحد ما دعم الحلقات (مستند لكل حلقة + مهمة تنزيل لكل حلقة) يخلص وينجح اختباره —
    عشان مايتنشرش مسلسل ناقص."""
    try:
        cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sources.json"), encoding="utf-8"))
        return bool(cfg.get("series_enabled", False))
    except Exception:
        return False

SEC_AR = {"am": "أفلام عربي", "fm": "أفلام أجنبي", "as": "مسلسلات عربي", "fs": "مسلسلات أجنبي"}

if not _series_on():
    SEC = {k: v for k, v in SEC.items() if k in ("am", "fm")}
    SEC_AR = {k: v for k, v in SEC_AR.items() if k in ("am", "fm")}
# empty/weak sections first (library 16:14: ar_series 0, fo_series 1, fo_movie 3, ar_movie 22): series first, then foreign films
_ORDER = ["as", "fs", "fm", "am"]
SEC = {k: SEC[k] for k in _ORDER if k in SEC}
SEC_AR = {k: SEC_AR[k] for k in _ORDER if k in SEC_AR}
MAX_ITEMS = int(os.environ.get("MAX_ITEMS", "25"))     # أقصى عدد أعمال جديدة في التشغيلة
MAX_PAGES = int(os.environ.get("MAX_PAGES", "3"))      # صفحات لكل قسم في وضع الجديد
DRY = os.environ.get("DRY") == "1"
PROJ = os.environ.get("PJS_PROJECT") or ""
TOK = os.environ.get("PJS_TOK") or ""
GH = os.environ.get("GH_TOKEN") or ""
REPO = os.environ.get("REPO") or ""
MODE = os.environ.get("MODE") or "auto"
# طلب بالاسم = أولوية قصوى: التشغيلة بتاخد أكبر عدد شرائح (مكنات) متاح، والحارس التلقائي بيسيب المكان
PRIO = 1 if MODE == "name" else 0
NAME_TID = None   # TMDb id اللي الأدمن أكّده بالكارت (وضع الاسم بس)


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- HTTP
def q(url):
    """روابط أكوام فيها عربي — لازم تتحول لـ %D8.. قبل الطلب"""
    return urllib.parse.quote(url, safe=":/?&=#%+~")


def get(url, referer=None, tries=3):
    url = q(url)
    h = dict(UA)
    if referer:
        h["Referer"] = q(referer)
    for i in range(tries):
        try:
            r = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(r, timeout=40) as f:
                d = f.read()
                if f.headers.get("Content-Encoding") == "gzip":
                    import gzip
                    d = gzip.decompress(d)
                return d.decode("utf-8", "replace")
        except Exception as e:
            if i == tries - 1:
                log("  ! get failed", url[:90], e)
                return ""
            time.sleep(2 + i * 3)
    return ""


def head_ok(url, referer=None):
    """اللينك فيه ملف فعلاً؟ بنطلب أول بايت وبنقرا الحجم الكلي — مش مجرد إن السيرفر ردّ.
    مرتين: مرة بـ Range ومرة من غيره، لأن بعض السيرفرات بترفض Range."""
    h = dict(UA)
    h["Referer"] = q(referer or "https://akwam.ss/")
    for rng in (True, False):
        hh = dict(h)
        if rng:
            hh["Range"] = "bytes=0-0"
        try:
            r = urllib.request.Request(q(url), headers=hh)
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(r, timeout=40, context=ctx) as f:
                code = f.status
                cr = f.headers.get("Content-Range") or ""
                cl = f.headers.get("Content-Length") or "0"
                m = re.search(r"/(\d+)$", cr)
                total = int(m.group(1)) if m else int(cl or 0)
                ctype = (f.headers.get("Content-Type") or "").lower()
                if code in (200, 206) and total > 5 * 1024 * 1024:
                    return True, total, ctype
        except Exception as e:
            last = str(e)[:60]
            continue
    return False, 0, ""


# ---------------------------------------------------------------- Firestore (REST)
LAST_FS_CODE = [0]    # كود آخر طلب فشل (404 = مش موجود فعلاً، غير كده = خطأ مؤقت)


def fs(path, method="GET", body=None):
    LAST_FS_CODE[0] = 0
    if not (PROJ and TOK):
        return None
    url = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents/%s" % (PROJ, path)
    data = None
    h = {"Authorization": "Bearer " + TOK}
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as f:
            return json.loads(f.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        LAST_FS_CODE[0] = e.code
        if e.code == 404:
            return None
        log("  ! fs", method, path[:60], e.code)
        return None
    except Exception as e:
        LAST_FS_CODE[0] = -1
        log("  ! fs", method, path[:60], e)
        return None


def fsv(v):
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if v is None:
        return {"nullValue": None}
    return {"stringValue": str(v)}


def fs_set(path, m, merge=True):
    if DRY:
        return True
    fields = {k: fsv(v) for k, v in m.items()}
    q = "?currentDocument.exists=true" if merge else ""
    # PATCH + updateMask = merge بدون ما نمسح باقي الحقول
    if merge:
        mask = "&".join("updateMask.fieldPaths=" + k for k in m)
        path = path + "?" + mask
    return fs(path, "PATCH", {"fields": fields})


def fs_claim(key):
    """قفل ذرّي: إنشاء مستند claims/<key> — لو موجود (409) يبقى حارس تاني أخد العمل في نفس اللحظة."""
    if DRY or not (PROJ and TOK):
        return True
    url = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents/claims?documentId=%s" % (PROJ, key)
    body = json.dumps({"fields": {"at": fsv(int(time.time() * 1000)), "by": fsv(MODE)}}).encode()
    r = urllib.request.Request(url, data=body, method="POST", headers={"Authorization": "Bearer " + TOK, "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(r, timeout=30).read()
        return True
    except urllib.error.HTTPError as e:
        if e.code == 409:
            return False
        log("  ! claim", e.code)
        return True
    except Exception as e:
        log("  ! claim", e)
        return True


def fs_unclaim(key):
    try:
        fs("claims/" + key, "DELETE")
    except Exception:
        pass


def fs_get_fields(path):
    d = fs(path)
    if not d or "fields" not in d:
        return {}
    out = {}
    for k, v in d["fields"].items():
        for t in ("stringValue", "booleanValue", "integerValue", "doubleValue"):
            if t in v:
                out[k] = v[t]
                break
        else:
            out[k] = None
    return out


DEFAULTS = {"on": True, "oldOn": False, "nameOn": True,
            "url1": "https://akwam.ss", "url2": "https://akwam.ss", "url3": "https://akwam.ss",
            "s_am": True, "s_fm": True, "s_as": True, "s_fs": True, "oldPages": "{}"}


def cfg():
    """إعدادات الحراس. لو المستند مش موجود بنعمله بقيم آمنة (الحارس واقف)، ولو الكتابة
    فشلت بنكمل بالقيم الافتراضية بدل ما الحراس يقفوا من غير سبب."""
    c = fs_get_fields("config/akwam")
    if c:
        return c
    if LAST_FS_CODE[0] != 404:
        # قراءة فشلت بخطأ مؤقت (مش "المستند مش موجود"): ممنوع نكتب القيم الافتراضية فوق إعدادات المستخدم
        for _t in range(3):
            time.sleep(3)
            c = fs_get_fields("config/akwam")
            if c:
                return c
        if LAST_FS_CODE[0] != 404:
            log("تحذير: قراءة config/akwam فشلت (خطأ مؤقت) — مش هكتب فوقه، شغال بالقيم الافتراضية في الذاكرة بس")
            return dict(DEFAULTS)
    local = os.environ.get("AKWAM_CFG_JSON") or ""
    if local:
        try:
            return json.loads(local)
        except Exception:
            pass
    fs_set("config/akwam", DEFAULTS, merge=False)
    c = fs_get_fields("config/akwam")
    if c:
        log("عملت config/akwam (الحارس واقف — شغّله من التطبيق)")
        return c
    log("تحذير: مقدرتش أكتب config/akwam — شغال بالقيم الافتراضية (أكوام، الأقسام الأربعة)")
    return dict(DEFAULTS)


def cfg_set(**kw):
    fs_set("config/akwam", kw)


# ---------------------------------------------------------------- akwam
def base_url(c):
    return ((c.get("url") or "https://akwam.ss").rstrip("/")) or "https://akwam.ss"


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = re.sub(r"[\u064B-\u0652\u0640]", "", s)
    s = s.lower()
    s = re.sub(r"[^0-9a-z\u0621-\u064A]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def cat_key(title, year, kind):
    return hashlib.sha1(("%s|%s|%s" % (norm(title), year or "", kind)).encode()).hexdigest()[:20]


def src_key(url):
    """مفتاح المصدر الفريد للعمل: (اسم المصدر + معرّف العمل في المصدر).
    أكوام: الرقم في المسار (/movie/11421/... أو /series/5743/...). المفتاح ده مش بيتغيّر لو
    المصدر غيّر الاسم، فإعادة التشغيل بتحدّث نفس المستند وماتعملش نسخة تانية."""
    host = re.sub(r"^https?://([^/]+).*$", r"\1", url or "")
    src = "akwam" if "akwam" in host else (host.split(".")[0] or "src")
    ident = ""
    m = re.search(r"/(?:movie|movies|series|episode|watch|film|post)/(\d+)", url or "")
    if m:
        ident = m.group(1)
    else:
        m = re.search(r"/(\d{2,})(?:/|$)", url or "")
        if m:
            ident = m.group(1)
    if not ident:
        # مصدر جديد بلينك من غير رقم: مفتاح التكرار من مسار الرابط نفسه (من غير اسم الدومين أو الباراميترز)
        path = re.sub(r"^https?://[^/]+", "", url or "").split("?")[0].split("#")[0].rstrip("/")
        if len(path) > 1:
            ident = "p" + hashlib.sha1(path.encode()).hexdigest()[:14]
    return src, ident


def srckey_path(src, ident):
    return "srckey/" + hashlib.sha1(("%s:%s" % (src, ident)).encode()).hexdigest()[:20]


def listing(base, sec, page):
    """روابط الأعمال في صفحة قسم + آخر صفحة"""
    u = base + SEC[sec] + "&page=%d" % page
    h = get(u)
    if not h:
        return [], 1
    ids = []
    for m in re.finditer(r'href="(https://[^/"]+/(?:movie|series)/(\d+)/[^"]*)"', h):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    ps = [int(x) for x in re.findall(r"(?:[?&]|&amp;)page=(\d+)", h)]
    return ids, (max(ps) if ps else 1)


def item_info(url):
    h = get(url)
    if not h:
        return None
    t = re.search(r"<title>(.*?)</title>", h, re.S)
    title = re.sub(r"\s*\|\s*اكوام\s*$", "", (t.group(1) if t else "").strip())
    title = re.sub(r"^فيلم\s+|^مسلسل\s+", "", title).strip()
    ym = re.search(r"\b(19|20)\d{2}\b", title) or re.search(r"\b(19|20)\d{2}\b", h[:4000])
    year = ym.group(0) if ym else ""
    kind = "series" if "/series/" in url else "movie"
    # صفحات التحميل: كل واحدة فيها جودة وحجم
    dls = []
    for m in re.finditer(r'<a[^>]+href="(https://[^/"]+/download/[^"]+)"[^>]*>(.*?)</a>', h, re.S):
        label = re.sub(r"<[^>]+>", " ", m.group(2))
        label = re.sub(r"\s+", " ", label).strip()
        sz = re.search(r"([\d.]+)\s*(GB|MB)", label, re.I)
        size = 0
        if sz:
            size = float(sz.group(1)) * (1024 if sz.group(2).upper() == "GB" else 1)
        dls.append({"page": m.group(1), "size_mb": size, "label": label[:60]})
    return {"title": title, "year": year, "kind": kind, "dls": dls, "url": url}


def direct_link(dl_page, referer):
    h = get(dl_page, referer=referer)
    if not h:
        return ""
    ls = re.findall(r"https://[a-z0-9.]*dl365s\.com/[^\"'\s<>]+\.(?:mp4|mkv|m4v)", h)
    if not ls:
        ls = re.findall(r"https://[^\"'\s<>]+\.(?:mp4|mkv|m4v)", h)
    return ls[0] if ls else ""


def qrank(link):
    l = link.lower()
    for q, r in (("2160", 5), ("4k", 5), ("1080", 4), ("720", 3), ("480", 2), ("360", 1)):
        if q in l:
            return r
    return 0


def episode_dead(item_id):
    """آخر تشغيلة fetch للحلقة دي خلصت بفشل/إلغاء ومفيش تشغيلة شغالة: يبقى لازم تتعاد (من غير تغيير لأي حلقة شغالة أو ناجحة)"""
    if not (GH and REPO):
        return False
    u = "https://api.github.com/repos/%s/actions/workflows/fetch.yml/runs?per_page=100" % REPO
    try:
        r = urllib.request.Request(u, headers={"Authorization": "Bearer " + GH, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(r, timeout=30) as f:
            d = json.loads(f.read().decode())
        mine = [x for x in d.get("workflow_runs", []) if (x.get("display_title") or "") == "fetch " + item_id]
        if not mine:
            return False
        if any(x.get("status") != "completed" for x in mine):
            return False
        return all(x.get("conclusion") in ("failure", "cancelled", "timed_out") for x in mine) and len(mine) < 4
    except Exception:
        return False


def dispatched_before(item_id):
    """fetch.yml بيسجّل عنوان التشغيلة fetch <id> — لو موجود يبقى اتبعت قبل كده"""
    if not (GH and REPO):
        return False
    u = "https://api.github.com/repos/%s/actions/workflows/fetch.yml/runs?per_page=60" % REPO
    try:
        r = urllib.request.Request(u, headers={"Authorization": "Bearer " + GH, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(r, timeout=30) as f:
            d = json.loads(f.read().decode())
        return any((x.get("display_title") or "") == "fetch " + item_id for x in d.get("workflow_runs", []))
    except Exception:
        return False


def dispatch(item_id, url, referer="", doc_path=""):
    if DRY:
        log("    [dry] dispatch", item_id, url[:70], doc_path)
        return True
    ins = {"id": item_id, "url": url, "detach": "1"}   # fetch يخرج بعد توزيع الشرائح (seg_watch بيكمل) فمايمسكش slot
    if doc_path:
        ins["doc_path"] = doc_path     # حلقة مسلسل: النشر بيكتب على مستند الحلقة، مش مستند العمل
    if PRIO:
        ins["prio"] = "1"   # بالاسم: كل المكنات للفيلم ده
    if referer:
        ins["referer"] = q(referer)      # سيرفرات الملفات بترفض من غير Referer
    body = json.dumps({"ref": "main", "inputs": ins}).encode()
    u = "https://api.github.com/repos/%s/actions/workflows/fetch.yml/dispatches" % REPO
    r = urllib.request.Request(u, data=body, method="POST",
                               headers={"Authorization": "Bearer " + GH, "Accept": "application/vnd.github+json",
                                        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=30) as f:
            return f.status in (200, 204)
    except Exception as e:
        log("    ! dispatch failed", e)
        return False


TMDB = os.environ.get("TMDB_KEY") or ""


LANGS_AR = {"ar": "العربية", "en": "الإنجليزية", "hi": "الهندية", "tr": "التركية", "ko": "الكورية", "ja": "اليابانية",
            "fr": "الفرنسية", "es": "الإسبانية", "de": "الألمانية", "it": "الإيطالية", "zh": "الصينية", "ru": "الروسية",
            "pt": "البرتغالية", "fa": "الفارسية", "ur": "الأردية", "th": "التايلاندية", "id": "الإندونيسية"}
CTRY_AR = {"EG": "مصر", "SA": "السعودية", "AE": "الإمارات", "KW": "الكويت", "LB": "لبنان", "SY": "سوريا", "JO": "الأردن",
           "MA": "المغرب", "DZ": "الجزائر", "TN": "تونس", "IQ": "العراق", "QA": "قطر", "BH": "البحرين", "OM": "عُمان",
           "PS": "فلسطين", "SD": "السودان", "LY": "ليبيا", "YE": "اليمن", "US": "الولايات المتحدة", "GB": "المملكة المتحدة",
           "FR": "فرنسا", "DE": "ألمانيا", "IT": "إيطاليا", "ES": "إسبانيا", "TR": "تركيا", "IN": "الهند", "KR": "كوريا الجنوبية",
           "JP": "اليابان", "CN": "الصين", "CA": "كندا", "AU": "أستراليا", "RU": "روسيا", "MX": "المكسيك", "BR": "البرازيل",
           "HK": "هونغ كونغ", "TH": "تايلاند", "SE": "السويد", "DK": "الدنمارك", "NO": "النرويج", "IE": "أيرلندا", "NL": "هولندا",
           "BE": "بلجيكا", "PL": "بولندا", "AR": "الأرجنتين", "NZ": "نيوزيلندا", "ZA": "جنوب أفريقيا"}


def _tm(path, **kw):
    kw["api_key"] = TMDB
    try:
        return json.loads(get("https://api.themoviedb.org/3" + path + "?" + urllib.parse.urlencode(kw)) or "{}")
    except Exception:
        return {}


def _latin(t):
    t = t or ""
    return bool(t) and sum(1 for ch in t if ch.isalpha() and ord(ch) < 0x250) >= max(1, len([c for c in t if c.isalpha()]) * 0.6)


def _pick_poster(imgs, langs):
    ps = imgs.get("posters") or []
    for lg in langs:
        cand = [x for x in ps if x.get("iso_639_1") == lg]
        if cand:
            cand.sort(key=lambda x: -(x.get("vote_average") or 0))
            return cand[0].get("file_path") or ""
    return ""


def to_ar(text):
    """Arabic text as is; otherwise automatic translation (free, no key). Returns the original if translation fails."""
    t = (text or "").strip()
    if not t or re.search(r"[\u0600-\u06FF]", t):
        return text or ""
    import urllib.parse as _up, urllib.request as _ur
    def _get(u):
        with _ur.urlopen(u, timeout=20) as f:
            return json.loads(f.read().decode())
    def _one(c):
        for cl in ("at", "gtx"):
            try:
                o = "".join(x[0] for x in _get("https://translate.googleapis.com/translate_a/single?client=%s&sl=auto&tl=ar&dt=t&q=%s" % (cl, _up.quote(c)))[0])
                if re.search(r"[\u0600-\u06FF]", o): return o
            except Exception:
                pass
        o = ""
        for m in re.findall(r"[\s\S]{1,450}(?:[.!?\n]|$)", c) or [c]:
            try:
                x = _get("https://api.mymemory.translated.net/get?langpair=en|ar&q=" + _up.quote(m))["responseData"]["translatedText"]
            except Exception:
                return ""
            if not re.search(r"[\u0600-\u06FF]", x or ""): return ""
            o += x + " "
        return o.strip()
    out = ""
    for ch in re.findall(r"[\s\S]{1,1200}(?:[.!?\n]|$)", t) or [t]:
        o = _one(ch)
        if not o:
            return text
        out += o + " "
    return out.strip()


def tmdb_full(tid, kind):
    """بيانات كاملة للتطبيق. عربي: الاسم والبوستر والأبطال بالعربي. أجنبي: الاسم والبوستر بلغته، القصة بالعربي."""
    tvk = kind in ("series", "tv")
    base = "/tv/%s" % tid if tvk else "/movie/%s" % tid
    det = _tm(base, language="ar", append_to_response="credits")
    if not det.get("id"):
        return {}
    lc = det.get("original_language") or ""
    arabic = lc == "ar"
    imgs = _tm(base + "/images", include_image_language="ar,en,%s,null" % (lc or "en"))
    orig = det.get("original_name") if tvk else det.get("original_title")
    ar_name = det.get("name") if tvk else det.get("title")
    if arabic:
        name = ar_name if ar_name else orig
        if not re.search(r"[\u0600-\u06FF]", name or "") and re.search(r"[\u0600-\u06FF]", orig or ""):
            name = orig
        poster = _pick_poster(imgs, ["ar", "en"]) or det.get("poster_path") or ""
    else:
        name = orig if _latin(orig) else ""
        if not name:
            en = _tm(base, language="en-US")
            name = (en.get("name") if tvk else en.get("title")) or orig or ar_name
        poster = _pick_poster(imgs, [lc, "en"]) or ""
        if not poster:
            poster = det.get("poster_path") or ""
    story = det.get("overview") or ""
    if not story:
        story = (_tm(base, language="en-US").get("overview") or "")
    story = to_ar(story)
    crew = [c for c in ((det.get("credits") or {}).get("cast") or []) if c.get("name") and c.get("id")][:12]
    cast = [c["name"] for c in crew]
    cast_ids = [int(c["id"]) for c in crew]
    codes = (det.get("origin_country") or []) if tvk else [c.get("iso_3166_1") for c in (det.get("production_countries") or [])]
    country = "، ".join([CTRY_AR.get(c, c) for c in codes if c][:2])
    yr = (det.get("first_air_date") if tvk else det.get("release_date")) or ""
    return {"name": name, "year": yr[:4], "poster": ("https://image.tmdb.org/t/p/w500" + poster) if poster else "",
            "story": story, "rating": round((det.get("vote_average") or 0), 1),
            "genre": "، ".join([g.get("name", "") for g in (det.get("genres") or []) if g.get("name")]),
            "country": country, "language": LANGS_AR.get(lc, lc), "cast": cast, "tmdb": det.get("id"),
            "castIds": cast_ids, "lc": lc, "seasons": (det.get("number_of_seasons") or 0) if tvk else 0,
            "section": ("ar" if arabic else "fo") + ("_series" if tvk else "_movie")}


def _norm_t(t):
    return re.sub(r"[^\w]+", "", (t or "").lower())


def tmdb_meta(title, year, kind, tid=None):
    """بيانات TMDb للعمل. tid = اللي ادمن أكّده بالكارت (دقيق). غير كده بنختار أحسن نتيجة بالاسم والسنة."""
    if not TMDB:
        return {}
    kind_k = "tv" if kind == "series" else "movie"
    if tid:
        return tmdb_full(tid, kind_k)
    q = re.sub(r"\b(19|20)\d{2}\b", "", title or "").strip()
    q = re.sub(r"(مترجم|مدبلج|كامل|HD|4K|1080p|720p)", "", q, flags=re.I).strip()
    q = re.sub(r"\s*الموس[مي]\s+\S+(\s+\S+)?\s*$", "", q).strip() or q   # "... الموسم الثاني": الموسم مش جزء من اسم TMDb
    if not q:
        return {}
    try:
        best, bs = None, -1
        for lg in ("ar", "en-US"):
            d = _tm("/search/" + kind_k, language=lg, query=q)
            for h in (d.get("results") or [])[:8]:
                nm = h.get("title") or h.get("name") or ""
                on = h.get("original_title") or h.get("original_name") or ""
                hy = (h.get("release_date") or h.get("first_air_date") or "")[:4]
                sc = 0
                if _norm_t(q) in (_norm_t(nm), _norm_t(on)): sc += 5
                elif _norm_t(q) and (_norm_t(q) in _norm_t(nm) or _norm_t(q) in _norm_t(on)): sc += 2
                if year and hy == str(year): sc += 3
                elif year and hy and abs(int(hy) - int(year)) <= 1: sc += 1
                sc += min(1.0, (h.get("popularity") or 0) / 50.0)
                if sc > bs: best, bs = h, sc
            if best and bs >= 5:
                break
        if not best or bs < 2:
            return {}
        return tmdb_full(best.get("id"), kind_k)
    except Exception as e:
        log("   ! TMDb:", str(e)[:60])
        return {}


def tmdb_candidates(name):
    """كروت للتأكيد: أقرب 4 أعمال (فيلم أو مسلسل) بالاسم اللي اتكتب"""
    out = []
    seen = set()
    for lg in ("ar", "en-US"):
        d = _tm("/search/multi", language=lg, query=name)
        for h in (d.get("results") or []):
            if h.get("media_type") not in ("movie", "tv"):
                continue
            key = (h.get("media_type"), h.get("id"))
            if key in seen:
                continue
            seen.add(key)
            out.append(key)
        if len(out) >= 4:
            break
    cards = []
    for mt, tid in out[:4]:
        m = tmdb_full(tid, mt)
        if m:
            m["kind"] = "series" if mt == "tv" else "movie"
            m["story"] = (m.get("story") or "")[:400]
            m["cast"] = (m.get("cast") or [])[:8]
            cards.append(m)
    return cards


def ensure_actors(meta):
    """بروفايل كل ممثل في actors/<id> (صورة + نبذة + ميلاد) عشان كرت الممثل وصوره يشتغلوا في التطبيق.
    بيتكتب مرة واحدة: لو المستند موجود مابنلمسوش (مفيش تكرار ولا مسح)."""
    if DRY or not TMDB:
        return
    for pid in (meta.get("castIds") or [])[:12]:
        try:
            if fs("actors/%s" % pid):
                continue
            pr = _tm("/person/%s" % pid, language="ar")
            if not pr.get("id"):
                continue
            bio = pr.get("biography") or ""
            if not bio:
                bio = _tm("/person/%s" % pid, language="en-US").get("biography") or ""
            bio = to_ar(bio); pr["place_of_birth"] = to_ar(pr.get("place_of_birth") or "")
            photo = ("https://image.tmdb.org/t/p/w185" + pr["profile_path"]) if pr.get("profile_path") else ""
            doc = {"name": pr.get("name") or "", "photo": photo, "bio": bio[:1500], "birth": pr.get("birthday") or "",
                   "place": pr.get("place_of_birth") or "", "death": pr.get("deathday") or ""}
            fs("actors/%s?currentDocument.exists=false" % pid, "PATCH", {"fields": {k: fsv(v) for k, v in doc.items()}})
        except Exception as e:
            log("   ! actor", pid, str(e)[:50])


def applog(key, text):
    """سطر في تاب السجل جوه التطبيق (التاب بيعرض مستندات pjstatus: stage + state + at)."""
    if DRY or not (PROJ and TOK):
        return
    m = "updateMask.fieldPaths=stage&updateMask.fieldPaths=state&updateMask.fieldPaths=reason&updateMask.fieldPaths=reasonAr&updateMask.fieldPaths=at"
    body = {"fields": {"stage": {"stringValue": text}, "state": {"stringValue": "ok"}, "reason": {"stringValue": ""},
                       "reasonAr": {"stringValue": ""}, "at": {"timestampValue": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}}}
    fs("pjstatus/%s?%s" % (key, m), "PATCH", body)


def retry_tmdb():
    """عناوين اتنشرت من غير بيانات TMDb: نحاول تاني تلقائي في كل تشغيلة، ولو نجح نملا الحقول الفاضية بس."""
    n = 0
    for doc_id, f in (fs_query("catalog") or []):
        if n >= 12:
            break
        if str(f.get("noTmdb")).lower() != "true":
            continue
        item_id = "ak" + doc_id[:10]
        meta = tmdb_meta(str(f.get("title") or ""), str(f.get("year") or ""), str(f.get("kind") or "movie"))
        n += 1
        if not meta or not meta.get("tmdb"):
            continue
        body = {k: meta.get(k) for k in ("poster", "story", "rating", "genre", "country", "language", "cast", "castIds", "seasons", "tmdb")}
        body["id"] = item_id
        ensure_actors(meta)
        r = subprocess.run(["node", "tools/title_refresh.mjs"], input=json.dumps(body), text=True, capture_output=True, timeout=120)
        if r.returncode == 0:
            fs_set("catalog/" + doc_id, {"noTmdb": False})
            applog("tmdbfix-" + item_id, "اتحدّثت بيانات TMDb - %s" % f.get("title"))
            log("   TMDb اتحدّث:", f.get("title"), (r.stdout or "").strip()[:60])
        else:
            log("   ! تحديث TMDb فشل:", f.get("title"), (r.stderr or r.stdout or "")[:80])


def make_title(item_id, info, meta, sec):
    """مدخل التطبيق: مستند titles/<id> مختوم بمفتاح التطبيق، مخفي لحد ما خط الأنابيب ينشر اللينكات."""
    body = {
        "id": item_id,
        # الاسم دايماً من المصدر (أكوام). TMDb بيملّي البيانات بس، وعمره ما بيغيّر الاسم
        "name": ((meta.get("name") or info["title"]) if info["kind"] == "series" else info["title"]),
        "year": (meta.get("year") or info["year"]),
        "type": info["kind"],
        "section": meta.get("section") or {"am": "ar_movie", "fm": "fo_movie", "as": "ar_series", "fs": "fo_series"}.get(sec, sec),
        "seasons": meta.get("seasons") or 0,
        "tmdb": meta.get("tmdb") or 0,
        "tmdbName": meta.get("name") or "",
        "poster": meta.get("poster") or "",
        "story": meta.get("story") or "",
        "rating": meta.get("rating") or 0,
        "genre": meta.get("genre") or "",
        "country": meta.get("country") or "",
        "language": meta.get("language") or "",
        "cast": meta.get("cast") or [],
        "castIds": meta.get("castIds") or [],
        "quality": "1080p",
        "qn": 0,
    }
    if DRY:
        log("    [dry] title", body["id"], body["name"])
        return True
    ensure_actors(meta)
    try:
        r = subprocess.run(["node", "tools/akwam_title.mjs"], input=json.dumps(body), text=True,
                           capture_output=True, timeout=120)
        out = (r.stdout or "").strip()
        log("    title:", out[:80] or (r.stderr or "")[:80])
        return r.returncode == 0
    except Exception as e:
        log("    ! title:", str(e)[:60])
        return False



def fs_query(coll, limit=200):
    """كل مستندات كولكشن (للتصحيح الذاتي: نشوف اللي اتاخد واتنشر فعلاً)"""
    if not (PROJ and TOK):
        return []
    url = ("https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents:runQuery" % PROJ)
    body = {"structuredQuery": {"from": [{"collectionId": coll}], "limit": limit}}
    r = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                               headers={"Authorization": "Bearer " + TOK, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=30) as f:
            rows = json.loads(f.read().decode() or "[]")
        out = []
        for row in rows:
            d = row.get("document")
            if not d:
                continue
            doc_id = d["name"].split("/")[-1]
            fields = {k: list(v.values())[0] for k, v in (d.get("fields") or {}).items()}
            out.append((doc_id, fields))
        return out
    except Exception as e:
        log("  ! query", coll, str(e)[:60])
        return []


def fs_del(path):
    if DRY or not (PROJ and TOK):
        return
    url = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents/%s" % (PROJ, path)
    r = urllib.request.Request(url, method="DELETE", headers={"Authorization": "Bearer " + TOK})
    try:
        urllib.request.urlopen(r, timeout=20)
    except Exception:
        pass


def reconcile():
    """تصحيح ذاتي: كل اللي في الكتالوج بيتشاف على الحقيقة."""
    rows = fs_query("catalog")
    if not rows:
        return
    fixed = 0
    for doc_id, f in rows:
        if str(f.get("state")) == "done":
            continue
        item_id = "ak" + doc_id[:10]
        st = fs_get_fields("pjstatus/" + item_id)
        state = str(st.get("state") or "")
        title = fs_get_fields("titles/" + item_id)
        if title and str(title.get("published")).lower() == "true":
            fs_set("catalog/" + doc_id, {"state": "done"})
            fixed += 1
            continue
        if state in ("failed", "error") or (state == "ok" and not title):
            fs_del("catalog/" + doc_id)
            fixed += 1
    if fixed:
        log("تصحيح ذاتي: ظبطت %d عمل في الكتالوج" % fixed)

AR_ORD = {"الاول": 1, "الأول": 1, "الثاني": 2, "الثالث": 3, "الرابع": 4,
          "الخامس": 5, "السادس": 6, "السابع": 7, "الثامن": 8, "التاسع": 9, "العاشر": 10}


def series_season(url, html):
    """رقم الموسم من رابط/وصف صفحة المسلسل عند المصدر."""
    txt = (url or "") + " " + (html or "")[:4000]
    for k, v in AR_ORD.items():
        if re.search(r"الموسم[- _]*" + k, txt):
            return v
    m = re.search(r"(?:season|الموسم)[- _]*([0-9]{1,2})", txt, re.I)
    return int(m.group(1)) if m else 1


def series_episodes(url):
    """حلقات المسلسل من صفحته: (موسم، رقم الحلقة، اسم، صفحة الحلقة). مفتاح الحلقة = موسم+رقم."""
    h = get(url)
    if not h:
        return []
    season = series_season(url, h)
    found = {}
    for m in re.finditer(r'href="(https://[^"]*/episode/[^"]+)"', h):
        u = m.group(1)
        slug = urllib.parse.unquote(u.rsplit("/", 1)[-1])
        n = None
        mm = re.search(r"(?:الحلقة|episode)[- _]*([0-9]+)", slug, re.I)
        if mm:
            n = int(mm.group(1))
        if n is None:
            mm = re.search(r"([0-9]+)$", slug)
            if mm:
                n = int(mm.group(1))
        if not n:
            continue
        found.setdefault(n, {"season": season, "number": n, "name": "", "url": u})
    return [found[k] for k in sorted(found)]


def pick_best(info):
    """أحسن لينك تحميل حقيقي من صفحة (فيلم أو حلقة): أكبر ملف بيفتح."""
    dls = sorted(info.get("dls") or [], key=lambda d: -d["size_mb"])[:5]
    best, size = None, 0
    for d in dls:
        l = direct_link(d["page"], info["url"])
        if not l:
            continue
        ok, total, ctype = head_ok(l, referer=info["url"])
        if ok and (total > size or (total == size and qrank(l) > (qrank(best["link"]) if best else -1))):
            best, size = {"link": l, "q": qrank(l), "page": d["page"]}, total
        time.sleep(1)
    return best, size


def find_series_doc(info, meta):
    """نفس المسلسل بدون تكرار: (1) مفتاح المصدر (2) الاسم+السنة (3) TMDb id للموسم الجديد."""
    src, ident = src_key(info.get("url", ""))
    if ident:
        prev = fs_get_fields(srckey_path(src, ident))
        if prev.get("titleId"):
            return str(prev["titleId"]), "srckey"
    k = cat_key(info["title"], info["year"], info["kind"])
    if fs_get_fields("catalog/" + k):
        return "ak" + k[:10], "catalog"
    tid = int(meta.get("tmdb") or 0) if meta else 0
    if tid:
        for doc_id, f in (fs_query("catalog") or []):
            if str(f.get("kind")) == "series" and str(f.get("tmdb") or "") == str(tid):
                return "ak" + doc_id[:10], "tmdb"
    return "", ""


def ep_have(item_id):
    """حلقات المسلسل عندنا: {(موسم، رقم): منشورة؟} من subcollection الحلقات (منشورة = فيها لينك play)."""
    out = {}
    tok = ""
    for _ in range(10):
        d = fs("titles/%s/episodes?pageSize=300%s" % (item_id, ("&pageToken=" + tok) if tok else ""))
        if not d:
            break
        for doc in d.get("documents", []):
            m = re.match(r"s(\d+)e(\d+)$", doc["name"].rsplit("/", 1)[-1])
            if m:
                out[(int(m.group(1)), int(m.group(2)))] = any(str(k).startswith("play") for k in (doc.get("fields") or {}))
        tok = d.get("nextPageToken") or ""
        if not tok:
            break
    return out


def season_need(tmdb_id, season):
    """عدد حلقات الموسم حسب TMDb (0 = مجهول)."""
    try:
        d = _tm("/tv/%s/season/%d" % (tmdb_id, season), language="en-US")
        return len(d.get("episodes") or [])
    except Exception:
        return 0


def take_series(info, sec):
    """مسلسل: مستند عمل واحد لكل مسلسل (published يتقلب مع أول حلقة) + مستند وتنزيل لكل حلقة جديدة بس.
    التكرار ممنوع على 3 مستويات: مفتاح مصدر الحلقة، حلقة (موسم+رقم) موجودة، claim ذري."""
    eps = series_episodes(info["url"])
    if not eps:
        log("   ! مفيش حلقات مقروءة من صفحة المسلسل:", info["title"])
        return "none"
    meta = {}
    for _try in range(4):
        meta = tmdb_meta(info["title"], info["year"], info["kind"], tid=(NAME_TID if PRIO and NAME_TID else None))
        if meta and meta.get("tmdb") and meta.get("poster") and meta.get("name"):
            break
        time.sleep(6)
    item_id, how = find_series_doc(info, meta)
    if not item_id and not (meta and meta.get("tmdb") and meta.get("poster") and meta.get("name")):
        log("   ! TMDb ناقص لـ", info["title"], "- المسلسل مش هيتنشر لحد ما بياناته تكمل (بوستر+اسم+سنة+نوع)، هنحاول في التشغيلة الجاية")
        applog("wait-tmdb-ak" + cat_key(info["title"], info["year"], info["kind"])[:10], "مسلسل مستني بيانات TMDb كاملة قبل النشر - %s" % info["title"])
        return "none"
    k = cat_key(info["title"], info["year"], info["kind"])
    if item_id:
        log("   = مسلسل موجود (%s): %s" % (how, item_id))
    else:
        item_id = "ak" + k[:10]
        make_title(item_id, info, meta, sec)
    # الترتيب إجباري: موسم أحدث ما ينزلش قبل ما اللي قبله يكتمل (كل حلقاته منشورة)، والحلقات جوه الموسم بالترتيب بدون فجوات
    cur_season = eps[0]["season"]
    have_map = ep_have(item_id) if how else {}
    if cur_season > 1:
        tmid = int((meta or {}).get("tmdb") or 0)
        for ps in range(1, cur_season):
            got = sorted(n for (sn, n), pub in have_map.items() if sn == ps and pub)
            allhave = sorted(n for (sn, n) in have_map if sn == ps)
            need = season_need(tmid, ps) if tmid else 0
            ok = bool(got) and got == allhave and (got == list(range(1, len(got) + 1))) and (need == 0 or len(got) >= need)
            if not ok:
                log("   = مسلسل %s موسم %d مستني: موسم %d مش كامل عندنا (منشور %d من %s) - الترتيب إجباري" % (info["title"], cur_season, ps, len(got), need or "؟"))
                applog("order-wait-%s-s%d" % (item_id, cur_season), "موسم %d متأجل لحد ما موسم %d يكمل - %s" % (cur_season, ps, info["title"]))
                return "none"
    ssrc, sident = src_key(info["url"])
    if sident and not DRY:
        fs_set(srckey_path(ssrc, sident), {"src": ssrc, "ident": sident, "titleId": item_id,
                                            "name": info["title"], "at": int(time.time() * 1000)}, merge=False)
    n_new, have = 0, 0
    if os.environ.get("EP_LIMIT"):
        eps = eps[:int(os.environ["EP_LIMIT"])]    # تجربة: أول N حلقات بس
    expect = 1
    for e in eps:
        if e["number"] != expect:
            log("   ! فجوة في ترتيب الحلقات عند المصدر: متوقع %d لقيت %d - هقف هنا (الترتيب إجباري)" % (expect, e["number"]))
            applog("order-gap-%s-s%d" % (item_id, e["season"]), "حلقة %d ناقصة عند المصدر، وقفنا عندها - %s" % (expect, info["title"]))
            break
        expect += 1
        sk = "s%02de%03d" % (e["season"], e["number"])
        ep_id = "%s%s" % (item_id, sk)
        doc = "titles/%s/episodes/%s" % (item_id, sk)
        es, eident = src_key(e["url"])
        epath = srckey_path(es, "ep" + (eident or hashlib.sha1(e["url"].encode()).hexdigest()[:8]))
        edoc = fs_get_fields(doc)
        if any(str(k).startswith("play") for k in edoc):
            have += 1
            continue    # الحلقة منشورة فعلاً (لينك تشغيل موجود): مفيش إعادة تنزيل
        if fs_get_fields(epath).get("epId") or (edoc.get("createdAt") and dispatched_before(ep_id)):
            if episode_dead(ep_id):
                log("   ~ حلقة %s: التشغيلة السابقة فشلت، هتتعاد (الشرائح الخالصة بتتستخدم تاني)" % sk)
                fs_unclaim(ep_id)
            else:
                have += 1
                continue
        einfo = item_info(e["url"])
        best, size = pick_best(einfo) if einfo else (None, 0)
        if not best:
            log("   ! حلقة %s: مفيش لينك شغال، هتتأجل وبعدها مش هننزل (الترتيب إجباري)" % sk)
            break
        if not fs_claim(ep_id):
            break
        body = json.dumps({"titleId": item_id, "season": e["season"], "number": e["number"],
                           "name": "", "quality": "1080p"})
        if not DRY:
            r = subprocess.run(["node", "tools/episode_doc.mjs"], input=body, text=True,
                               capture_output=True, env=dict(os.environ))
            if r.returncode != 0:
                log("   ! مستند الحلقة فشل:", sk, (r.stderr or "")[:120])
                fs_unclaim(ep_id)
                break
        if not dispatch(ep_id, best["page"], e["url"], doc_path=doc):
            fs_unclaim(ep_id)
            break
        fs_set(epath, {"epId": ep_id, "title": item_id, "at": int(time.time() * 1000)}, merge=False)
        n_new += 1
        time.sleep(1)
    fs_set("catalog/" + k, {"title": info["title"], "year": info["year"], "kind": info["kind"],
                            "src": sec, "page": info["url"], "eps": len(eps), "tmdb": int(meta.get("tmdb") or 0) if meta else 0, "noTmdb": not meta,
                            "at": int(time.time() * 1000), "state": "queued"}, merge=False)
    log("   + مسلسل:", info["title"], "— على المصدر", len(eps), "حلقة، موجودة عندنا", have, "، ناقصة وهتتنزل", n_new)
    return "new" if n_new else "dup"


def take(info, sec):
    """عمل واحد: كتالوج → أعلى جودة → تأكيد الملف → إرسال للمهام"""
    if info.get("kind") == "series":
        return take_series(info, sec)
    # 1) مفتاح المصدر الأول: نفس العمل من نفس المصدر = نفس المستند، مهما اتغيّر اسمه
    src, ident = src_key(info.get("url", ""))
    spath = srckey_path(src, ident) if ident else ""
    if spath:
        prev = fs_get_fields(spath)
        if prev.get("titleId"):
            log("   = نفس عمل المصدر (%s #%s) — موجود، تحديث مش إنشاء" % (src, ident))
            return "dup"
    # 2) مفتاح الاسم/السنة كخط دفاع تاني
    k = cat_key(info["title"], info["year"], info["kind"])
    if fs_get_fields("catalog/" + k):
        log("   = مكرر:", info["title"], info["year"], "— اتاخد قبل كده")
        if spath and ident:
            fs_set(spath, {"src": src, "ident": ident, "at": int(time.time() * 1000)})
        return "dup"
    if not info["dls"]:
        log("   ! مفيش صفحات تحميل:", info["title"])
        return "none"
    # أعلى جودة = أكبر ملف حقيقي بيفتح. الحجم هو الإشارة الأصدق (بعض السيرفرات بتحط الجودة
    # في الاسم وبعضها لأ)، وترتيب الجودة بيكسر التعادل.
    dls = sorted(info["dls"], key=lambda d: -d["size_mb"])[:5]
    best, link, size = None, "", 0
    for d in dls:
        l = direct_link(d["page"], info["url"])
        if not l:
            continue
        ok, total, ctype = head_ok(l, referer=info["url"])
        if ok and (total > size or (total == size and qrank(l) > (qrank(best["link"]) if best else -1))):
            best, link, size = {"link": l, "q": qrank(l), "page": d["page"]}, l, total
        time.sleep(1)
    if not best:
        log("   ! اللينك مش شغال:", info["title"])
        return "dead"
    if dispatched_before("ak" + k[:10]):
        log("   = اتبعت قبل كده:", info["title"])
        return "dup"
    item_id = "ak" + k[:10]
    if not fs_claim(k):
        log("   = حارس تاني أخد نفس العمل في نفس اللحظة:", info["title"])
        return "dup"
    meta = tmdb_meta(info["title"], info["year"], info["kind"], tid=(NAME_TID if PRIO and NAME_TID else None))
    if not meta:
        log("   ! TMDb ما رجّعش بيانات لـ", info["title"], "- هيتنشر بالاسم بس")
        applog("nodata-" + item_id, "نُشر بدون بيانات TMDb - %s" % info["title"])
    make_title(item_id, info, meta, sec)
    if not dispatch(item_id, best["page"], info["url"]):
        fs_unclaim(k)
        return "err"
    fs_set("catalog/" + k, {"title": info["title"], "year": info["year"], "kind": info["kind"],
                            "src": sec, "link": link, "page": best["page"], "size": size, "noTmdb": not meta,
                            "at": int(time.time() * 1000), "state": "queued"})
    if spath and ident:
        fs_set(spath, {"src": src, "ident": ident, "titleId": item_id,
                       "name": info["title"], "at": int(time.time() * 1000)})
    log("   + اتاخد:", info["title"], info["year"], "—", round(size / 1048576), "MB —", link[:60])
    return "new"


# ---------------------------------------------------------------- مصدر جديد بيتعلم لوحده
def learn(sample):
    """من لينك واحد بنطلع بصمة المصدر: دومين الملفات والامتداد.
    بعد كده أي مصدر بنحطه في config/akwam.url بيتفهم بنفس البصمة، فمش لازم كود جديد لكل موقع."""
    if not sample:
        return {}
    try:
        u = urllib.parse.urlparse(sample)
        host = u.netloc
        parts = host.split(".")
        root = ".".join(parts[-2:]) if len(parts) >= 2 else host
        ext = (u.path.rsplit(".", 1)[-1] if "." in u.path else "mp4").lower()
        return {"host": root, "ext": ext, "sample": sample}
    except Exception:
        return {}


def root_of(url):
    n = urllib.parse.urlparse(url).netloc.split(".")
    return ".".join(n[-2:]) if len(n) >= 2 else urllib.parse.urlparse(url).netloc


def generic_pages(base, sig, pages=3):
    """لما المصدر مش أكوام: بنمشي على صفحات القائمة ونجمع روابط الأعمال اللي على نفس الموقع"""
    out = []
    rb = root_of(base)
    for p in range(1, pages + 1):
        u = base if p == 1 else base + ("&" if "?" in base else "?") + "page=%d" % p
        h = get(u)
        if not h:
            continue
        for m in re.finditer(r'href="(https?://[^"]+)"', h):
            x = m.group(1)
            if root_of(x) != rb:
                continue
            path = urllib.parse.urlparse(x).path
            if re.search(r"/(movie|movies|series|watch|film|post|video|episode)/", path) or re.search(r"/\d{3,}", path):
                if x not in out:
                    out.append(x)
        time.sleep(1)
    return out


def generic_direct(page_url, sig):
    """من صفحة العمل: أول لينك مطابق لبصمة المصدر (نفس دومين الملفات ونفس الامتداد)"""
    h = get(page_url)
    if not h:
        return ""
    cand = []
    for m in re.finditer(r'https?://[^"\'\s<>]+', h):
        x = m.group(0)
        if root_of(x) != sig.get("host", ""):
            continue
        if not x.lower().split("?")[0].endswith("." + sig.get("ext", "mp4")):
            continue
        cand.append(x)
    return cand[0] if cand else ""


def take_generic(page_url, sig, sec):
    info = item_info(page_url)
    if not info:
        return "err"
    k = cat_key(info["title"], info["year"], info["kind"])
    if fs_get_fields("catalog/" + k):
        log("   = مكرر:", info["title"])
        return "dup"
    link = generic_direct(page_url, sig)
    if not link:
        log("   ! مفيش لينك مطابق للبصمة:", info["title"])
        return "none"
    ok, total, _ = head_ok(link, referer=page_url)
    if not ok:
        log("   ! اللينك مش شغال:", info["title"])
        return "dead"
    gsrc, gident = src_key(page_url)
    if gident and fs_get_fields(srckey_path(gsrc, gident)).get("titleId"):
        log("   = نفس عمل المصدر — موجود:", info["title"])
        return "dup"
    if dispatched_before("ak" + k[:10]):
        log("   = اتبعت قبل كده:", info["title"])
        return "dup"
    if not fs_claim(k):
        log("   = حارس تاني أخد نفس العمل:", info["title"])
        return "dup"
    gmeta = tmdb_meta(info["title"], info["year"], info["kind"])
    if not gmeta:
        log("   ! TMDb ما رجّعش بيانات لـ", info["title"], "- هيتنشر بالاسم بس، بدون بوستر/وصف/تقييم/كاست")
        applog("nodata-ak" + k[:10], "نُشر بدون بيانات TMDb - %s" % info["title"])
    make_title("ak" + k[:10], info, gmeta, sec)
    if not dispatch("ak" + k[:10], link, page_url):
        fs_unclaim(k)
        return "err"
    if gident:
        fs_set(srckey_path(gsrc, gident), {"src": gsrc, "ident": gident, "titleId": "ak" + k[:10],
                                            "name": info["title"], "at": int(time.time() * 1000)}, merge=False)
    fs_set("catalog/" + k, {"title": info["title"], "year": info["year"], "kind": info["kind"],
                            "src": sec, "link": link, "size": total, "noTmdb": not gmeta,
                            "at": int(time.time() * 1000), "state": "queued"})
    log("   + اتاخد:", info["title"], "—", round(total / 1048576), "MB")
    return "new"


def preflight(c):
    """كل تشغيلة بتفحص نفسها: القاعدة بتكتب؟ GitHub بيرد؟ المصدر شغال؟
    أي حاجة واقعة بتتسجل والحراس بيكملوا باللي شغال بدل ما يقفوا."""
    st = {}
    if not (PROJ and TOK):
        st["db"] = "no token"
    else:
        fs_set("config/akwam", {"beat": int(time.time() * 1000)})
        st["db"] = "ok" if fs_get_fields("config/akwam").get("beat") else "read-back failed"
    if GH and REPO:
        try:
            r = urllib.request.Request("https://api.github.com/repos/" + REPO,
                                       headers={"Authorization": "Bearer " + GH, "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(r, timeout=20) as f:
                st["gh"] = "ok" if f.status == 200 else str(f.status)
        except Exception as e:
            st["gh"] = str(e)[:40]
    else:
        st["gh"] = "no token"
    log("فحص ذاتي:", json.dumps(st, ensure_ascii=False))
    if st.get("db") != "ok" and not DRY:
        log("تحذير: القاعدة مش بتكتب — الكتالوج مش هيتمسك، فممكن يتكرر. مش هكمّل من غير كتالوج.")
        return False
    return True


def main():
    c = cfg()
    if not c:
        log("config/akwam مش موجود")
        return 0
    gk = {"auto": "1", "old": "3", "name": "2"}.get(MODE, "1")
    gurl = (c.get("url" + gk) or c.get("url") or "https://akwam.ss").rstrip("/")
    base = gurl
    sig = learn((c.get("sample" + gk) or c.get("sample") or "").strip())
    akwam_src = root_of(base) == "akwam.ss"
    if not akwam_src and not sig:
        log("مصدر جديد من غير لينك نموذج — حط لينك واحد من المصدر في خانة sample وأنا أتعلمه")
        return 0
    force = os.environ.get("FORCE") == "1"
    on = c.get("on") is True or c.get("on") == "true" or (force and MODE == "auto")
    old_on = c.get("oldOn") is True or c.get("oldOn") == "true" or (force and MODE == "old")
    name_on = c.get("nameOn") is True or c.get("nameOn") == "true" or (force and MODE == "name")
    req = (c.get("nameReq") or "").strip()
    if MODE != "card":
        try:
            retry_tmdb()      # عناوين ناقصة بيانات TMDb: محاولة تلقائية في كل تشغيلة، من أي حارس
        except Exception as e:
            log("! إعادة TMDb:", str(e)[:80])

    if MODE == "repair":
        # ONLY_URL = "<titleId>|<TMDb search name>|<year or empty>" : يصلّح مستند مسلسل اتنشر ناقص (TMDb كامل + قسم من TMDb + اسم كامل + حلقات من غير اسم مكرر)
        rid, rq, ry = (os.environ.get("ONLY_URL", "||").split("|") + ["", "", ""])[:3]
        meta = {}
        for _try in range(5):
            meta = tmdb_meta(rq, ry, "series")
            if meta and meta.get("tmdb") and meta.get("poster") and meta.get("name"):
                break
            time.sleep(6)
        if not (meta and meta.get("tmdb") and meta.get("poster") and meta.get("name")):
            log("REPAIR فشل: TMDb ناقص لـ", rq)
            return 1
        ensure_actors(meta)
        patch = {k: meta.get(k) for k in ("name", "year", "poster", "story", "rating", "genre", "country", "language", "cast", "castIds", "seasons", "tmdb", "section")}
        patch["tmdbName"] = meta.get("name")
        patch["type"] = "series"
        r = subprocess.run(["node", "tools/title_fix.mjs", rid, json.dumps(patch, ensure_ascii=False)], capture_output=True, text=True, timeout=120)
        log("REPAIR title:", (r.stdout or r.stderr or "").strip()[:200])
        r = subprocess.run(["node", "tools/ep_fix.mjs", rid, json.dumps({"name": ""})], capture_output=True, text=True, timeout=120)
        log("REPAIR proof:\n" + (r.stdout or r.stderr or "").strip()[:3000])
        for doc_id, f in (fs_query("catalog") or []):
            if "ak" + doc_id[:10] == rid:
                fs_set("catalog/" + doc_id, {"noTmdb": False, "tmdb": int(meta.get("tmdb") or 0)})
        applog("repair-" + rid, "اتصلّح مستند المسلسل (بوستر/قسم/اسم/حلقات) - %s" % meta.get("name"))
        return 0

    if MODE == "find":
        qq = os.environ.get("ONLY_URL", "")
        seen = set()
        for u in [base + "/search?q=" + urllib.parse.quote(qq), base + "/series?q=" + urllib.parse.quote(qq)] + [str(f.get("page")) for _, f in (fs_query("catalog") or []) if qq.lower() in str(f.get("title", "")).lower() and f.get("page")]:
            h = get(u) or ""
            log("FIND page", u[:90], "len", len(h))
            for m in re.finditer(r'href="(https://[^"]*/series/\d+/[^"]*)"', h):
                if m.group(1) not in seen:
                    seen.add(m.group(1))
                    log("FIND", urllib.parse.unquote(m.group(1))[:150])
        return 0

    if MODE == "show":
        r = subprocess.run(["node", "tools/ep_fix.mjs", os.environ.get("ONLY_URL", ""), "{}"], capture_output=True, text=True, timeout=120)
        log("SHOW:\n" + (r.stdout or r.stderr or "").strip()[:3000])
        return 0

    if MODE == "tmdbfix":
        rows = [x for x in (fs_query("catalog") or []) if str(x[1].get("noTmdb")).lower() == "true"]
        log("TMDB-FIX catalog rows without TMDb:", len(rows), "of", len(fs_query("catalog") or []))
        return 0

    if MODE == "cfgdump":
        for k in sorted(c):
            if not re.search(r"token|key|secret|pass|cards", k, re.I):
                log("CFG", k, "=", str(c[k])[:120])
        return 0

    if MODE == "series_watch":
        # كشف حلقات جديدة لمسلسلات منشورة (نفس الحارس، نفس منع التكرار). ONLY_URL = تجربة مسلسل واحد بعينه.
        only = os.environ.get("ONLY_URL", "").strip()
        urls = [only] if only else [str(f.get("page")) for _, f in (fs_query("catalog") or [])
                                    if str(f.get("kind")) == "series" and f.get("page")]
        if not only and not _series_on():
            log("المسلسلات مقفولة (series_enabled=false) — مفيش كشف حلقات")
            return 0
        added = 0
        for u in urls:
            info = item_info(u)
            if info:
                if take(info, "as") == "new":
                    added += 1
            time.sleep(0.5)
        log("series_watch خلص، مسلسلات فيها حلقات جديدة:", added)
        return 0

    if MODE == "card":
        # الخطوة الأولى بالاسم: كروت TMDb للتأكيد في التطبيق. مفيش تحميل هنا.
        if not req:
            log("مفيش طلب بالاسم")
            return 0
        cards = tmdb_candidates(req)
        log("كروت TMDb للتأكيد:", len(cards))
        cfg_set(nameCards=json.dumps(cards, ensure_ascii=False), nameState=("pick" if cards else "nocard"),
                lastNote=("اختار العمل الصح من الكروت" if cards else "مالقيتش على TMDb: %s" % req))
        return 0

    def _confirmed():
        try:
            return str(c.get("nameState")) == "queued" and int(c.get("nameTmdb") or 0) > 0
        except Exception:
            return False
    if MODE == "name" or (name_on and req and _confirmed()):
        if not req:
            log("مفيش طلب بالاسم")
            return 0
        if not _confirmed():
            log("بالاسم: مفيش تنزيل قبل ما تأكد الكارت — الحالة:", c.get("nameState"), "— مستني اختيارك")
            return 0
        log("حارس بالاسم:", req)
        global NAME_TID
        try:
            NAME_TID = int(c.get("nameTmdb") or 0) or None
        except Exception:
            NAME_TID = None
        alts = [req]
        if NAME_TID:
            cm = tmdb_full(NAME_TID, "series" if str(c.get("nameKind")) == "series" else "movie")
            for x in (cm.get("name"),):
                if x and x not in alts:
                    alts.append(x)
            log("بيانات TMDb المؤكدة:", cm.get("name"), cm.get("year"))
        cfg_set(nameState="running")
        found = 0
        want_year = str((cm.get("year") if NAME_TID else "") or "").strip()[:4]
        want_kind = "series" if str(c.get("nameKind")) == "series" else "movie"
        fallback = None
        taken = False
        for sec in ("am", "fm", "as", "fs"):
            if (sec in ("as", "fs")) != (want_kind == "series"):
                continue    # الكارت المؤكد نوعه معروف: فيلم يدور في أقسام الأفلام، مسلسل في المسلسلات
            if sec not in SEC:
                log("  تخطّيت", {"am": "أفلام عربي", "fm": "أفلام أجنبي", "as": "مسلسلات عربي", "fs": "مسلسلات أجنبي"}[sec], "— المسلسلات لسه مقفولة في الكود")
                continue
            if not (c.get("s_" + sec) is True or c.get("s_" + sec) == "true"):
                log("  تخطّيت", SEC_AR[sec], "— القسم مقفول من اختيارك")
                continue
            ids, _ = listing(base, sec, 1)
            for u in ids[:60]:
                info = item_info(u)
                if info and any(norm(a) in norm(info["title"]) for a in alts if norm(a)):
                    if not want_year or str(info.get("year") or "")[:4] == want_year:
                        log("  مطابقة بالسنة:", info["title"], info.get("year"), "—", SEC_AR[sec])
                        r = take(info, sec)
                        found += 1
                        taken = True
                        break
                    if fallback is None:
                        fallback = (info, sec)
                time.sleep(0.5)
            if taken:
                break
        if not taken and fallback:
            info, sec = fallback
            log("  مفيش نسخة بنفس السنة (%s) — أخدت أقرب اسم: %s سنة %s من %s (%s). راجعها لو غلط" % (
                want_year, info["title"], info.get("year") or "؟", SEC_AR[sec], info["url"].split("/")[2]))
            take(info, sec)
            found += 1
        cfg_set(nameState="done" if found else "failed",
                lastNote=("الاسم: %s" % req) if found else ("مالقيتش: %s" % req))
        log("خلص وضع الاسم، نتائج:", found)
        return 0

    def run_old(cap):
        log("حارس القديم (حد %d أعمال جديدة)" % cap)
        total_new = 0
        pages = c.get("oldPages") or {}
        for sec in SEC:
            if not (c.get("s_" + sec) is True or c.get("s_" + sec) == "true"):
                continue
            p = int(pages.get(sec) or 1) if isinstance(pages, dict) else 1
            ids, last = listing(base, sec, p)
            log(" ", SEC_AR[sec], "صفحة", p, "من", last, "—", len(ids), "عمل")
            for u in ids:
                if total_new >= cap:
                    break
                try:
                    info = item_info(u)
                    if not info:
                        continue
                    if take(info, sec) == "new":
                        total_new += 1
                except Exception as e:
                    log("   ! خطأ في العمل، بنكمل اللي بعده:", str(e)[:80])
                time.sleep(0.5)
            if total_new >= cap:
                break
            pages[sec] = (p % max(last, 1)) + 1
        cfg_set(oldPages=json.dumps(pages), oldDone=int(c.get("oldDone") or 0) + total_new,
                oldTotal=int(c.get("oldTotal") or 0), lastAt=int(time.time() * 1000),
                lastAdded=total_new)
        log("خلص القديم، جديد:", total_new)
        return 0

    if MODE == "old":
        return run_old(min(MAX_ITEMS, 3))
    if MODE == "auto" and old_on and not on:
        return run_old(3)

    if not on:
        log("الحارس واقف")
        return 0
    if PRIO == 0 and name_on and (c.get("nameState") in ("queued", "running") or False):
        log("فيه طلب بالاسم شغال — الحارس التلقائي بيسيب المكنات له")
        return 0
    if not preflight(c):
        cfg_set(lastAt=int(time.time() * 1000), lastNote="الكتالوج مش شغال — وقفت من غير ما أنزّل حاجة")
        return 0
    try:
        reconcile()
    except Exception as e:
        log("! تصحيح ذاتي:", str(e)[:80])

    log("حارس الجديد" + ("" if akwam_src else " — مصدر متعلم: " + str(sig.get("host"))))
    total_new, seen = 0, 0
    CAP = min(MAX_ITEMS, 6)    # أقصى 6 أعمال جديدة في الدورة (المستخدم ضاعف الحد من 3 لـ6 الساعة 4:14)
    if akwam_src and _series_on() and not os.environ.get("ONLY_URL"):
        # أولوية للمسلسلات الناقصة (موسم/حلقات لسه ما نزلتش بالترتيب) قبل أي فيلم جديد
        for _, f in (fs_query("catalog") or []):
            if total_new >= CAP:
                break
            if str(f.get("kind")) != "series" or not f.get("page"):
                continue
            try:
                info = item_info(str(f.get("page")))
                if info and take(info, "as") == "new":
                    total_new += 1
                    log("   (أولوية مسلسل ناقص)", info["title"])
            except Exception as e:
                log("   ! مسلسل ناقص:", str(e)[:80])
    if not akwam_src:
        for sec in [k for k in SEC if (c.get("s_" + k) is True or c.get("s_" + k) == "true")]:
            for u in generic_pages(base, sig, MAX_PAGES):
                if total_new >= MAX_ITEMS:
                    break
                seen += 1
                if take_generic(u, sig, sec) == "new":
                    total_new += 1
                time.sleep(0.5)
            break
        cfg_set(lastAt=int(time.time() * 1000), lastSeen=seen, lastAdded=total_new,
                sig=json.dumps(sig), lastNote="" if total_new else "مفيش جديد")
        log("خلص (مصدر متعلم)، شاف %d وضاف %d" % (seen, total_new))
        return 0
    # two passes: first at most 2 new works per section (so every section, series first, gets its share), then fill up to CAP
    for QUOTA in (2, CAP):
        for sec in SEC:
            if not (c.get("s_" + sec) is True or c.get("s_" + sec) == "true"):
                continue
            sec_start = total_new
            for page in range(1, MAX_PAGES + 1):
                ids, last = listing(base, sec, page)
                if os.environ.get("ONLY_URL"):   # تجربة: الحارس التلقائي يعالج عمل واحد بعينه بس
                    ids = [os.environ["ONLY_URL"]] if (sec == list(SEC)[0] and page == 1) else []
                log(" ", SEC_AR[sec], "صفحة", page, "—", len(ids), "عمل")
                for ui, u in enumerate(ids):
                    if total_new >= CAP or total_new - sec_start >= QUOTA:
                        left = len(ids) - ui
                        log("   = متأجل لحد الدورة الجاية: %d عمل (الحد %d أعمال جديدة في الدورة)" % (left, CAP))
                        applog("defer-%d" % int(time.time() // 600), "متأجل لحد الدورة الجاية: %d عمل (الحد %d في الدورة)" % (left, CAP))
                        break
                    seen += 1
                    try:
                        info = item_info(u)
                        if not info:
                            continue
                        if take(info, sec) == "new":
                            total_new += 1
                    except Exception as e:
                        log("   ! خطأ في العمل، بنكمل اللي بعده:", str(e)[:80])
                    time.sleep(0.5)
                if total_new >= CAP or total_new - sec_start >= QUOTA or page >= last:
                    break
    cfg_set(lastAt=int(time.time() * 1000), lastSeen=seen, lastAdded=total_new,
            lastNote="" if total_new else "مفيش جديد", health=int(time.time() * 1000))
    log("خلص، شاف %d وضاف %d" % (seen, total_new))
    if MODE == "auto" and old_on and total_new < CAP:
        return run_old(CAP - total_new)    # القديم بيكمل في نفس الدورة بالباقي من الحد (نفس take والـclaims: مفيش تكرار)
    return 0


if __name__ == "__main__":
    sys.exit(main())
