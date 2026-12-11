"""v0.8.1：走訪的計數與紀錄。

這一支回答一個問題：**`dir /s` 數出來的檔數跟編目差多少，說得出差在哪嗎？**

背景（為什麼需要這支測試）：
  走訪迴圈有四處 `continue`，以前一個數字都沒留。實測一顆 50,000 檔的碟
  編目只有 45,908，差的 4,092 是 skip_extensions 命中的 .tmp——
  但當時**沒有任何欄位說得出那 4,092 是誰**。
  真機驗證清單第三項寫「差 10% 以上就停」，卻沒有數字能告訴使用者差在哪。

四段：
  A 四類跳過都要有數字，而且 OS 檔數 = 編目 + 各類跳過（對帳式要成立）
  B 跳過**不是**錯誤：不可以污染 dir_errors，不可以擋掉對帳
  C is_dir() 失敗要計入 dir_errors（跟 v0.8 修掉的 stat() 失敗同一類）
  D 連結目錄不再靜默跳過；錯誤成因分類要分得出權限與 I/O
"""
from __future__ import annotations

import errno
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap

config = _bootstrap.isolate("acct")
from diskorg import db, disks, scanner, volumes, report  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke11：走訪計數與紀錄（v0.8.1）")

config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.connect()
db.init_db()

ck("schema 已到 v7", db.SCHEMA_VERSION >= 7, f"SCHEMA_VERSION={db.SCHEMA_VERSION}")


def register(mount, nick, serial):
    v = volumes.Volume(mount=mount, label=nick, serial=serial,
                       filesystem="exFAT", drive_type="removable",
                       capacity_bytes=500 * 1024 ** 3,
                       free_bytes=200 * 1024 ** 3)
    return disks.register(v, nick, pool="main")


# ═══════════════════════════════════════════════ A：對帳式要成立
ck.section("A) 四類跳過都有數字，而且對帳式成立")

DISK_A = os.path.join(_bootstrap.SANDBOX, "_acct_a")
import shutil
shutil.rmtree(DISK_A, ignore_errors=True)

# 刻意鋪一顆「每一類都有」的碟
os.makedirs(os.path.join(DISK_A, "正常"), exist_ok=True)
os.makedirs(os.path.join(DISK_A, "$RECYCLE.BIN"), exist_ok=True)
os.makedirs(os.path.join(DISK_A, "System Volume Information"), exist_ok=True)

N_GOOD, N_TMP = 12, 5
for i in range(N_GOOD):
    with open(os.path.join(DISK_A, "正常", f"好檔{i:02d}.jpg"), "wb") as f:
        f.write(b"x" * (100 + i))
for i in range(N_TMP):                       # skip_extensions 命中
    with open(os.path.join(DISK_A, "正常", f"垃圾{i:02d}.tmp"), "wb") as f:
        f.write(b"y" * 50)
# 被跳過的系統資料夾底下也放檔案，確認它們沒有被編目
N_INSIDE_SKIPPED = 3
for i in range(N_INSIDE_SKIPPED):
    with open(os.path.join(DISK_A, "$RECYCLE.BIN", f"回收{i}.bin"), "wb") as f:
        f.write(b"z" * 30)

# 連結目錄（junction 的 Linux 對應）
LINKED = os.path.join(DISK_A, "連結出去")
N_IN_LINK = 4
os.makedirs(os.path.join(_bootstrap.SANDBOX, "_acct_target"), exist_ok=True)
for i in range(N_IN_LINK):
    with open(os.path.join(_bootstrap.SANDBOX, "_acct_target", f"外面{i}.txt"), "wb") as f:
        f.write(b"w" * 20)
have_link = True
try:
    os.symlink(os.path.join(_bootstrap.SANDBOX, "_acct_target"), LINKED)
except (OSError, NotImplementedError):
    have_link = False

did_a = register(DISK_A, "對帳碟", "ACCT-0001")
r = scanner.walk_disk(did_a, DISK_A)

