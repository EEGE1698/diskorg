"""schema v5：路徑大小寫、硬連結、雜湊語意、FK 刪除、設定驗證、rollup 效能。"""
import os
import shutil
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test6")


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

from diskorg import disks, hashing, scanner, volumes  # noqa: E402

MOUNT = _bootstrap.FIX + "/testdisk6"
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


# ===================================================== A. 路徑大小寫
print("\nA. 改名大小寫不能變成兩列（NTFS 不分大小寫）")
shutil.rmtree(MOUNT, ignore_errors=True)
w("相簿/Foo.JPG", "same-content")
w("相簿/Bar.txt", "b")

vol = volumes.Volume(mount=MOUNT, label="測試6", serial="S6-0001",
                     filesystem="NTFS", drive_type="removable",
                     capacity_bytes=100 * 1024**3, free_bytes=50 * 1024**3)
did = disks.register(vol, "測試碟6", pool="main")
scanner.walk_disk(did, MOUNT)
n0 = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)
check("第一次走訪 2 檔", n0 == 2, str(n0))

os.rename(os.path.join(MOUNT, "相簿/Foo.JPG"), os.path.join(MOUNT, "相簿/foo.jpg"))
r = scanner.walk_disk(did, MOUNT)
n1 = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)
check("改大小寫後仍然只有 2 列（不是 3 列）", n1 == 2, str(n1))
row = db.q1("SELECT rel_path, path_key, missing_since FROM file"
            " WHERE disk_id=? AND path_key=?", (did, "相簿/foo.jpg"))
check("rel_path 更新成新的寫法", row["rel_path"] == "相簿/foo.jpg", row["rel_path"])
check("沒有被標記成消失", row["missing_since"] is None)
gone = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                 " missing_since IS NOT NULL", (did,), 0)
check("沒有任何檔案被誤判消失", gone == 0, str(gone))
check("容量沒有被重複計算",
      db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                " missing_since IS NULL", (did,), 0) == 2)

print("\nA2. 資料夾改大小寫也一樣")
os.rename(os.path.join(MOUNT, "相簿"), os.path.join(MOUNT, "相簿2"))
os.rename(os.path.join(MOUNT, "相簿2"), os.path.join(MOUNT, "相簿"))
scanner.walk_disk(did, MOUNT)
nf = db.scalar("SELECT COUNT(*) FROM folder WHERE disk_id=? AND"
               " missing_since IS NULL", (did,), 0)
check("資料夾列數正常（根 + 相簿）", nf == 2, str(nf))

# ===================================================== B. 硬連結
print("\nB. 硬連結：同一份實體資料，容量不能算兩次")
w("原始/資料.bin", "H" * 5000)
src = os.path.join(MOUNT, "原始/資料.bin")
link = os.path.join(MOUNT, "原始/連結.bin")
try:
    os.link(src, link)
    made = True
except OSError:
    made = False
if made:
    scanner.walk_disk(did, MOUNT)
    rows = db.q("SELECT rel_path, inode, nlink, size_bytes FROM file"
                " WHERE disk_id=? AND name LIKE '%.bin' ORDER BY rel_path", (did,))
    check("兩個路徑都編目了", len(rows) == 2, str(len(rows)))
if made and os.name == "nt":
    # 已知限制：Windows 走訪目錄拿不到 inode。要記成「不知道」，不可以記成「不是硬連結」
    check("Windows：拿不到 inode → nlink 記成未知（NULL）",
          all(r["nlink"] is None for r in rows), str([r["nlink"] for r in rows]))
