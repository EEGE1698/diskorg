"""壓縮檔目錄表讀取（不解壓）。規格 §1、§7 已確認要做。

目的：抓出「一顆碟存壓縮檔、另一顆碟存解壓後的資料夾」這種重複。
必須在①讀檔階段做完，漏掉就得重插所有碟。

.zip 用 Python 內建 zipfile（快，而且直接給 CRC32）。
其餘格式（rar / 7z / tar / cab …）走 7-Zip 的 `l -slt`。
"""
from __future__ import annotations

import os
import zipfile

from .. import tools
from ..config import load_settings, long_path

_MAX_ENTRIES_HARD = 200_000


def probe(path: str, ext: str, size_bytes: int) -> tuple[dict, list[dict]] | None:
    """回傳 (archive_meta, entries)。完全讀不到回 None。"""
    cfg = load_settings()["archive"]
    if not cfg.get("enabled", True):
        return None
    max_gb = float(cfg.get("max_size_gib", cfg.get("max_size_gb", 50)))
    if max_gb and size_bytes > max_gb * (1024 ** 3):
        return ({"format": ext.lstrip("."), "entry_count": None,
                 "total_uncompressed": None, "is_encrypted": 0,
                 "truncated": 0, "list_ok": 0,
                 "error": f"檔案超過 {max_gb}GiB，依設定跳過目錄表"}, [])

    limit = int(cfg.get("max_entries", 20000)) or _MAX_ENTRIES_HARD

    if ext == ".zip":
        r = _via_zipfile(path, limit)
        if r is not None:
            return r
    return _via_7z(path, ext, limit)


# ---------------------------------------------------------------- zipfile
def _via_zipfile(path: str, limit: int) -> tuple[dict, list[dict]] | None:
    try:
        with zipfile.ZipFile(long_path(path)) as z:
            infos = z.infolist()
            encrypted = any(i.flag_bits & 0x1 for i in infos)
            entries = []
            total = 0
            for i, info in enumerate(infos):
                total += info.file_size
                if i >= limit:
                    continue
                name = info.filename
                entries.append(_entry(
                    name, info.file_size, f"{info.CRC:08X}" if info.CRC else "",
                    _dt(info.date_time), info.is_dir()))
            meta = {
                "format": "zip",
                "entry_count": len(infos),
                "total_uncompressed": total,
                "is_encrypted": 1 if encrypted else 0,
                "truncated": 1 if len(infos) > limit else 0,
                "list_ok": 1,
                "error": None,
            }
            return meta, entries
    except (zipfile.BadZipFile, OSError, NotImplementedError, RuntimeError):
        # 回 None 而不是回錯誤 dict，這樣呼叫端才會讓 7-Zip 接手。
        # Python zipfile 讀不了的 zip（Deflate64、某些 zip64 變體）7z 讀得到。
        return None
    except Exception:
        return None


def _dt(t) -> str:
    try:
        return "%04d-%02d-%02d %02d:%02d:%02d" % tuple(t)
    except Exception:
        return ""


