# -*- coding: utf-8 -*-
"""第一次使用：準備程式專用的 Python 環境（.venv），裝兩個看圖用的套件。

由「開始.bat」→ scripts\\start.cmd 在「還沒有 .venv」的時候呼叫，執行它的是這台
電腦本來就有的 Python。回傳 0 之後，start.cmd 會接著開程式。
程式裡「其他 → 設定 → 外部工具」補裝套件時，也是呼叫這裡的 install_packages()。

★ 這個檔案刻意只用很舊的 Python 也讀得懂的語法（沒有 f-string、沒有型別標註）：
  Python 太舊的時候，要能用中文說清楚「版本太舊、怎麼換」，而不是丟出一個
  看不懂的 SyntaxError。（測試會檢查這件事。）

★ 使用者看得到的字全部由這裡（Python）印。以前寫在 setup.bat 裡用 echo 印，
  Windows 的命令列讀 UTF-8 的 .bat 會變成亂碼，使用者完全看不懂、也不知道下一步。

離開碼：0 = 好了（接著開程式）；2 = 使用者說先不要；3 = Python 太舊；
        4 = 建不出 .venv。後三種 start.cmd 會停下來讓人看訊息。
"""
from __future__ import print_function

import os
import subprocess
import sys
import time

MIN_VERSION = (3, 10)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IS_WINDOWS = os.name == "nt"

# pip 的套件名稱（小寫）→ (裝好之後 import 的名字, 做什麼用)。
# requirements.txt 裡的每一個套件都要在這裡有一行（測試會檢查）。
PACKAGES = {
    "pillow": ("PIL", "圖片縮圖、基本 EXIF"),
    "pillow-heif": ("pillow_heif", "iPhone 的 HEIC 照片縮圖"),
}

BAR = "=" * 60


def say(text=""):
    print(text)
    try:
        sys.stdout.flush()
    except Exception:
        pass


def venv_dir(root=ROOT):
    return os.path.join(root, ".venv")


def venv_python(root=ROOT):
    if IS_WINDOWS:
        return os.path.join(venv_dir(root), "Scripts", "python.exe")
    return os.path.join(venv_dir(root), "bin", "python")


def read_requirements(root=ROOT):
    """requirements.txt → [(pip 要的寫法, 套件名稱小寫), ...]。"""
    out = []
    path = os.path.join(root, "requirements.txt")
    with open(path, "rb") as f:
        text = f.read().decode("utf-8", "replace")
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name = line
        for sep in ("<", ">", "=", "!", "~", ";", "[", " "):
            name = name.split(sep, 1)[0]
        out.append((line, name.strip().lower()))
    return out


def ask_yes_no(question, default=True):
    """Y/N。Enter = default；Ctrl+C 或輸入被關掉 = 否（沒有人回答就不做）。"""
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        try:
            raw = input("\n  {0} {1} ".format(question, hint))
        except (EOFError, KeyboardInterrupt):
            say()
            return False
        raw = raw.strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes", "是", "1"):
            return True
        if raw in ("n", "no", "否", "0"):
            return False
        say("  請回答 Y 或 N。")


def pause(text):
    try:
        input("\n  {0}".format(text))
    except (EOFError, KeyboardInterrupt):
        say()


class Log(object):
    """安裝紀錄：data\\logs\\安裝紀錄_<時間>.txt。出問題時把它傳給我就能查。"""

    def __init__(self, root=ROOT, log_dir=None):
        self.path = None
        try:
            d = log_dir or os.path.join(root, "data", "logs")
            if not os.path.isdir(d):
                os.makedirs(d)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(d, "安裝紀錄_{0}.txt".format(stamp))
            n = 2
            while os.path.exists(path):
                path = os.path.join(d, "安裝紀錄_{0}_{1}.txt".format(stamp, n))
                n += 1
            self.path = path
            self.write("Python {0}  {1}".format(sys.version.split()[0], sys.executable))
            self.write("系統 {0}  程式資料夾 {1}".format(sys.platform, root))
        except Exception:
            self.path = None

    def write(self, line):
        if not self.path:
            return
        try:
            with open(self.path, "ab") as f:
                f.write((time.strftime("%H:%M:%S ") + line + "\n").encode("utf-8"))
        except Exception:
            pass

    def shown(self, root=ROOT):
        if not self.path:
            return "（紀錄檔寫不進 data\\logs）"
        rel = os.path.relpath(self.path, root)
        return rel.replace("/", "\\") if IS_WINDOWS else rel


