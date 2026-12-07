"""v0.7：使用者選了 (b)「危險的碟只是不放弄丟就再也拿不到的資料」。

這支測試釘住的核心是**保守預設**：未判定一律當成不可再生。
那一行寫錯的話，第③段會把唯一的一份排到快壞的碟上，
第④段還會複製完把來源刪掉——資料永久消失。
"""
import os
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test8")


import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402

s = config.load_settings()
s["thumbs"]["enabled"] = False
config.save_settings(s)
config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

from diskorg import disks, policy, scanner, volumes  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def mkdisk(nick, pool="main", verdict=None, cap=500 * 1000**3, free=None):
    did = disks.register_manual(nick, cap, "NTFS", pool)
    disks.update_disk(did, health_verdict=verdict,
                      free_bytes=cap // 2 if free is None else free)
    return did


def addfile(did, rel, size=1000, replaceable=policy.UNJUDGED):
    db.execute(
        "INSERT INTO file(disk_id,rel_path,path_key,parent_path,name,ext,"
        " size_bytes,kind,probe_state,replaceable) VALUES(?,?,?,'',?,'.bin',?,"
        " 'other','done',?)",
        (did, rel, rel.casefold(), rel, size, replaceable))


# ===================================================== A. 保守預設
print("\nA. 未判定一律當成不可再生（這是整個模組最重要的一行）")
check("★ NULL（未判定）→ 當成不可再生",
      policy.is_irreplaceable(policy.UNJUDGED) is True)
check("明確標為不可再生 → 不可再生",
      policy.is_irreplaceable(policy.IRREPLACEABLE) is True)
check("只有明確標為「可再取得」才放行",
      policy.is_irreplaceable(policy.REPLACEABLE) is False)
check("奇怪的值也往保守靠（0/1 以外）",
      policy.is_irreplaceable(7) is True and policy.is_irreplaceable("") is True)

# ===================================================== B. (b) 的規則本體
print("\nB. 危險的碟不是不能用，只是不收不可再生的資料")
cases = [
    ("good", True, "良好"),
    ("watch", True, "注意 → 可以放，但排序讓好碟先拿"),
    ("unknown", True, "讀不到 SMART → 可以放（外接盒不傳很常見）"),
    ("danger", False, "危險 → 唯一被擋下的"),
    (None, True, "沒檢查過 → 視為 unknown，可以放"),
]
for verdict, expect_ok, desc in cases:
    d = {"health_verdict": verdict}

    class Row(dict):
        def keys(self): return list(super().keys())
    ok, why = policy.can_hold_irreplaceable(Row(d))
    check(f"{desc}", ok is expect_ok, f"ok={ok} why={why[:40]}")

check("★ 只有 danger 是硬擋", policy.BLOCKS_IRREPLACEABLE == ("danger",),
      str(policy.BLOCKS_IRREPLACEABLE))


class Row(dict):
    def keys(self): return list(dict.keys(self))


print("\nB2. 放不可再生資料的優先序：良好先用完才輪到其他")
prefs = {v: policy.placement_preference(Row({"health_verdict": v}))
         for v in ("good", "unknown", "watch", "danger")}
check("良好排最前", prefs["good"] < prefs["unknown"], str(prefs))
check("讀不到排在「注意」前面（讀不到不是壞消息，只是沒消息）",
      prefs["unknown"] < prefs["watch"], str(prefs))
check("危險排最後", prefs["danger"] > prefs["watch"], str(prefs))

# ===================================================== C. ③只吃 done
print("\nC. 分配只能吃「已完成」的碟")
for st, expect in (("done", True), ("probing", False), ("incomplete", False),
                   ("identity_unknown", False), ("never", False)):
    ok, why = policy.disk_is_scan_trusted(Row({"scan_state": st}))
    check(f"scan_state={st} → {'可用' if expect else '不可用'}",
          ok is expect, why[:46])

# ===================================================== D. 初步判定
print("\nD. 第①段只斷言使用者自己宣告過的事")
val, why = policy.provisional_replaceability(Row({"pool": "media"}))
check("媒體池（你已決定不備份）→ 可再取得",
      val == policy.REPLACEABLE, f"{val} / {why}")
val, why = policy.provisional_replaceability(Row({"pool": "main"}))
check("★ 主池 → 留未判定，不可以推成不可再生也不可以推成可再生",
      val is policy.UNJUDGED, f"{val} / {why}")
val, _ = policy.provisional_replaceability(Row({"pool": "unassigned"}))
check("未指定池 → 未判定", val is policy.UNJUDGED, str(val))
# v0.7.2：backup 池改成「留未判定」。原本推「鏡像來源在別處所以可再取得」
# 太大膽——來源還在不在正是這整套系統要解決的問題，不能當前提。
# 來源碟壞了、或搬完把來源刪了，備份碟上那一份就是唯一的一份。
val, why = policy.provisional_replaceability(Row({"pool": "backup"}))
check("★ 備份碟 → 留未判定（不可以假設來源還在）",
      val is policy.UNJUDGED, f"{val} / {why}")
check("只有 media 池會被推成可再取得",
      policy.provisional_replaceability(Row({"pool": "media"}))[0]
      == policy.REPLACEABLE)

# ===================================================== E. 走訪會寫入初步判定
print("\nE. 走訪結束會把初步判定寫進尚未判定的列")
MOUNT = _bootstrap.FIX + "/testdisk8"
shutil.rmtree(MOUNT, ignore_errors=True)
os.makedirs(os.path.join(MOUNT, "影片"), exist_ok=True)
for i in range(3):
    with open(os.path.join(MOUNT, "影片", f"v{i}.mkv"), "w") as f:
        f.write("x" * 100)

vol = volumes.Volume(mount=MOUNT, label="媒體", serial="S8-0001",
                     filesystem="exFAT", drive_type="removable",
                     capacity_bytes=500 * 1000**3, free_bytes=250 * 1000**3)
mid = disks.register(vol, "媒體碟8", pool="media")
scanner.walk_disk(mid, MOUNT)
n_rep = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND replaceable=1",
                  (mid,), 0)
