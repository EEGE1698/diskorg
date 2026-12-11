"""v0.9.1：「再次檢查是否有流程會造成檔案丟失」逐條驗證。

使用者：「順便再次檢查是否有流程會造成檔案丟失」。

這次盤點找到的每一條會弄丟東西的路徑，這裡各有一段會失敗的測試：
  A 測試本身：不准碰真正的 data/、config/（以前會刪掉使用者的備份）
  B 設定檔：讀不懂的設定檔不可以被預設值蓋掉
  C 編目備份：只搬不刪（外接碟上有一模一樣的一份才移開）、永久保留的不動、
    少了東西不整理、只認自己的檔名、第二份的資料夾不自己建
  D 封存舊編目（取代以前的清編目／刪碟）：先備份、備份失敗就不動、半途失敗整個回滾
  E 編目不見了／是新版的：開程式時先講清楚，不默默建一份空的
  F Ctrl+C 在 [Y/n] 不可以等於「是」
  G exiftool 常駐模式：檔名有換行不可以被切成參數
  H 對帳：跳過規則改了，那底下還在的檔案不可以被標成消失
  I 同一個資料夾兩個名字只差大小寫：不可以默默只編一個
  J 重新探測：這次讀不到，不可以把上次讀到的蓋掉
  K SMART：不准對光碟機送 sat,12；認碟以掛載點為準
  L 匯出：同一秒匯出兩次不可以互蓋
  M 同時開兩個視窗：第二個要拿不到鎖
  N 中斷時最後一批：身分沒確認不寫
  O 第二輪盤點：新程式自己帶進來的遺失路徑
  P 沒有刪除鍵：程式裡每一個會移除東西的地方都要在清單上、而且寫得出理由
  Q 系統碟壞了／換電腦：外接碟上的備份要還原得回來（而且外接碟上的一個位元組都不動）
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("loss")
from diskorg import db, disks, policy, report, scanner, ui, volumes  # noqa: E402
from diskorg.probes import exif_session  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke15：檔案遺失盤點（v0.9.1）")
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
s = config.load_settings()
s["thumbs"]["enabled"] = False
config.save_settings(s)
db.connect()
db.init_db()
SB = _bootstrap.SANDBOX


def put(root, rel, data: bytes):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


def register(root, nick, serial, fs="NTFS", pool="main"):
    v = volumes.Volume(mount=root, label=nick, serial=serial, filesystem=fs,
                       drive_type="removable", capacity_bytes=500 * 1024 ** 3,
                       free_bytes=100 * 1024 ** 3)
    return disks.register(v, nick, pool=pool)


# ═══════════════════════════════════════════════ A：測試隔離
ck.section("A) 測試只准碰沙盒")
from pathlib import Path  # noqa: E402
path_consts = {k for k, v in vars(config).items()
               if isinstance(v, Path) and k.isupper()}
ck("★ config 裡每一個路徑常數都在隔離清單裡（新增常數忘了加會在這裡抓到）",
   path_consts - {"ROOT"} == set(_bootstrap.PATH_ATTRS),
   f"多的：{sorted(path_consts - {'ROOT'} - set(_bootstrap.PATH_ATTRS))}"
   f" 少的：{sorted(set(_bootstrap.PATH_ATTRS) - path_consts)}")
ck("★ 備份資料夾在沙盒裡", _bootstrap.inside_sandbox(config.BACKUP_DIR),
   str(config.BACKUP_DIR))
ck("★ 設定檔在沙盒裡", _bootstrap.inside_sandbox(config.SETTINGS_PATH),
   str(config.SETTINGS_PATH))
ck("第二份備份位置被清空", (config.load_settings().get("backup") or {})
   .get("second_copy_dir") == "")

outside = os.path.join(os.path.dirname(str(SB)), "_diskorg_not_sandbox_probe")
os.makedirs(outside, exist_ok=True)
with open(os.path.join(outside, "重要.txt"), "w") as f:
    f.write("不可以被刪")
r = subprocess.run([sys.executable, os.path.join(_bootstrap.TESTS, "make_fixture.py"),
                    outside], capture_output=True, text=True)
ck("★ make_fixture.py 拒絕在沙盒以外動手", r.returncode != 0
   and os.path.exists(os.path.join(outside, "重要.txt")),
   (r.stdout + r.stderr)[-120:])
shutil.rmtree(outside, ignore_errors=True)

# ═══════════════════════════════════════════════ B：設定檔
ck.section("B) 讀不懂的設定檔不可以被預設值蓋掉")
sp = config.SETTINGS_PATH
broken = '{ "backup": { "second_copy_dir": "E:\\備份" } }'     # 單一反斜線：JSON 不合法
sp.write_text(broken, encoding="utf-8")
cfg = config.load_settings(reload=True)
ck("讀不懂 → 啟動時的問題清單會列出來",
   any("讀不懂" in p for p in cfg["_problems"]), str(cfg["_problems"][:1]))
config.save_settings(cfg)
kept = [n for n in os.listdir(sp.parent) if n.startswith("settings.讀不懂_")]
ck("★ 存設定之前，讀不懂的原檔另存了一份", len(kept) == 1, str(kept))
if kept:
    ck("★ 另存的那份內容跟使用者打的一模一樣",
       (sp.parent / kept[0]).read_text(encoding="utf-8") == broken)
on_disk = json.loads(sp.read_text(encoding="utf-8"))
ck("_problems 這種內部欄位不會寫進設定檔", "_problems" not in on_disk,
   str(list(on_disk)))
cfg = config.load_settings(reload=True)
cfg["scan"]["commit_every"] = 321
config.save_settings(cfg)
bak = sp.with_suffix(".json.bak")
ck("★ 正常的設定檔被蓋之前留一份 .bak", bak.exists()
   and json.loads(bak.read_text(encoding="utf-8"))["scan"]["commit_every"] != 321)
cfg["scan"]["commit_every"] = 200
config.save_settings(cfg)

# ═══════════════════════════════════════════════ C：編目備份
ck.section("C) 編目備份：只搬不刪、永久保留的不動、少了東西不整理、只認自己的檔名")
for n in os.listdir(config.BACKUP_DIR) if config.BACKUP_DIR.exists() else []:
    os.remove(config.BACKUP_DIR / n)
DISK = os.path.join(SB, "_loss_a")
shutil.rmtree(DISK, ignore_errors=True)
for i in range(6):
    put(DISK, f"照片/p{i}.jpg", os.urandom(5000))
did = register(DISK, "遺失A", "LOSS-A")
scanner.walk_disk(did, DISK)

ok, msg, made = db.backup_catalog(reason="pin", keep=True)
ck("永久備份做得出來，檔名帶 KEEP", ok and "_KEEP" in os.path.basename(made[0]),
   str(made))
user_file = config.BACKUP_DIR / "catalog_我的手動備份.db"
shutil.copy2(made[0], user_file)
for i in range(5):
    time.sleep(1.02)
    db.backup_catalog(reason=f"r{i}")
names_before = {b["name"] for b in db.list_backups()}
pruned = db.prune_backups(keep_recent=1, external_dir="")
names_after = {b["name"] for b in db.list_backups()}
ck("★ 沒有外接碟的副本 → 一份都不刪（使用者的原則：沒有刪除）",
   pruned == 0 and names_after == names_before, str(pruned))
ck("★ 永久保留的那份不會被清", os.path.basename(made[0]) in names_after,
   str(sorted(names_after)))
ck("★ 不是程式取的檔名一律不碰（不列、不刪）",
   user_file.exists() and user_file.name not in names_before)
ck("清單是照檔名裡的時間排的（最新的在最前面）",
   db.list_backups()[0]["stamp"] >= db.list_backups()[-1]["stamp"])

# 少了東西（碟被刪、編目變空）→ 這次不輪替
time.sleep(1.02)
db.backup_catalog(reason="full")
n_before = len(db.list_backups())
db.execute("DELETE FROM folder WHERE disk_id=?", (did,))
db.execute("DELETE FROM file WHERE disk_id=?", (did,))
time.sleep(1.02)
ok2, msg2, _ = db.backup_catalog(reason="shrunk")
ck("★ 這一份比上一份少 → 不搬動任何舊備份", ok2 and "不搬動" in msg2, msg2[-80:])
ck("  而且真的一份都沒少", len(db.list_backups()) == n_before + 1,
   f"{n_before} → {len(db.list_backups())}")
scanner.walk_disk(did, DISK)      # 把編目補回來

# 第二份也照同樣的規則輪替，而且只動自己的檔名
SECOND = os.path.join(SB, "_loss_second")
shutil.rmtree(SECOND, ignore_errors=True)
os.makedirs(SECOND)
with open(os.path.join(SECOND, "別的程式的檔案.db"), "wb") as f:
    f.write(b"x")
# 另一台電腦也把第二份放在這裡（檔名格式一樣，同一個月、時間比較早）。
# 如果第二份的資料夾自己套「最近 N 份 + 每月一份」，這兩個一定會被當成舊的清掉。
from datetime import datetime as _dt  # noqa: E402
_today = _dt.now().strftime("%Y%m%d")
OTHER_PC = [os.path.join(SECOND, f"catalog_{_today}_00000{i}_laptop.db")
            for i in (1, 2)]
for _p in OTHER_PC:
    with open(_p, "wb") as f:
        f.write(b"another installation")
cfg_b = config.load_settings(reload=True)
cfg_b["backup"]["keep_recent"] = 2
config.save_settings(cfg_b)
for i in range(5):
    time.sleep(1.02)
    db.backup_catalog(reason=f"s{i}", second_copy_dir=SECOND)
in_second = sorted(n for n in os.listdir(SECOND) if n.startswith("catalog_")
                   and "laptop" not in n)
local_now = {b["name"] for b in db.list_backups()}
ck("★ 外接碟上的備份一份都沒被動（程式永遠不碰外接碟）",
   len(in_second) == 5 and all(f"_s{i}.db" in " ".join(in_second) for i in range(5)),
   str(in_second))
moved_names = [n for n in in_second if n not in local_now]
ck("★ 本機舊的那幾份是「搬」到外接碟：本機移開的，外接碟上都有",
   len(moved_names) >= 1 and all(os.path.exists(os.path.join(SECOND, n))
                                 for n in moved_names), str(moved_names))
ck("  外接碟沒有副本的舊備份（r0～r4 那些）還留在本機",
   all(any(f"_r{i}.db" in n for n in local_now) for i in range(5)),
   str(sorted(local_now)))
cfg_b["backup"]["keep_recent"] = 6
config.save_settings(cfg_b)
ck("  第二份資料夾裡別的檔案不碰",
   os.path.exists(os.path.join(SECOND, "別的程式的檔案.db")))
ck("★ 另一台電腦放在同一個資料夾的備份不會被當成舊的刪掉",
   all(os.path.exists(_p) for _p in OTHER_PC), str(sorted(os.listdir(SECOND))))


def _pair(tag, names):
    """在沙盒裡做一組「本機／外接碟」資料夾，兩邊放一模一樣的備份檔。"""
    loc = os.path.join(SB, f"_loss_{tag}_local")
    ext = os.path.join(SB, f"_loss_{tag}_ext")
    for d in (loc, ext):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        for nm in names:
            shutil.copy2(made[0], os.path.join(d, nm))
    return loc, ext


# C2 永久保留的：外接碟上有一模一樣的一份，也不搬（永遠留在本機）
_names = ["catalog_20260101_000001_KEEP_old.db", "catalog_20260101_000002_a.db",
          "catalog_20260101_000003_b.db"]
L2, X2 = _pair("keep", _names)
n_moved = db.prune_backups(keep_recent=1, folder=L2, external_dir=X2)
ck("  保留規則以外、外接碟上有一模一樣的一份 → 本機這份移開",
   n_moved == 1 and not os.path.exists(os.path.join(L2, _names[1])), str(n_moved))
ck("★ 永久保留的（封存、升級、還原之前那份）就算外接碟上有，也永遠留在本機",
   os.path.exists(os.path.join(L2, _names[0])), str(sorted(os.listdir(L2))))
ck("  外接碟上的三份一份都沒動", sorted(os.listdir(X2)) == sorted(_names))

# C3 外接碟上同名、同大小，但內容已經不一樣了（放久了的位元衰減、壞軌）
L3, X3 = _pair("rot", _names[1:])
_rot = os.path.join(X3, _names[1])
with open(_rot, "r+b") as f:
    f.seek(os.path.getsize(_rot) - 10)
    f.write(b"\xff" * 4)
ck("準備：外接碟那份還打得開、大小也一樣（只看這兩樣會以為是同一份）",
   db.probe_catalog(_rot)[1] is None
   and os.path.getsize(_rot) == os.path.getsize(os.path.join(L3, _names[1])))
db.prune_backups(keep_recent=1, folder=L3, external_dir=X3)
ck("★ 內容不一樣 → 本機這份不移開（移開的話就只剩外接碟那份壞的）",
   os.path.exists(os.path.join(L3, _names[1])), str(sorted(os.listdir(L3))))

# C4 第二份的資料夾不在 → 不自己建（碟機代號可能已經換給別顆碟了）
_gone = os.path.join(SB, "_loss_gone_drive", "diskorg_編目備份")
shutil.rmtree(os.path.dirname(_gone), ignore_errors=True)
os.makedirs(os.path.dirname(_gone))            # 「別顆碟」掛在這個代號上
ok4, msg4, made4 = db.backup_catalog(reason="nofolder", second_copy_dir=_gone)
ck("★ 第二份的資料夾找不到 → 不會自己建出來（不放到剛好佔了這個代號的別顆碟）",
   not os.path.exists(_gone), str(os.listdir(os.path.dirname(_gone))))
ck("  本機那份照樣做了，而且訊息講清楚「找不到」",
   ok4 and len(made4) == 1 and "找不到" in msg4, msg4[-90:])

# C5 外接碟上已經有同名的檔案 → 不覆蓋
_real_name = db._backup_name
X5 = os.path.join(SB, "_loss_same_name")
shutil.rmtree(X5, ignore_errors=True)
os.makedirs(X5)
with open(os.path.join(X5, "catalog_20260101_000009_x.db"), "wb") as f:
    f.write(b"another installation's file")
db._backup_name = lambda reason, keep: "catalog_20260101_000009_x.db"
try:
    ok5, msg5, made5 = db.backup_catalog(reason="x", second_copy_dir=X5)
finally:
    db._backup_name = _real_name
ck("★ 外接碟上同名的檔案不會被蓋掉",
   open(os.path.join(X5, "catalog_20260101_000009_x.db"), "rb").read()
   == b"another installation's file", msg5[-60:])

# C6 同一秒兩份「沒有標記」的備份 → 兩份都在還原清單裡
db._backup_name = lambda reason, keep: "catalog_20260101_000010.db"
try:
    ok6a, _m, made6a = db.backup_catalog(reason="")
    ok6b, _m, made6b = db.backup_catalog(reason="")
finally:
    db._backup_name = _real_name
_listed = {b["name"] for b in db.list_backups()}
ck("★ 同一秒的第二份換了名字，而且還原清單看得到它（以前接「-2」就看不到了）",
   ok6a and ok6b and made6a and made6b
   and os.path.basename(made6a[0]) in _listed
   and os.path.basename(made6b[0]) in _listed
   and made6a[0] != made6b[0], f"{made6a} {made6b}")

# ═══════════════════════════════════════════════ D：封存舊編目（沒有刪除）
ck.section("D) 封存舊編目：先做永久備份；備份失敗就不動；半途失敗整個回滾；沒有刪碟／清編目")
ck("★ disks 模組裡沒有刪碟、清編目的函式（使用者的原則：沒有刪除鍵）",
   not any(hasattr(disks, _n) for _n in ("delete_disk", "wipe_catalog_keep_disk",
                                          "_delete_catalog_rows", "_wipe_thumbs")))
n_files = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)
n_disks = db.scalar("SELECT COUNT(*) FROM disk", (), 0)
keep_before = {b["name"] for b in db.list_backups() if b["keep"]}
_real_backup = db.backup_catalog
db.backup_catalog = lambda **kw: (False, "模擬：磁碟滿了", [])
err = None
try:
    disks.archive_catalog(did)
except disks.BackupFailed as e:
    err = str(e)
finally:
    db.backup_catalog = _real_backup
ck("★ 備份做不成 → 拒絕封存", err is not None, str(err))
ck("★ 而且什麼都沒動（檔案還掛在原本的碟下、沒有多出封存登記）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0) == n_files
   and db.scalar("SELECT COUNT(*) FROM disk", (), 0) == n_disks)

_real_exec = db.execute


def _fail_folder(sql, params=()):
    if sql.lstrip().upper().startswith("UPDATE FOLDER SET DISK_ID"):
        raise sqlite3.OperationalError("模擬：搬到一半失敗")
    return _real_exec(sql, params)


db.execute = _fail_folder
err = None
try:
    disks.archive_catalog(did)
except sqlite3.OperationalError as e:
    err = str(e)
finally:
    db.execute = _real_exec
ck("搬到一半失敗了", err is not None)
ck("★ 半途失敗 → 整個回滾（檔案列都還掛在原本的碟下）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0) == n_files,
   str(db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)))
ck("★ 封存登記那一列也跟著回滾（不會留下一筆空的封存）",
   db.scalar("SELECT COUNT(*) FROM disk", (), 0) == n_disks)
ck("交易沒有留著", not db.connect().in_transaction)

_tdir = config.THUMB_DIR / str(did) / "0000"
_tdir.mkdir(parents=True, exist_ok=True)
(_tdir / "1.jpg").write_bytes(b"thumb of a lost photo")
n_all = db.scalar("SELECT COUNT(*) FROM file", (), 0)
arch_id, n = disks.archive_catalog(did)
ck("封存成功：回報的筆數對", n == n_files, f"{n} vs {n_files}")
ck("★ 檔案列一筆都沒少，全部掛到封存登記底下",
   db.scalar("SELECT COUNT(*) FROM file", (), 0) == n_all
   and db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (arch_id,), 0) == n_files)
ck("★ 縮圖原地不動（封存不碰縮圖，也沒有 thumbs_removed 這種東西了）",
   (_tdir / "1.jpg").exists()
   and not (config.DATA_DIR / "thumbs_removed").exists())
keep_after = {b["name"] for b in db.list_backups() if b["keep"]}
new_keep = sorted(keep_after - keep_before)
ck("★ 封存之前做了一份永久備份", any("archive" in k for k in new_keep), str(new_keep))
if new_keep:
    p = [b["path"] for b in db.list_backups() if b["name"] == new_keep[-1]][0]
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    n_in_bk = c.execute("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,)).fetchone()[0]
    c.close()
    ck("★ 那份備份裡是封存之前的樣子", n_in_bk == n_files, f"{n_in_bk}")
ck("登記那一列還在", disks.get_disk(did) is not None)
_rejected = []
for bad in ("", "..", 0, -1, True, None, "1/../.."):
    try:
        disks.archive_catalog(bad)
    except (ValueError, TypeError):
        _rejected.append(bad)
ck("封存的 disk_id 不是正整數（''、..、0、True…）→ 一律拒絕",
   len(_rejected) == 7, str(_rejected))

# ═══════════════════════════════════════════════ E：開機檢查、還原、新版編目
ck.section("E) 編目不見了／是新版的：先講清楚，不默默建一份空的")
db.close()
ck("正常的編目 → ok", db.startup_check()["state"] == "ok")
_real_path = config.DB_PATH
real_db = str(config.DB_PATH)
aside = real_db + ".moved"
os.replace(real_db, aside)
for suf in ("-wal", "-shm"):
    if os.path.exists(real_db + suf):
        os.remove(real_db + suf)
st = db.startup_check()
ck("★ 編目不見了、但有備份 → 認得出是「不見了」（不是第一次用）",
   st["state"] == "lost", st["state"])
ck("  startup_check 沒有建出任何檔案", not os.path.exists(real_db))
open(real_db, "wb").write(b"\x00garbage, not sqlite" * 50)
ck("★ 檔案在、但打不開（被截斷／寫壞）→ corrupt，不會直接開下去",
   db.startup_check()["state"] == "corrupt", db.startup_check()["state"])
open(real_db, "wb").close()
ck("★ 0 位元組的編目也算不見了", db.startup_check()["state"] == "lost")
open(real_db + "-wal", "wb").write(b"stale wal")
bks = db.list_backups()
okr, msgr = db.restore_backup(bks[0]["path"])
ck("還原成功", okr, msgr)
ck("★ 原本那個 0 位元組的檔案與舊 WAL 搬到備份資料夾（永久保留），沒有刪",
   any("before-restore" in n and n.endswith(".db-wal")
       for n in os.listdir(config.BACKUP_DIR))
   and any("before-restore" in b["name"] and b["keep"] for b in db.list_backups()),
   msgr)
ck("（還原訊息有說原本那份去了哪裡）", "備份資料夾" in msgr, msgr)
ck("  舊的 WAL 不會被套到還原回來的編目上", not os.path.exists(real_db + "-wal"))
ck("還原回來的編目打得開", db.file_schema_version(real_db) == db.SCHEMA_VERSION)
os.remove(aside)

db.connect()
db.init_db()
db.execute("PRAGMA user_version=99")
db.close()
ck("★ 新版程式建的編目 → startup_check 認得出來", db.startup_check()["state"] == "newer")
err = None
try:
    db.init_db()
except db.SchemaTooNew as e:
    err = str(e)
ck("★ init_db 拒絕打開新版的編目", err is not None, str(err)[:60])
c = sqlite3.connect(real_db)
c.execute(f"PRAGMA user_version={db.SCHEMA_VERSION}")
c.commit()
c.close()
db._conn = None
db.connect()
db.init_db()

bk_dir_backup = [b for b in db.list_backups()]
ok_fresh = db.startup_check()["state"] == "ok"
ck("改回來之後又是 ok", ok_fresh)

# 編目不見時，現有的備份先改成永久保留
b0 = [b for b in db.list_backups() if not b["keep"]]
if b0:
    newp = db.pin_backup(b0[0]["path"])
    ck("pin_backup：一般備份可以改成永久保留", "_KEEP" in os.path.basename(newp)
       and os.path.exists(newp), os.path.basename(newp))

# ═══════════════════════════════════════════════ F：Ctrl+C
ck.section("F) Ctrl+C 在 [Y/n] 不可以等於「是」")
import builtins  # noqa: E402
_real_input = builtins.input


def _ctrl_c(prompt=""):
    raise KeyboardInterrupt


builtins.input = _ctrl_c
try:
    a1 = ui.ask_yes_no("開始？", default=True)
    a2 = ui.ask_yes_no("要把它們改回未判定嗎？", default=True, cancel=True)
    a3 = ui.ask_yes_no("啟用 ffprobe？", default=True, cancel=True)
finally:
    builtins.input = _real_input
ck("★ 「開始？[Y/n]」按 Ctrl+C → 否（以前是「是」→ 開始讀一顆危險的碟）",
   a1 is False, str(a1))
ck("安全方向是「是」的問句可以指定 Ctrl+C = 是", a2 is True)
ck("設定開關：Ctrl+C = 維持原值", a3 is True)


def _eof(prompt=""):
    raise EOFError


builtins.input = _eof
try:
    a4 = ui.ask_yes_no("開始？", default=True)
finally:
    builtins.input = _real_input
ck("輸入被關掉（EOF）也一樣是「否」", a4 is False)

# ═══════════════════════════════════════════════ G：exiftool 換行
ck.section("G) exiftool 常駐模式：檔名有換行不可以被切成好幾個參數")
sess = exif_session.ExifSession()
wrote = []


class _FakeStdin:
    def write(self, b):
        wrote.append(b)

    def flush(self):
        pass


class _FakeProc:
    stdin = _FakeStdin()


import queue as _queue  # noqa: E402
sess.proc = _FakeProc()
sess.start = lambda: True
sess._q = _queue.Queue()
for _i in range(1, 4):                     # 假的 exiftool：直接回「這一筆做完了」
    sess._q.put("{ready%d}\n" % _i)
res = sess.get("/x/a\n-overwrite_original\n-all=\nb.jpg")
ck("★ 有換行的路徑直接拒絕，一個位元組都沒送給 exiftool",
   res is None and wrote == [], str(wrote)[:80])
sess.proc = None

# ═══════════════════════════════════════════════ H：跳過規則改了
ck.section("H) 跳過規則改了：那底下還在的檔案不可以被標成消失")
D2 = os.path.join(SB, "_loss_skip")
shutil.rmtree(D2, ignore_errors=True)
put(D2, "照片/舊專案/a.jpg", os.urandom(3000))
put(D2, "照片/舊專案/b.jpg", os.urandom(3000))
put(D2, "文件/c.tmp2", os.urandom(3000))
put(D2, "文件/d.txt", os.urandom(3000))
put(D2, "文件/e.txt", os.urandom(3000))
did2 = register(D2, "跳過碟", "LOSS-SKIP")
r1 = scanner.walk_disk(did2, D2)
ck("基準走訪完成", r1["status"] == "done" and r1["files"] == 5, str(r1["files"]))
cfg = config.load_settings(reload=True)
cfg["scan"]["skip_dir_names"] = list(cfg["scan"]["skip_dir_names"]) + ["舊專案"]
cfg["scan"]["skip_extensions"] = list(cfg["scan"]["skip_extensions"]) + [".tmp2"]
config.save_settings(cfg)
os.remove(os.path.join(D2, "文件", "e.txt"))           # 這個是真的刪了
r2 = scanner.walk_disk(did2, D2)
gone = {r["rel_path"] for r in db.q(
    "SELECT rel_path FROM file WHERE disk_id=? AND missing_since IS NOT NULL", (did2,))}
ck("★ 新加的跳過資料夾底下的檔案 → 沒有被標成消失",
   "照片/舊專案/a.jpg" not in gone and "照片/舊專案/b.jpg" not in gone, str(gone))
ck("★ 新加的跳過副檔名 → 沒有被標成消失", "文件/c.tmp2" not in gone, str(gone))
ck("★ 真的被刪掉的照樣標成消失（對帳沒有被關掉）", gone == {"文件/e.txt"}, str(gone))
ck("回報的消失數只算真的那一個", r2.get("gone") == 1, str(r2.get("gone")))
cfg["scan"]["skip_dir_names"] = [x for x in cfg["scan"]["skip_dir_names"] if x != "舊專案"]
cfg["scan"]["skip_extensions"] = [x for x in cfg["scan"]["skip_extensions"] if x != ".tmp2"]
config.save_settings(cfg)

# ═══════════════════════════════════════════════ I：大小寫衝突
ck.section("I) 同一個資料夾兩個名字只差大小寫：不可以默默只編一個")
D3 = os.path.join(SB, "_loss_case")
shutil.rmtree(D3, ignore_errors=True)
put(D3, "夾/Photo.JPG", b"A" * 3000)
put(D3, "夾/photo.jpg", b"B" * 3000)
if len(os.listdir(os.path.join(D3, "夾"))) == 2:
    did3 = register(D3, "大小寫碟", "LOSS-CASE")
    r3 = scanner.walk_disk(did3, D3)
    n3 = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did3,), 0)
    ck("只編得進一列（唯一鍵不分大小寫）", n3 == 1, str(n3))
    ck("★ 沒編進去的那個有留紀錄", db.scalar(
        "SELECT COUNT(*) FROM scan_error WHERE disk_id=? AND stage='name-clash'",
        (did3,), 0) == 1)
    ck("★ 這一趟不算完整（不可以對帳、不可以當成已完成）",
       r3["status"] == "incomplete" and r3["dir_errors"] >= 1,
       f'{r3["status"]} / {r3["dir_errors"]}')
    row = db.q1("SELECT rel_path, size_bytes FROM file WHERE disk_id=?", (did3,))
    ck("編進去的那一列沒有被第二個蓋掉（名字與內容是同一個檔案的）",
       row is not None and row["rel_path"] in ("夾/Photo.JPG", "夾/photo.jpg"))
else:
    ck("（這個檔案系統不分大小寫，這段略過）", True)

# ═══════════════════════════════════════════════ J：重新探測不可以變差
ck.section("J) 這次讀不到，不可以把上次讀到的蓋掉")
D4 = os.path.join(SB, "_loss_probe")
shutil.rmtree(D4, ignore_errors=True)
os.makedirs(os.path.join(D4, "壓縮"), exist_ok=True)
with zipfile.ZipFile(os.path.join(D4, "壓縮", "a.zip"), "w") as z:
    for i in range(5):
        z.writestr(f"f{i}.txt", os.urandom(2000))
from PIL import Image  # noqa: E402
os.makedirs(os.path.join(D4, "照片"), exist_ok=True)
Image.new("RGB", (640, 480), (10, 20, 30)).save(os.path.join(D4, "照片", "p.jpg"))
did4 = register(D4, "探測碟", "LOSS-PROBE")
scanner.scan(did4, D4)
fid_zip = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='a.zip'", (did4,))
fid_jpg = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='p.jpg'", (did4,))
n_entries = db.scalar("SELECT COUNT(*) FROM archive_entry WHERE file_id=?", (fid_zip,), 0)
raw_before = db.scalar("SELECT raw_json FROM image_meta WHERE file_id=?", (fid_jpg,), "")
ck("基準：壓縮檔目錄表讀到了", n_entries == 5, str(n_entries))
ck("基準：照片有 metadata", bool(raw_before))

from diskorg.probes import archive as p_archive, image as p_image  # noqa: E402
from diskorg import tools  # noqa: E402
_real_ap, _real_ip, _real_have = p_archive.probe, p_image.probe, tools.have
p_archive.probe = lambda path, ext, size: ({
    "format": "zip", "entry_count": None, "total_uncompressed": None,
    "is_encrypted": 0, "truncated": 0, "list_ok": 0,
    "error": "模擬：7-Zip 逾時"}, [])
p_image.probe = lambda path: {
    "camera_make": None, "camera_model": None, "lens": None,
    "datetime_original": None, "gps_lat": None, "gps_lon": None,
    "width": 640, "height": 480, "software": None, "artist": None,
    "has_exif": 0, "raw_json": '{"ImageWidth": 640}', "_source": "pillow"}
tools.have = lambda name: True if name == "exiftool" else _real_have(name)
scanner.tools.have = tools.have
try:
    db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did4,))
    scanner.probe_disk(did4, D4)
finally:
    p_archive.probe, p_image.probe, tools.have = _real_ap, _real_ip, _real_have
    scanner.tools.have = _real_have
ck("★ 壓縮檔這次讀不到 → 上次的目錄表還在",
   db.scalar("SELECT COUNT(*) FROM archive_entry WHERE file_id=?", (fid_zip,), 0) == 5
   and db.scalar("SELECT list_ok FROM archive_meta WHERE file_id=?", (fid_zip,), 0) == 1)
ck("  而且標成 partial，工具修好之後會重試",
   db.scalar("SELECT probe_state FROM file WHERE file_id=?", (fid_zip,)) == "partial")
ck("★ exiftool 這次沒回應 → 上次的 metadata 沒有被 Pillow 的退路蓋掉",
   db.scalar("SELECT raw_json FROM image_meta WHERE file_id=?", (fid_jpg,), "")
   == raw_before)
ck("  照片也標成 partial（以前會當成完成，再也不重試）",
   db.scalar("SELECT probe_state FROM file WHERE file_id=?", (fid_jpg,)) == "partial")

# 內容真的換了 → 舊的 metadata 不能留在「現在」的表裡描述別的內容，
# 但也**不可以刪掉**：搬到 file_version（可能只是修改時間被動過，例如 FAT32 的日光節約）
cfg_t = config.load_settings(reload=True)
cfg_t["thumbs"]["enabled"] = True
config.save_settings(cfg_t)
db.execute("UPDATE file SET probe_state='pending' WHERE file_id=?", (fid_jpg,))
scanner.probe_disk(did4, D4)
old_thumb = db.scalar("SELECT thumb_path FROM file WHERE file_id=?", (fid_jpg,), None)
ck("前提：這張照片有縮圖", bool(old_thumb), str(old_thumb))
old_thumb_bytes = (config.THUMB_DIR / old_thumb).read_bytes() if old_thumb else b""
time.sleep(1.1)
Image.new("RGB", (800, 600), (200, 20, 30)).save(os.path.join(D4, "照片", "p.jpg"))
scanner.walk_disk(did4, D4)
ver = db.q1("SELECT * FROM file_version WHERE file_id=? ORDER BY version_id DESC",
            (fid_jpg,))
ck("★ 內容換了 → 「現在」的 metadata 表裡沒有舊內容的資料",
   db.scalar("SELECT COUNT(*) FROM image_meta WHERE file_id=?", (fid_jpg,), 0) == 0)
ck("★ 但舊的 EXIF／raw_json 搬到了 file_version（不是刪掉）",
   ver is not None and bool(ver["image_json"]), str(ver["image_json"])[:60] if ver else "")
ck("  舊版本的縮圖路徑也記著", ver is not None and ver["thumb_path"] == old_thumb)
scanner.probe_disk(did4, D4)
ver2 = db.q1("SELECT * FROM file_version WHERE version_id=?", (ver["version_id"],))
new_thumb = db.scalar("SELECT thumb_path FROM file WHERE file_id=?", (fid_jpg,), None)
ck("★ 重新探測後，舊縮圖改名留著、沒有被新的蓋掉",
   ver2["thumb_path"] and ver2["thumb_path"] != new_thumb
   and (config.THUMB_DIR / ver2["thumb_path"]).read_bytes() == old_thumb_bytes,
   f'{ver2["thumb_path"]} / {new_thumb}')
ck("  新內容有自己的縮圖", bool(new_thumb)
   and (config.THUMB_DIR / new_thumb).exists())
cfg_t["thumbs"]["enabled"] = False
config.save_settings(cfg_t)

# 壓縮檔內容換了：舊的目錄表也搬過去
with zipfile.ZipFile(os.path.join(D4, "壓縮", "a.zip"), "w") as z:
    z.writestr("new.txt", os.urandom(3000))
scanner.walk_disk(did4, D4)
vz = db.q1("SELECT * FROM file_version WHERE file_id=? ORDER BY version_id DESC",
           (fid_zip,))
ck("★ 壓縮檔換了 → 舊的目錄表整份搬到 file_version_entry",
   vz is not None and db.scalar(
       "SELECT COUNT(*) FROM file_version_entry WHERE version_id=?",
       (vz["version_id"],), 0) == 5
   and json.loads(vz["arch_json"])["entry_count"] == 5, str(dict(vz)) if vz else "")

# Pillow 退路：拿得到的廠牌／時間要存進 raw_json（以前算好了卻沒存）
exif = Image.Exif()
exif[271] = "Canon"
exif[272] = "EOS R5"
pp = os.path.join(D4, "照片", "exif.jpg")
Image.new("RGB", (320, 240)).save(pp, exif=exif)
out = p_image._via_pillow(pp)
ck("Pillow 退路讀到的廠牌有存進 raw_json（分類線索只讀 raw_json）",
   out is not None and "Canon" in (out["raw_json"] or ""), str(out and out["raw_json"]))

# ═══════════════════════════════════════════════ K：SMART
ck.section("K) SMART：不准對光碟機送 sat,12；認碟以掛載點為準")
from diskorg.health import smartctl  # noqa: E402
V1 = volumes.Volume(mount="E:\\", label="a", serial="SAME-1", filesystem="exFAT")
V2 = volumes.Volume(mount="F:\\", label="b", serial="SAME-1", filesystem="exFAT")
drow = {"volume_serial": "SAME-1"}
ck("★ 有掛載點 → 只認掛載點（克隆碟排前面也不會認錯）",
   smartctl.volume_for(drow, "F:\\", [V1, V2]) is V2)
ck("★ 沒有掛載點、卷序號有兩顆撞號 → 不認（寧可讀不到）",
   smartctl.volume_for(drow, None, [V1, V2]) is None)
ck("沒有掛載點、卷序號只有一顆 → 認", smartctl.volume_for(drow, None, [V1]) is V1)
ck("光碟機的裝置名認得出來", smartctl._looks_optical("/dev/sr0")
   and smartctl._looks_optical("/dev/scd1") and not smartctl._looks_optical("/dev/sdb"))
calls = []
_real_found, _real_scan, _real_read = smartctl.found, smartctl.scan_devices, smartctl.read_device
smartctl.found = lambda: "/usr/bin/smartctl"
smartctl.scan_devices = lambda: [{"name": "/dev/sr0"}, {"name": "/dev/sdb"}]
smartctl.read_device = lambda dev, dtype=None, timeout=60.0: calls.append((dev, dtype))
_real_lv = volumes.list_volumes
import diskorg.volumes as _vm  # noqa: E402
_vm.list_volumes = lambda: []
try:
    smartctl.read_for_disk({"volume_serial": "X", "smart_type": None,
                            "smart_serial": None, "capacity_bytes": 0},
                           None, quiet=True, budget_sec=30)
finally:
    smartctl.found, smartctl.scan_devices, smartctl.read_device = \
        _real_found, _real_scan, _real_read
    _vm.list_volumes = _real_lv
ck("★ 光碟機（/dev/sr0）連試都沒試", all(d != "/dev/sr0" for d, _t in calls), str(calls))
ck("★ 不確定是這顆碟的裝置不送 sat,12（0xA1 = 光碟的 BLANK）",
   all(t != "sat,12" for _d, t in calls) and calls, str(calls))

# 上次經由 /dev/pdN 讀成功、存下來的型別就是 sat,12；這次拿不到實體碟編號，
# 只能退回 `--scan` 的清單——清單裡的裝置一個都不可以收到 sat,12。
calls3 = []
smartctl.found = lambda: "/usr/bin/smartctl"
smartctl.scan_devices = lambda: [{"name": "/dev/sdb"}, {"name": "/dev/sdc"}]
smartctl.read_device = lambda dev, dtype=None, timeout=60.0: calls3.append((dev, dtype))
_vm.list_volumes = lambda: []
try:
    smartctl.read_for_disk({"volume_serial": "X", "smart_type": "sat,12",
                            "smart_serial": None, "capacity_bytes": 0},
                           None, quiet=True, budget_sec=30)
finally:
    smartctl.found, smartctl.scan_devices, smartctl.read_device = \
        _real_found, _real_scan, _real_read
    _vm.list_volumes = _real_lv
ck("★ 存過的型別是 sat,12、這次只能退回掃描清單 → 清單裡的裝置一個都不送 sat,12",
   all(t != "sat,12" for _d, t in calls3) and calls3, str(calls3))

# ═══════════════════════════════════════════════ L：匯出不互蓋
ck.section("L) 同一秒匯出兩次不可以互蓋")
D5 = os.path.join(SB, "_loss_exp")
shutil.rmtree(D5, ignore_errors=True)
put(D5, "a.txt", b"hello" * 100)
did5 = register(D5, "匯出碟", "LOSS-EXP")
scanner.walk_disk(did5, D5)
f1 = report.export_csvs()
f2 = report.export_csvs(did5)
ck("★ 兩次匯出的檔名完全不重疊", not (set(f1) & set(f2)), f"{len(f1)} / {len(f2)}")
ck("  兩次的檔案都還在", all(os.path.exists(p) for p in f1 + f2))
s1 = report.export_disk_snapshot(did5)
s2 = report.export_disk_snapshot(did5)
ck("快照連續匯出兩次也不互蓋", s1 != s2 and os.path.exists(s1) and os.path.exists(s2))

# ═══════════════════════════════════════════════ M：同時開兩個
ck.section("M) 同時開兩個視窗：第二個拿不到鎖")
from diskorg import lock  # noqa: E402
lp = config.DATA_DIR / "diskorg.lock"
child = subprocess.Popen(
    [sys.executable, "-c",
     "import sys,time; sys.path.insert(0, sys.argv[1]);"
     "from diskorg import lock; ok = lock.acquire(sys.argv[2]);"
     "print('locked' if ok else 'nolock', flush=True); time.sleep(3)",
     _bootstrap.ROOT, str(lp)], stdout=subprocess.PIPE, text=True)
line = child.stdout.readline().strip()
got = lock.acquire(lp, wait_seconds=0)
ck("另一個行程拿著鎖", line == "locked", line)
ck("★ 這時候這邊拿不到", got is False)
child.wait(timeout=10)
got2 = lock.acquire(lp, wait_seconds=2)
ck("★ 那邊結束（作業系統自動放掉）之後拿得到", got2 is True)
lock.release()

# ═══════════════════════════════════════════════ N：收尾前的身分確認
ck.section("N) 中斷時最後一批：身分沒確認就不寫")


class _BadGuard:
    def check(self, force=False):
        raise scanner.DiskIdentityChanged("模擬：已經是另一顆碟")


class _GoodGuard:
    def check(self, force=False):
        return None


ck("★ 身分確認不過 → 不寫", scanner._last_batch_identity_ok(_BadGuard(), None, None, "") is False)
ck("沒有守衛 → 不寫", scanner._last_batch_identity_ok(None, None, None, "") is False)
ck("確認通過 → 寫", scanner._last_batch_identity_ok(_GoodGuard(), None, None, "") is True)


# ═══════════════════════════════════════════════ O：第二輪盤點（這一版新寫的程式）
ck.section("O) 第二輪：新程式自己帶進來的遺失路徑")

# O1 路徑裡有 # 或 %：唯讀連線不可以變成讀寫、不可以在別處建檔案
WEIRD = os.path.join(SB, "備份#2 100% 資料")
os.makedirs(WEIRD, exist_ok=True)
okw, _msgw, madew = db.backup_catalog(reason="weird", second_copy_dir=WEIRD)
ck("★ 第二份放在名字有 # 和 % 的資料夾 → 驗得過、留得住",
   okw and len(madew) == 2 and os.path.exists(madew[1]), _msgw[-80:])
if len(madew) == 2:
    ck("  那份唯讀打開讀得到版本號（不是 0、不是打不開）",
       db.probe_catalog(madew[1]) == (db.SCHEMA_VERSION, None),
       str(db.probe_catalog(madew[1])))
stray = [n for n in os.listdir(SB) if n.startswith("備份") and n != os.path.basename(WEIRD)]
ck("  沒有在截斷的路徑上多建出空檔案", stray == [], str(stray))

# O2a 被別的程式鎖住的資料庫 → 分類成「打不開」，不是「壞掉」
LOCKED = os.path.join(SB, "_locked.db")
if os.path.exists(LOCKED):          # 單獨重跑這支測試時，上一次留下的
    os.remove(LOCKED)
_lc = sqlite3.connect(LOCKED, timeout=0.1)
_lc.execute("PRAGMA journal_mode=DELETE")
_lc.execute("CREATE TABLE t(x)")
_lc.commit()
_lc.isolation_level = None
_lc.execute("BEGIN EXCLUSIVE")
try:
    _real_ro = db._ro_connect
    db._ro_connect = lambda path, timeout=10.0: _real_ro(path, timeout=0.2)
    got_l = db.probe_catalog(LOCKED)
finally:
    db._ro_connect = _real_ro
    _lc.execute("ROLLBACK")
    _lc.close()
ck("★ 被鎖住的編目 → unavailable（不是 corrupt，不會被移開去還原）",
   got_l == (None, "unavailable"), str(got_l))

# O2 「這一刻打不開」不可以當成壞掉去還原
_real_probe = db.probe_catalog
db.probe_catalog = lambda path: (None, "unavailable")
try:
    st_u = db.startup_check()["state"]
finally:
    db.probe_catalog = _real_probe
ck("★ 被鎖住／在雲端還沒下載 → unavailable（不走還原、不移開那份）",
   st_u == "unavailable", st_u)

# O3 備份變少：上一份完整的直接改成永久保留（只「這次不清」不夠）
time.sleep(1.02)
db.backup_catalog(reason="before-shrink")
prev_name = db.list_backups()[0]["name"]
D_S = os.path.join(SB, "_loss_shrink")
shutil.rmtree(D_S, ignore_errors=True)
put(D_S, "a.txt", os.urandom(4000))
did_s = register(D_S, "縮小碟", "LOSS-SHRINK")
scanner.walk_disk(did_s, D_S)
time.sleep(1.02)
db.backup_catalog(reason="bigger")
big_name = db.list_backups()[0]["name"]
db.execute("DELETE FROM folder WHERE disk_id=?", (did_s,))
db.execute("DELETE FROM file WHERE disk_id=?", (did_s,))
db.execute("DELETE FROM scan_run WHERE disk_id=?", (did_s,))
db.execute("DELETE FROM disk WHERE disk_id=?", (did_s,))
time.sleep(1.02)
_ok_s, msg_s, _ = db.backup_catalog(reason="smaller")
names_s = {b["name"]: b for b in db.list_backups()}
pinned_big = [n for n in names_s if "_KEEP_bigger" in n]
ck("★ 變少的時候，上一份完整的被改成永久保留（之後的輪替永遠不會動它）",
   len(pinned_big) == 1, str(sorted(names_s))[:200])

# O4 還原失敗（系統碟滿了）→ 現在的編目原封不動
db.close()
before_bytes = open(real_db, "rb").read()
_real_copyfile = shutil.copyfile         # copy2 也是透過它複製內容


def _disk_full(src, dst, *a, **k):
    if str(dst).endswith(".restoring"):
        with open(dst, "wb") as f:
            f.write(b"half")
        raise OSError(28, "模擬：No space left on device")
    return _real_copyfile(src, dst, *a, **k)


shutil.copyfile = _disk_full
try:
    ok_r, msg_r = db.restore_backup(db.list_backups()[0]["path"])
finally:
    shutil.copyfile = _real_copyfile
ck("★ 還原複製到一半失敗 → 回報失敗", ok_r is False, msg_r)
ck("★ 而且現在的編目一個位元組都沒變、沒被移開",
   open(real_db, "rb").read() == before_bytes and
   not os.path.exists(real_db + ".restoring"))
db._conn = None
db.connect()

# O5 編目打得開、卻一顆碟都沒有，而備份裡有 → 被空的蓋掉了
db.close()
os.replace(real_db, real_db + ".real")
for suf in ("-wal", "-shm"):
    if os.path.exists(real_db + suf):
        os.replace(real_db + suf, real_db + ".real" + suf)
db._conn = None
db.init_db()          # 一份全新的空編目
db.close()
st_e = db.startup_check()["state"]
ck("★ 空的編目 + 有內容的備份 → empty（開程式時會問要不要還原）", st_e == "empty", st_e)
db._conn = None
db.connect()
db.set_meta("emptied_by_user", "test")
db.close()
ck("是使用者自己刪光的（有記號）→ 不再問", db.startup_check()["state"] == "ok")
for suf in ("", "-wal", "-shm"):
    if os.path.exists(real_db + suf):
        os.remove(real_db + suf)
    if os.path.exists(real_db + ".real" + suf):
        os.replace(real_db + ".real" + suf, real_db + suf)
db._conn = None
db.connect()
db.init_db()

# O6 straße 與 strasse：NTFS 認為是兩個不同的名字，兩個都要編進去
D_K = os.path.join(SB, "_loss_key")
shutil.rmtree(D_K, ignore_errors=True)
put(D_K, "夾/straße.txt", b"A" * 3000)
put(D_K, "夾/strasse.txt", b"B" * 3000)
did_k = register(D_K, "摺疊碟", "LOSS-KEY")
rk = scanner.walk_disk(did_k, D_K)
nk = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_k,), 0)
ck("★ straße.txt 與 strasse.txt 兩個都編進去了（以前會搶同一列）", nk == 2, str(nk))
ck("  而且不算大小寫衝突，這一趟是完整的", rk["status"] == "done"
   and rk["dir_errors"] == 0, f'{rk["status"]} / {rk["dir_errors"]}')

# O7 檔案連結：不編成檔案，而且不會每一趟都「內容變了」
D_L = os.path.join(SB, "_loss_link")
shutil.rmtree(D_L, ignore_errors=True)
put(D_L, "真的/photo.jpg", os.urandom(6000))
have_symlink = True
try:
    os.symlink(os.path.join(D_L, "真的", "photo.jpg"), os.path.join(D_L, "連結.jpg"))
except (OSError, NotImplementedError):
    have_symlink = False
if have_symlink:
    did_l = register(D_L, "連結碟", "LOSS-LINK")
    scanner.scan(did_l, D_L)
    rows_l = {r["rel_path"] for r in db.q("SELECT rel_path FROM file WHERE disk_id=?",
                                          (did_l,))}
    ck("★ 檔案連結沒有被當成檔案編目（目標那個有）",
       rows_l == {"真的/photo.jpg"}, str(rows_l))
    ck("  連結有記在「刻意跳過」裡", db.scalar(
        "SELECT COUNT(*) FROM scan_error WHERE disk_id=? AND stage='skip-filelink'",
        (did_l,), 0) >= 1)
    nver0 = db.scalar("SELECT COUNT(*) FROM file_version f JOIN file x"
                      " ON x.file_id=f.file_id WHERE x.disk_id=?", (did_l,), 0)
    scanner.scan(did_l, D_L)
    scanner.scan(did_l, D_L)
    nver1 = db.scalar("SELECT COUNT(*) FROM file_version f JOIN file x"
                      " ON x.file_id=f.file_id WHERE x.disk_id=?", (did_l,), 0)
    ck("★ 連掃三次，沒有任何一次被當成「內容變了」（以前每一趟都會）",
       nver1 == nver0 == 0, f"{nver0} → {nver1}")
    ck("  碟到得了「已完成」", disks.get_disk(did_l)["scan_state"] == "done",
       disks.get_disk(did_l)["scan_state"])

# O8 沒裝 exiftool 的電腦上重探：不可以拿 Pillow 的結果蓋掉之前的完整 EXIF
db.execute("UPDATE image_meta SET raw_json='{\"Make\":\"Canon\",\"GPSLatitude\":25.0}'"
           " WHERE file_id=?", (fid_jpg,))
rich = db.scalar("SELECT raw_json FROM image_meta WHERE file_id=?", (fid_jpg,), "")
_real_ip2, _real_have2 = p_image.probe, tools.have
p_image.probe = lambda path: {
    "camera_make": None, "camera_model": None, "lens": None,
    "datetime_original": None, "gps_lat": None, "gps_lon": None,
    "width": 800, "height": 600, "software": None, "artist": None,
    "has_exif": 0, "raw_json": '{"ImageWidth": 800}', "_source": "pillow"}
tools.have = lambda name: False if name == "exiftool" else _real_have2(name)
scanner.tools.have = tools.have
try:
    db.execute("UPDATE file SET probe_state='pending' WHERE file_id=?", (fid_jpg,))
    scanner.probe_disk(did4, D4)
finally:
    p_image.probe, tools.have = _real_ip2, _real_have2
    scanner.tools.have = _real_have2
ck("★ 沒裝 exiftool 的電腦上重探 → 之前的完整 EXIF 還在",
   db.scalar("SELECT raw_json FROM image_meta WHERE file_id=?", (fid_jpg,), "") == rich)

# O9 目錄表這次只讀到一部分 → 不可以拿少的蓋掉多的
with zipfile.ZipFile(os.path.join(D4, "壓縮", "a.zip"), "w") as z:
    for i in range(6):
        z.writestr(f"g{i}.txt", os.urandom(2000))
scanner.walk_disk(did4, D4)
scanner.probe_disk(did4, D4)
n_full = db.scalar("SELECT COUNT(*) FROM archive_entry WHERE file_id=?", (fid_zip,), 0)
cfg_z = config.load_settings(reload=True)
cfg_z["archive"]["max_entries"] = 2
config.save_settings(cfg_z)
db.execute("UPDATE file SET probe_state='pending' WHERE file_id=?", (fid_zip,))
scanner.probe_disk(did4, D4)
ck("★ max_entries 被調低、這次只讀到一部分 → 上次完整的目錄表還在",
   n_full == 6 and db.scalar("SELECT COUNT(*) FROM archive_entry WHERE file_id=?",
                             (fid_zip,), 0) == 6, str(n_full))
cfg_z["archive"]["max_entries"] = 20000
config.save_settings(cfg_z)

# O10 封存（取代「清掉舊清單」）：搬家，一筆都不刪
D_A = os.path.join(SB, "_loss_arch")
shutil.rmtree(D_A, ignore_errors=True)
put(D_A, "只在這顆.txt", os.urandom(5000))
put(D_A, "別處也有.txt", b"shared-content" * 400)
put(os.path.join(SB, "_loss_arch_other"), "複本.txt", b"shared-content" * 400)
did_a2 = register(D_A, "封存碟", "LOSS-ARCH")
did_o2 = register(os.path.join(SB, "_loss_arch_other"), "另一顆", "LOSS-OTHER")
scanner.scan(did_a2, D_A)
scanner.scan(did_o2, os.path.join(SB, "_loss_arch_other"))
n_all_before = db.scalar("SELECT COUNT(*) FROM file", (), 0)
keep_b = {b["name"] for b in db.list_backups() if b["keep"]}
new_id, n_moved = disks.archive_catalog(did_a2)
ck("★ 封存：檔案列一筆都沒少（只是換了主人）",
   db.scalar("SELECT COUNT(*) FROM file", (), 0) == n_all_before and n_moved == 2)
ck("  搬到一筆停用的「封存」登記下，那筆沒有任何識別欄位",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (new_id,), 0) == 2
   and disks.get_disk(new_id)["active"] == 0
   and not disks.get_disk(new_id)["volume_serial"]
   and not disks.get_disk(new_id)["volume_guid"]
   and not disks.get_disk(new_id)["disk_serial"])
ck("  那些檔案標成「已消失」（碟格式化過，不在任何碟上了）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL",
             (new_id,), 0) == 0)
ck("  原本那顆碟回到「未掃描」、編目是空的，登記還在",
   disks.get_disk(did_a2)["scan_state"] == "never"
   and db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_a2,), 0) == 0)
ck("  封存之前一樣做了一份永久備份",
   any("archive" in n for n in
       {b["name"] for b in db.list_backups() if b["keep"]} - keep_b))
from diskorg import disputes as dz  # noqa: E402
dz.rebuild()
van = [r["rel_path"] for g in db.q("SELECT dispute_id FROM dispute WHERE kind='vanished'"
                                   " AND status<>'gone'")
       for r in dz.members(g["dispute_id"])]
ck("★ 爭議區列出「格式化前有、現在哪裡都找不到」的（別處有複本的不列）",
   "只在這顆.txt" in van and "別處也有.txt" not in van, str(van))

# O11 SMART：不確定是這顆碟的裝置，不送廠商專用的指令
calls2 = []
smartctl.found = lambda: "/usr/bin/smartctl"
smartctl.scan_devices = lambda: [{"name": "/dev/sdb", "type": "sat"}]
smartctl.read_device = lambda dev, dtype=None, timeout=60.0: calls2.append((dev, dtype))
_vm.list_volumes = lambda: []
try:
    smartctl.read_for_disk({"volume_serial": "X", "smart_type": None,
                            "smart_serial": None, "capacity_bytes": 0},
                           None, quiet=True, budget_sec=30)
finally:
    smartctl.found, smartctl.scan_devices, smartctl.read_device = \
        _real_found, _real_scan, _real_read
    _vm.list_volumes = _real_lv
ck("★ 別的裝置只試 smartctl 自己判斷的型別，不輪試 usbjmicron 之類的私有指令",
   {t for _d, t in calls2} <= {"sat", "auto"} and calls2, str(calls2))

# O12 舊縮圖已經留過了，就不要再改名（會拿新的蓋掉舊的）
TD = int(db.scalar("SELECT MAX(disk_id) FROM disk", (), 0)) + 100
TF = int(db.scalar("SELECT MAX(file_id) FROM file", (), 0)) + 100
TV = int(db.scalar("SELECT COALESCE(MAX(version_id),0) FROM file_version", (), 0)) + 100
tdst = config.THUMB_DIR / str(TD) / "0000" / f"{TF}.jpg"
tdst.parent.mkdir(parents=True, exist_ok=True)
tdst.write_bytes(b"NEW thumb")
kept_p = config.THUMB_DIR / str(TD) / "0000" / f"{TF}_v{TV}.jpg"
kept_p.write_bytes(b"OLD thumb (the only picture of a lost photo)")
db.execute("INSERT INTO disk(disk_id, nickname) VALUES(?, '縮圖測試')", (TD,))
db.execute("INSERT INTO file(file_id, disk_id, rel_path, path_key, name)"
           " VALUES(?, ?, 'x.jpg', 'x.jpg', 'x.jpg')", (TF, TD))
db.execute("INSERT INTO file_version(version_id, file_id, thumb_path)"
           " VALUES(?, ?, ?)", (TV, TF, f"{TD}/0000/{TF}.jpg"))
scanner._keep_old_thumb(TF, str(tdst))
ck("★ 舊縮圖已經留過了 → 不再改名、不會被新的蓋掉",
   kept_p.read_bytes().startswith(b"OLD") and tdst.read_bytes() == b"NEW thumb")
ck("  紀錄指回留下來的那張", db.scalar(
    "SELECT thumb_path FROM file_version WHERE version_id=?", (TV,))
   == f"{TD}/0000/{TF}_v{TV}.jpg")

# ═══════════════════════════════════════════════ Q：外接碟上的備份還原得回來
ck.section("Q) 系統碟壞了／換了電腦：外接碟上的備份要還原得回來")
from diskorg import app  # noqa: E402
_bootstrap.assert_sandboxed()
QM = os.path.join(SB, "_loss_q_mount")            # 假的外接碟
QX = os.path.join(QM, app.SECOND_COPY_FOLDER)
shutil.rmtree(QM, ignore_errors=True)
os.makedirs(QX)
_src_q = next(b for b in db.list_backups()
              if (db.backup_counts(b["path"]) or {}).get("disks"))
QNAME = "catalog_20250101_000001_scan.db"
shutil.copy2(_src_q["path"], os.path.join(QX, QNAME))
with open(os.path.join(QX, QNAME), "rb") as f:
    q_bytes = f.read()
_real_app_lv = app.list_volumes
app.list_volumes = lambda: [volumes.Volume(mount=QM, label="EXT", serial="EXT-Q")]
real_db_q = str(config.DB_PATH)
aside_q = real_db_q + ".q_aside"
_real_bk_q = config.BACKUP_DIR
try:
    rows_q = app._all_backups()
    ck("★ 還原清單裡看得到外接碟上的備份（舊備份搬過去之後，選單裡照樣還原得回來）",
       any(r["name"] == QNAME and r["where"] == QX for r in rows_q),
       str([(r["name"], r["where"]) for r in rows_q][:3]))
    # 換了電腦：這台沒有編目、也沒有本機備份，設定也是新的
    db.close()
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(real_db_q + suf):
            os.replace(real_db_q + suf, aside_q + suf)
    config.BACKUP_DIR = config.DATA_DIR / "_q_new_pc_backups"
    st_q = db.startup_check()["state"]
    ck("準備：這台電腦上沒有編目也沒有本機備份 → fresh", st_q == "fresh", st_q)
    _ans = ["1", "n"]           # 選第一份；「以後的第二份也放那裡嗎？」→ 否
    builtins.input = lambda prompt="": _ans.pop(0) if _ans else ""
    try:
        ok_q = app._startup_catalog_check()
    finally:
        builtins.input = _real_input
    ck("★ 新電腦第一次開：先問要不要從外接碟上的備份還原，選了就還原",
       ok_q is True and os.path.exists(real_db_q))
    if os.path.exists(real_db_q):
        c = sqlite3.connect(f"file:{real_db_q}?mode=ro", uri=True)
        n_q = c.execute("SELECT COUNT(*) FROM disk").fetchone()[0]
        c.close()
        ck("  還原回來的編目裡有碟", n_q > 0, str(n_q))
    with open(os.path.join(QX, QNAME), "rb") as f:
        ck("★ 外接碟上那份一個位元組都沒被動", f.read() == q_bytes)
    ck("  外接碟上沒有多出或少掉任何檔案", sorted(os.listdir(QX)) == [QNAME],
       str(sorted(os.listdir(QX))))
finally:
    app.list_volumes = _real_app_lv
    config.BACKUP_DIR = _real_bk_q
    db.close()
    for suf in ("-wal", "-shm", ""):              # 測試自己的沙盒：換回原本那份
        if os.path.exists(aside_q) and os.path.exists(real_db_q + suf):
            os.remove(real_db_q + suf)
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(aside_q + suf):
            os.replace(aside_q + suf, real_db_q + suf)
    db._conn = None

# ═══════════════════════════════════════════════ P：沒有刪除鍵
ck.section("P) 程式裡每一個會「移除」東西的地方都在清單上（使用者的原則：沒有刪除）")
import ast  # noqa: E402
import re as _re  # noqa: E402

# 程式裡**全部**會移除或覆蓋東西的地方，以及為什麼那不是「刪你的資料」。
# 新增任何一個刪除動作，這一段就會失敗——要嘛改成移動／複製，
# 要嘛（只限程式自己的暫存檔、可以重算的東西）加進這裡並寫清楚理由。
_TRIG = "內容變了：舊內容的 metadata 先整份搬進 file_version，才清掉「現在」這份"
ALLOWED = {
    ("config.py", "save_settings", "os.replace"):
        "存設定：舊的先留成 .bak（讀不懂的另存一份有時間的），再換上新的",
    ("db.py", "_trigger_sql", "SQL DELETE FROM archive_entry"): _TRIG,
    ("db.py", "_trigger_sql", "SQL DELETE FROM archive_meta"): _TRIG,
    ("db.py", "_trigger_sql", "SQL DELETE FROM doc_meta"): _TRIG,
    ("db.py", "_trigger_sql", "SQL DELETE FROM file_signal"): _TRIG,
    ("db.py", "_trigger_sql", "SQL DELETE FROM image_meta"): _TRIG,
    ("db.py", "_trigger_sql", "SQL DELETE FROM media_meta"): _TRIG,
    ("db.py", "_discard_tmp", "_os.remove"):
        "程式自己的暫存檔（檔名結尾是 .寫入中_八碼，函式只認這個名字）：做到一半、"
        "驗不過、或確認不了寫到碟上的備份複本——從來沒有用正式檔名出現過，原本那份還在",
    ("db.py", "_rename_no_clobber", "_os.rename"):
        "暫存檔驗過之後改成正式檔名；目的地已經有東西就不動它",
    ("db.py", "prune_backups", "_os.remove"):
        "「搬到外接碟」的最後一步：外接碟上已經有逐位元組相同、打得開的一份",
    ("db.py", "keep_aside", "_os.replace"):
        "把現在的編目移到備份資料夾（目的地是新取的檔名，不會蓋到東西）",
    ("db.py", "pin_backup", "_os.replace"): "改名成永久保留（目的地已經存在就不動）",
    ("db.py", "restore_backup", "_os.remove"):
        "還原用的暫存複本（.restoring）；原本那份備份還在",
    ("db.py", "restore_backup", "_os.replace"):
        "還原：現在的編目已經先移到備份資料夾（永久保留）",
    ("disputes.py", "_collect_same_content", "SQL DROP TABLE temp._dk"): "暫存表",
    ("disputes.py", "_collect_same_name", "SQL DROP TABLE temp._nk"): "暫存表",
    ("disputes.py", "rebuild", "SQL DELETE FROM dispute_member"):
        "組員名單每次從編目重算（檔案本身、編目的列都不動）",
    ("disputes.py", "rebuild", "SQL DELETE FROM dispute"):
        "只移除「從來沒被碰過、而且已經不成立」的組；決定過、寫過備註、"
        "按過稍後再說的，一律留著",
    ("lock.py", "acquire", "fh.truncate"): "鎖定檔裡記的行程編號",
    ("probes/thumbs.py", "_rmtree", "shutil.rmtree"): "ffmpeg 抽影片縮圖用的暫存資料夾",
    ("scanner.py", "_keep_old_thumb", "os.replace"):
        "舊縮圖改名留著（目的地已經有就不再動）",
    ("scanner.py", "_probe_one", "SQL DELETE FROM archive_entry"):
        "壓縮檔目錄表換成這次讀到的——只有這次讀得跟上次一樣完整或更完整才換",
}
_MOD = {"os", "_os", "shutil", "_sh", "_shutil"}
_ANY_BASE = {"unlink", "rmdir", "removedirs", "rmtree", "truncate", "rename"}
_FS = {"remove", "unlink", "rmtree", "rmdir", "removedirs", "replace", "rename",
       "move", "truncate"}
_SQL = _re.compile(r"\b(DELETE\s+FROM|DROP\s+TABLE(?:\s+IF\s+EXISTS)?|"
                   r"INSERT\s+OR\s+REPLACE\s+INTO|REPLACE\s+INTO)\s+([\w.]+)", _re.I)


def _inventory(pkg_dir):
    found = {}

    def visit(node, stack, rel):
        where = ".".join(stack) or "<module>"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in _FS:
            base = node.func.value
            bname = base.id if isinstance(base, ast.Name) else type(base).__name__
            if bname in _MOD or node.func.attr in _ANY_BASE:
                found.setdefault((rel, where, f"{bname}.{node.func.attr}"),
                                 node.lineno)
        texts = []
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            texts = [node.value]
        elif isinstance(node, ast.JoinedStr):
            texts = ["".join(v.value for v in node.values
                             if isinstance(v, ast.Constant))]
        for t in texts:
            for m in _SQL.finditer(t):
                verb = _re.sub(r"\s+", " ", m.group(1).upper())
                verb = verb.replace(" IF EXISTS", "")
                found.setdefault((rel, where, f"SQL {verb} {m.group(2)}"), node.lineno)
        if isinstance(node, ast.JoinedStr):
            return
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(ch, stack + [ch.name], rel)
            else:
                visit(ch, stack, rel)

    for dp, dn, fn in os.walk(pkg_dir):
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in fn:
            if f.endswith(".py"):
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, pkg_dir).replace(os.sep, "/")
                visit(ast.parse(open(p, encoding="utf-8").read()), [], rel)
    return found


_found = _inventory(os.path.join(_bootstrap.ROOT, "diskorg"))
_new = {k: v for k, v in _found.items() if k not in ALLOWED}
ck("★ 沒有清單以外的刪除動作（新增的一律要改成移動／複製）", not _new,
   "; ".join(f"{k[0]}:{v} {k[1]} {k[2]}" for k, v in sorted(_new.items())))
_stale = [k for k in ALLOWED if k not in _found]
ck("  清單裡沒有過期的項目（清單就是實際的程式）", not _stale, str(_stale))
ck("★ 清單裡沒有任何一項會碰到使用者的硬碟或編目的檔案列",
   not any("file" == k[2].split()[-1] for k in _found if k[2].startswith("SQL"))
   and not any(k[2].endswith(" disk") for k in _found if k[2].startswith("SQL")),
   str(sorted(k for k in _found if k[2].startswith("SQL"))))
ck("  （清單共 %d 處，全部是程式自己的暫存檔、可重算的東西、或已經搬好的副本）"
   % len(_found), len(_found) == len(ALLOWED))

ck.finish()
