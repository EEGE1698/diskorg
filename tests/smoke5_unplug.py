"""極端情況測試：拔碟、換碟、掃描途中檔案被改。

核心不變式：**任何非完整的掃描都不能產生 done，也不能把別顆碟的檔案
寫進這顆碟的 disk_id。**
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test5")


import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402

s = config.load_settings()
s["thumbs"]["enabled"] = False
s["scan"]["commit_every"] = 5          # 讓批次邊界容易命中
config.save_settings(s)

config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

from diskorg import disks, identity, scanner, volumes  # noqa: E402

A_MOUNT = _bootstrap.FIX + "/t5_slotA"      # 模擬「E:」這個掛載點
FAIL = []


def check(name, cond, extra=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def w(root, rel, text="x"):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def paths_of(disk_id):
    return {r["rel_path"] for r in db.q(
        "SELECT rel_path FROM file WHERE disk_id=?", (disk_id,))}


# --------------------------------------------------------------- 假的磁碟區
# identity.snapshot() 會去問 volumes.list_volumes()，我們攔截它，
# 讓「同一個掛載點在不同時間回報不同的碟」變得可以模擬。
CURRENT = {"serial": "AAAA-0001", "label": "碟A", "cap": 100 * 1024**3,
           "present": True, "guid": r"\\?\Volume{aaaaaaaa-0000}\\"}


GONE = A_MOUNT + "_unplugged"


def unplug():
    """真實的拔碟：磁碟區列舉不到，掛載點本身也不存在。"""
    CURRENT["present"] = False
    if os.path.isdir(A_MOUNT):
        os.rename(A_MOUNT, GONE)


def replug():
    CURRENT["present"] = True
    if os.path.isdir(GONE):
        if os.path.isdir(A_MOUNT):
            shutil.rmtree(A_MOUNT)
        os.rename(GONE, A_MOUNT)


def fake_list_volumes():
    if not CURRENT["present"]:
        return []
    v = volumes.Volume(mount=A_MOUNT, label=CURRENT["label"],
                       serial=CURRENT["serial"], filesystem="NTFS",
                       drive_type="removable",
                       capacity_bytes=CURRENT["cap"], free_bytes=CURRENT["cap"] // 2)
    v.extra["disk_serial"] = CURRENT["serial"]
    return [v]


volumes.list_volumes = fake_list_volumes
disks.list_volumes = fake_list_volumes
identity.volume_guid_for = lambda mount: CURRENT["guid"]

# --------------------------------------------------------------- A 碟內容
shutil.rmtree(A_MOUNT, ignore_errors=True)
for i in range(40):
    w(A_MOUNT, f"A資料夾/檔案{i:03d}.txt", f"A-content-{i}\n" * 20)

did = disks.register(fake_list_volumes()[0], "碟A", pool="main")

print("\nA. 正常掃描（基準）")
r = scanner.scan(did, A_MOUNT)
check("走訪 40 檔", r["walk"]["files"] == 40, str(r["walk"]["files"]))
check("身分驗證有跑", r["walk"]["identity_checks"] > 0,
      str(r["walk"]["identity_checks"]))
check("狀態 done", disks.get_disk(did)["scan_state"] == "done",
      disks.get_disk(did)["scan_state"])

print("\nB. 走訪途中碟被拔掉 → 絕不能是 done")
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did,))
calls = {"n": 0}
_real_scandir = scanner.os.scandir


def unplug_after(path):
    calls["n"] += 1
    if calls["n"] == 2:
        unplug()
    return _real_scandir(path)


for extra in range(30):
    w(A_MOUNT, f"更多/子{extra:02d}/x.txt", "y")

scanner.os.scandir = unplug_after
try:
    r = scanner.walk_disk(did, A_MOUNT)
finally:
    scanner.os.scandir = _real_scandir
    replug()

check("走訪狀態是 offline", r["status"] == "offline", r["status"])
check("有寫下原因", bool(r["end_reason"]), r["end_reason"][:50])
check("沒有對帳", not r["reconciled"])
d = disks.get_disk(did)
check("碟狀態不是 done", d["scan_state"] != "done", d["scan_state"])
check("碟狀態是 offline 或 probing",
      d["scan_state"] in ("offline", "probing"), d["scan_state"])
check("walk_status 記成 offline", d["walk_status"] == "offline", d["walk_status"])
check("交易沒留著", not db.connect().in_transaction)

print("\nC. 掛載點被『另一顆碟』接管 → 檔案絕不能寫進原本的 disk_id")
before = paths_of(did)
# 把 A 碟內容換成 B 碟內容，並讓 list_volumes 回報不同的身分
shutil.rmtree(A_MOUNT, ignore_errors=True)
for i in range(60):
    w(A_MOUNT, f"B碟獨有資料夾/B檔{i:03d}.txt", "B-content\n" * 5)

calls2 = {"n": 0}


def swap_disk(path):
    calls2["n"] += 1
    if calls2["n"] == 2:
        CURRENT.update(serial="BBBB-0002", label="碟B",
                       guid=r"\\?\Volume{bbbbbbbb-0000}\\")
    return _real_scandir(path)


scanner.os.scandir = swap_disk
try:
    r = scanner.walk_disk(did, A_MOUNT)
finally:
    scanner.os.scandir = _real_scandir

check("走訪狀態是 identity_changed", r["status"] == "identity_changed", r["status"])
check("identity_ok 記成 False", r["identity_ok"] is False)
check("原因說得出是哪個欄位不同",
      "GUID" in r["end_reason"] or "序號" in r["end_reason"], r["end_reason"][:60])
after = paths_of(did)
b_leaked = {p for p in after if p.startswith("B碟獨有資料夾")}
check("B 碟的檔案沒有寫進 A 碟的 disk_id", not b_leaked,
      f"洩漏 {len(b_leaked)} 筆")
d = disks.get_disk(did)
check("碟狀態不是 done", d["scan_state"] != "done", d["scan_state"])
check("沒有對帳（不能把 A 的檔案當成消失）", not r["reconciled"])
gone = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                 " missing_since IS NOT NULL", (did,), 0)
check("A 碟原有檔案沒被標記消失", gone == 0, str(gone))

# 還原成 A 碟
CURRENT.update(serial="AAAA-0001", label="碟A",
               guid=r"\\?\Volume{aaaaaaaa-0000}\\")
shutil.rmtree(A_MOUNT, ignore_errors=True)
for i in range(40):
    w(A_MOUNT, f"A資料夾/檔案{i:03d}.txt", f"A-content-{i}\n" * 20)

print("\nD. 探測途中碟被拔掉 → 大量 failed 不能算完成")
db.execute("UPDATE file SET probe_state='pending', missing_since=NULL"
           " WHERE disk_id=?", (did,))
disks.update_disk(did, walk_status="done")
_real_hash = scanner.hashing.hash_file
hcalls = {"n": 0}


def hash_then_unplug(path, size):
    hcalls["n"] += 1
    if hcalls["n"] == 3:
        unplug()
        raise OSError(5, "Input/output error")
    return _real_hash(path, size)


scanner.hashing.hash_file = hash_then_unplug
try:
    r = scanner.probe_disk(did, A_MOUNT)
finally:
    scanner.hashing.hash_file = _real_hash
    replug()

check("探測狀態是 offline", r["status"] == "offline", r["status"])
d = disks.get_disk(did)
check("碟狀態不是 done", d["scan_state"] != "done", d["scan_state"])
check("碟狀態是 offline", d["scan_state"] == "offline", d["scan_state"])
check("沒有把幾十萬個 failed 當成跑完",
      r["failed"] <= 1, f"failed={r['failed']}")

print("\nE. 探測期間檔案被替換 → 雜湊作廢、標回 pending")
disks.update_disk(did, walk_status="done")
db.execute("UPDATE file SET probe_state='pending', quick_hash=NULL,"
           " probe_error=NULL WHERE disk_id=?", (did,))
victim_rel = "A資料夾/檔案000.txt"
victim = os.path.join(A_MOUNT, victim_rel)
_real_hash2 = scanner.hashing.hash_file


def hash_then_modify(path, size):
    out = _real_hash2(path, size)
    if path.endswith("檔案000.txt"):
        # 模擬雜湊算到一半，別的程式把檔案換掉
        with open(path, "w", encoding="utf-8") as f:
            f.write("完全不同的新內容" * 50)
        os.utime(path, (0, 0))
    return out


scanner.hashing.hash_file = hash_then_modify
try:
    r = scanner.probe_disk(did, A_MOUNT)
finally:
    scanner.hashing.hash_file = _real_hash2

check("有偵測到 1 個檔案被改", r["changed"] == 1, str(r["changed"]))
row = db.q1("SELECT probe_state, quick_hash, probe_error FROM file"
            " WHERE disk_id=? AND rel_path=?", (did, victim_rel))
# v0.7.1：轉回 pending 的時機從「跑完」改成「下一輪開跑前」，
# 跟 partial 統一在同一個地方（partial 留在 while True 裡重試會無限迴圈，
# 所以兩者都改成開跑前轉）。所以這一輪結束時它還是 changed，
# 真正要保證的是「有排進重試佇列」而且「下一輪真的會重做」。
check("被改的檔案排進重試佇列（changed 或 pending）",
      row["probe_state"] in ("changed", "pending"), row["probe_state"])
check("狀態算得出還有事情沒做完",
      disks.disk_stats(did)["pending"] >= 1,
      str(disks.disk_stats(did)["pending"]))
check("作廢的雜湊沒有留下", row["quick_hash"] is None, str(row["quick_hash"]))
check("有寫明原因", "修改" in (row["probe_error"] or ""), row["probe_error"] or "")
check("其他檔案照常完成", r["done"] >= 38, str(r["done"]))
d = disks.get_disk(did)
check("還有待重試所以狀態是 probing", d["scan_state"] == "probing",
      d["scan_state"])

# 這一段最後才驗「下一輪真的會重做」——順序要放在上面那些檢查之後，
# 因為跑完之後 pending 就歸零了。
row2 = db.q1("SELECT probe_state FROM file WHERE disk_id=? AND rel_path=?",
             (did, victim_rel))
scanner.probe_disk(did, A_MOUNT)
row2 = db.q1("SELECT probe_state FROM file WHERE disk_id=? AND rel_path=?",
             (did, victim_rel))
check("★ 下一輪真的會重做它，而且做完", row2["probe_state"] == "done",
      str(row2["probe_state"]))

print("\nF. 探測失敗（真的壞檔）→ 不能算完成")
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did,))
disks.update_disk(did, walk_status="done")
_real_hash3 = scanner.hashing.hash_file
_real_snapshot = identity.snapshot


def one_bad(path, size):
    if path.endswith("檔案005.txt"):
        raise OSError(5, "Input/output error")
    return _real_hash3(path, size)


scanner.hashing.hash_file = one_bad
try:
    r = scanner.probe_disk(did, A_MOUNT)
finally:
    scanner.hashing.hash_file = _real_hash3

check("有 1 個檔案失敗", r["failed"] == 1, str(r["failed"]))
check("待探測歸零", r["left"] == 0, str(r["left"]))
d = disks.get_disk(did)
check("有失敗就不是 done，而是 incomplete",
      d["scan_state"] == "incomplete", d["scan_state"])

print("\nG. 修好之後重跑 → 才會回到 done")
db.execute("UPDATE file SET probe_state='pending', probe_error=NULL"
           " WHERE disk_id=? AND probe_state='failed'", (did,))
r = scanner.probe_disk(did, A_MOUNT)
d = disks.get_disk(did)
check("全部成功後回到 done", d["scan_state"] == "done", d["scan_state"])

print("\nH. 程式被強制結束 → 下次啟動要收拾孤兒")
db.execute("INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status)"
           " VALUES(?,?,?,?,'running')", (did, A_MOUNT, "walk", db.now_iso()))
disks.update_disk(did, scan_state="walking")
n = scanner.close_orphan_runs()
check("收拾了 1 個孤兒場次", n == 1, str(n))
row = db.q1("SELECT status, end_reason FROM scan_run ORDER BY run_id DESC LIMIT 1")
check("孤兒場次標成 aborted", row["status"] == "aborted", row["status"])
check("有寫原因", "非正常結束" in (row["end_reason"] or ""), row["end_reason"] or "")
d = disks.get_disk(did)
check("碟狀態不再是 walking", d["scan_state"] != "walking", d["scan_state"])
check("碟狀態是 interrupted", d["scan_state"] == "interrupted", d["scan_state"])

print("\nI. 身分比對本身")
fp = identity.Fingerprint(volume_guid="G1", volume_serial="S1",
                          capacity_bytes=1000, filesystem="NTFS")
same = identity.Fingerprint(volume_guid="G1", volume_serial="S1",
                            capacity_bytes=1000, filesystem="NTFS")
check("相同 → ok", identity.compare(fp, same)[0] == identity.OK)
check("不見了 → offline", identity.compare(fp, None)[0] == identity.OFFLINE)
check("GUID 不同 → changed",
      identity.compare(fp, identity.Fingerprint(
          volume_guid="G2", volume_serial="S1", capacity_bytes=1000))[0]
      == identity.CHANGED)
check("卷序號不同 → changed",
      identity.compare(fp, identity.Fingerprint(
          volume_serial="S2", capacity_bytes=1000))[0] == identity.CHANGED)
check("容量差很多 → changed",
      identity.compare(fp, identity.Fingerprint(
          volume_serial="S1", capacity_bytes=4000))[0] == identity.CHANGED)
check("檔案系統變了（被重新格式化）→ changed",
      identity.compare(fp, identity.Fingerprint(
          volume_serial="S1", capacity_bytes=1000, filesystem="exFAT"))[0]
      == identity.CHANGED)
check("外接盒不傳序號（欄位空）→ 不因此判定改變",
      identity.compare(
          identity.Fingerprint(volume_serial="S1", disk_serial="", capacity_bytes=1000),
          identity.Fingerprint(volume_serial="S1", disk_serial="X", capacity_bytes=1000)
      )[0] == identity.OK)
res, why = identity.compare(identity.Fingerprint(), identity.Fingerprint())
check("完全沒有可比對欄位時要講出來", "無法確認" in why, why)

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