def run_logged(cmd, log, show=True, indent="      ", tail=None):
    """跑一個指令，輸出一行一行印出來（縮排）並寫進紀錄。回傳離開碼。

    tail 是一個 list 的話，最後幾行輸出會放進去（出錯時拿來說「它說了什麼」）。"""
    log.write("$ " + " ".join(cmd))
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env=env)
    except OSError as e:
        log.write("無法執行：{0}".format(e))
        if show:
            say(indent + "無法執行：{0}".format(e))
        return -1
    for raw in iter(p.stdout.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip()
        log.write("  " + line)
        if tail is not None and line.strip():
            tail.append(line.strip())
            del tail[:-5]
        if show and line.strip():
            say(indent + line)
    p.stdout.close()
    rc = p.wait()
    log.write("（離開碼 {0}）".format(rc))
    return rc


def missing_modules(python_exe, reqs, log=None):
    """在 python_exe 那個環境裡，哪些套件 import 不到。回傳 [(pip 寫法, 名稱), ...]。"""
    out = []
    for spec, name in reqs:
        mod = PACKAGES.get(name, (name.replace("-", "_"), ""))[0]
        try:
            rc = subprocess.call([python_exe, "-c", "import " + mod],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 stdin=subprocess.DEVNULL)
        except OSError:
            rc = -1
        if log is not None:
            log.write("檢查 import {0}：{1}".format(mod, "有" if rc == 0 else "沒有"))
        if rc != 0:
            out.append((spec, name))
    return out


def install_packages(python_exe, reqs, log, tails=None):
    """一個一個裝（其中一個裝不起來，不會連累別的）。回傳裝不起來的 [(pip 寫法, 名稱)]。

    tails 是 dict 的話，每個套件 pip 最後說的幾行會放進去（拿來判斷為什麼裝不起來）。"""
    for spec, name in reqs:
        say("      ── {0} ──".format(spec))
        tail = []
        run_logged([python_exe, "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-input", spec], log, tail=tail)
        if tails is not None:
            tails[name] = tail
    return missing_modules(python_exe, reqs, log)


def failure_hint(tails):
    """從 pip 最後說的話猜原因，回傳給人看的幾行。猜不出來就當成網路問題。"""
    said = " ".join(" ".join(t) for t in (tails or {}).values())
    if "No module named pip" in said:
        return ["程式的執行環境 .venv 裡少了安裝工具（pip）。",
                "把 .venv 資料夾改名（例如 .venv_舊的），再雙擊一次「開始」重新準備。"]
    if ("Microsoft Visual C++" in said or "Failed to build" in said
            or "Failed building wheel" in said or "Could not build wheels" in said
            or "No matching distribution" in said):
        return ["這台電腦的 Python（{0}.{1}）可能太新，這個套件還沒有對應的版本。".format(
                    *sys.version_info[:2]),
                "最簡單的做法：另外裝 Python 3.12（winget install -e --id Python.Python.3.12），",
                "把 .venv 資料夾改名（例如 .venv_舊的），再雙擊一次「開始」。"]
    return ["多半是沒有網路，或公司／學校的網路擋住了下載。"]


def purpose(name):
    return PACKAGES.get(name, ("", name))[1] or name


def too_old_message():
    have = "%d.%d" % tuple(sys.version_info[:2])
    need = "%d.%d" % MIN_VERSION
    if sys.version_info < (3, 6):
        # 3.6 以前的 Python 在 Windows 的命令視窗印中文可能直接出錯，只能用英文
        say("")
        say("  This program needs Python %s or newer, but this computer has %s." % (need, have))
        say("  Install a newer one in PowerShell:  winget install -e --id Python.Python.3.12")
        say("  then close this window and double-click the start file again.")
        return
    say("")
    say("  " + BAR)
    say("    Python 版本太舊")
    say("  " + BAR)
    say("    這台電腦的 Python 是 {0}，這個程式需要 {1} 以上。".format(have, need))
    say("")
    say("    裝新版（舊的不用移除，兩個可以並存）：")
    say("      1. 按開始鍵，輸入 PowerShell，按 Enter 打開")
    say("      2. 貼上下面這一行，按 Enter：")
    say("")
    say("           winget install -e --id Python.Python.3.12")
    say("")
    say("      3. 裝好之後，把這個視窗關掉，再雙擊一次「開始」")


def main(argv=None):
    # 印不出來的字用 ? 代替，不要因為一個字讓整個安裝停下來
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    if sys.version_info < MIN_VERSION:
        too_old_message()
        return 3
    return setup(ROOT)


def setup(root):
    reqs = read_requirements(root)
    vpy = venv_python(root)
    say("")
    say("  " + BAR)
    say("    多硬碟整理系統 —— 第一次使用，要先準備執行環境")
    say("  " + BAR)
    say("")
    say("    只有第一次需要，會做兩件事：")
    say("      1. 在這個資料夾裡建一個 .venv 資料夾（這個程式專用的 Python 環境）")
    say("      2. 從網路下載 {0} 個套件：{1}".format(
        len(reqs), "、".join("{0}（{1}）".format(n, purpose(n)) for _s, n in reqs)))
    say("")
    say("    不會動到這個資料夾以外的東西，你硬碟上的檔案一個都不會碰。")
    say("    大約 1～3 分鐘，需要網路。")
    if not ask_yes_no("要開始嗎？", default=True):
        say("")
        say("  好，什麼都沒有做。要用的時候再雙擊「開始」就會再問一次。")
        return 2

    log = Log(root)
    log.write("開始準備執行環境")
    say("")
    if os.path.isfile(vpy):
        say("  [1/2] 執行環境 .venv 已經有了，沿用。")
        log.write(".venv 已經有了")
    else:
        say("  [1/2] 建立執行環境 .venv（大約半分鐘）……")
        tail = []
        rc = run_logged([sys.executable, "-m", "venv", venv_dir(root)], log, tail=tail)
        if rc != 0 or not os.path.isfile(vpy):
            said = " ".join(tail)
            say("")
            say("  [錯誤] 建不出執行環境 .venv。")
            if "No module named venv" in said or "ensurepip" in said:
                say("    這台電腦上的 Python（{0}）不完整：".format(sys.executable))
                say("    少了建立執行環境要用的部分。請裝 python.org 或 winget 的正式版：")
                say("        winget install -e --id Python.Python.3.12")
                say("    裝好之後關掉這個視窗，再雙擊一次「開始」。")
            else:
                say("    常見原因：這個資料夾不能寫（放在「Program Files」底下、或是唯讀的碟），")
                say("    或是防毒軟體擋住了。把整個資料夾搬到例如 D:\\diskorg 再試一次。")
            say("    安裝紀錄：{0}（找不出原因的話把它傳給我）".format(log.shown(root)))
            return 4
        say("        完成。")

    say("")
    say("  [2/2] 下載並安裝套件（下面的英文是安裝程式自己的訊息，不用看）")
    tails = {}
    failed = install_packages(vpy, reqs, log, tails)
    say("")
    if not failed:
        log.write("全部完成")
        say("  [OK] 準備好了。以後雙擊「開始」就會直接進入程式。")
        say("       安裝紀錄：{0}".format(log.shown(root)))
        pause("按 Enter 進入程式……")
        return 0

    log.write("裝不起來：" + "、".join(n for _s, n in failed))
    say("  [注意] 這幾個套件沒裝好：")
    for _spec, name in failed:
        say("      {0}（{1}）".format(name, purpose(name)))
    say("")
    for line in failure_hint(tails):
        say("    " + line)
    say("    程式還是可以開，只是上面那些功能做不了。掃描之前請先補裝：")
    say("    進程式後選「其他 → 設定 → 外部工具」，它會問你要不要再裝一次。")
    say("    安裝紀錄：{0}".format(log.shown(root)))
    if ask_yes_no("先開程式嗎？", default=True):
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
