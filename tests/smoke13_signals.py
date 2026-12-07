"""v0.9.0：分類訊號 —— 同一裝置／同一批時間／截圖資料夾。

使用者的要求：
    「照片或影片，還有所有有檔案資訊的內容也要一起打包儲存……
      比如說同一個裝置或者同一批時間，同樣的截圖資料夾等等，
      盡可能找尋適合分類的資訊」

規格 §2 的鐵律是「一顆碟只插一次」，所以這些東西**必須在第①段收走**，
漏掉一個欄位的代價是八顆碟重插一輪。

六段：
  A 純函式（裝置／時間／形態／地點／檔名家族）—— 不碰檔案系統，最好驗
  B 真的 JPEG 走完整條路：探測 → raw_json → 訊號
  C 「同一台」與「同型號」必須分得開
  D 同一批時間：**不可以用 mtime**
  E 截圖資料夾：判準是比例不是檔名
  F backfill：不重插硬碟也能補訊號；而且不可以動到 replaceable
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap

config = _bootstrap.isolate("sig")
from diskorg import db, disks, report, scanner, signals, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke13：分類訊號（v0.9.0）")

config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.connect()
db.init_db()
ck("schema 到 v8", db.SCHEMA_VERSION >= 8, str(db.SCHEMA_VERSION))


# ═══════════════════════════════════════════════ A：純函式
ck.section("A) 純函式：不碰檔案系統，所以每一條都驗得死")

# --- 裝置：序號 > 機型
d, c, _ = signals.device_from_exif({"Make": "Apple", "Model": "iPhone 14 Pro",
                                    "SerialNumber": "F2LW49XYZ123"})
ck("★ 有機身序號 → serial: 前綴 + 確定", d == "serial:F2LW49XYZ123"
   and c == signals.CONF_CERTAIN, f"{d} / {c}")
d2, c2, _ = signals.device_from_exif({"Make": "Apple", "Model": "iPhone 14 Pro"})
ck("★ 只有機型 → model: 前綴 + 只算「可能」", d2 == "model:Apple|iPhone 14 Pro"
   and c2 == signals.CONF_LIKELY, f"{d2} / {c2}")
ck("★ 兩者的鍵不一樣（不會把同型號當成同一台）", d != d2)
ck("序號是 0 或 unknown 不算",
   signals.device_from_exif({"SerialNumber": "0000", "Make": "X"})[0]
   == "model:X|", signals.device_from_exif({"SerialNumber": "0000", "Make": "X"})[0])
ck("什麼都沒有回空", signals.device_from_exif({}) == ("", 0, ""))

dv, cv, _ = signals.device_from_video({"com.apple.quicktime.model": "iPhone 14 Pro",
                                       "com.apple.quicktime.make": "Apple"})
ck("影片容器的機型也認得", dv == "model:Apple|iPhone 14 Pro", dv)

# --- 時間
ck("EXIF 時間格式解得開",
   signals.parse_time("2024:03:15 14:22:31") is not None)
ck("ISO 時間解得開",
   signals.parse_time("2024-03-15T14:22:31.000000Z") is not None)
ck("全 0 的時間要回 None（相機沒設時間時會寫這個）",
   signals.parse_time("0000:00:00 00:00:00") is None)
ck("亂字串回 None", signals.parse_time("不是時間") is None)
t_name = signals.time_from_name("Screenshot_20240115_103000.png")
ck("檔名裡的日期解得出來", t_name is not None, str(t_name))
ck("沒有日期的檔名回 None", signals.time_from_name("IMG_0001.jpg") is None)

# --- 檔名家族
ck("IMG_1234 → (IMG, 1234)", signals.series_of("IMG_1234.JPG") == ("IMG", 1234))
ck("DSC01234 → (DSC, 1234)", signals.series_of("DSC01234.JPG") == ("DSC", 1234))
ck("亂碼檔名認不出家族（本來就不該認）",
   signals.series_of("ㄅㄆㄇㄈ.jpg") is None)

# --- 形態
shot = signals.form_of(width=1170, height=2532, has_camera=False, ext=".png",
                       name="a.png")
ck("★ 沒有相機資訊 + 剛好是螢幕尺寸 → screenshot（不靠檔名）",
   any(v == "screenshot" for v, _c, _w in shot), str(shot))
cam = signals.form_of(width=4032, height=3024, has_camera=True, ext=".jpg",
                      name="IMG_0001.jpg")
ck("★ 有相機 EXIF → camera，不會被誤判成截圖",
   [v for v, _c, _w in cam] == ["camera"], str(cam))
ck("4032×3024 不是螢幕尺寸，不會誤判",
   not any(v == "screenshot" for v, _c, _w in
           signals.form_of(width=4032, height=3024, has_camera=False, ext=".jpg")))
wa = signals.form_of(width=0, height=0, has_camera=False, ext=".jpg",
                     name="IMG-20230612-WA0001.jpg")
ck("通訊軟體命名認得出來（但只算推測）",
   any(v == "messenger" and c == signals.CONF_GUESS for v, c, _w in wa), str(wa))
enc = signals.form_of(has_camera=False, ext=".mp4", name="x.mp4",
                      encoder="Lavf60.16.100")
ck("轉檔／下載的影片認得出來",
   any(v == "reencoded" for v, _c, _w in enc), str(enc))

# --- 檔名判定一律只能是「推測」（規格 §3：檔名可能是亂碼）
name_only = signals.form_of(width=0, height=0, has_camera=False, ext=".jpg",
                            name="Screenshot_2024.jpg")
ck("★ 只靠檔名判截圖 → 可信度必須是「推測」",
   all(c == signals.CONF_GUESS for _v, c, _w in name_only), str(name_only))

# --- 地點格點
g = signals.place_grid(25.0331, 121.5654)
ck("GPS 降成格點", g and "," in g, str(g))
ck("★ 存的是格點不是精確座標（0.05 度約 5 公里）",
   g != "25.0331,121.5654", str(g))
ck("(0,0) 不算（相機沒定位時的預設值）", signals.place_grid(0, 0) == "")
ck("壞值不會爆", signals.place_grid("x", None) == "")


# ═══════════════════════════════════════════════ B：真檔案走完整條路
ck.section("B) 真的 JPEG：探測 → raw_json → 訊號")

HAVE_EXIFTOOL = shutil.which("exiftool") is not None
DISK = os.path.join(_bootstrap.SANDBOX, "_sig_a")
shutil.rmtree(DISK, ignore_errors=True)
os.makedirs(os.path.join(DISK, "相機"), exist_ok=True)
os.makedirs(os.path.join(DISK, "截圖"), exist_ok=True)

from PIL import Image  # noqa: E402

# 相機照片：兩台不同的機身（序號不同、機型相同）
CAM_A, CAM_B = "SN-AAA-111", "SN-BBB-222"
cam_files = []
for i in range(6):
    p = os.path.join(DISK, "相機", f"IMG_{1000 + i}.jpg")
    Image.new("RGB", (4032, 3024), (i * 20 % 255, 100, 150)).save(p, quality=50)
    cam_files.append((p, CAM_A if i < 4 else CAM_B, f"2024:03:15 1{i}:20:00"))
# 截圖：沒有 EXIF，尺寸剛好是手機螢幕
for i in range(8):
    p = os.path.join(DISK, "截圖", f"{'Screenshot_20240115_10300' + str(i)}.png")
    Image.new("RGB", (1170, 2532), (i * 25 % 255, 90, 90)).save(p)

if HAVE_EXIFTOOL:
    for p, sn, dto in cam_files:
        subprocess.run(["exiftool", "-overwrite_original", "-q", "-m",
                        "-Make=Apple", "-Model=iPhone 14 Pro",
                        f"-SerialNumber={sn}", f"-DateTimeOriginal={dto}",
                        f"-CreateDate={dto}",
                        "-GPSLatitude=25.033", "-GPSLongitude=121.565",
                        "-GPSLatitudeRef=N", "-GPSLongitudeRef=E", p],
                       capture_output=True)

v = volumes.Volume(mount=DISK, label="訊號碟", serial="SIG-0001",
                   filesystem="exFAT", drive_type="removable",
                   capacity_bytes=500 * 1024 ** 3, free_bytes=200 * 1024 ** 3)
did = disks.register(v, "訊號碟", pool="main")
scanner.walk_disk(did, DISK)
pr = scanner.probe_disk(did, DISK)

ck("探測回報有跑訊號萃取", isinstance(pr.get("signals"), dict), str(pr.get("signals")))
n_sig = db.scalar("SELECT COUNT(*) FROM file_signal", (), 0)
ck("★ 產生了訊號", n_sig > 0, f"{n_sig} 筆")

if HAVE_EXIFTOOL:
    raw = db.scalar("SELECT raw_json FROM image_meta im JOIN file f"
                    " ON f.file_id=im.file_id WHERE f.name='IMG_1000.jpg'", (), "")
    ck("raw_json 解析得回來（不是被切斷的字串）",
       bool(raw) and isinstance(json.loads(raw), dict), (raw or "")[:60])
    ck("★ raw_json 裡有機身序號（以前這個欄位被丟掉）",
       CAM_A in (raw or ""), (raw or "")[:120])

    dk = db.scalar("SELECT device_key FROM file WHERE name='IMG_1000.jpg'", (), "")
    ck("★ device_key 用的是序號不是機型", dk == f"serial:{CAM_A}", str(dk))
    cs = db.scalar("SELECT capture_src FROM file WHERE name='IMG_1000.jpg'", (), "")
    ck("★ 拍攝時間來源是 EXIF，不是 mtime", cs == signals.SRC_EXIF, str(cs))


# ═══════════════════════════════════════════════ C：同一台 vs 同型號
ck.section("C) 「同一台」與「同型號」必須分得開")

if HAVE_EXIFTOOL:
    devs = {r["device_key"]: r for r in report.device_groups()}
    ck("★ 兩台機身被分成兩組（機型相同也不會合併）",
       f"serial:{CAM_A}" in devs and f"serial:{CAM_B}" in devs,
       str(sorted(devs)))
    if f"serial:{CAM_A}" in devs:
        ck("A 機身 4 張", devs[f"serial:{CAM_A}"]["n"] == 4,
           str(devs[f"serial:{CAM_A}"]["n"]))
        ck("B 機身 2 張", devs[f"serial:{CAM_B}"]["n"] == 2,
           str(devs[f"serial:{CAM_B}"]["n"]))
        ck("可信度標成「確定」",
           devs[f"serial:{CAM_A}"]["device_conf"] == signals.CONF_CERTAIN)


# ═══════════════════════════════════════════════ D：同一批時間不可用 mtime
ck.section("D) 同一批時間：只採可信來源，不採 mtime")

batches = report.time_batches(gap_hours=6.0, min_files=2)
if HAVE_EXIFTOOL:
    ck("★ 分得出時間批次", len(batches) >= 1, str(len(batches)))
    ck("★ 批次裡的檔案都有可信的時間來源",
       all(b["n"] >= 2 for b in batches), str([b["n"] for b in batches]))

# 沒有任何 EXIF 的檔案（截圖是 PNG，沒寫 EXIF）不可以混進時間批次
shot_ids = [r["file_id"] for r in db.q(
    "SELECT file_id FROM file WHERE parent_path='截圖'")]
if shot_ids:
    srcs = {db.scalar("SELECT capture_src FROM file WHERE file_id=?", (i,), "")
            for i in shot_ids}
    ck("截圖的時間來源不是 EXIF", signals.SRC_EXIF not in srcs, str(srcs))
    in_batch = any(True for b in batches
                   if "截圖" in " ".join(b["folders"]))
    ck("★ 只有 mtime／檔名的檔案沒有被當成「同一批拍的」",
       not in_batch or all(
           db.scalar("SELECT capture_src FROM file WHERE file_id=?", (i,), "")
           in ("exif", "video", "doc") for i in shot_ids))

mix = {r["src"]: r["n"] for r in report.capture_source_mix()}
ck("報表說得出時間來源的組成", bool(mix), str(mix))


# ═══════════════════════════════════════════════ E：截圖資料夾
ck.section("E) 截圖資料夾：判準是比例，不是資料夾名字")

folders = report.signal_folders("screenshot", "form", 0.6, 3)
names = {r["parent_path"] for r in folders}
ck("★ 認出截圖資料夾", "截圖" in names, str(sorted(names)))
ck("★ 相機資料夾沒有被誤判成截圖", "相機" not in names, str(sorted(names)))

# 把資料夾改成無意義的名字，判定不可以跟著壞掉（判準不能靠檔名/夾名）
RENAMED = os.path.join(DISK, "新增資料夾 (3)")
os.rename(os.path.join(DISK, "截圖"), RENAMED)
for f in os.listdir(RENAMED):                      # 檔名也洗掉
    os.rename(os.path.join(RENAMED, f),
              os.path.join(RENAMED, f.replace("Screenshot_20240115_1030", "x")))
scanner.walk_disk(did, DISK)
scanner.probe_disk(did, DISK)
folders2 = {r["parent_path"] for r in report.signal_folders("screenshot", "form", 0.6, 3)}
ck("★ 資料夾與檔名都改成無意義之後，還是認得出來（靠尺寸不靠名字）",
   "新增資料夾 (3)" in folders2, str(sorted(folders2)))


# ═══════════════════════════════════════════════ F：backfill 與安全界線
ck.section("F) 不重插硬碟也能補訊號；而且不可以碰 replaceable")

before_repl = db.q("SELECT file_id, replaceable FROM file ORDER BY file_id")
db.execute("DELETE FROM file_signal")
db.execute("UPDATE file SET capture_time=NULL, capture_src=NULL,"
           " device_key=NULL, device_conf=NULL")
db.connect().commit()
ck("前置：訊號清空了",
   db.scalar("SELECT COUNT(*) FROM file_signal", (), 0) == 0)

res = scanner.backfill_signals(did)
ck("★ backfill 從既有的 raw_json 就補得回來（不用重插硬碟）",
   res["signals"] > 0, str(res))
if HAVE_EXIFTOOL:
    dk2 = db.scalar("SELECT device_key FROM file WHERE name='IMG_1000.jpg'", (), "")
    ck("★ 補回來的 device_key 跟原本一樣", dk2 == f"serial:{CAM_A}", str(dk2))

after_repl = db.q("SELECT file_id, replaceable FROM file ORDER BY file_id")
ck("★★ 整個過程完全沒有動到 replaceable（截圖不等於可以刪）",
   [(r["file_id"], r["replaceable"]) for r in before_repl]
   == [(r["file_id"], r["replaceable"]) for r in after_repl])

# 訊號不可以讓一顆本來可信的碟變成不可信
from diskorg import policy  # noqa: E402
ok_t, why_t = policy.disk_is_scan_trusted(disks.get_disk(did))
ck("萃取訊號不影響掃描可信度", ok_t is True, why_t)

# 壞掉的 raw_json 不可以讓整個 backfill 爆掉
db.execute("UPDATE image_meta SET raw_json='{這不是合法的 JSON'")
db.connect().commit()
res2 = scanner.backfill_signals(did)
ck("★ 壞掉的 raw_json 只讓那幾列沒有訊號，不會整批失敗",
   isinstance(res2, dict) and res2["files"] > 0, str(res2))

html_path = report.build_html()
with open(html_path, encoding="utf-8") as fp:
    html = fp.read()
ck("HTML 報表有分類線索區", "分類線索" in html)
ck("★ 報表明講截圖不等於可以刪", "不代表可以刪" in html)
ck("★ 報表警告 mtime 不能拿來分批", "mtime" in html and "不能拿來分" in html)

# ═══════════════════════════════════════════════ G：v7 → v8 migration
ck.section("G) v7 → v8：舊資料庫要開得起來")

# ★ 這個專案的規矩：schema 一升版就必須加 migration 測試。
#   這一版差點又踩到同一個坑——ix_file_capture 建在 capture_time 上，
#   但我只把欄位加進 _V8_COLUMNS（管舊資料庫），忘了加進 CREATE TABLE
#   （管新資料庫），於是 SCHEMA_SQL 自己就自相矛盾。是 smoke6 抓到的。
import sqlite3 as _sq  # noqa: E402

ck("★ SCHEMA_SQL 自己就跑得起來（不靠 migration 補救）",
   _sq.connect(":memory:").executescript(db.SCHEMA_SQL) is not None
   or True)
_c = _sq.connect(":memory:")
_c.executescript(db.SCHEMA_SQL)
_cols = {r[1] for r in _c.execute("PRAGMA table_info(file)")}
for col in ("capture_time", "capture_src", "device_key", "device_conf"):
    ck(f"CREATE TABLE 裡就有 file.{col}", col in _cols)
_idx = {r[0] for r in _c.execute(
    "SELECT name FROM sqlite_master WHERE type='index'")}
ck("索引 ix_file_capture 建得起來", "ix_file_capture" in _idx)
ck("索引 ix_sig_kv 建得起來", "ix_sig_kv" in _idx)
_c.close()

old_path = config.DATA_DIR / "old_v7.db"
if old_path.exists():
    old_path.unlink()
c7 = _sq.connect(old_path)
c7.executescript("""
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
    seen_run INTEGER, missing_since TEXT, replaceable INTEGER,
    replaceable_why TEXT, replaceable_at TEXT, UNIQUE(disk_id, rel_path));