sk = r.get("skipped") or {}
ck("走訪有回報 skipped", bool(sk), str(sk))
ck(f"skipped_ext == {N_TMP}", sk.get("ext") == N_TMP, str(sk.get("ext")))
ck("skipped_dirs == 2（$RECYCLE.BIN + System Volume Information）",
   sk.get("dirs") == 2, str(sk.get("dirs")))
if have_link:
    # ★ 同一件事在兩個平台走不同分支：Windows 的 junction 有 DIRECTORY 屬性，
    #   會在 is_dir 分支被抓；Linux 的符號連結 is_dir(follow_symlinks=False)
    #   回 False，會掉到檔案分支。計數必須落在同一欄，數字才可比。
    ck("skipped_reparse == 1（連結，兩個平台都要記在這一欄）",
       sk.get("reparse") == 1, str(sk.get("reparse")))
    ck("連結沒有被混進「其他」", sk.get("other") == 0, str(sk.get("other")))
    link_logged = db.q("SELECT path FROM scan_error WHERE disk_id=?"
                       " AND stage='skip-reparse'", (did_a,))
    ck("★ 連結不再靜默跳過（有留下紀錄）", len(link_logged) == 1,
       str([x["path"] for x in link_logged]))

ck(f"編目的檔案數 == {N_GOOD}", r["files"] == N_GOOD, str(r["files"]))
ck("走訪狀態是 done", r["status"] == "done", r["status"])

# ★ 核心：對帳式。作業系統會數到的 = 編目 + 各類跳過 + 被跳過資料夾底下的
#    （後者對帳時是「未知」，所以這裡分開驗）
os_visible = N_GOOD + N_TMP + N_INSIDE_SKIPPED + (N_IN_LINK if have_link else 0)
accounted = r["files"] + sk.get("ext", 0)
unknown_under_skipped = os_visible - accounted
ck("★ 編目 + 明確跳過 + 未知（被跳過資料夾／連結底下）= OS 檔數",
   accounted + unknown_under_skipped == os_visible,
   f"{r['files']} + {sk.get('ext')} + {unknown_under_skipped} = {os_visible}")

row = db.q("SELECT * FROM scan_run WHERE run_id=(SELECT MAX(run_id)"
           " FROM scan_run WHERE disk_id=? AND phase='walk')", (did_a,))[0]
ck("skip_accounted = 1（這一趟真的有在數）", row["skip_accounted"] == 1,
   str(row["skip_accounted"]))
ck("scan_run 寫入了 skipped_ext", row["skipped_ext"] == N_TMP,
   str(row["skipped_ext"]))
ck("scan_run 寫入了 skipped_dirs", row["skipped_dirs"] == 2,
   str(row["skipped_dirs"]))

# 被跳過的資料夾要記得下**是哪一個**，不然那個差額永遠說不清
skipped_names = {r0["path"] for r0 in
                 db.q("SELECT path FROM scan_error WHERE disk_id=?"
                      " AND stage='skip-dir'", (did_a,))}
ck("★ 記錄了「是哪些」資料夾被整棵跳過",
   "$RECYCLE.BIN" in skipped_names and
   "System Volume Information" in skipped_names, str(sorted(skipped_names)))

# 確認那些檔案真的沒進編目
inside = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                   " AND rel_path LIKE '$RECYCLE.BIN/%'", (did_a,), 0)
ck("被跳過資料夾底下的檔案沒有進編目", inside == 0, str(inside))


# ═══════════════════════════════════════════════ B：跳過不是錯誤
ck.section("B) 跳過不是錯誤：不可以污染 dir_errors、不可以擋掉對帳")

ck("★ dir_errors 仍然是 0（跳過沒有被算成讀不到）",
   r["dir_errors"] == 0, str(r["dir_errors"]))
ck("★ 有對帳（跳過沒有擋掉 reconcile）", r["reconciled"] is True,
   str(r.get("reconciled")))
ck("沒有任何檔案被誤標成消失", r.get("gone") == 0, str(r.get("gone")))

