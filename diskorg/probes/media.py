"""ffprobe：時長／解析度／音軌／字幕軌（規格 §1 ①、§4）。

不備份的碟只有目錄可以記錄，所以時長與解析度一定要抓到。
"""
from __future__ import annotations

import json

from .. import tools
from ..config import long_path


def probe(path: str, timeout: float = 60.0) -> dict | None:
    exe = tools.find("ffprobe")
    if not exe:
        return None
    argv = [
        exe, "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        # ★ tag 不要過濾。
        #
        # 舊版寫 `format_tags=title`，於是 **creation_time、裝置機型、encoder
        # 全部在 ffprobe 這一層就被丟掉了**——影片的「什麼時候拍的、哪台拍的」
        # 唯一的來源就是這裡。而且實測不過濾反而快一點點（12 個 720p mp4，
        # 逐檔呼叫：只要 title 44.5 ms/檔、全部 tag 41.4 ms/檔，差在雜訊內）。
        # 原因跟 exiftool 一樣：反正容器標頭都要剖析完，過濾只是多做比對。
        #
        # 規格 §2「一顆碟只插一次」：能免費拿的就全部拿走。
        "-show_entries", "format=duration,size,bit_rate,format_name,format_long_name:"
                         "stream=index,codec_type,codec_name,width,height,"
                         "avg_frame_rate,duration,bit_rate,channels:"
                         "stream_tags:format_tags",
        long_path(path),
    ]
    code, out, err = tools.run(argv, timeout=timeout)
    if code != 0 or not out:
        return None
    try:
        data = json.loads(out)
    except Exception:
        return None
    return _flatten(data)


def _fps(rate: str | None) -> float | None:
    if not rate or "/" not in str(rate):
        return None
    try:
        a, b = str(rate).split("/")
        b = float(b)
        return round(float(a) / b, 3) if b else None
    except Exception:
        return None


def _num(v, cast=float):
    try:
        return cast(v)
    except (TypeError, ValueError):
        return None


def _flatten(data: dict) -> dict:
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    vids = [s for s in streams if s.get("codec_type") == "video"]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    # 封面圖（mjpeg/png 附件）不算真正的視訊軌
    real_vids = [s for s in vids if s.get("codec_name") not in ("mjpeg", "png", "bmp", "gif")]
    v0 = (real_vids or vids or [None])[0]

    duration = _num(fmt.get("duration"))
    if duration is None and v0:
        duration = _num(v0.get("duration"))

    def langs(sl):
        out = []
        for s in sl:
            t = (s.get("tags") or {})
            lang = t.get("language") or ""
            title = t.get("title") or ""
            out.append(f"{lang}:{title}".strip(":") or "?")
        return ",".join(out)[:500]

    return {
        "duration_sec": duration,
        "width": _num(v0.get("width"), int) if v0 else None,
        "height": _num(v0.get("height"), int) if v0 else None,
        "fps": _fps(v0.get("avg_frame_rate")) if v0 else None,
        "bitrate": _num(fmt.get("bit_rate"), int),
        "vcodec": v0.get("codec_name") if v0 else None,
        "acodec": auds[0].get("codec_name") if auds else None,
        "audio_tracks": len(auds),
        "subtitle_tracks": len(subs),
        "sub_langs": langs(subs),
        "audio_langs": langs(auds),
        "container": fmt.get("format_name"),
        "tag_title": ((fmt.get("tags") or {}).get("title") or "")[:300] or None,
        "raw_json": json.dumps(
            {"format": fmt, "streams": [
                {k: s.get(k) for k in
                 ("index", "codec_type", "codec_name", "width", "height",
                  "channels", "tags")}
                for s in streams]},
            ensure_ascii=False)[:20000],
    }
