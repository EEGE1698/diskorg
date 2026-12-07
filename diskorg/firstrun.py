"""開程式前後、跟「使用者第一次打開」有關的事：出錯紀錄、舊版檔案整理。

★ v0.9.4 使用者實測回報：README 一堆修改紀錄不是給安裝者看的；照步驟做沒有看到
  程式視窗、也不知道下一步；setup.bat 一點下去全是亂碼。這個模組處理其中兩件：
    * 程式出錯時，把錯誤經過存成檔案、用中文說清楚在哪裡（以前視窗一關就什麼都沒了）
    * 新版解壓縮蓋過舊資料夾時，舊版留在最外層的啟動檔與文件搬進 docs\\（搬，不刪）
"""
from __future__ import annotations

import os
import re
import sys
import time
import traceback

# v0.9.3 以前放在程式資料夾最外層、v0.9.4 起不再放在那裡的檔案。
# 解壓縮新版蓋過舊資料夾時，壓縮檔不會移除它們——使用者會同時看到舊的
# setup.bat／run.bat（點下去就是亂碼的那個）和新的「開始.bat」。
OLD_ROOT_FILES = (
    "setup.bat", "run.bat", "run_admin.bat",
    "INSTALL.md", "使用與交接步驟.md", "真機驗證清單.md", "開發進度與設計原則.md",
    "需求規格_v2.md", "需求規格_v3.md", "整合計畫.md", "借鏡_TreeSize_Free.md",
    "決定_沒有刪除鍵.md", "DECISION_健康判定與分配.md",
)
_OLD_REPORT = re.compile(r"^DEBUG_REPORT_v[0-9][0-9A-Za-z._-]*\.md$")
TIDY_DIR = ("docs", "舊版留下的檔案")


def _free_name(folder: str, name: str) -> str:
    """folder 底下一個還沒有人用的名字（同名的話加 _2、_3……）。"""
    stem, ext = os.path.splitext(name)
    cand = os.path.join(folder, name)
    n = 2
    while os.path.lexists(cand):
        cand = os.path.join(folder, f"{stem}_{n}{ext}")
        n += 1
    return cand


def tidy_old_root_files(root) -> list[str]:
    """把舊版留在最外層的檔案搬到 docs\\舊版留下的檔案\\。回傳搬了哪些。

    只認 OLD_ROOT_FILES 裡的名字與 DEBUG_REPORT_v*.md，只搬一般檔案；
    目的地已經有同名的就換一個名字，**不蓋掉任何東西**。搬不動（被別的程式開著）
    就留在原地，下次再試——這不是什麼要緊的事，不可以因為它擋住程式。
    """
    from . import db
    root = str(root)
    moved: list[str] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return moved
    dst_dir = os.path.join(root, *TIDY_DIR)
    for name in names:
        if name not in OLD_ROOT_FILES and not _OLD_REPORT.match(name):
            continue
        src = os.path.join(root, name)
        if os.path.islink(src) or not os.path.isfile(src):
            continue
        try:
            os.makedirs(dst_dir, exist_ok=True)
            db._rename_no_clobber(src, _free_name(dst_dir, name))
        except OSError:
            continue
        moved.append(name)
    return moved


def tidy_note(moved: list[str]) -> list[str]:
    if not moved:
        return []
    bats = [n for n in moved if n.lower().endswith(".bat")]
    return [
        f"整理：舊版留在最外層的 {len(moved)} 個檔案"
        + (f"（包括舊的 {'、'.join(bats)}）" if bats else "")
        + "已經搬到 docs\\舊版留下的檔案\\，沒有刪掉任何東西。",
        "以後開程式只要雙擊「開始」；讀硬碟健康用「開始（系統管理員）」。",
    ]


# ---------------------------------------------------------------- 出錯紀錄
def _log_dir():
    try:
        from .config import LOG_DIR
        return LOG_DIR
    except Exception:
        from pathlib import Path
        return Path(__file__).resolve().parent.parent / "data" / "logs"


def _shown(path) -> str:
    """畫面上顯示的路徑：在程式資料夾裡就用相對路徑（data\\logs\\…），比較好找。"""
    try:
        from .config import ROOT
        rel = os.path.relpath(str(path), str(ROOT))
        if not rel.startswith(".."):
            return rel.replace("/", "\\") if os.name == "nt" else rel
    except Exception:
        pass
    return str(path)


def write_crash_log(text: str) -> str | None:
    """錯誤經過寫進 data\\logs\\程式出錯_<時間>.txt（不蓋掉舊的）。寫不進去回 None。"""
    try:
        from . import __version__
    except Exception:
        __version__ = "?"
    head = (f"多硬碟整理系統 v{__version__}   {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Python {sys.version.split()[0]}   {sys.executable}\n"
            f"系統 {sys.platform}   參數 {sys.argv[1:]}\n\n")
    try:
        d = _log_dir()
        os.makedirs(str(d), exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = _free_name(str(d), f"程式出錯_{stamp}.txt")
        with open(path, "x", encoding="utf-8") as f:
            f.write(head + text)
        return path
    except Exception:
        return None


def crash_report(exc_info=None) -> int:
    """沒有被接住的錯誤：存紀錄、用中文說清楚，回傳離開碼 1。"""
    exc_info = exc_info or sys.exc_info()
    text = "".join(traceback.format_exception(*exc_info))
    path = write_crash_log(text)
    last = (text.strip().splitlines() or ["?"])[-1]
    bar = "=" * 60
    print()
    print("  " + bar)
    print("    程式出錯，已經停下來")
    print("  " + bar)
    if path:
        print(f"    錯誤經過存在：{_shown(path)}")
        print("    把這個檔案傳給我就能查。傳之前可以先打開看一下：")
        print("    裡面可能有出錯當下正在讀的檔案路徑。")
    else:
        print("    錯誤經過存不進 data\\logs（資料夾不能寫？），直接印在下面，")
        print("    請把這個視窗的內容全部複製給我：")
        print()
        print(text)
    print()
    print("    這個程式只「讀」你的硬碟，不會寫進去；編目資料庫在出錯時")
    print("    會自己退回最後一個完整的狀態。通常再雙擊一次「開始」就能繼續用。")
    print()
    print(f"    錯誤訊息：{last[:300]}")
    return 1
