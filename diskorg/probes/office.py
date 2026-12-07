"""文件內嵌欄位：作者、公司、建立時間、頁數。

規格 §3：Office 內嵌作者 = 自己寫的強訊號。
OOXML（docx/xlsx/pptx）直接用 zipfile 讀，快且零依賴。
PDF 與舊版 Office 走 ExifTool。
"""
from __future__ import annotations

import json
import re
import zipfile

from ..config import long_path
from ..kinds import OLE_OFFICE, OOXML
from . import exif_session

_CORE = "docProps/core.xml"
_APP = "docProps/app.xml"

_CORE_MAP = {
    "creator": "creator",
    "lastModifiedBy": "last_modified_by",
    "title": "title",
    "created": "created",
    "modified": "modified",
}
_APP_MAP = {
    "Company": "company",
    "Application": "app",
    "Pages": "pages",
    "Slides": "pages",
}


def probe(path: str, ext: str) -> dict | None:
    if ext in OOXML:
        d = _ooxml(path)
        if d:
            return d
    if ext == ".pdf" or ext in OLE_OFFICE:
        return _via_exiftool(path)
    return None


def _ooxml(path: str) -> dict | None:
    out = {
        "creator": None, "last_modified_by": None, "title": None,
        "company": None, "created": None, "modified": None,
        "app": None, "pages": None, "raw_json": None,
    }
    try:
        with zipfile.ZipFile(long_path(path)) as z:
            names = set(z.namelist())
            found = False
            if _CORE in names:
                found = True
                _parse_into(z.read(_CORE).decode("utf-8", "replace"), _CORE_MAP, out)
            if _APP in names:
                found = True
                _parse_into(z.read(_APP).decode("utf-8", "replace"), _APP_MAP, out)
        if not found:
            return None
        if out["pages"] is not None:
            try:
                out["pages"] = int(out["pages"])
            except (TypeError, ValueError):
                out["pages"] = None
        out["raw_json"] = json.dumps(
            {k: v for k, v in out.items() if k != "raw_json" and v},
            ensure_ascii=False)[:4000]
        return out
    except (zipfile.BadZipFile, OSError, KeyError):
        return None
    except Exception:
        return None


def _parse_into(xml: str, mapping: dict, out: dict) -> None:
    """一個標籤一個標籤地找。

    不能用「抓所有 <x>…</x>」的通用寫法：最外層的 <cp:coreProperties> 會先命中，
    把整份內容吃掉，裡面的欄位就一個都抓不到了。
    """
    for tag, key in mapping.items():
        if out.get(key) not in (None, ""):
            continue
        m = re.search(rf"<(?:\w+:)?{re.escape(tag)}\b[^>]*>(.*?)</(?:\w+:)?{re.escape(tag)}>",
                      xml, re.S)
        if not m:
            continue
        v = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        v = (v.replace("&amp;", "&").replace("&lt;", "<")
              .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
        out[key] = v[:300] or None


_PDF_TAGS = ["Author", "Creator", "Producer", "Title", "Company",
             "CreateDate", "ModifyDate", "PageCount", "LastModifiedBy"]


def _via_exiftool(path: str) -> dict | None:
    s = exif_session.session()
    raw = None
    if not s.dead:
        raw = s.get(path, _PDF_TAGS)
    if raw is None:
        raw = exif_session.oneshot(path, _PDF_TAGS)
        # 一次性成功累積夠多次就把常駐行程救回來（快 20～50 倍）
        (s.note_oneshot_ok if raw is not None else s.note_oneshot_fail)()
    if not raw:
        return None
    keys = [k for k in raw if k != "SourceFile"]
    if not keys:
        return None
    pages = raw.get("PageCount")
    try:
        pages = int(pages) if pages is not None else None
    except (TypeError, ValueError):
        pages = None
    return {
        "creator": _s(raw.get("Author") or raw.get("Creator")),
        "last_modified_by": _s(raw.get("LastModifiedBy")),
        "title": _s(raw.get("Title")),
        "company": _s(raw.get("Company")),
        "created": _s(raw.get("CreateDate")),
        "modified": _s(raw.get("ModifyDate")),
        "app": _s(raw.get("Producer") or raw.get("Creator")),
        "pages": pages,
        "raw_json": json.dumps({k: raw[k] for k in keys}, ensure_ascii=False)[:4000],
    }


def _s(v):
    if v is None:
        return None
    s = str(v).strip()
    return s[:300] or None
