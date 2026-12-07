"""v0.8.2：對帳的交易收尾、連結判定的 fail-open、佔位檔被反覆復活。

第 10 輪稽核（使用者自己解開 v0.8.1 的壓縮包跑出來的）找到的四項。
共同特徵：**程式回報的事情與它實際做的事情不一致**，而沒有任何地方會發現。

四段：
  A reconcile() 中途失敗 → 必須 ROLLBACK。半套的 missing 不可以留在資料庫裡
  B reparse 判定要三值。判不出來時**不可以當成「不是連結」**走進去
  C 目錄循環要計入 dir_errors（那個子樹這一趟刻意沒列舉 → 不可以對帳）；
    拿不到目錄身分時 follow_links 要在開掃前就被拒絕
  D 佔位檔（skipped）不可以每次重走訪都被打回 pending
"""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap

config = _bootstrap.isolate("txn")
from diskorg import db, disks, scanner, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke12：交易收尾、連結判定、佔位檔（v0.8.2）")

config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.connect()
db.init_db()


def register(mount, nick, serial):
    v = volumes.Volume(mount=mount, label=nick, serial=serial,
                       filesystem="exFAT", drive_type="removable",
                       capacity_bytes=500 * 1024 ** 3,
                       free_bytes=200 * 1024 ** 3)
    return disks.register(v, nick, pool="main")


def make_disk(name, n=8, sub="夾"):
    root = os.path.join(_bootstrap.SANDBOX, name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(os.path.join(root, sub), exist_ok=True)
    for i in range(n):
        with open(os.path.join(root, sub, f"f{i:02d}.jpg"), "wb") as f:
            f.write(b"x" * (50 + i))
    return root


# ═══════════════════════════════════════════════ A：reconcile 的交易收尾
ck.section("A) reconcile() 中途失敗 → ROLLBACK，不可以留半套的 missing")

DISK_A = make_disk("_txn_a", 8)
did_a = register(DISK_A, "交易碟", "TXN-0001")
r = scanner.walk_disk(did_a, DISK_A)
ck("基準走訪完成", r["status"] == "done" and r["files"] == 8,
   f"{r['status']} / {r['files']}")

live = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                 " AND missing_since IS NULL", (did_a,), 0)
ck("8 筆都在（沒有 missing）", live == 8, str(live))

# 讓 reconcile 的**第二句** UPDATE（folder）失敗，第一句（file）成功。
# 這是稽核指出的觸發條件：兩句都在同一個交易裡。
_real_execute = db.execute
_real_executemany = db.executemany
_state = {"folder_hits": 0}


def _fail_second_update(sql, params=()):
    if sql.lstrip().upper().startswith("UPDATE FOLDER SET MISSING_SINCE"):
        _state["folder_hits"] += 1
        raise RuntimeError("模擬：folder 那句 UPDATE 失敗")
    return _real_execute(sql, params)


# v0.9.1 起對帳改成先挑出「這一趟真的看過的地方」再逐筆標記（executemany），
# 所以兩條路都要攔。
def _fail_second_update_many(sql, seq):
    if sql.lstrip().upper().startswith("UPDATE FOLDER SET MISSING_SINCE"):
        _state["folder_hits"] += 1
        raise RuntimeError("模擬：folder 那句 UPDATE 失敗")
    return _real_executemany(sql, seq)


# 造出「有東西該被標成消失」的狀態：刪掉一半的檔案再走訪
for i in range(4):
    os.remove(os.path.join(DISK_A, "夾", f"f{i:02d}.jpg"))

db.execute = _fail_second_update
db.executemany = _fail_second_update_many
try:
    r2 = scanner.walk_disk(did_a, DISK_A)
finally:
    db.execute = _real_execute
    db.executemany = _real_executemany

ck("確實觸發了 folder 那句失敗", _state["folder_hits"] >= 1,
   str(_state["folder_hits"]))
ck("走訪回報「沒有對帳」", r2.get("reconciled") is False,
   str(r2.get("reconciled")))
ck("走訪回報 gone = 0", r2.get("gone") == 0, str(r2.get("gone")))

# ★ 核心：函式說「沒對帳」，資料庫就不可以留下任何 missing 標記
marked = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                   " AND missing_since IS NOT NULL", (did_a,), 0)
ck("★ 資料庫裡一筆 missing 都沒有（半套的修改被 ROLLBACK 掉了）",
   marked == 0, f"{marked} 筆被標成消失")

