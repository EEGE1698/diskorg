"""系統管理員權限：現在是不是，以及「用系統管理員權限重開這個程式」。

只有讀硬碟健康（SMART）需要系統管理員權限（Windows 的規定），掃描不需要。

★ v0.9.4：重開一律直接用 Windows 的 ShellExecuteW（"runas"），而且**不依賴工作目錄**。
  以前是組一行 PowerShell 的 Start-Process，再帶 `-m diskorg` 與 -WorkingDirectory：
    * 路徑裡有單引號（D:\\Eege's\\diskorg）那一行就壞了
    * 用系統管理員權限開的程式，Windows 可能把工作目錄設成 C:\\Windows\\System32，
      這時候 `-m diskorg` 找不到程式，新視窗一閃就關——使用者只看到「什麼都沒出現」
  現在改成執行 scripts\\launch.py 的**絕對路徑**，由它自己切到程式資料夾；
  參數用 subprocess.list2cmdline 照 Windows 的規則加引號（空白、括號、中文都可以）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "scripts" / "launch.py"

IS_WINDOWS = os.name == "nt"


def is_admin() -> bool:
    if not IS_WINDOWS:
        return os.geteuid() == 0 if hasattr(os, "geteuid") else True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevation_request(extra: tuple | list = ()) -> tuple[str, str, str]:
    """要交給 ShellExecuteW 的 (執行檔, 參數字串, 工作目錄)。

    參數裡的啟動檔是絕對路徑，`--elevated` 讓新視窗知道自己是重開的
    （出錯時要自己停下來讓人看，因為沒有外層的 start.cmd 幫它 pause）。
    """
    args = ["-X", "utf8", str(LAUNCHER), "--elevated", *[str(a) for a in extra]]
    return sys.executable, subprocess.list2cmdline(args), str(ROOT)


def _shell_execute(verb: str, exe: str, params: str, cwd: str) -> int:
    """ShellExecuteW。回傳值 > 32 = 送出成功；使用者在 UAC 按「否」會是 5。

    這個呼叫會等到使用者回答 UAC 視窗才回來。測試會把這個函式換掉。
    """
    import ctypes
    fn = ctypes.windll.shell32.ShellExecuteW
    fn.restype = ctypes.c_void_p
    return int(fn(None, verb, exe, params, cwd, 1) or 0)


def relaunch_elevated(extra: tuple | list = ()) -> bool:
    """用系統管理員權限另開一個視窗跑這個程式。送出成功回 True。

    回 True 之後，呼叫端要**自己結束**（先放掉鎖）：兩個視窗同時開著，
    會互相把對方的掃描標成中斷（見 lock.py）。新視窗會等幾秒拿鎖。
    """
    if not IS_WINDOWS:
        return False
    exe, params, cwd = elevation_request(extra)
    try:
        return _shell_execute("runas", exe, params, cwd) > 32
    except Exception:
        return False