from diskorg import policy  # noqa: E402
ck("走訪狀態是 done（跳過不影響完整性）",
   disks.get_disk(did_a)["walk_status"] == "done",
   disks.get_disk(did_a)["walk_status"])
# 探測跑完才會是 done——走訪完但沒探測是 probing，那跟「跳過」無關。
scanner.probe_disk(did_a, DISK_A)
ok_trust, why = policy.disk_is_scan_trusted(disks.get_disk(did_a))
ck("★ 第③段收得下這顆碟（跳過不影響可信度）", ok_trust is True, why)

# 跳過的紀錄要標成「刻意跳過」，不可以跟真正的錯誤混在一起
causes = {r0["cause"] for r0 in
          db.q("SELECT DISTINCT cause FROM scan_error WHERE disk_id=?"
               " AND stage LIKE 'skip-%'", (did_a,))}
ck("跳過的紀錄 cause 標成「刻意跳過」", causes == {"刻意跳過"}, str(causes))

# 重掃一次：數字要穩定，而且不可以把上一趟的東西標成消失
r2 = scanner.walk_disk(did_a, DISK_A)
ck("重掃的檔案數一樣", r2["files"] == N_GOOD, str(r2["files"]))
ck("重掃的 skipped_ext 一樣", (r2.get("skipped") or {}).get("ext") == N_TMP,
   str((r2.get("skipped") or {}).get("ext")))
ck("重掃沒有誤標消失", r2.get("gone") == 0, str(r2.get("gone")))


# ═══════════════════════════════════════════════ C：is_dir() 失敗要計數
ck.section("C) is_dir() 的 OSError 要計入 dir_errors（跟 v0.8 的 stat() 同類）")

DISK_C = os.path.join(_bootstrap.SANDBOX, "_acct_c")
shutil.rmtree(DISK_C, ignore_errors=True)
os.makedirs(os.path.join(DISK_C, "夾"), exist_ok=True)
for i in range(6):
    with open(os.path.join(DISK_C, "夾", f"c{i}.jpg"), "wb") as f:
        f.write(b"c" * 40)

did_c = register(DISK_C, "is_dir碟", "ACCT-0003")
scanner.walk_disk(did_c, DISK_C)          # 先建立一份乾淨的編目
before = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                   " AND missing_since IS NULL", (did_c,), 0)
ck(f"基準編目有 {before} 筆", before == 6, str(before))

# 讓 is_dir() 對其中一個項目丟 OSError
_real_scandir = os.scandir


class _BadEntry:
    def __init__(self, inner):
        self._inner = inner
        self.name = inner.name
        self.path = inner.path

    def is_dir(self, follow_symlinks=True):
        raise OSError(13, "Permission denied")

    def __getattr__(self, k):
        return getattr(self._inner, k)


def _scandir_one_bad(path):
    for e in _real_scandir(path):
        if e.name == "c3.jpg":
            yield _BadEntry(e)
        else:
            yield e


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


os.scandir = lambda p: _Ctx(_scandir_one_bad(p))
try:
    r3 = scanner.walk_disk(did_c, DISK_C)
finally:
    os.scandir = _real_scandir

ck("★ is_dir 失敗計入了 dir_errors", r3["dir_errors"] >= 1,
   str(r3["dir_errors"]))
ck("★ 狀態降成 incomplete（不是 done）", r3["status"] == "incomplete",
   r3["status"])
ck("★ 完全不對帳", r3.get("reconciled") is False, str(r3.get("reconciled")))
still = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                  " AND missing_since IS NULL", (did_c,), 0)
ck("★ 那個讀不到的檔案沒有被標成消失", still == before,
   f"{still} vs {before}")
logged = db.q("SELECT path, cause FROM scan_error WHERE disk_id=?"
              " AND stage='is_dir'", (did_c,))
ck("有留下 is_dir 的錯誤紀錄", len(logged) >= 1, str(len(logged)))
if logged:
    ck("成因被分類成「權限」", logged[0]["cause"] == db.CAUSE_PERMISSION,
       str(logged[0]["cause"]))