run = db.q("SELECT reconciled, gone_files FROM scan_run"
           " WHERE disk_id=? AND phase='walk' ORDER BY run_id DESC LIMIT 1",
           (did_a,))[0]
ck("scan_run 記的也是「沒對帳」", not run["reconciled"],
   str(run["reconciled"]))
ck("★ scan_run 與資料庫一致（都說沒有檔案消失）",
   (run["gone_files"] or 0) == 0 and marked == 0,
   f"gone_files={run['gone_files']} / 實際 missing={marked}")

ck("交易沒有留在開啟狀態", not scanner._in_tx())

# 修好之後再正常跑一次，該標的要標得出來（確認不是「永遠不對帳」）
r3 = scanner.walk_disk(did_a, DISK_A)
ck("恢復正常後有對帳", r3.get("reconciled") is True, str(r3.get("reconciled")))
ck("這次正確標出 4 筆消失", r3.get("gone") == 4, str(r3.get("gone")))


# ═══════════════════════════════════════════════ B：reparse 三值
ck.section("B) 判不出是不是連結時，不可以當成「不是連結」走進去")

ck("reparse_state 有三個值",
   {scanner.REPARSE_YES, scanner.REPARSE_NO, scanner.REPARSE_UNKNOWN}
   == {"yes", "no", "unknown"})


class _E:
    """stat 會爆的假 entry。"""

    def __init__(self, name, raise_on_stat=True, attrs=None):
        self.name = name
        self.path = name
        self._raise = raise_on_stat
        self._attrs = attrs

    def is_symlink(self):
        if self._raise:
            raise OSError(5, "Input/output error")
        return False

    def stat(self, follow_symlinks=True):
        if self._raise:
            raise OSError(5, "Input/output error")

        class _S:
            st_file_attributes = self._attrs or 0
        return _S()


ck("★ stat 失敗 → unknown（不是 no）",
   scanner.reparse_state(_E("壞", raise_on_stat=True))
   == scanner.REPARSE_UNKNOWN,
   scanner.reparse_state(_E("壞", raise_on_stat=True)))

# 真實的連結目錄要判成 yes
DISK_B = make_disk("_txn_b", 5)
TARGET = os.path.join(_bootstrap.SANDBOX, "_txn_target")
shutil.rmtree(TARGET, ignore_errors=True)
os.makedirs(TARGET, exist_ok=True)
for i in range(3):
    with open(os.path.join(TARGET, f"外{i}.txt"), "wb") as f:
        f.write(b"o" * 10)
have_link = True
try:
    os.symlink(TARGET, os.path.join(DISK_B, "連結"))
except (OSError, NotImplementedError):
    have_link = False

if have_link:
    with os.scandir(DISK_B) as it:
        states = {e.name: scanner.reparse_state(e) for e in it}
    ck("真的連結判成 yes", states.get("連結") == scanner.REPARSE_YES,
       str(states.get("連結")))
    ck("普通資料夾判成 no", states.get("夾") == scanner.REPARSE_NO,
       str(states.get("夾")))

# ★ 走訪時碰到 unknown 的目錄：不進去、計入 dir_errors、不對帳
did_b = register(DISK_B, "連結碟", "TXN-0002")
scanner.walk_disk(did_b, DISK_B)
base_b = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                   " AND missing_since IS NULL", (did_b,), 0)
ck(f"基準編目 {base_b} 筆", base_b == 5, str(base_b))

_real_scandir = os.scandir


class _UnknownDir:
    """一個「判不出是不是連結」的目錄。裡面其實有檔案。"""

    def __init__(self, inner):
        self._inner = inner
        self.name = inner.name
        self.path = inner.path

    def is_dir(self, follow_symlinks=True):
        return True

    def stat(self, follow_symlinks=True):
        raise OSError(5, "Input/output error")

    def is_symlink(self):
        raise OSError(5, "Input/output error")

    def __getattr__(self, k):
        return getattr(self._inner, k)


class _Ctx:
    def __init__(self, gen):
        self._gen = gen

    def __iter__(self):
        return self._gen

    def __next__(self):
        return next(self._gen)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _scandir_unknown(path):
    for e in _real_scandir(path):
        if e.name == "夾":
            yield _UnknownDir(e)
        else:
            yield e


os.scandir = lambda p: _Ctx(_scandir_unknown(p))
try:
    rb = scanner.walk_disk(did_b, DISK_B)