check("媒體池的檔案被標成可再取得", n_rep == 3, str(n_rep))
row = db.q1("SELECT replaceable_why, replaceable_at FROM file WHERE disk_id=?", (mid,))
check("有寫判定依據（要能對使用者解釋）", bool(row["replaceable_why"]),
      str(row["replaceable_why"]))
check("有寫判定時間", bool(row["replaceable_at"]))

# 主池的碟走訪完應該留 NULL
MOUNT2 = _bootstrap.FIX + "/testdisk8b"
shutil.rmtree(MOUNT2, ignore_errors=True)
os.makedirs(os.path.join(MOUNT2, "照片"), exist_ok=True)
with open(os.path.join(MOUNT2, "照片", "p.jpg"), "w") as f:
    f.write("y" * 50)
vol2 = volumes.Volume(mount=MOUNT2, label="主", serial="S8-0002",
                      filesystem="NTFS", drive_type="removable",
                      capacity_bytes=500 * 1000**3, free_bytes=250 * 1000**3)
main_id = disks.register(vol2, "主碟8", pool="main")
scanner.walk_disk(main_id, MOUNT2)
nulls = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND replaceable IS NULL",
                  (main_id,), 0)
check("★ 主池的檔案留未判定（不猜）", nulls == 1, str(nulls))

print("\nE2. 重掃不可以抹掉第②段判過的結果")
db.execute("UPDATE file SET replaceable=0, replaceable_why='假裝②判過的'"
           " WHERE disk_id=?", (main_id,))
scanner.walk_disk(main_id, MOUNT2)
row = db.q1("SELECT replaceable, replaceable_why FROM file WHERE disk_id=?", (main_id,))
check("★ 既有判定沒有被重掃覆寫", row["replaceable"] == 0
      and row["replaceable_why"] == "假裝②判過的",
      f'{row["replaceable"]} / {row["replaceable_why"]}')

# ===================================================== F. 風險盤點
print("\nF. 風險盤點：不可再生的資料躺在危險碟上")
bad_id = mkdisk("快壞的碟8", pool="main", verdict="danger")
addfile(bad_id, "重要/家庭錄影.mov", 5_000_000_000)          # 未判定
addfile(bad_id, "重要/掃描的老照片.tif", 2_000_000_000,
        policy.IRREPLACEABLE)                                # 明確不可再生
addfile(bad_id, "電影/某部電影.mkv", 8_000_000_000,
        policy.REPLACEABLE)                                  # 可再取得

risks = policy.risk_summary()
mine = [r for r in risks if r["disk_id"] == bad_id]
check("危險碟被列出來", len(mine) == 1, str(len(risks)))
if mine:
    r = mine[0]
    check("★ 未判定的也算進來", r["files"] == 2, str(r["files"]))
    check("已判定不可再生 1 筆", r["judged_irreplaceable"] == 1,
          str(r["judged_irreplaceable"]))
    check("未判定 1 筆", r["unjudged"] == 1, str(r["unjudged"]))
    check("★ 可再取得的那部電影不算風險",
          r["bytes"] == 7_000_000_000, f'{r["bytes"]:,}')

good_id = mkdisk("健康的碟8", pool="main", verdict="good")
addfile(good_id, "重要/文件.docx", 1_000_000)
check("健康的碟不會被列進風險",
      not [r for r in policy.risk_summary() if r["disk_id"] == good_id])

watch_id = mkdisk("注意的碟8", pool="main", verdict="watch")
addfile(watch_id, "重要/東西.bin", 1_000_000)
check("「注意」的碟也不算風險（(b) 只擋 danger）",
      not [r for r in policy.risk_summary() if r["disk_id"] == watch_id])

unk_id = mkdisk("讀不到的碟8", pool="main", verdict="unknown")
addfile(unk_id, "重要/東西2.bin", 1_000_000)
check("SMART 讀不到的碟也不算風險",
      not [r for r in policy.risk_summary() if r["disk_id"] == unk_id])

