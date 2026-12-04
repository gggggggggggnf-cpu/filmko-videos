"""adapter أكوام: الاسم والسنة والنوع من صفحة العمل نفسها (المصدر)، والباقي بيملّيه TMDb في make_title.
مفيش أي حاجة هنا بتخص التنزيل — التنزيل في tools/dl.sh المشترك."""
import re

AR = re.compile(r"[\u0600-\u06FF]")


def get_item(url, fetch_html, cfg):
    h = fetch_html(url)
    if not h:
        return {}
    t = ""
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', h, re.I)
    if m:
        t = m.group(1)
    if not t:
        m = re.search(r"<title[^>]*>([^<]+)", h, re.I)
        t = m.group(1) if m else ""
    t = re.sub(r"\s*[|\-–]\s*(أكوام|akwam).*$", "", t, flags=re.I).strip()
    t = re.sub(r"^(مشاهدة|تحميل)\s+", "", t).strip()
    t = re.sub(r"\s+(مترجم|مدبلج|كامل).*$", "", t).strip()
    year = ""
    m = re.search(r"\((19|20)\d{2}\)", t) or re.search(r"\b(19|20)\d{2}\b", t)
    if m:
        year = m.group(0).strip("()")
        t = t.replace("(" + year + ")", "").strip()
    kind = "series" if re.search(r"/(series|serie)/", url) or re.search(r"(مسلسل|حلقة)", h[:6000]) else "movie"
    arabic = bool(AR.search(t))
    return {"name": t, "year": year, "kind": kind,
            "section": ("ar" if arabic else "fo") + ("_series" if kind == "series" else "_movie"),
            "source": "akwam"}