elif made:
    check("inode 相同（認得出是同一份資料）",
          rows[0]["inode"] == rows[1]["inode"] and rows[0]["inode"],
          f"{rows[0]['inode']} vs {rows[1]['inode']}")
    check("nlink > 1（標示為硬連結）", all(r["nlink"] > 1 for r in rows),
          str([r["nlink"] for r in rows]))
    uniq = db.scalar(
        "SELECT COALESCE(SUM(size_bytes),0) FROM (SELECT inode, MAX(size_bytes)"
        " size_bytes FROM file WHERE disk_id=? AND inode IS NOT NULL AND inode<>0"
        "  AND name LIKE '%.bin' GROUP BY inode)", (did,), 0)
    naive = db.scalar("SELECT COALESCE(SUM(size_bytes),0) FROM file"
                      " WHERE disk_id=? AND name LIKE '%.bin'", (did,), 0)
    check("依 inode 去重後容量只算一次",
          uniq == 5000 and naive == 10000, f"去重 {uniq} / 直接加總 {naive}")
if not made:
    print("     （這個檔案系統不支援硬連結，跳過）")

# ===================================================== C. 雜湊語意
print("\nC. 雜湊要標明是全檔還是抽樣")
scanner.probe_disk(did, MOUNT)
kinds_seen = {r["hash_kind"] for r in db.q(
    "SELECT DISTINCT hash_kind FROM file WHERE disk_id=? AND hash_kind IS NOT NULL",
    (did,))}
check("小檔標成 full", "full" in kinds_seen, str(kinds_seen))
big = os.path.join(MOUNT, "大檔.bin")
with open(big, "wb") as f:
    f.write(b"Z" * (9 * 1024 * 1024))
h = hashing.hash_file(big, os.path.getsize(big))
check("9MB 檔標成 sampled", h["kind"] == "sampled", h["kind"])
check("有記錄演算法", h["algo"].startswith("blake2b"), h["algo"])
small = hashing.hash_file(os.path.join(MOUNT, "相簿/Bar.txt"), 1)
check("小檔的 kind 是 full", small["kind"] == "full", small["kind"])

# ---- 配方：抽樣參數也要跟著雜湊一起存下來
print("\nC2. 抽樣參數改掉，雜湊就不能跟舊的混在一起比")
check("配方帶了抽樣參數，不是只有演算法名",
      h["algo"].startswith("blake2b/c1/f8/"), h["algo"])
before = hashing.hash_file(big, os.path.getsize(big))
s2 = config.load_settings()
s2["hash"]["quick_chunk_mb"] = 4          # 使用者用記事本改設定
config.save_settings(s2)                  # save_settings 會順便更新快取
after = hashing.hash_file(big, os.path.getsize(big))
check("chunk 改了 → 雜湊真的不一樣（所以不能混比）",
      before["quick"] != after["quick"],
      f'{before["quick"][:12]} vs {after["quick"][:12]}')
check("chunk 改了 → 配方也跟著不一樣",
      before["algo"] != after["algo"], f'{before["algo"]} vs {after["algo"]}')
check("新配方寫得出參數", after["algo"].startswith("blake2b/c4/f8/"), after["algo"])

# 兩筆不同配方、但雜湊字串故意設成相同 → 不可以被湊成同一組
#
# （v0.9.1：大小要先改、雜湊後改，分兩句。大小一變，觸發器
#   trg_file_content_changed 就會把「舊內容的雜湊」清掉——那正是它的工作。
#   同一句裡一起改的話，剛寫進去的假雜湊也會被當成舊的清掉。）
for _agg in ("MIN", "MAX"):
    db.execute("UPDATE file SET size_bytes=99 WHERE file_id="
               f"(SELECT {_agg}(file_id) FROM file WHERE disk_id=?)", (did,))
db.execute("UPDATE file SET quick_hash='DEADBEEF', hash_algo='blake2b/c1/f8/v2',"
           " hash_kind='sampled' WHERE file_id="
           "(SELECT MIN(file_id) FROM file WHERE disk_id=?)", (did,))
db.execute("UPDATE file SET quick_hash='DEADBEEF', hash_algo='blake2b/c4/f8/v2',"
           " hash_kind='sampled' WHERE file_id="
           "(SELECT MAX(file_id) FROM file WHERE disk_id=?)", (did,))