# ===================================================== G. 容量算式
print("\nG. 不可再生的資料還放得下多少")
cap = policy.capacity_for_irreplaceable()
blocked = [r for r in cap["disks"] if not r["can_hold"]]
check("危險的碟被標成不能放", len(blocked) == 1, str(len(blocked)))
check("但它的容量沒有從總量消失（仍可放可再取得的）",
      cap["capacity_blocked"] == 500 * 1000**3, f'{cap["capacity_blocked"]:,}')
check("可用餘裕不含危險碟",
      cap["free_for_irreplaceable"] > 0
      and cap["free_for_irreplaceable"] < cap["total_capacity"],
      f'{cap["free_for_irreplaceable"]:,} / {cap["total_capacity"]:,}')
order = [r["preference"] for r in cap["disks"]]
check("清單依優先序排好（良好的在前）", order == sorted(order), str(order))

# ===================================================== H. 報表與匯出
print("\nH. 報表要把這件事講在最前面")
html = report.build_html(str(config.EXPORT_DIR / "風險.html"))
doc = open(html, encoding="utf-8").read()
check("報表有風險那一節", "現在就該處理" in doc)
check("報表講清楚未判定為什麼算進來", "未判定" in doc)
check("報表有容量算式", "還放得下多少" in doc)
check("報表說明 SMART 讀不到不算擋", "讀不到" in doc)

paths = report.export_csvs()
main_csv = [p for p in paths if "檔案清單" in p][0]
head = open(main_csv, encoding="utf-8-sig").readline()
check("CSV 帶可否再生", "可否再生" in head, head.strip()[:100])
check("CSV 帶判定依據", "判定依據" in head)
body = open(main_csv, encoding="utf-8-sig").read()
check("未判定的列在 CSV 裡講得明白",
      "未判定（當成不可再生）" in body)

# ===================================================== I. schema 升級
print("\nI. 舊資料庫升級到 v6")
db.close()
old = config.DATA_DIR / "old_v5.db"
c = sqlite3.connect(old)
c.executescript("""
CREATE TABLE disk (disk_id INTEGER PRIMARY KEY, nickname TEXT NOT NULL UNIQUE,
    volume_serial TEXT, volume_label TEXT, filesystem TEXT,
    capacity_bytes INTEGER, free_bytes INTEGER, drive_type TEXT,
    pool TEXT DEFAULT 'unassigned', is_portable INTEGER DEFAULT 0,
    media_type TEXT DEFAULT 'unknown', form_factor TEXT, notes TEXT,
    registered_at TEXT, last_seen_at TEXT, last_mount TEXT,
    scan_state TEXT DEFAULT 'never', scan_completed_at TEXT,
    volume_guid TEXT, disk_serial TEXT, walk_status TEXT DEFAULT 'never',
    smart_serial TEXT, smart_type TEXT, health_verdict TEXT,
    health_checked_at TEXT, active INTEGER DEFAULT 1);
CREATE TABLE file (file_id INTEGER PRIMARY KEY, disk_id INTEGER NOT NULL,
    rel_path TEXT NOT NULL, path_key TEXT, parent_path TEXT, name TEXT,
    ext TEXT, size_bytes INTEGER, mtime REAL, ctime REAL, inode INTEGER,
    nlink INTEGER, kind TEXT, quick_hash TEXT, hash_kind TEXT, hash_algo TEXT,
    full_hash TEXT, crc32 TEXT, thumb_path TEXT,
    probe_state TEXT DEFAULT 'pending', probe_error TEXT, seen_at TEXT,
    seen_run INTEGER, missing_since TEXT, UNIQUE(disk_id, rel_path));
INSERT INTO disk(nickname, volume_serial, scan_state) VALUES('舊碟','OLD-8','done');
INSERT INTO file(disk_id, rel_path, path_key, name, size_bytes)
VALUES(1,'舊/檔.bin','舊/檔.bin','檔.bin',123);
PRAGMA user_version=5;
""")
c.commit()
c.close()

db._conn = None
db.DB_PATH = old
config.DB_PATH = old
conn = db.init_db()
check(f"user_version 升到 {db.SCHEMA_VERSION}",
      conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION,
      str(conn.execute("PRAGMA user_version").fetchone()[0]))
cols = {r[1] for r in conn.execute("PRAGMA table_info(file)")}
for col in ("replaceable", "replaceable_why", "replaceable_at"):
    check(f"補上 file.{col}", col in cols)
val = conn.execute("SELECT replaceable FROM file").fetchone()[0]
check("★ 舊資料留 NULL（= 當成不可再生，不是當成可再生）", val is None, str(val))
check("原有資料沒動",
      conn.execute("SELECT rel_path FROM file").fetchone()[0] == "舊/檔.bin")
check("索引建得起來",
      bool(conn.execute("SELECT name FROM sqlite_master"
                        " WHERE name='ix_file_replaceable'").fetchone()))
plan = [r[-1] for r in conn.execute(
    "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM file WHERE disk_id=1"
    " AND (replaceable IS NULL OR replaceable<>1) AND missing_since IS NULL")]
check("風險盤點的查詢用得到索引",
      any("ix_file_replaceable" in p for p in plan), str(plan))

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
