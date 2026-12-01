"""PDF عربي لتطبيق المتابعة الإدارية (خاص بـ lite، لا يغيّر مولّد PDF في النظام الكامل).

تشكيل الحروف العربية (أشكال العرض FE70-FEFC من جدول يونيكود نفسه) + ترتيب اتجاه النص
(يمين لليسار مع بقاء الأرقام والإنجليزية من اليسار لليمين) + خط Noto Naskh المضمّن في static/fonts.
"""
import unicodedata
from io import BytesIO
from pathlib import Path

from django.conf import settings

FONT_DIR = Path(settings.BASE_DIR) / "static" / "fonts"

_FORMS = {}      # base -> {"isolated","final","initial","medial"}
_LAM_ALEF = {}   # alef -> {"isolated","final"}
for _cp in range(0xFE70, 0xFEFD):
    _d = unicodedata.decomposition(chr(_cp)).split()
    if not _d or not _d[0].startswith("<"):
        continue
    _tag, _base = _d[0].strip("<>"), [int(x, 16) for x in _d[1:]]
    if len(_base) == 1:
        _FORMS.setdefault(_base[0], {})[_tag] = chr(_cp)
    elif len(_base) == 2 and _base[0] == 0x644:
        _LAM_ALEF.setdefault(_base[1], {})[_tag] = chr(_cp)
_TASHKEEL = set(range(0x64B, 0x653)) | {0x670}


_MIRROR = {"(": ")", ")": "("}


def _is_ar(ch):
    o = ord(ch)
    return 0x600 <= o <= 0x6FF or 0xFB50 <= o <= 0xFEFF


def _joins_next(ch):
    return ord(ch) in _FORMS and "initial" in _FORMS[ord(ch)]


def _joinable(ch):
    return ord(ch) in _FORMS


def shape(text):
    chars = [c for c in text if ord(c) not in _TASHKEEL]
    out, i, n = [], 0, len(chars)
    while i < n:
        c = chars[i]
        if not _joinable(c) and not (ord(c) == 0x644):
            out.append(c); i += 1; continue
        prev = chars[i - 1] if i else ""
        prev_joins = bool(prev) and _joins_next(prev) and not (len(out) and out[-1] == "\0")
        if ord(c) == 0x644 and i + 1 < n and ord(chars[i + 1]) in _LAM_ALEF:
            f = _LAM_ALEF[ord(chars[i + 1])]
            out.append(f.get("final") if prev_joins and f.get("final") else f["isolated"]); i += 2; continue
        forms = _FORMS[ord(c)]
        nxt = chars[i + 1] if i + 1 < n else ""
        next_joins = bool(nxt) and _joinable(nxt) and _joins_next(c)
        if prev_joins and next_joins:
            k = "medial"
        elif prev_joins:
            k = "final"
        elif next_joins:
            k = "initial"
        else:
            k = "isolated"
        out.append(forms.get(k) or forms.get("isolated") or c)
        i += 1
    return "".join(out)


def _cls(ch):
    if _is_ar(ch):
        return "R"
    if ch.isalnum() or ch in "#/.-@_%+":
        return "L"
    return "N"


def visual(text):
    """نص منطقي -> ترتيب بصري لفقرة يمينية."""
    s = shape(text)
    cl = [_cls(c) for c in s]
    for i, k in enumerate(cl):          # المحايد يأخذ اتجاه جيرانه إن اتفقوا
        if k == "N":
            a = next((cl[j] for j in range(i - 1, -1, -1) if cl[j] != "N"), "R")
            b = next((cl[j] for j in range(i + 1, len(cl)) if cl[j] != "N"), "R")
            cl[i] = a if a == b else "R"
    runs = []
    for ch, k in zip(s, cl):
        if runs and runs[-1][0] == k:
            runs[-1][1].append(ch)
        else:
            runs.append([k, [ch]])
    res = []
    for k, chs in reversed(runs):
        res.append("".join(chs) if k == "L" else "".join(_MIRROR.get(x, x) for x in reversed(chs)))
    return "".join(res)


def build_subject_pdf(title, meta, sections):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    for name, f in (("NaskhR", "NotoNaskhArabic-Regular.ttf"), ("NaskhB", "NotoNaskhArabic-Bold.ttf")):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f)))
    cmap = pdfmetrics.getFont("NaskhR").face.charToGlyph

    def segs(vis, font):
        out = []
        for ch in vis:
            f = font if ord(ch) in cmap or ch == " " else ("Helvetica-Bold" if font == "NaskhB" else "Helvetica")
            if out and out[-1][0] == f:
                out[-1][1] += ch
            else:
                out.append([f, ch])
        return out

    def width(vis, font, size):
        return sum(pdfmetrics.stringWidth(t, f, size) for f, t in segs(vis, font))

    def draw_right(x, y, vis, font, size):
        x -= width(vis, font, size)
        for f, t in segs(vis, font):
            c.setFont(f, size); c.drawString(x, y, t)
            x += pdfmetrics.stringWidth(t, f, size)

    W, H = A4
    right, left, top, bottom = W - 42, 42, H - 48, 54
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(visual(title))
    st = {"y": top, "page": 1}

    def footer():
        c.setFont("NaskhR", 9)
        c.setFillGray(0.4)
        c.drawCentredString(W / 2, 28, f"{st['page']}")
        c.setFillGray(0)

    def newpage():
        footer(); c.showPage(); st["page"] += 1; st["y"] = top

    def wrap(text, font, size, maxw):
        lines, cur = [], ""
        for w in str(text).split():
            t = (cur + " " + w).strip()
            if cur and width(visual(t), font, size) > maxw:
                lines.append(cur); cur = w
            else:
                cur = t
        lines.append(cur)
        return lines

    def line(text, font="NaskhR", size=11, gap=6, color=0):
        for ln in wrap(text, font, size, right - left):
            if st["y"] < bottom:
                newpage()
            c.setFillGray(color)
            draw_right(right, st["y"], visual(ln), font, size)
            st["y"] -= size + gap
        c.setFillGray(0)

    line(title, "NaskhB", 15, 8)
    c.setStrokeGray(0.75); c.line(left, st["y"] + 4, right, st["y"] + 4); st["y"] -= 8
    for k, v in meta:
        line(f"{k}: {v if v not in (None, '') else '-'}", size=11)
    for heading, items in sections:
        st["y"] -= 8
        if st["y"] < bottom + 40:
            newpage()
        line(heading, "NaskhB", 13, 6, 0.15)
        for it in items or ["-"]:
            line(it, size=10.5, gap=5)
    footer(); c.save()
    return buf.getvalue()