groups = [r for r in report.quick_dupe_preview(50) if r["quick_hash"] == "DEADBEEF"]
check("配方不同的相同雜湊不會被當成重複", groups == [], str(len(groups)))
db.execute("UPDATE file SET hash_algo='blake2b/c1/f8/v2' WHERE quick_hash='DEADBEEF'")
groups = [r for r in report.quick_dupe_preview(50) if r["quick_hash"] == "DEADBEEF"]
check("配方相同才算同一組", len(groups) == 1 and groups[0]["n"] == 2, str(groups))
check("群組帶得出確信度", groups and groups[0]["kind"] == "sampled",
      str(groups[0]["kind"]) if groups else "")
# 模擬「掃到一半改了設定，後面幾顆碟用新參數算」的編目
db.execute("UPDATE file SET hash_algo='blake2b/c4/f8/v2' WHERE file_id="
           "(SELECT file_id FROM file WHERE disk_id=? AND quick_hash<>'DEADBEEF'"
           " LIMIT 1)", (did,))
split = report.hash_recipe_split()
check("查得出編目裡混了幾種配方", len(split) >= 2,
      str([(r["algo"], r["n"]) for r in split]))
html = report.build_html(str(config.EXPORT_DIR / "混配方.html"))
with open(html, encoding="utf-8") as f:
    doc = f.read()
check("報表會警告配方被改過", "雜湊參數" in doc)
db.execute("UPDATE file SET hash_algo='blake2b/c1/f8/v2' WHERE disk_id=?", (did,))
html = report.build_html(str(config.EXPORT_DIR / "單配方.html"))
with open(html, encoding="utf-8") as f:
    doc = f.read()
check("只有一種配方時不要亂警告", "雜湊參數" not in doc)

s2["hash"]["quick_chunk_mb"] = 1
config.save_settings(s2)

# ===================================================== D. 沒有刪除，只有停用
# v0.9.1 以前這一段測的是 delete_disk() 撞不撞 foreign key。
# 使用者的原則「所有內容都是移動和複製，沒有刪除鍵」之後，刪碟整個拿掉了。
print("\nD. 硬碟只能停用，不能刪除；停用之後編目整份還在")
check("disks 模組裡沒有刪碟的函式", not hasattr(disks, "delete_disk"))
check("disks 模組裡沒有清編目的函式", not hasattr(disks, "wipe_catalog_keep_disk"))
n_f = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)
n_d = db.scalar("SELECT COUNT(*) FROM folder WHERE disk_id=?", (did,), 0)
n_r = db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=?", (did,), 0)
disks.deactivate(did)
check("停用 → 不在「使用中」的清單裡",
      all(r["disk_id"] != did for r in disks.list_disks(active_only=True)))
check("★ 停用之後檔案、資料夾、掃描紀錄一筆都沒少",
      n_f > 0
      and db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0) == n_f
      and db.scalar("SELECT COUNT(*) FROM folder WHERE disk_id=?", (did,), 0) == n_d
      and db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=?", (did,), 0) == n_r,
      f"{n_f} 檔")
disks.reactivate(did)
check("重新啟用 → 回到清單", any(r["disk_id"] == did
                                 for r in disks.list_disks(active_only=True)))

# ===================================================== E. 設定驗證
print("\nE. 壞設定要在啟動時擋下，不是掃到一半才炸")
import copy  # noqa: E402
bad = copy.deepcopy(config.DEFAULTS)
bad["scan"]["commit_every"] = "abc"
bad["thumbs"]["jpeg_quality"] = 500
bad["thumbs"]["enabled"] = "yes"
bad["hash"]["algorithm"] = "crc99"
bad["hash"]["quick_chunk_mb"] = 0
bad["scan"]["skip_extensions"] = "不是清單"
bad["policy"]["keyword_tier_min_gib"] = 600
bad["policy"]["keyword_tier_max_gib"] = 410
fixed, probs = config.validate_settings(bad)
check("抓到型別錯誤", any("commit_every" in x for x in probs))
check("抓到超出範圍", fixed["thumbs"]["jpeg_quality"] == 100,
      str(fixed["thumbs"]["jpeg_quality"]))