finally:
    os.scandir = _real_scandir

ck("★ 判不出來的目錄計入了 dir_errors", rb["dir_errors"] >= 1,
   str(rb["dir_errors"]))
ck("★ 狀態降成 incomplete", rb["status"] == "incomplete", rb["status"])
ck("★ 完全不對帳", rb.get("reconciled") is False, str(rb.get("reconciled")))
still_b = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                    " AND missing_since IS NULL", (did_b,), 0)
ck("★ 那個子樹的檔案沒有被標成消失", still_b == base_b,
   f"{still_b} vs {base_b}")
logged_b = db.q("SELECT path FROM scan_error WHERE disk_id=?"
                " AND stage='reparse-unknown'", (did_b,))
ck("有留下 reparse-unknown 的紀錄", len(logged_b) >= 1, str(len(logged_b)))


# ═══════════════════════════════════════════════ C：循環與 follow_links
ck.section("C) 目錄循環要計入 dir_errors；拿不到目錄身分要拒絕 follow_links")

ck("這個平台拿得到目錄身分（Linux 有 st_ino）",
   scanner._dir_identity_available(DISK_B) is True)

# 模擬 Windows：st_ino 恆為 0 → 開掃前就要拒絕
import json  # noqa: E402

_real_avail = scanner._dir_identity_available
scanner._dir_identity_available = lambda m: False
_cfg = json.loads(json.dumps(config.DEFAULTS))
_cfg["scan"]["follow_links"] = True
config.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
config.SETTINGS_PATH.write_text(json.dumps(_cfg, ensure_ascii=False),
                                encoding="utf-8")
try:
    from diskorg.config import load_settings
    load_settings(reload=True)
    raised = None
    try:
        scanner.walk_disk(did_b, DISK_B)
    except scanner.DirIdentityUnavailable as e:
        raised = e
    except Exception as e:                     # 其他例外也算沒過
        raised = e
    ck("★ 拿不到目錄身分 + follow_links=true → 開掃前就拒絕",
       isinstance(raised, scanner.DirIdentityUnavailable),
       type(raised).__name__ if raised else "沒有丟例外")
    if isinstance(raised, scanner.DirIdentityUnavailable):
        ck("訊息說得出要改哪個設定", "follow_links" in str(raised))
finally:
    scanner._dir_identity_available = _real_avail
    config.SETTINGS_PATH.write_text(
        json.dumps(config.DEFAULTS, ensure_ascii=False), encoding="utf-8")
    from diskorg.config import load_settings as _ls
    _ls(reload=True)

# 循環偵測要計數（用真的 follow_links=true + 真的循環）
if have_link:
    DISK_C = make_disk("_txn_c", 4, sub="真")
    inner = os.path.join(DISK_C, "真", "繞回去")
    try:
        os.symlink(DISK_C, inner)          # 指回碟根 → 循環
        loop_ok = True
    except (OSError, NotImplementedError):
        loop_ok = False
    if loop_ok:
        _cfg2 = json.loads(json.dumps(config.DEFAULTS))
        _cfg2["scan"]["follow_links"] = True
        config.SETTINGS_PATH.write_text(
            json.dumps(_cfg2, ensure_ascii=False), encoding="utf-8")
        from diskorg.config import load_settings as _ls2
        _ls2(reload=True)
        did_c = register(DISK_C, "循環碟", "TXN-0003")
        try:
            rc = scanner.walk_disk(did_c, DISK_C)
        finally:
            config.SETTINGS_PATH.write_text(
                json.dumps(config.DEFAULTS, ensure_ascii=False),
                encoding="utf-8")
            _ls2(reload=True)
        loops = db.q("SELECT path FROM scan_error WHERE disk_id=?"
                     " AND stage='walk-loop'", (did_c,))
        ck("偵測到目錄循環", len(loops) >= 1, str(len(loops)))
        ck("★ 循環計入了 dir_errors", rc["dir_errors"] >= 1,
           str(rc["dir_errors"]))
        ck("★ 有循環就不對帳", rc.get("reconciled") is False,
           str(rc.get("reconciled")))
        ck("走訪有正常結束（沒有無限繞）", rc["status"] in scanner.STATES,
           rc["status"])


# ═══════════════════════════════════════════════ D：佔位檔不可以被復活
ck.section("D) skipped（雲端佔位檔）不可以每次重走訪都被打回 pending")

