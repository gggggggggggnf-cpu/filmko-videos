"""adapter عام لأي مصدر: الاسم/البوستر/السنة من وسوم og/meta.
الافتراضي لأي دومين مش متسجل في sources.json — فإضافة مصدر جديد مش محتاجة كود لو شكله قياسي."""
import re


def _meta(h, prop):
    m = re.search(r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % re.escape(prop), h, re.I)
    if not m:
        m = re.search(r'<meta[^>]+content="([^"]*)"[^>]+(?:property|name)="%s"' % re.escape(prop), h, re.I)
    return (m.group(1).strip() if m else "")


def get_item(url, fetch_html, cfg):
    h = fetch_html(url)
    if not h:
        return {}
    title = _meta(h, "og:title") or _meta(h, "twitter:title")
    if not title:
        m = re.search(r"<title[^>]*>([^<]+)", h, re.I)
        title = m.group(1).strip() if m else ""
    year = ""
    m = re.search(r"(19|20)\d{2}", title)
    if m:
        year = m.group(0)
    kind = "series" if re.search(r"(series|season|episode|مسلسل|حلقة)", h[:4000], re.I) else "movie"
    return {"name": title, "year": year, "kind": kind,
            "section": "ar_movie" if kind == "movie" else "ar_series",
            "poster": _meta(h, "og:image"), "story": _meta(h, "og:description"),
            "cast": [], "source": "generic"}
