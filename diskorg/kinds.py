"""副檔名 → 檔案類別。

這是最粗的一層判定，只用來決定「要跑哪些探測器」。
真正的分類（重要／可重新取得／落點）是階段②的事，不在這裡決定。
規格說檔名可能是亂碼，所以這裡只信副檔名，不信檔名內容。
"""
from __future__ import annotations

import os

VIDEO = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".m4v", ".mpg", ".mpeg",
    ".ts", ".m2ts", ".mts", ".vob", ".rmvb", ".rm", ".webm", ".3gp", ".asf",
    ".ogv", ".divx", ".f4v", ".mxf", ".m2v", ".iso",
}
AUDIO = {
    ".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".opus", ".wma", ".ape",
    ".alac", ".aiff", ".aif", ".dsf", ".dff", ".mka", ".ac3", ".dts",
}
IMAGE = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic",
    ".heif", ".avif", ".raw", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf",
    ".rw2", ".pef", ".sr2", ".raf", ".jfif", ".ico", ".svg",
}
DOCUMENT = {
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".rtf",
    ".odt", ".ods", ".odp", ".md", ".csv", ".tsv", ".epub", ".mobi", ".azw3",
    ".djvu", ".pages", ".numbers", ".key", ".one", ".chm", ".xps", ".hwp",
}
ARCHIVE = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".tbz",
    ".cab", ".arj", ".lzh", ".z", ".zst", ".001",
}
SOFTWARE = {
    ".exe", ".msi", ".apk", ".dmg", ".pkg", ".deb", ".rpm", ".appx", ".msix",
    ".jar", ".bat", ".cmd", ".ps1", ".sh", ".img", ".vhd", ".vhdx", ".ipa",
}
SUBTITLE = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".smi", ".sup"}

# 專案檔：出現這種副檔名，整個資料夾視為專案包，不拆（規格 §3）
PROJECT_MARKERS = {
    ".prproj", ".psd", ".psb", ".aep", ".ai", ".indd", ".veg", ".vpj",
    ".drp", ".blend", ".c4d", ".max", ".ma", ".mb", ".fla", ".xd", ".sketch",
    ".afphoto", ".afdesign", ".cpr", ".als", ".flp", ".ptx", ".rpp", ".sln",
    ".pproj", ".camproj", ".kdenlive",
}

# Office 內嵌作者欄位可讀的（OOXML = zip 裡的 docProps/core.xml）
OOXML = {".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm", ".dotx", ".potx"}
OLE_OFFICE = {".doc", ".xls", ".ppt"}

# 7-Zip 能列目錄表的
ARCHIVE_LISTABLE = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz",
    ".cab", ".arj", ".lzh", ".iso", ".001", ".zst",
}

_MAP: list[tuple[set[str], str]] = [
    (VIDEO, "video"),
    (AUDIO, "audio"),
    (IMAGE, "image"),
    (DOCUMENT, "document"),
    (ARCHIVE, "archive"),
    (SOFTWARE, "software"),
    (SUBTITLE, "subtitle"),
]

KIND_LABELS = {
    "video": "影片",
    "audio": "音訊",
    "image": "圖片",
    "document": "文件",
    "archive": "壓縮檔",
    "software": "軟體",
    "subtitle": "字幕",
    "project": "專案檔",
    "other": "其他",
}


def ext_of(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def kind_of(name: str) -> str:
    e = ext_of(name)
    if e in PROJECT_MARKERS:
        return "project"
    for exts, kind in _MAP:
        if e in exts:
            # .iso 同時在 VIDEO 與 ARCHIVE_LISTABLE，優先當影片光碟映像
            return kind
    return "other"


def kind_label(kind: str) -> str:
    return KIND_LABELS.get(kind, kind)


def wants_ffprobe(kind: str, ext: str) -> bool:
    return kind in ("video", "audio")


def wants_exif(kind: str, ext: str) -> bool:
    return kind == "image"


def wants_office(kind: str, ext: str) -> bool:
    return ext in OOXML or ext in OLE_OFFICE or ext == ".pdf"


def wants_archive(kind: str, ext: str) -> bool:
    return ext in ARCHIVE_LISTABLE and ext != ".iso"


def wants_thumb(kind: str, ext: str) -> bool:
    return kind in ("image", "video")