DISK_D = make_disk("_txn_d", 6, sub="照片")
did_d = register(DISK_D, "佔位碟", "TXN-0004")
scanner.walk_disk(did_d, DISK_D)
scanner.probe_disk(did_d, DISK_D)

# 手動把一筆設成 skipped + 沒有雜湊，這正是佔位檔探測完的樣子
target = db.q("SELECT file_id, rel_path FROM file WHERE disk_id=? LIMIT 1",
              (did_d,))[0]
db.execute("UPDATE file SET probe_state='skipped', probe_error='雲端佔位檔',"
           " quick_hash=NULL, full_hash=NULL, hash_kind=NULL, hash_algo=NULL"
           " WHERE file_id=?", (target["file_id"],))
db.connect().commit()
st0 = db.scalar("SELECT probe_state FROM file WHERE file_id=?",
                (target["file_id"],), "")
ck("前置：那一筆是 skipped 且沒有雜湊", st0 == "skipped", str(st0))

# 檔案本身完全沒動，只是重走訪一次
scanner.walk_disk(did_d, DISK_D)
st1 = db.scalar("SELECT probe_state FROM file WHERE file_id=?",
                (target["file_id"],), "")
ck("★ 重走訪之後還是 skipped（沒有被打回 pending）", st1 == "skipped", str(st1))

# 再走訪一次也一樣（確認不是只有第一次成立）
scanner.walk_disk(did_d, DISK_D)
st2 = db.scalar("SELECT probe_state FROM file WHERE file_id=?",
                (target["file_id"],), "")
ck("★ 再走訪一次仍然是 skipped", st2 == "skipped", str(st2))

# 但檔案**真的變了**的時候還是要重探——這條路不能一起關掉
with open(os.path.join(DISK_D, "照片", os.path.basename(target["rel_path"])),
          "wb") as f:
    f.write(b"CHANGED" * 20)
scanner.walk_disk(did_d, DISK_D)
st3 = db.scalar("SELECT probe_state FROM file WHERE file_id=?",
                (target["file_id"],), "")
ck("★ 檔案大小真的變了 → 還是會回到 pending", st3 == "pending", str(st3))

# 其他狀態的重探邏輯沒有被連帶關掉
others = db.q("SELECT file_id FROM file WHERE disk_id=? AND file_id<>? LIMIT 1",
              (did_d, target["file_id"]))
if others:
    oid = others[0]["file_id"]
    db.execute("UPDATE file SET probe_state='failed', quick_hash=NULL"
               " WHERE file_id=?", (oid,))
    db.connect().commit()
    scanner.walk_disk(did_d, DISK_D)
    sf = db.scalar("SELECT probe_state FROM file WHERE file_id=?", (oid,), "")
    ck("failed 的列不受影響（探測開跑時才轉回 pending）",
       sf in ("failed", "pending"), str(sf))

# ═══════════════════════════════════════════════ E：編目備份（§16.1）
ck.section("E) 編目自己的備份 —— 規格 v3 §16 標的最大缺口")

# 為什麼這一段存在：規格 §4 說「沒有備份 → 目錄是唯一的記錄」，
# 而那份記錄本來就是 data/catalog.db 一個檔案，放在系統碟上，沒有備份。

import time as _t  # noqa: E402

ok, msg, made = db.backup_catalog(reason="test")
ck("★ 備份得出來", ok is True, msg)
ck("產生了一個檔案", len(made) == 1, str(made))
if made:
    good, detail = db.verify_backup(made[0])
    ck("★ 備份驗得過（唯讀開得起來、schema 版號對、quick_check ok）",
       good is True, detail)

# 備份裡的資料要跟本體一致
if made:
    import sqlite3 as _sq
    c2 = _sq.connect(f"file:{made[0]}?mode=ro", uri=True)
    try:
        n_bk = c2.execute("SELECT COUNT(*) FROM file").fetchone()[0]
    finally:
        c2.close()
    n_live = db.scalar("SELECT COUNT(*) FROM file", (), 0)
    ck("★ 備份的檔案筆數跟本體一樣", n_bk == n_live, f"{n_bk} vs {n_live}")

