"""外部工具定位與呼叫（ffprobe / ffmpeg / exiftool / 7z）。

找不到工具時整套系統仍然可以跑，只是對應的 metadata 會缺。
每個工具都可以在 config/settings.json 的 "tools" 填絕對路徑覆寫。
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess

from .config import IS_WINDOWS, load_settings

# winget / 常見安裝位置（PATH 沒設好時的備援）
_WIN_HINTS = {
    "ffprobe": [
        r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffprobe.exe",
        r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\ffmpeg*\bin\ffprobe.exe",
        r"%ProgramFiles%\ffmpeg\bin\ffprobe.exe",
        r"C:\ffmpeg\bin\ffprobe.exe",
    ],
    "ffmpeg": [
        r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe",
        r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\ffmpeg*\bin\ffmpeg.exe",
        r"%ProgramFiles%\ffmpeg\bin\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ],
    "exiftool": [
        r"%LOCALAPPDATA%\Microsoft\WinGet\Links\exiftool.exe",
        r"%ProgramFiles%\ExifTool\exiftool.exe",
        r"%ProgramFiles(x86)%\ExifTool\exiftool.exe",
        r"C:\exiftool\exiftool.exe",
    ],
    "sevenzip": [
        r"%ProgramFiles%\7-Zip\7z.exe",
        r"%ProgramFiles(x86)%\7-Zip\7z.exe",
        r"%LOCALAPPDATA%\Microsoft\WinGet\Links\7z.exe",
    ],
    "smartctl": [
        r"%ProgramFiles%\smartmontools\bin\smartctl.exe",
        r"%ProgramFiles(x86)%\smartmontools\bin\smartctl.exe",
        r"%LOCALAPPDATA%\Microsoft\WinGet\Links\smartctl.exe",
    ],
}

_EXE_NAMES = {
    "ffprobe": ["ffprobe"],
    "ffmpeg": ["ffmpeg"],
    "exiftool": ["exiftool"],
    "sevenzip": ["7z", "7za", "7zz"],
    "smartctl": ["smartctl"],
}

_cache: dict[str, str | None] = {}

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


_warned: set[str] = set()


def _warn_once(key: str, msg: str) -> None:
    if key in _warned:
        return
    _warned.add(key)
    try:
        from . import ui
        ui.warn(msg)
    except Exception:
        pass


def find(tool: str) -> str | None:
    """回傳工具的絕對路徑，找不到回 None。結果會快取。"""
    if tool in _cache:
        return _cache[tool]

    override = (load_settings().get("tools", {}) or {}).get(tool, "").strip()
    if override:
        if os.path.isfile(override):
            _cache[tool] = override
            return override
        # 設定檔寫了路徑但檔案不在（搬過位置、打錯字、複製了別台電腦的設定）。
        # 舊版直接快取 None 就放棄——明明 PATH 上裝好好的工具也找不到，
        # 而且畫面上只會顯示「未安裝」，看不出是設定寫錯。
        _warn_once(tool, f"設定檔指定的 {tool} 路徑不存在：{override}\n"
                         f"    改用 PATH 上找到的版本（要指定請修正 "
                         f"config/settings.json 的 tools.{tool}）")

    for name in _EXE_NAMES.get(tool, [tool]):
        p = shutil.which(name)
        if p:
            _cache[tool] = p
            return p

    if IS_WINDOWS:
        for pattern in _WIN_HINTS.get(tool, []):
            expanded = os.path.expandvars(pattern)
            if "%" in expanded:      # 環境變數不存在
                continue
            for hit in sorted(glob.glob(expanded), reverse=True):
                if os.path.isfile(hit):
                    _cache[tool] = hit
                    return hit

    _cache[tool] = None
    return None


def have(tool: str) -> bool:
    return find(tool) is not None


def clear_cache() -> None:
    _cache.clear()


def run(argv: list[str], timeout: float = 60.0,
        binary: bool = False) -> tuple[int, str | bytes, str]:
    """跑外部工具。回傳 (returncode, stdout, stderr)。不會丟例外。"""
    try:
        r = subprocess.run(
            argv,
            capture_output=True,
            stdin=subprocess.DEVNULL,   # 避免工具停在密碼提示等輸入
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
        out = r.stdout if binary else r.stdout.decode("utf-8", "replace")
        err = r.stderr.decode("utf-8", "replace")
        return r.returncode, out, err
    except subprocess.TimeoutExpired:
        return -9, (b"" if binary else ""), "逾時"
    except FileNotFoundError:
        return -2, (b"" if binary else ""), "找不到執行檔"
    except Exception as e:
        return -1, (b"" if binary else ""), str(e)


def version_of(tool: str) -> str:
    exe = find(tool)
    if not exe:
        return ""
    args = {
        "ffprobe": ["-version"],
        "ffmpeg": ["-version"],
        "exiftool": ["-ver"],
        "sevenzip": ["i"],
        "smartctl": ["--version"],
    }.get(tool, ["--version"])
    code, out, err = run([exe] + args, timeout=20)
    text = (out or "") + (err or "")
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:80]
    return "(有回應但無版本字串)"


# ---------------------------------------------------------------- 選用套件
def have_pillow() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except Exception:
        return False


def have_heif() -> bool:
    try:
        import pillow_heif  # noqa: F401
        return True
    except Exception:
        return False


TOOL_LABELS = {
    "ffprobe": ("ffprobe", "影片時長／解析度／音軌／字幕軌", "winget install -e --id Gyan.FFmpeg"),
    "ffmpeg": ("ffmpeg", "影片抽縮圖、聯絡表", "winget install -e --id Gyan.FFmpeg"),
    "exiftool": ("ExifTool", "相機型號／鏡頭／GPS／拍攝時間", "winget install -e --id OliverBetz.ExifTool"),
    "sevenzip": ("7-Zip", "讀 rar/7z/zip 目錄表（不解壓）", "winget install -e --id 7zip.7zip"),
    "smartctl": ("smartmontools", "硬碟健康 SMART 讀值（需系統管理員權限）",
                 "winget install -e --id smartmontools.smartmontools"),
}


def status_report() -> list[dict]:
    rows = []
    for key, (label, purpose, install) in TOOL_LABELS.items():
        path = find(key)
        rows.append({
            "key": key,
            "label": label,
            "purpose": purpose,
            "install": install,
            "path": path or "",
            "found": bool(path),
            "version": version_of(key) if path else "",
        })
    rows.append({
        "key": "pillow", "label": "Pillow (Python)",
        "purpose": "圖片縮圖、基本 EXIF",
        "install": "pip install Pillow",
        "path": "(Python 套件)" if have_pillow() else "",
        "found": have_pillow(), "version": _pillow_ver(),
    })
    rows.append({
        "key": "pillow_heif", "label": "pillow-heif (Python)",
        "purpose": "iPhone HEIC 照片縮圖",
        "install": "pip install pillow-heif",
        "path": "(Python 套件)" if have_heif() else "",
        "found": have_heif(), "version": "",
    })
    return rows


def _pillow_ver() -> str:
    try:
        import PIL
        return getattr(PIL, "__version__", "")
    except Exception:
        return ""
