"""照片 EXIF：相機型號／鏡頭／GPS／拍攝時間。

規格 §3：有相機資訊 = 自己拍的強訊號。這是免費的判定訊號，一定要抓。
優先用 ExifTool（涵蓋最廣，RAW/HEIC 都行），沒有就退回 Pillow。
"""
from __future__ import annotations

import json

from .. import tools
from . import capped_json
from . import exif_session

# ★ 不指定標籤，讓 exiftool 把這個檔的 metadata 全部吐出來。
#
# 這是實測決定的，而且結果跟直覺相反（60 張 4032×3024 JPEG、-stay_open 逐檔）：
#
#   目前的 24 個標籤        4.87 ms/檔   拿到 13 種欄位
#   擴充成 44 個標籤        5.50 ms/檔   拿到 16 種欄位   → 30 萬檔多花 189 秒
#   **不指定標籤（全拿）    4.88 ms/檔   拿到 44 種欄位   → 30 萬檔多花 3 秒**
#
# 原因是 exiftool 反正要把 metadata 區塊整個剖析完；指定標籤反而要
# 逐一比對名字。所以「全拿」幾乎免費，而且欄位多三倍。
#
# 規格 §2 的鐵律是「一顆碟只插一次」——漏掉一個欄位的代價是八顆碟重插一輪，
# 所以能免費拿的就全部拿走，之後要用什麼再從 raw_json 挑（見 signals.py）。
TAGS = None

# 但**存**的時候要挑。下面這些是純技術欄位，對分類完全沒有幫助，
# 30 萬列存下來只是白佔空間。
DROP_TAGS = frozenset({
    "SourceFile", "Directory", "FileName", "FilePermissions", "FileModifyDate",
    "FileAccessDate", "FileInodeChangeDate", "ExifToolVersion", "FileSize",
    "JFIFVersion", "YCbCrSubSampling", "YCbCrPositioning", "ComponentsConfiguration",
    "EncodingProcess", "BitsPerSample", "ColorComponents", "ExifByteOrder",
    "FlashpixVersion", "ResolutionUnit", "XResolution", "YResolution",
    "InteropIndex", "InteropVersion", "ThumbnailImage", "PreviewImage",
    "JpgFromRaw", "OtherImage", "ImageSize", "Megapixels",
})


def probe(path: str) -> dict | None:
    d = _via_exiftool(path)
    if d is not None:
        return d
    return _via_pillow(path)


def _via_exiftool(path: str) -> dict | None:
    # 常駐行程掛掉之後一定要退回一次性呼叫。
    # 舊版寫成 `if not s.dead` 才 oneshot，等於行程一死，
    # 這顆碟剩下的所有照片就全部沒有 EXIF，而且沒有任何跡象。
    s = exif_session.session()
    raw = None
    if not s.dead:
        raw = s.get(path, TAGS)
    if raw is None:
        s.fallback_count += 1
        raw = exif_session.oneshot(path, TAGS)
        # 一次性成功累積夠多次就把常駐行程救回來（快 20～50 倍）
        (s.note_oneshot_ok if raw is not None else s.note_oneshot_fail)()
    if not raw:
        return None

    make = _s(raw.get("Make"))
    model = _s(raw.get("Model"))
    lens = _s(raw.get("LensModel") or raw.get("LensID") or raw.get("LensInfo"))
    dto = _s(raw.get("DateTimeOriginal") or raw.get("CreateDate"))

    return {
        "camera_make": make,
        "camera_model": model,
        "lens": lens,
        "datetime_original": dto,
        "gps_lat": _f(raw.get("GPSLatitude")),
        "gps_lon": _f(raw.get("GPSLongitude")),
        "width": _i(raw.get("ImageWidth")),
        "height": _i(raw.get("ImageHeight")),
        "software": _s(raw.get("Software")),
        "artist": _s(raw.get("Artist") or raw.get("Creator") or raw.get("OwnerName")),
        # 有相機廠牌或機型 = 相機拍的
        "has_exif": 1 if (make or model) else 0,
        # ★ 切字串會產生不合法的 JSON，而 signals 要把它讀回來解析。
        #   用 capped_json：超過上限丟欄位，保證解析得回來。
        "raw_json": capped_json(raw, 8000, DROP_TAGS),
        # 呼叫端靠這個分辨「完整結果」與「退路」（退路不可以蓋掉完整的）
        "_source": "exiftool",
    }


_PIL_TAGS = {
    271: "camera_make", 272: "camera_model", 305: "software",
    315: "artist", 36867: "datetime_original", 42036: "lens",
}


def _via_pillow(path: str) -> dict | None:
    if not tools.have_pillow():
        return None
    try:
        from PIL import Image
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        from ..config import long_path
        with Image.open(long_path(path)) as im:
            w, h = im.size
            out = {
                "camera_make": None, "camera_model": None, "lens": None,
                "datetime_original": None, "gps_lat": None, "gps_lon": None,
                "width": w, "height": h, "software": None, "artist": None,
                # Pillow 這條退路拿不到完整 metadata，但**尺寸拿得到**——
                # 而尺寸正是「沒有相機資訊 + 剛好是螢幕解析度 = 截圖」的判準，
                # 所以這條路徑也要寫 raw_json，訊號才產得出來。
                "has_exif": 0,
                "raw_json": capped_json({"ImageWidth": w, "ImageHeight": h}),
                "_source": "pillow",
            }
            exif = None
            try:
                exif = im.getexif()
            except Exception:
                exif = None
            _pil_raw = {"ImageWidth": w, "ImageHeight": h}
            if exif:
                _PIL_RAW = {271: "Make", 272: "Model", 305: "Software",
                            315: "Artist", 36867: "DateTimeOriginal",
                            42036: "LensModel"}
                for tag, key in _PIL_TAGS.items():
                    v = exif.get(tag)
                    if v:
                        out[key] = _s(v)
                        if tag in _PIL_RAW:
                            _pil_raw[_PIL_RAW[tag]] = _s(v)
                out["has_exif"] = 1 if (out["camera_make"] or out["camera_model"]) else 0
            # ★ 以前 _pil_raw 算好了卻沒存：Pillow 讀得到的廠牌、機型、
            #   拍攝時間只進了上面幾欄，沒進 raw_json，而分類線索（signals）
            #   只讀 raw_json——於是這條退路的照片永遠認不出裝置與時間。
            out["raw_json"] = capped_json(_pil_raw)
            return out
    except Exception:
        return None


def _s(v):
    if v is None:
        return None
    s = str(v).strip()
    return s[:200] or None


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