check("抓到 bool 寫成字串", fixed["thumbs"]["enabled"] is True)
check("抓到不支援的演算法", fixed["hash"]["algorithm"] == "blake2b")
check("quick_chunk_mb 0 會被拉回 1（否則同大小檔案全部撞號）",
      fixed["hash"]["quick_chunk_mb"] == 1)
check("清單型別錯誤會還原", isinstance(fixed["scan"]["skip_extensions"], list))
check("級距上下限顛倒會對調",
      fixed["policy"]["keyword_tier_min_gib"] == 410
      and fixed["policy"]["keyword_tier_max_gib"] == 600)
check("正常設定沒有任何問題",
      config.validate_settings(copy.deepcopy(config.DEFAULTS))[1] == [],
      str(config.validate_settings(copy.deepcopy(config.DEFAULTS))[1]))

print("\nE2. 舊鍵名（GB）自動搬到新鍵名（GiB）")
old = copy.deepcopy(config.DEFAULTS)
del old["policy"]["keyword_tier_min_gib"]
old["policy"]["keyword_tier_min_gb"] = 440
fixed2, probs2 = config.validate_settings(old)
check("舊鍵名搬過去", fixed2["policy"]["keyword_tier_min_gib"] == 440,
      str(fixed2["policy"]["keyword_tier_min_gib"]))
check("不會噴「不認得的欄位」", not any("keyword_tier_min_gb" in x for x in probs2),
      str(probs2))

# ===================================================== E3. 手動登記的容量單位
print("\nE3. 手動登記容量：盒子上印的 GB 是 1000³，不是 1024³")
did2 = disks.register_manual("手動登記的500GB碟", 500 * (1000 ** 3), "NTFS")
real = volumes.Volume(mount=_bootstrap.FIX + "/nonexistent", label="", serial="MAN-0001",
                      filesystem="NTFS", drive_type="removable",
                      capacity_bytes=500_107_862_016,   # 真的 500GB 碟報的數字
                      free_bytes=0)
d2 = disks.get_disk(did2)
check("用 1000³ 登記 → 真碟插上來容量對得起來",
      disks.serial_conflict(d2, real) is None,
      str(disks.serial_conflict(d2, real)))

did3 = disks.register_manual("用GiB算錯的碟", 500 * (1024 ** 3), "NTFS")
d3 = disks.get_disk(did3)
check("若誤用 1024³ 就會被判容量不符（所以上面那條很要緊）",
      disks.serial_conflict(d3, real) is not None,
      str(disks.serial_conflict(d3, real)))
for x in (did2, did3):
    disks.deactivate(x)

# ===================================================== F. rollup 效能
print("\nF. rollup 的索引（沒有的話大碟會慢好幾分鐘）")
c = sqlite3.connect(":memory:")
c.executescript(db.SCHEMA_SQL)
plan = [r[-1] for r in c.execute(
    "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM file f WHERE f.disk_id=1"
    " AND f.parent_path='x' AND f.missing_since IS NULL")]
check("用到 ix_file_parent", any("ix_file_parent" in p for p in plan), str(plan))
check("而且是 covering index", any("COVERING" in p for p in plan), str(plan))

NF, ND = 40000, 2000
c.execute("INSERT INTO disk(disk_id,nickname) VALUES(1,'x')")
c.executemany("INSERT INTO folder(disk_id,rel_path,path_key,parent_path,name,depth)"
              " VALUES(1,?,?,'',?,2)",
              [(f"d{i}", f"d{i}", f"d{i}") for i in range(ND)])
c.executemany("INSERT INTO file(disk_id,rel_path,path_key,parent_path,name,size_bytes)"
              " VALUES(1,?,?,?,?,100)",
              [(f"d{i%ND}/f{i}", f"d{i%ND}/f{i}", f"d{i%ND}", f"f{i}")
               for i in range(NF)])
c.commit()
t = time.time()
c.execute("""UPDATE folder SET file_count = COALESCE((SELECT COUNT(*) FROM file f
             WHERE f.disk_id=folder.disk_id AND f.parent_path=folder.rel_path
               AND f.missing_since IS NULL),0) WHERE disk_id=1""")