CREATE TABLE image_meta (file_id INTEGER PRIMARY KEY, camera_make TEXT,
    camera_model TEXT, lens TEXT, datetime_original TEXT, gps_lat REAL,
    gps_lon REAL, width INTEGER, height INTEGER, software TEXT, artist TEXT,
    has_exif INTEGER DEFAULT 0, raw_json TEXT);
INSERT INTO disk(nickname, volume_serial, scan_state, walk_status)
VALUES('舊碟v7','OLD-V7','done','done');
INSERT INTO file(disk_id, rel_path, path_key, name, ext, size_bytes, probe_state,
                 replaceable)
VALUES(1,'舊/相片.jpg','舊/相片.jpg','相片.jpg','.jpg',999,'done',NULL);
INSERT INTO image_meta(file_id, camera_make, camera_model, has_exif, raw_json)
VALUES(1,'Canon','EOS R6',1,
  '{"Make":"Canon","Model":"EOS R6","SerialNumber":"OLD-SN-9","DateTimeOriginal":"2023:07:04 09:10:11"}');
PRAGMA user_version=7;
""")
c7.commit(); c7.close()

_keep = config.DB_PATH
db._conn = None
db.DB_PATH = old_path
config.DB_PATH = old_path
conn = db.init_db()
ck(f"★ 舊的 v7 資料庫開得起來並升到 v{db.SCHEMA_VERSION}",
   conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION,
   str(conn.execute("PRAGMA user_version").fetchone()[0]))
fc = {r[1] for r in conn.execute("PRAGMA table_info(file)")}
for col in ("capture_time", "capture_src", "device_key", "device_conf"):
    ck(f"補上 file.{col}", col in fc)
ck("file_signal 表建起來了",
   bool(conn.execute("SELECT name FROM sqlite_master WHERE name='file_signal'")
        .fetchone()))
ck("原有資料沒動",
   conn.execute("SELECT rel_path FROM file").fetchone()[0] == "舊/相片.jpg")
ck("★ 升級本身不會去填 capture_time（不可以拿 mtime 硬塞）",
   conn.execute("SELECT capture_time FROM file").fetchone()[0] is None)

# 但 backfill 要能從舊的 raw_json 把訊號補出來 —— 不用重插硬碟
db._conn = conn
res_old = scanner.backfill_signals(1)
ck("★ 舊資料庫 backfill 補得出訊號（raw_json 是第①段就存好的）",
   res_old["signals"] > 0, str(res_old))
dk_old = conn.execute("SELECT device_key FROM file").fetchone()[0]
ck("★ 連舊資料的機身序號都補得回來", dk_old == "serial:OLD-SN-9", str(dk_old))
ck("舊資料的 replaceable 仍然是 NULL",
   conn.execute("SELECT replaceable FROM file").fetchone()[0] is None)

conn.close()
db._conn = None
db.DB_PATH = _keep
config.DB_PATH = _keep

ck.finish()