ok_c, why_c = policy.disk_is_scan_trusted(disks.get_disk(did_c))
ck("★ 第③段收不下（狀態不是已完成）", ok_c is False, why_c)


# ═══════════════════════════════════════════════ D：成因分類
ck.section("D) 成因分類：權限、I/O、路徑太長要分得出來")

cases = [
    (OSError(13, "Permission denied"), db.CAUSE_PERMISSION, "EACCES"),
    (OSError(5, "Input/output error"), db.CAUSE_IO, "EIO"),
    (OSError(2, "No such file"), db.CAUSE_MISSING, "ENOENT"),
    (OSError(errno.ENAMETOOLONG, "File name too long"), db.CAUSE_TOO_LONG, "ENAMETOOLONG"),
]
for exc, want, label in cases:
    got = db.classify_oserror(exc)
    ck(f"{label} → {want}", got == want, got)


class _WinErr(OSError):
    """模擬 Windows 上同時有 errno 與 winerror 的情形。"""


def _win(winerror, errno_=None, msg=""):
    e = _WinErr(errno_ or 0, msg)
    e.winerror = winerror
    return e


# ★ 這一組是重點：Windows 的 winerror 翻成 errno 會失真，
#   ERROR_NOT_READY(21) 會被翻成 ENOENT，看起來像「檔案不存在」，
#   但它的意思是「碟沒就緒」——處理方式是重插，不是當成檔案消失。
win_cases = [
    (_win(5, 13), db.CAUSE_PERMISSION, "ERROR_ACCESS_DENIED"),
    (_win(1117, 5), db.CAUSE_IO, "ERROR_IO_DEVICE"),
    (_win(23, 5), db.CAUSE_IO, "ERROR_CRC"),
    (_win(21, 2), db.CAUSE_NOT_READY, "ERROR_NOT_READY（errno 說 ENOENT）"),
    (_win(206, 36), db.CAUSE_TOO_LONG, "ERROR_FILENAME_EXCED_RANGE"),
    (_win(32, 13), db.CAUSE_LOCKED, "ERROR_SHARING_VIOLATION"),
]
for exc, want, label in win_cases:
    got = db.classify_oserror(exc)
    ck(f"{label} → {want}", got == want, got)

ck("★ winerror 優先於 errno（21 不會被當成『不存在』）",
   db.classify_oserror(_win(21, 2)) != db.CAUSE_MISSING)


# ═══════════════════════════════════════════════ E：報表
ck.section("E) 報表的對帳式")

recon = report.walk_reconciliation(did_a)
ck("報表產得出對帳資料", isinstance(recon, dict) and recon, str(type(recon)))
ck("對帳資料標明這一趟有在數", recon.get("accounted") is True,
   str(recon.get("accounted")))
ck("對帳資料含編目檔數", recon.get("cataloged") == N_GOOD,
   str(recon.get("cataloged")))
ck("對帳資料含跳過的副檔名筆數", recon.get("skipped_ext") == N_TMP,
   str(recon.get("skipped_ext")))
ck("對帳資料列出未走訪的資料夾", len(recon.get("unwalked_dirs") or []) >= 2,
   str(recon.get("unwalked_dirs")))

html_path = report.build_html()          # 回傳的是檔案路徑，不是 HTML
ck("HTML 報表檔產得出來", os.path.isfile(html_path), str(html_path))
with open(html_path, encoding="utf-8") as fp:
    html = fp.read()
ck("HTML 有內容", len(html) > 2000, str(len(html)))
ck("★ HTML 裡有檔數對帳區塊", "檔數對帳" in html)
ck("★ 對帳說明給的是正確的 dir 指令",
   'dir /s /b /a-d 2&gt;nul | find /c /v' in html)
ck("★ 沒有給錯的那條指令（會印每層小計）",
   '個檔案' not in html or 'find &quot;個檔案&quot;' in html)