el = time.time() - t
check(f"{NF:,} 檔 / {ND:,} 夾的 rollup 在 1 秒內完成", el < 1.0, f"{el:.3f}s")

# ===================================================== G. schema 版本
print("\nG. 舊資料庫升級到 v5")
db.close()
old_db = config.DATA_DIR / "old_v4.db"
c2 = sqlite3.connect(old_db)
# 造一個「v4 當時真的長這樣」的資料庫：有 v4 的欄位，沒有 v5 的
c2.executescript("""
CREATE TABLE disk (disk_id INTEGER PRIMARY KEY, nickname TEXT NOT NULL UNIQUE,
  volume_serial TEXT, volume_label TEXT, filesystem TEXT, capacity_bytes INTEGER,
  free_bytes INTEGER, drive_type TEXT, pool TEXT, is_portable INTEGER,
  media_type TEXT, form_factor TEXT, volume_guid TEXT, disk_serial TEXT,
  walk_status TEXT, smart_serial TEXT, smart_type TEXT, health_verdict TEXT,
  health_checked_at TEXT, notes TEXT, registered_at TEXT, last_seen_at TEXT,
  last_mount TEXT, scan_state TEXT, scan_completed_at TEXT, active INTEGER);
CREATE TABLE file (file_id INTEGER PRIMARY KEY, disk_id INTEGER,
  rel_path TEXT, parent_path TEXT, name TEXT, ext TEXT, size_bytes INTEGER,
  mtime REAL, ctime REAL, kind TEXT, quick_hash TEXT, full_hash TEXT,
  crc32 TEXT, thumb_path TEXT, probe_state TEXT, probe_error TEXT,
  seen_at TEXT, seen_run INTEGER, missing_since TEXT,
  UNIQUE(disk_id, rel_path));
CREATE TABLE folder (folder_id INTEGER PRIMARY KEY, disk_id INTEGER,
  rel_path TEXT, parent_path TEXT, name TEXT, depth INTEGER,
  file_count INTEGER, total_bytes INTEGER, tree_files INTEGER,
  tree_bytes INTEGER, seen_at TEXT, seen_run INTEGER, missing_since TEXT,
  UNIQUE(disk_id, rel_path));
INSERT INTO disk(disk_id,nickname) VALUES(1,'舊碟');
INSERT INTO file(disk_id,rel_path,seen_run,probe_state) VALUES(1,'A/Foo.JPG',1,'done');
INSERT INTO file(disk_id,rel_path,seen_run,probe_state) VALUES(1,'A/foo.jpg',2,'done');
INSERT INTO file(disk_id,rel_path,seen_run,probe_state) VALUES(1,'A/other.txt',2,'done');
INSERT INTO folder(disk_id,rel_path,seen_run) VALUES(1,'A',2);
PRAGMA user_version=4;
""")
c2.commit()
c2.close()
db._conn = None
db.DB_PATH = old_db
config.DB_PATH = old_db
conn = db.init_db()
# 不要寫死版號（v0.7 又踩了一次）：讀 db.SCHEMA_VERSION
check(f"user_version 升到最新版 {db.SCHEMA_VERSION}",
      conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION,
      str(conn.execute("PRAGMA user_version").fetchone()[0]))
cols = {r[1] for r in conn.execute("PRAGMA table_info(file)")}
for col in ("path_key", "hash_kind", "hash_algo", "inode", "nlink"):
    check(f"補上 file.{col}", col in cols)
live = conn.execute("SELECT rel_path FROM file WHERE missing_since IS NULL"
                    " ORDER BY rel_path").fetchall()
check("大小寫重複的舊資料被收斂成一列",
      [r[0] for r in live] == ["A/foo.jpg", "A/other.txt"],
      str([r[0] for r in live]))
check("被收斂的那一列沒有被刪掉（只是標記）",
      conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 3)
check("唯一索引建得起來",
      bool(conn.execute("SELECT name FROM sqlite_master"
                        " WHERE name='ux_file_pathkey'").fetchone()))

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
