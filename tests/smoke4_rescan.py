"""重掃一致性測試：編目對帳。

這是整套系統最危險的失效模式——「編目宣稱存在、碟上其實沒有」。
之後階段②會拿編目去判斷「這份已經有備份了」，錯一次就可能刪掉唯一的一份。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test4")


import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402

# 關掉縮圖，這支測試只關心編目一致性
s = config.load_settings()
s["thumbs"]["enabled"] = False
config.save_settings(s)

config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

from diskorg import disks, scanner, volumes  # noqa: E402

MOUNT = _bootstrap.FIX + "/testdisk4"
FAIL = []


def check(name, cond, extra=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def w(rel, text="x"):
    p = os.path.join(MOUNT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def live_paths():
    return {r["rel_path"] for r in db.q(
        "SELECT rel_path FROM file WHERE missing_since IS NULL")}


def gone_paths():
    return {r["rel_path"] for r in db.q(
        "SELECT rel_path FROM file WHERE missing_since IS NOT NULL")}


# ===================================================== 建立初始內容
shutil.rmtree(MOUNT, ignore_errors=True)
w("根層.txt", "root")
w("A/一.txt", "a1")
w("A/二.txt", "a2")
w("A/B/深層.txt", "deep")
w("C/單獨.txt", "c1")
os.makedirs(os.path.join(MOUNT, "空資料夾"), exist_ok=True)

vol = volumes.Volume(mount=MOUNT, label="重掃測試", serial="R-0001",
                     filesystem="NTFS", drive_type="removable",
                     capacity_bytes=100 * 1024**3, free_bytes=50 * 1024**3)
did = disks.register(vol, "重掃測試碟", pool="main")

print("\nA. 第一次完整掃描")
r = scanner.scan(did, MOUNT)
check("走訪到 5 個檔案", r["walk"]["files"] == 5, str(r["walk"]["files"]))
check("沒有目錄錯誤", r["walk"]["dir_errors"] == 0)
check("有做對帳", r["walk"]["reconciled"] is True)
check("第一次沒有消失的檔案", r["walk"]["gone"] == 0, str(r["walk"]["gone"]))
check("編目 5 筆", len(live_paths()) == 5, str(len(live_paths())))
d = disks.get_disk(did)
check("狀態變 done", d["scan_state"] == "done", d["scan_state"])
st = disks.disk_stats(did)
check("disk_stats 5 檔", st["files"] == 5, str(st["files"]))

print("\nB. 刪掉整個 A/ 之後重掃 → 應該標記 3 個消失，不是留著幽靈")
shutil.rmtree(os.path.join(MOUNT, "A"))
r = scanner.walk_disk(did, MOUNT)
check("走訪到 2 個檔案", r["files"] == 2, str(r["files"]))
check("對帳標記 3 個消失", r["gone"] == 3, str(r["gone"]))
check("有效編目剩 2 筆", live_paths() == {"根層.txt", "C/單獨.txt"},
      str(sorted(live_paths())))
check("消失的是 A 底下那 3 個",
      gone_paths() == {"A/一.txt", "A/二.txt", "A/B/深層.txt"},
      str(sorted(gone_paths())))
st = disks.disk_stats(did)
check("disk_stats 不算消失的", st["files"] == 2, str(st["files"]))
check("disk_stats 回報 missing=3", st["missing"] == 3, str(st["missing"]))
fr = db.q1("SELECT missing_since FROM folder WHERE rel_path='A'")
check("資料夾 A 也標記消失", fr and fr["missing_since"] is not None)

print("\nC. 資料夾大小重算不含消失的檔案")
root = db.q1("SELECT tree_files, tree_bytes FROM folder WHERE rel_path=''")
check("根目錄 tree_files=2", root["tree_files"] == 2, str(root["tree_files"]))

print("\nD. 報表與 CSV 都排除消失的檔案，但單獨列出來")
p = report.build_html(str(config.EXPORT_DIR / "r.html"))
html = open(p, encoding="utf-8").read()
check("HTML 有「已經找不到了」專節", "已經找不到了" in html)
check("HTML 的類型分佈不含消失的", "A/一.txt" not in html.split("已經找不到了")[0])
check("missing_files() 回 3 筆", len(report.missing_files()) == 3)
files = report.export_csvs()
csv_text = open([f for f in files if "檔案清單" in f][0], encoding="utf-8").read()
check("CSV 不含消失的檔案", "A/一.txt" not in csv_text)
check("CSV 含還在的檔案", "C/單獨.txt" in csv_text)

print("\nE. 檔案回來了 → 標記自動清掉（所以誤判可以救）")
w("A/一.txt", "a1")
r = scanner.walk_disk(did, MOUNT)
check("走訪到 3 個檔案", r["files"] == 3, str(r["files"]))
check("A/一.txt 回到有效編目", "A/一.txt" in live_paths())
check("剩 2 個仍標記消失", len(gone_paths()) == 2, str(sorted(gone_paths())))
row = db.q1("SELECT probe_state, missing_since FROM file WHERE rel_path='A/一.txt'")
check("回來的檔案重新排入探測", row["probe_state"] == "pending", row["probe_state"])
check("missing_since 已清空", row["missing_since"] is None)

print("\nF. 改名 = 舊的消失 + 新的出現")
os.rename(os.path.join(MOUNT, "C/單獨.txt"), os.path.join(MOUNT, "C/改名了.txt"))
r = scanner.walk_disk(did, MOUNT)
check("新名字進編目", "C/改名了.txt" in live_paths())
check("舊名字標記消失", "C/單獨.txt" in gone_paths())

print("\nG. 走訪中斷時絕不對帳（半掃描不能當成刪除）")
import diskorg.scanner as sc  # noqa: E402
before_live = len(live_paths())
_orig = sc.os.scandir
calls = {"n": 0}


def boom(path):
    calls["n"] += 1
    if calls["n"] > 1:
        raise KeyboardInterrupt()
    return _orig(path)


sc.os.scandir = boom
try:
    r = sc.walk_disk(did, MOUNT)
finally:
    sc.os.scandir = _orig
check("狀態是 interrupted 而不是 done",
      r["status"] == "interrupted", r["status"])
check("中斷時沒有對帳", not r.get("reconciled"), str(r.get("reconciled")))
check("有效編目筆數沒被誤砍", len(live_paths()) == before_live,
      f"{len(live_paths())} vs {before_live}")
check("交易沒留著開著", not db.connect().in_transaction)

print("\nH. 目錄打不開時也絕不對帳")
# 容器裡是 root，chmod 擋不住，所以直接讓 scandir 對那個路徑丟 PermissionError
locked = os.path.join(MOUNT, "鎖住的資料夾")
os.makedirs(locked, exist_ok=True)
w("鎖住的資料夾/裡面.txt", "inside")
scanner.walk_disk(did, MOUNT)          # 先讓它進編目
before_live = len(live_paths())
_real_scandir = sc.os.scandir


def deny(path):
    if "鎖住的資料夾" in str(path):
        raise PermissionError(13, "Permission denied")
    return _real_scandir(path)


sc.os.scandir = deny
try:
    r = scanner.walk_disk(did, MOUNT)
    check("偵測到目錄錯誤", r["dir_errors"] >= 1, str(r["dir_errors"]))
    check("有目錄錯誤就不對帳", not r["reconciled"], str(r["reconciled"]))
    check("裡面的檔案沒被誤判消失",
          "鎖住的資料夾/裡面.txt" in live_paths())
    check("有效編目筆數不變", len(live_paths()) == before_live,
          f"{len(live_paths())} vs {before_live}")
finally:
    sc.os.scandir = _real_scandir

print("\nI. 空碟不會卡在 probing")
shutil.rmtree(_bootstrap.FIX + "/testdisk4_empty", ignore_errors=True)
os.makedirs(_bootstrap.FIX + "/testdisk4_empty/$RECYCLE.BIN", exist_ok=True)
with open(_bootstrap.FIX + "/testdisk4_empty/pagefile.sys", "w") as f:
    f.write("x")     # 這兩個都會被略過 → 等於 0 個可編目檔案
v2 = volumes.Volume(mount=_bootstrap.FIX + "/testdisk4_empty", label="空", serial="R-0002",
                    filesystem="NTFS", capacity_bytes=1024**3, free_bytes=1024**3)
did2 = disks.register(v2, "空碟", pool="main")
r = scanner.scan(did2, _bootstrap.FIX + "/testdisk4_empty")
d2 = disks.get_disk(did2)
check("空碟走訪 0 檔", r["walk"]["files"] == 0, str(r["walk"]["files"]))
check("空碟狀態變 done 不卡 probing", d2["scan_state"] == "done", d2["scan_state"])

print("\nJ. 只補探測跑第二次不會卡住")
r = scanner.probe_disk(did2, _bootstrap.FIX + "/testdisk4_empty")
check("沒有 pending 也能正常回傳", r["status"] == "done", r["status"])
check("狀態仍是 done", disks.get_disk(did2)["scan_state"] == "done")

print("\nK. 檔名含代理字元不會毀掉整趟走訪")
# 用字串路徑：Linux 上 \udcff 會還原成位元組 0xFF；NTFS 本來就收落單的代理字元
bad = os.path.join(MOUNT, "壞檔名_\udcff.txt")
try:
    with open(bad, "wb") as f:
        f.write(b"x")
    made = True
except OSError:
    made = False
if made:
    r = scanner.walk_disk(did, MOUNT)
    check("走訪仍然完成", r["status"] == "done", r["status"])
    check("其他檔案照樣在編目裡", "根層.txt" in live_paths())
    print(f"     （壞列數 bad_rows={r.get('bad_rows')}）")
else:
    print("     （這個檔案系統不接受代理字元檔名，跳過）")

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