# 壞掉的備份必須驗不過（不然「有備份」這句話沒有意義）
bad_path = config.BACKUP_DIR / "catalog_99999999_000000_bad.db"
bad_path.write_bytes("這不是一個 SQLite 檔案".encode("utf-8") * 20)
bad_ok, bad_why = db.verify_backup(bad_path)
ck("★ 壞掉的檔案驗不過", bad_ok is False, bad_why)
_zero = config.BACKUP_DIR / "catalog_00000000_000000_zero.db"
_zero.write_bytes(b"")
ck("0 位元組的檔案驗不過", db.verify_backup(_zero)[0] is False,
   db.verify_backup(_zero)[1])
_zero.unlink(missing_ok=True)
bad_path.unlink(missing_ok=True)

# 交易開著的時候不可以備份（VACUUM INTO 在交易中會失敗）
scanner._safe_begin()
tx_ok, tx_msg, _ = db.backup_catalog(reason="intx")
scanner._safe_rollback()
ck("★ 交易開著時拒絕備份，而且說得出原因", tx_ok is False, tx_msg)
ck("拒絕的理由提到交易", "交易" in tx_msg, tx_msg)

# 第二份：放到另一個資料夾。
# v0.9.1 起資料夾要先存在（由「設定 → 編目備份的第二份」選碟時建好）；
# 備份時找不到就不放，不會自己建——碟機代號可能已經換給別顆碟了。
SECOND = os.path.join(_bootstrap.SANDBOX, "_txn_second")
shutil.rmtree(SECOND, ignore_errors=True)
okn, msgn, maden = db.backup_catalog(reason="none", second_copy_dir=SECOND)
ck("★ 第二份的資料夾不在 → 不自己建、只放本機、訊息講清楚",
   okn and len(maden) == 1 and not os.path.exists(SECOND) and "找不到" in msgn, msgn)
os.makedirs(SECOND)
ok2, msg2, made2 = db.backup_catalog(reason="two", second_copy_dir=SECOND)
ck("★ 指定第二份位置時，兩份都產得出來", ok2 and len(made2) == 2, msg2)
if len(made2) == 2:
    ck("第二份也驗得過", db.verify_backup(made2[1])[0] is True)
    ck("第二份真的在另一個資料夾", made2[1].startswith(SECOND), made2[1])

# 沒指定第二份時要警告（只放系統碟等於沒有備份）
ok3, msg3, _ = db.backup_catalog(reason="one", second_copy_dir="")
ck("★ 只有本機一份時訊息要警告", ok3 and "只有本機" in msg3, msg3)

# 保留策略：最近 N 份 + 每個月固定一份
for i in range(4):
    _t.sleep(1.05)          # 檔名是秒級時間戳，要錯開
    db.backup_catalog(reason=f"r{i}", second_copy_dir="")
# 手動塞兩份「上個月」與「前年」的，確認它們不會被沖掉
old_names = ["catalog_20250115_101010_old.db", "catalog_20240320_101010_older.db"]
src = db.list_backups()[0]["path"]
for n in old_names:
    shutil.copy2(src, str(config.BACKUP_DIR / n))
before_n = len(db.list_backups())
ck(f"整理前有 {before_n} 份", before_n >= 8, str(before_n))

# v0.9.1：使用者的原則是「沒有刪除」。外接碟上沒有副本的備份一份都不動。
db.prune_backups(keep_recent=2, external_dir="")
ck("★ 外接碟上沒有副本 → 一份都不刪（唯一的一份不可以被清掉）",
   len(db.list_backups()) == before_n, f"{before_n} → {len(db.list_backups())}")

# 外接碟上有同名同大小的副本 → 本機那份才「搬走」（= 移動的最後一步）
EXT = os.path.join(_bootstrap.SANDBOX, "_txn_ext")
shutil.rmtree(EXT, ignore_errors=True)
os.makedirs(EXT)
for b in db.list_backups():
    shutil.copy2(b["path"], os.path.join(EXT, b["name"]))
ext_before = sorted(os.listdir(EXT))
moved = db.prune_backups(keep_recent=2, external_dir=EXT)
names_after = {b["name"] for b in db.list_backups()}
ck("★ 保留規則以外、外接碟上有副本的 → 本機這份移開了",
   moved >= 1 and len(names_after) < before_n, f"{before_n} → {len(names_after)}")
ck("★ 外接碟上的檔案一個都沒被動", sorted(os.listdir(EXT)) == ext_before)
for n in old_names:
    ck(f"★ 每月固定留一份：{n[8:14]} 那份留在本機", n in names_after,
       str(sorted(names_after)))

ck.finish()