# ---------------------------------------------------------------- 7-Zip
def _via_7z(path: str, ext: str, limit: int) -> tuple[dict, list[dict]] | None:
    exe = tools.find("sevenzip")
    if not exe:
        return ({"format": ext.lstrip("."), "entry_count": None,
                 "total_uncompressed": None, "is_encrypted": 0, "truncated": 0,
                 "list_ok": 0, "error": "未安裝 7-Zip，無法讀此格式目錄表"}, [])

    argv = [exe, "l", "-slt", "-sccUTF-8", "-y", "-p", long_path(path)]
    code, out, err = tools.run(argv, timeout=180)
    # exit code != 0 就是失敗，有沒有 stdout 都一樣。
    # 舊版是 `code != 0 and not out`——7z 吐了半份清單再失敗（壞檔、密碼、
    # 讀到一半 I/O 錯）時照樣往下解析，最後還設 list_ok=1，
    # 於是一個殘缺的目錄表被當成完整的。§7 的比對就是靠這張表。
    if code != 0:
        msg = (err or "").strip().splitlines()
        return ({"format": ext.lstrip("."), "entry_count": None,
                 "total_uncompressed": None,
                 "is_encrypted": 1 if "annot open encrypted" in (err or "") else 0,
                 "truncated": 0, "list_ok": 0,
                 "error": (msg[-1] if msg else f"7z 失敗 code={code}")[:400]}, [])

    entries, total, encrypted, count, parsed = _parse_slt(out, limit)
    if not parsed:
        # 找不到分隔線＝這份輸出我們看不懂，不是「這個壓縮檔是空的」。
        # 舊版這種情況回 0 筆 + list_ok=1，一個讀不到的壓縮檔會長得跟
        # 一個空壓縮檔一模一樣，而且永遠不會被重試。
        return ({"format": ext.lstrip("."), "entry_count": None,
                 "total_uncompressed": None, "is_encrypted": 0, "truncated": 0,
                 "list_ok": 0,
                 "error": "7z 輸出格式看不懂（找不到分隔線），目錄表沒讀到"}, [])
    return ({
        "format": ext.lstrip("."),
        "entry_count": count,
        "total_uncompressed": total,
        "is_encrypted": 1 if encrypted else 0,
        "truncated": 1 if count > len(entries) else 0,
        "list_ok": 1,
        "error": None,
    }, entries)


def _parse_slt(text: str, limit: int):
    """解析 7z l -slt 的輸出。

    分隔線一定要逐行比對，不能用 text.find("\n----------\n")：
    Windows 的 7z.exe 輸出 CRLF，那個 find 永遠找不到，結果整份輸出
    （包含開頭那段「這個壓縮檔本身」的資訊）都被當成 entry 解析，
    每個非 zip 壓縮檔的內含檔數都會多 1，還多一列 entry_path 是壓縮檔自己。
    splitlines() 本來就吃 CRLF，改成逐行就一起解決了。
    """
    lines = text.splitlines()
    body_lines = None
    for i, ln in enumerate(lines):
        if ln.strip() == "-" * 10:
            body_lines = lines[i + 1:]
            break
    if body_lines is None:
        # 找不到分隔線就不要硬吃標頭，寧可回報讀不到
        return [], 0, False, 0, False
    body = "\n".join(body_lines)

    entries: list[dict] = []
    total = 0
    count = 0
    encrypted = False

    cur: dict[str, str] = {}
    for line in body.splitlines():
        if not line.strip():
            if cur.get("Path"):
                count += 1
                total += _int(cur.get("Size"))
                if cur.get("Encrypted", "").strip() == "+":
                    encrypted = True
                if len(entries) < limit:
                    entries.append(_from_slt(cur))
            cur = {}
            continue
        k, sepc, v = line.partition(" = ")
        if sepc:
            cur[k.strip()] = v.strip()
    if cur.get("Path"):
        count += 1
        total += _int(cur.get("Size"))
        if cur.get("Encrypted", "").strip() == "+":
            encrypted = True
        if len(entries) < limit:
            entries.append(_from_slt(cur))

    return entries, total, encrypted, count, True


def _from_slt(d: dict) -> dict:
    parts = (d.get("Attributes") or "").split()
    is_dir = bool(parts) and "D" in parts[0]
    if d.get("Folder") == "+":
        is_dir = True
    return _entry(d.get("Path", ""), _int(d.get("Size")),
                  d.get("CRC", ""), d.get("Modified", ""), is_dir)


def _int(v) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def _crc8(crc) -> str:
    t = str(crc or "").strip().upper()
    return t.zfill(8)[:16] if t else ""


def _entry(path: str, size: int, crc: str, mtime: str, is_dir: bool) -> dict:
    norm = path.replace("\\", "/")
    name = norm.rsplit("/", 1)[-1]
    return {
        "entry_path": norm[:1000],
        "entry_name": name[:255],
        "entry_ext": os.path.splitext(name)[1].lower()[:20],
        "entry_size": size,
        # 補零到 8 碼並轉大寫：zipfile 那條路用 f"{crc:08X}"，
        # 7z 給的是原始字串，格式不統一的話兩邊比對不起來
        "entry_crc": _crc8(crc),
        "entry_mtime": (mtime or "")[:32],
        "is_dir": 1 if is_dir else 0,
    }
