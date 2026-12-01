"""معاينة مصغّرة للملفات في lite: صورة فعلية للصور، وأيقونة بنوع الملف لغيرها."""
from django import template

register = template.Library()
IMG = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}
KINDS = {"pdf": "pdf", "doc": "word", "docx": "word", "xls": "excel", "xlsx": "excel", "csv": "excel", "ppt": "ppt", "pptx": "ppt",
         "txt": "txt", "zip": "zip", "rar": "zip", "7z": "zip"}


def _ext(name):
    n = str(name or "")
    return n.rsplit(".", 1)[-1].lower() if "." in n else ""


@register.filter
def file_ext(name):
    return (_ext(name) or "file")[:4].upper()


@register.filter
def file_kind(name, mime=""):
    e = _ext(name)
    if e in IMG or str(mime or "").startswith("image/"):
        return "img"
    return KINDS.get(e, "file")
