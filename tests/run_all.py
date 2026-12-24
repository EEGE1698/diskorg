"""跑全部測試，回報真正的成敗。這是唯一該用的入口。

    python tests/run_all.py            全部
    python tests/run_all.py 1-9        只跑第 1～9 支（環境一個指令只能跑幾分鐘時，分兩段跑）
    python tests/run_all.py 10-20      第 10～20 支
    python tests/run_all.py smoke15    只跑名字裡有 smoke15 的

為什麼需要它：每支測試各自 print、各自 sys.exit，人工一支一支跑很容易
把「崩潰」看成「跑完」（v0.7.1 的 smoke.py 就是這樣被我當成通過的）。
這支只看退出碼，不看畫面上印了什麼。

退出碼：全過 0，有任何一支失敗（或逾時）1。

★ v0.9.3：
  * 每一支開始時就先印出名字（而且馬上送出）：整套被外面的時間限制砍掉時，
    看得到停在哪一支（以前要等那一支跑完才印，被砍掉就什麼都看不到）
  * 子行程的輸出寫到暫存檔，不用管線：測試裡開的外部程式（exiftool 常駐之類）
    就算還握著輸出，也不會讓這裡一直等
  * 子行程的標準輸入接到空的：任何一支測試都不可能停下來等人按 Enter
  * 每一支有自己的時間上限（預設 900 秒，環境變數 DISKORG_TEST_TIMEOUT 可以改），
    超過就算失敗、繼續跑下一支
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)

ORDER = [
    ("smoke.py", "端到端：登記→走訪→探測→報表"),
    ("smoke2.py", "探測各型別、中斷續作、EXIF 常駐、fd"),
    ("smoke3_health.py", "SMART／事件記錄／趨勢／check_disk 進入點"),
    ("smoke4_rescan.py", "編目對帳、幽靈列、空碟"),
    ("smoke5_unplug.py", "拔碟／換碟／檔案被改"),
    ("smoke6_schema.py", "大小寫、硬連結、雜湊配方、效能、v4→v5"),
    ("smoke7_identity.py", "認碟、克隆碟、身分退化、雜湊可攜"),
    ("smoke8_policy.py", "(b) 放置規則、保守預設、風險盤點"),
    ("smoke9_probe_loop.py", "探測無限迴圈、partial 語意、rebind"),
    ("smoke10_disaster.py", "災難情境：拔碟／斷電／換碟／檔案變動"),
    ("smoke11_accounting.py", "檔數對帳：跳過計數、is_dir 失敗、成因分類"),
    ("smoke12_txn_links.py", "對帳交易收尾、連結判定三值、佔位檔復活"),
    ("smoke13_signals.py", "分類訊號：同裝置／同批時間／截圖資料夾"),
    ("smoke14_disputes.py", "爭議區：該進來的都進來、一律保護、決定不消失"),
    ("smoke15_loss_audit.py", "遺失盤點：測試隔離、備份、設定、對帳、重探"),
    ("smoke16_audit11.py", "第11輪審查：開掃身分、第二份綁定、偷換內容、假碟"),
    ("smoke17_audit12.py", "第12輪審查：備份寫到一半、fsync、確認不了、收尾複驗"),
    ("smoke18_firstrun.py", "第一次安裝與開啟：啟動檔、準備環境、出錯紀錄、下一步提示"),
    ("smoke19_audit13.py", "第13輪審查：走訪出錯的狀態、CSV 公式、進度列、全形輸入"),
    ("smoke20_onebutton.py", "首頁走真的程式：新碟只問名字、認得的補測、換碟不誤掃"),
    ("smoke21_eject.py", "掃完的安全退出：只有外接碟、碟出事不碰"),
    ("smoke22_dock.py", "外接盒序號相同的多顆碟：能登記新碟、不弄混"),
    ("smoke23_identity_v2.py", "認碟規則：分割表、強弱依據、複製碟"),
    ("smoke24_upgrade_v10.py", "v9→v10 升級、身分紀錄、健檢結果重算、一行提醒"),
    ("smoke25_volumes_read.py", "讀磁碟區：身分欄位、上鎖、讀不到"),
    ("smoke26_events.py", "磁碟錯誤歸給當時接著的那一顆"),
    ("smoke27_plugwatch.py", "偵測接上／拔除、倒數、不阻塞輸入"),
    ("smoke28_nav.py", "選單：最多三項、0 返回、Q 離開"),
    ("smoke29_arrive.py", "辨識之後該進哪一頁、對照表"),
    ("smoke24_menu.py", "三層選單：每層最多三項、舊功能照對照表都按得到"),
    ("smoke30_home.py", "首頁：倒數、辨識後進對的頁、換了碟不寫入"),
    ("smoke31_scanwatch.py", "掃描中按 Q 停止、接上拔除只提示一行"),
    ("smoke_flow.py", "同一份編目連續走完整個流程"),
]


sys.path.insert(0, TESTS_DIR)
import _bootstrap  # noqa: E402


def _clean():
    """只清測試沙盒，**其他地方一律不碰**。

    ★ v0.9.1 以前這裡會刪專案根目錄底下所有 data_* / exports_* / _* 資料夾，
      以及 config/ 裡所有 settings_*.json。那些名字是測試自己取的沒錯，
      但使用者也很可能取一樣的名字：手動把 data 複製成 data_old、
      把設定存一份 settings_備份.json——照 README 跑一次測試，就沒了。
      現在測試只准寫沙盒（見 _bootstrap.isolate），所以這裡也只清沙盒。
    """
    import shutil
    import stat

    def _force(fn, path, _exc):
        # Windows 刪不掉唯讀檔（有一支測試會做唯讀的假編目），不處理的話第二次跑就出錯
        try:
            os.chmod(path, stat.S_IWRITE)
            fn(path)
        except OSError:
            pass

    key = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(_bootstrap.SANDBOX, **{key: _force})


# 這幾個是使用者自己的東西。任何一支測試跑完之後，這裡面只要有一個檔案
# 被新增、刪除或改過，那支測試就算失敗——不管它自己回報什麼。
_GUARDED = ("data", "exports", "config")


def _snapshot() -> dict:
    snap: dict = {}
    for top in _GUARDED:
        base = os.path.join(ROOT, top)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                fp = os.path.join(dirpath, fn)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                snap[os.path.relpath(fp, ROOT)] = (st.st_size, st.st_mtime_ns)
    # 專案根目錄本身：不准多出任何東西（以前測試會在這裡建 _acct_a、data_test…）
    try:
        for name in os.listdir(ROOT):
            if name in ("__pycache__", ".pytest_cache"):
                continue
            snap["<root>/" + name] = ("entry",)
    except OSError:
        pass
    return snap


def _diff(a: dict, b: dict) -> list[str]:
    out = []
    for k in sorted(set(a) | set(b)):
        if k not in b:
            out.append(f"被刪掉：{k}")
        elif k not in a:
            out.append(f"多出來：{k}")
        elif a[k] != b[k]:
            out.append(f"被改過：{k}")
    return out


def _pick(args: list[str]) -> list[tuple[str, str]]:
    """命令列選哪幾支：`1-9`、`10`、`smoke15`（名字裡有這段字）。沒給就全部。"""
    if not args:
        return list(ORDER)
    chosen: list[int] = []
    for a in args:
        rng = a.split("-")
        if len(rng) == 2 and rng[0].isdigit() and rng[1].isdigit():
            chosen += list(range(int(rng[0]), int(rng[1]) + 1))
        elif a.isdigit():
            chosen.append(int(a))
        else:
            chosen += [i + 1 for i, (f, _d) in enumerate(ORDER) if a in f]
    seen: list[int] = []
    for i in chosen:
        if 1 <= i <= len(ORDER) and i not in seen:
            seen.append(i)
    return [ORDER[i - 1] for i in sorted(seen)]


def _environment_line() -> str:
    """跑測試的環境：別人回報「跑很慢／跑不完」時，先看這一行。"""
    tools = [(n, shutil.which(n) is not None) for n in ("ffprobe", "exiftool", "7z")]
    return (f"Python {sys.version.split()[0]}｜"
            + "、".join(f"{n} {'有' if ok else '沒有'}" for n, ok in tools)
            + f"｜沙盒 {_bootstrap.SANDBOX}")


def _run_one(path: str, limit: float) -> tuple[int | None, str]:
    """跑一支。回傳 (離開碼；逾時是 None, 輸出)。"""
    with tempfile.TemporaryFile() as out_f:
        # UTF-8 模式，跟程式本身一樣（start.cmd 的 -X utf8）。不開的話中文 Windows 用 cp950，
        # 測試自己印字就當掉。用環境變數：測試再開的子行程也要一樣
        p = subprocess.Popen([sys.executable, path], cwd=ROOT,
                             env=dict(os.environ, PYTHONUTF8="1"),
                             stdin=subprocess.DEVNULL, stdout=out_f,
                             stderr=subprocess.STDOUT)
        try:
            rc: int | None = p.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            rc = None
        out_f.seek(0)
        return rc, out_f.read().decode("utf-8", "replace")


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "-v"]
    verbose = "-v" in sys.argv
    todo = _pick(args)
    try:
        limit = float(os.environ.get("DISKORG_TEST_TIMEOUT", "900"))
    except ValueError:
        limit = 900.0
    results = []
    # 輸出導到檔案或管線時，中文 Windows 是 cp950，印不出 ✓ ✗（整支會在這裡當掉）
    ok_mark, bad_mark = "✓", "✗"
    try:
        (ok_mark + bad_mark).encode(sys.stdout.encoding or "utf-8")
    except (UnicodeError, LookupError):
        ok_mark, bad_mark = "O", "X"
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    print("=" * 72)
    print(_environment_line(), flush=True)
    if len(todo) != len(ORDER):
        print(f"（只跑其中 {len(todo)} 支；全部共 {len(ORDER)} 支）", flush=True)
    for fname, desc in todo:
        path = os.path.join(TESTS_DIR, fname)
        if not os.path.exists(path):
            results.append((fname, "缺檔", 0.0, ""))
            print(f"{bad_mark} {fname:<24} 找不到這支測試", flush=True)
            continue
        # 先印名字、馬上送出：被外面的時間限制砍掉時，看得到停在哪一支
        print(f"  {fname:<24} {desc:<34} ", end="", flush=True)
        _clean()
        before = _snapshot()
        t0 = time.time()
        rc, out = _run_one(path, limit)
        el = time.time() - t0
        if verbose:
            print()
            print(out)
        # 抓出失敗的項目名稱給人看
        fails = [ln.strip() for ln in out.replace("\r", "\n").splitlines()
                 if ln.strip().startswith("FAIL")]
        touched = _diff(before, _snapshot())
        timed_out = rc is None
        if timed_out:
            rc = 1
        if touched:
            # 碰到使用者的資料夾，一律算失敗
            rc = rc or 1
            fails = [f"FAIL  ★★ 測試碰到了真正的資料夾：{t}" for t in touched[:6]] + fails
        tail = ""
        if rc != 0:
            tb = [ln for ln in out.splitlines() if ln.strip()]
            tail = (f"超過 {limit:.0f} 秒還沒跑完，已經停掉" if timed_out
                    else f"碰到真正的資料夾 {len(touched)} 處" if touched
                    else (tb[-1][:110] if tb else ""))
        results.append((fname, "通過" if rc == 0 else ("逾時" if timed_out else "失敗"),
                        el, tail))
        mark = ok_mark if rc == 0 else bad_mark
        print(f"{mark} {el:5.1f}s", flush=True)
        for f in fails[:6]:
            print(f"      {f}")
        if rc != 0 and tail:
            print(f"      → {tail}", flush=True)
    _clean()

    print("=" * 72)
    bad = [r for r in results if r[1] != "通過"]
    total = sum(r[2] for r in results)
    part = "" if len(todo) == len(ORDER) else f"（這次只跑了其中 {len(todo)} 支，全部共 {len(ORDER)} 支）"
    if bad:
        print(f"失敗 {len(bad)} / {len(results)} 支，共 {total:.0f} 秒{part}：")
        for name, st, _el, tail in bad:
            print(f"  {name}：{st}　{tail}")
        return 1
    if part:
        print(f"選的 {len(results)} 支全部通過，共 {total:.0f} 秒{part}。")
    else:
        print(f"全部 {len(results)} 支通過，共 {total:.0f} 秒。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