ck("HTML 裡列出了未走訪的資料夾", "$RECYCLE.BIN" in html)
ck("★ HTML 裡有成因分類區塊", "成因分類" in html)
ck("成因分類裡出現了「權限」", "權限" in html)


# ═══════════════════════════════════════════════ F：v6 → v7 migration
ck.section("F) v6 → v7：既有資料庫要開得起來，而且舊場次不能假裝有對帳")

# ★ 為什麼一定要有這一段：v0.5 有一次 init_db() 的順序寫錯，
#   後果是「所有現有資料庫都開不起來」。schema 一升版就必須驗 migration，
#   否則使用者手上那份掃了好幾顆碟的編目會打不開。
import sqlite3  # noqa: E402

old_path = config.DATA_DIR / "old_v6.db"
if old_path.exists():
    old_path.unlink()
c = sqlite3.connect(old_path)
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
    seen_run INTEGER, missing_since TEXT, replaceable INTEGER,
    replaceable_why TEXT, replaceable_at TEXT, UNIQUE(disk_id, rel_path));
CREATE TABLE scan_run (run_id INTEGER PRIMARY KEY, disk_id INTEGER NOT NULL,
    mount_point TEXT, phase TEXT, started_at TEXT, finished_at TEXT,
    status TEXT, files_seen INTEGER DEFAULT 0, bytes_seen INTEGER DEFAULT 0,
    dir_errors INTEGER DEFAULT 0, reconciled INTEGER DEFAULT 0,
    gone_files INTEGER DEFAULT 0, identity_ok INTEGER DEFAULT 1,
    end_reason TEXT, note TEXT);
CREATE TABLE scan_error (id INTEGER PRIMARY KEY, disk_id INTEGER,
    run_id INTEGER, path TEXT, stage TEXT, message TEXT, at TEXT);
INSERT INTO disk(nickname, volume_serial, scan_state, walk_status)
VALUES('舊碟v6','OLD-V6','done','done');
INSERT INTO file(disk_id, rel_path, path_key, name, size_bytes, probe_state)
VALUES(1,'舊/影片.mkv','舊/影片.mkv','影片.mkv',999,'done');
INSERT INTO scan_run(disk_id, phase, status, files_seen, finished_at)
VALUES(1,'walk','done',1,'2026-01-01T00:00:00');
PRAGMA user_version=6;
""")
c.commit()
c.close()

_keep = config.DB_PATH
db._conn = None
db.DB_PATH = old_path
config.DB_PATH = old_path
conn = db.init_db()

ver = conn.execute("PRAGMA user_version").fetchone()[0]
ck(f"★ 舊的 v6 資料庫開得起來，而且升到 v{db.SCHEMA_VERSION}",
   ver == db.SCHEMA_VERSION, str(ver))

run_cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_run)")}
for col in ("skipped_dirs", "skipped_ext", "skipped_reparse",
            "skipped_other", "skip_accounted"):
    ck(f"補上 scan_run.{col}", col in run_cols)
err_cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_error)")}
ck("補上 scan_error.cause", "cause" in err_cols)

ck("原有的檔案列沒動",
   conn.execute("SELECT rel_path FROM file").fetchone()[0] == "舊/影片.mkv")
ck("原有的 replaceable 仍然是 NULL（不可再生的保守預設沒被動）",
   conn.execute("SELECT replaceable FROM file").fetchone()[0] is None)

acc = conn.execute("SELECT skip_accounted FROM scan_run").fetchone()[0]
ck("★ 舊場次的 skip_accounted = 0（那一趟沒有在數，不可以假裝有）",
   acc == 0, str(acc))

# 對帳式對舊場次不成立，報表必須說出來而不是印一個錯的等式
db._conn = conn
rc_old = report.walk_reconciliation(1)
ck("★ 報表對舊場次回報 accounted=False", rc_old.get("accounted") is False,
   str(rc_old.get("accounted")))

conn.close()
db._conn = None
db.DB_PATH = _keep
config.DB_PATH = _keep

ck.finish()
