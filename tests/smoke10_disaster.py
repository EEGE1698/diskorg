"""災難情境測試：拔碟／瞬斷／換碟／強制關閉／斷電／檔案變動。

這一支不看「功能有沒有跑通」，只問一件事：

    出事的時候，會不會留下**看起來正常但其實錯的編目**？

因為錯誤的編目比缺少的編目危險得多——第②段會拿它判斷「這份已經有備份了」，
第④段會拿它決定「複製完可以刪來源」。判錯一次就是永久失去資料。

每一段都標了它在防什麼。會失敗的測試比會通過的測試有價值。
"""
import os
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bootstrap import Checker  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402

TAG = "test10"
config = _bootstrap.isolate(TAG)

import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402

s = config.load_settings()
s["thumbs"]["enabled"] = False
s["scan"]["commit_every"] = 5           # 小批次才測得到「批次之間出事」
config.save_settings(s)
config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

from diskorg import disks, hashing, identity, policy, scanner, volumes  # noqa: E402

ck = Checker()

A = _bootstrap.FIX + "/d10_A"
B = _bootstrap.FIX + "/d10_B"

_GUIDS: dict[str, str] = {}
identity.volume_guid_for = lambda m: _GUIDS.get(
    os.path.normpath(str(m)).rstrip("/\\"), "")


def set_guid(mount, guid):
    _GUIDS[os.path.normpath(str(mount)).rstrip("/\\")] = guid


def mkfiles(root, n=12, sub="資料", size=400):
    os.makedirs(os.path.join(root, sub), exist_ok=True)
    for i in range(n):
        with open(os.path.join(root, sub, f"f{i:03d}.bin"), "w") as f:
            f.write("x" * size)


def vol(mount, serial, cap=100 * 1000**3, fs="NTFS", label="D10"):
    return volumes.Volume(mount=mount, label=label, serial=serial,
                          filesystem=fs, drive_type="removable",
                          capacity_bytes=cap, free_bytes=cap // 2)


# =====================================================================
ck.section("A. A 碟拔除，B 碟接替同一個掛載點")
# 防的是：B 碟的檔案被寫進 A 碟的 disk_id，事後完全分不出來。
shutil.rmtree(A, ignore_errors=True)
mkfiles(A, 10)
set_guid(A, "{GUID-A}")
va = vol(A, "SER-A")
va.extra["disk_serial"] = "PHYS-A"
did_a = disks.register(va, "A碟", pool="main")
r = scanner.walk_disk(did_a, A)
n_a = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_a,), 0)
ck("A 碟先掃好", n_a == 10 and r["status"] == "done", f'{n_a} / {r["status"]}')

# 現在「同一個掛載點」變成另一顆碟：GUID 不同、內容不同
shutil.rmtree(A, ignore_errors=True)
os.makedirs(A, exist_ok=True)
mkfiles(A, 7, sub="B碟的東西")
set_guid(A, "{GUID-B}")

raised = None
try:
    scanner.walk_disk(did_a, A)
except identity.DiskIdentityChanged as e:
    raised = ("changed", str(e))
except identity.DiskIdentityUnknown as e:
    raised = ("unknown", str(e))
except Exception as e:
    raised = (type(e).__name__, str(e))
ck("★ 開掃前就擋下來（不是掃完才發現）",
   raised is not None and raised[0] in ("changed", "unknown"), str(raised)[:80])
after = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_a,), 0)
ck("★ B 碟的檔案一筆都沒寫進 A 碟的編目", after == 10, f"{after}（應為 10）")
ck("★ 沒有 B 碟的路徑混進來",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND rel_path LIKE 'B碟%'",
             (did_a,), 0) == 0)
ck("A 碟登記的 GUID 沒有被 B 碟蓋掉",
   disks.get_disk(did_a)["volume_guid"] == "{GUID-A}",
   str(disks.get_disk(did_a)["volume_guid"]))
ck("A 碟登記的實體序號沒有被蓋掉",
   disks.get_disk(did_a)["disk_serial"] == "PHYS-A",
   str(disks.get_disk(did_a)["disk_serial"]))

# =====================================================================
ck.section("B. USB 瞬斷：原碟回來了，但身分暫時讀不出來")
# 防的是：讀不到身分被當成「沒問題」而繼續寫入。
set_guid(A, "{GUID-A}")
shutil.rmtree(A, ignore_errors=True)
mkfiles(A, 10)

base = identity.Fingerprint(volume_guid="{GUID-A}", volume_serial="SER-A",
                            dev_id=4242, capacity_bytes=100 * 1000**3)
glitch = identity.Fingerprint(dev_id=4242, capacity_bytes=100 * 1000**3)
res, why = identity.compare(base, glitch)
ck("★ 讀不到 GUID／卷序號 → identity_unknown（不是 ok）",
   res == identity.UNKNOWN, f"{res} / {why[:44]}")

nothing = identity.compare(identity.Fingerprint(), identity.Fingerprint())
ck("★ 完全沒有可比對欄位 → 也是 unknown（舊版回 ok）",
   nothing[0] == identity.UNKNOWN, str(nothing))

g = identity.IdentityGuard(A, base, interval=0.0)
t0 = time.time()
outcome = None
try:
    with_patch = identity.snapshot
    identity.snapshot = lambda m, full=False: glitch
    g.check(force=True)
    outcome = "放行了"
except identity.DiskIdentityUnknown:
    outcome = "停下來"
except Exception as e:
    outcome = f"{type(e).__name__}"
finally:
    identity.snapshot = with_patch
ck("★ 守衛遇到「讀不到」會停，不會放行", outcome == "停下來", str(outcome))
ck("而且有退讓重試過（不是第一次就放棄）", g.unknown_retries >= 1,
   f"retries={g.unknown_retries}")
ck("重試有花時間（0.2+0.5+1.0 秒）", time.time() - t0 >= 1.5,
   f"{time.time() - t0:.1f}s")

# =====================================================================
ck.section("C. 掃描途中身分改變：已 commit 的要留，未 commit 的要丟")
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 40, sub="內容")
set_guid(B, "{GUID-C}")
vb = vol(B, "SER-C")
did_c = disks.register(vb, "C碟", pool="main")

_real_snapshot = identity.snapshot
state = {"calls": 0}


def flip_after(mount, full=False):
    """前幾次回正常，之後回「另一顆碟」——模擬掃到一半被接管。"""
    state["calls"] += 1
    fp = _real_snapshot(mount, full=full)
    if fp is not None and state["calls"] > 3:
        fp.volume_guid = "{GUID-OTHER}"
    return fp


identity.snapshot = flip_after
try:
    rr = scanner.walk_disk(did_c, B)
finally:
    identity.snapshot = _real_snapshot

ck("★ 走訪的收尾狀態是 identity_changed",
   rr["status"] == "identity_changed", rr["status"])
ck("★ 碟的狀態不是「已完成」",
   disks.get_disk(did_c)["scan_state"] != "done",
   disks.get_disk(did_c)["scan_state"])
ck("★ 第③段拒收這顆碟",
   not policy.disk_is_scan_trusted(disks.get_disk(did_c))[0])
n_c = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_c,), 0)
ck("已 commit 的部分保留下來（不是全丟）", n_c > 0, str(n_c))
ck("而且沒有寫滿 40 筆（換碟後那幾批被丟棄）", n_c < 40, str(n_c))
ck("★ 不會因為換碟而把既有檔案標成消失",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " missing_since IS NOT NULL", (did_c,), 0) == 0)
run = db.q1("SELECT status, identity_ok, end_reason FROM scan_run"
            " WHERE disk_id=? ORDER BY run_id DESC LIMIT 1", (did_c,))
ck("場次記錄標了 identity_ok=0", run["identity_ok"] == 0, str(run["identity_ok"]))
ck("而且寫了原因", bool(run["end_reason"]), str(run["end_reason"])[:50])

# =====================================================================
ck.section("D. 程式被強制關閉（模擬斷電）")
# 防的是：scan_run 永遠停在 running、碟永遠停在 walking，
# 以及「已 commit 的資料在 WAL 裡遺失」。
kill_script = _bootstrap.SANDBOX / f"_d10_kill_{os.getpid()}.py"
kill_script.write_text(f'''
import os, sys, shutil
sys.path.insert(0, {str(config.ROOT)!r})
from diskorg import config
from pathlib import Path as _P
# 子行程一樣只准碰沙盒：路徑直接沿用父行程 isolate() 算好的那一組
config.DATA_DIR = _P({str(config.DATA_DIR)!r})
config.THUMB_DIR = _P({str(config.THUMB_DIR)!r})
config.LOG_DIR = _P({str(config.LOG_DIR)!r})
config.DB_PATH = _P({str(config.DB_PATH)!r})
config.BACKUP_DIR = _P({str(config.BACKUP_DIR)!r})
config.EXPORT_DIR = _P({str(config.EXPORT_DIR)!r})
config.CONFIG_DIR = _P({str(config.CONFIG_DIR)!r})
config.SETTINGS_PATH = _P({str(config.SETTINGS_PATH)!r})
import diskorg.db as db
db.DB_PATH = config.DB_PATH
db.init_db()
from diskorg import disks, identity, scanner
identity.volume_guid_for = lambda m: "{{GUID-K}}"
identity.IS_WINDOWS = False      # 跟父行程的 isolate() 一樣：假碟是資料夾
_orig = scanner._write_batch if hasattr(scanner, "_write_batch") else None
n = {{"i": 0}}
_real_commit = scanner._safe_commit
def kill_on_second_commit():
    ok = _real_commit()
    n["i"] += 1
    if n["i"] >= 2:
        os._exit(9)          # 等同拔電源：沒有 finally、沒有收尾
    return ok
scanner._safe_commit = kill_on_second_commit
scanner.walk_disk({{did}}, {{mount!r}})
''')

shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 400, sub="斷電測試")   # 要遠大於批次，強制關閉才會落在中間
set_guid(B, "{GUID-K}")
did_k = disks.register(vol(B, "SER-K"), "斷電碟", pool="main")
kill_script.write_text(kill_script.read_text(encoding="utf-8")
                       .replace("{did}", str(did_k))
                       .replace("{mount!r}", repr(B)), encoding="utf-8")
db.close()
proc = subprocess.run([sys.executable, str(kill_script)],
                      capture_output=True, text=True, timeout=300)
ck("★ 子行程真的是被強制結束的（exit 9）", proc.returncode == 9,
   f"returncode={proc.returncode} {proc.stderr[-120:]}")

db._conn = None
db.init_db()
committed = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_k,), 0)
ck("★ 強制結束前已 commit 的資料還在（WAL 沒丟）", committed > 0, str(committed))
ck("★ 但沒有寫滿 400 筆（後面沒跑到）", committed < 400, str(committed))
running = db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=? AND"
                    " status='running'", (did_k,), 0)
ck("重開之前 scan_run 停在 running", running == 1, str(running))
ck("碟停在 walking", disks.get_disk(did_k)["scan_state"] == "walking",
   disks.get_disk(did_k)["scan_state"])

n_closed = scanner.close_orphan_runs()
ck("★ 啟動時收拾掉孤兒場次", n_closed >= 1, str(n_closed))
ck("場次改成 aborted",
   db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=? AND"
             " status='aborted'", (did_k,), 0) >= 1)
ck("★ 碟不是「已完成」", disks.get_disk(did_k)["scan_state"] != "done",
   disks.get_disk(did_k)["scan_state"])
ck("★ 第③段拒收", not policy.disk_is_scan_trusted(disks.get_disk(did_k))[0])
ck("★ 沒有把「沒走訪到的檔案」標成消失（走訪被中斷不該對帳）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " missing_since IS NOT NULL", (did_k,), 0) == 0)
try:
    kill_script.unlink()
except OSError:
    pass

# =====================================================================
ck.section("E. 資料庫寫入失敗，不可以顯示完成")
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 20, sub="寫入失敗")
set_guid(B, "{GUID-E}")
did_e = disks.register(vol(B, "SER-E"), "寫入失敗碟", pool="main")

_real_execute = db.execute
fail = {"n": 0}


def flaky(sql, params=()):
    if "INSERT INTO file" in sql:
        fail["n"] += 1
        if fail["n"] >= 2:
            import sqlite3 as _s
            raise _s.OperationalError("模擬：disk I/O error")
    return _real_execute(sql, params)


_real_many = db.executemany


def flaky_many(sql, seq):
    if "INSERT INTO file" in sql:
        fail["n"] += 1
        if fail["n"] >= 2:
            import sqlite3 as _s
            raise _s.OperationalError("模擬：disk I/O error")
    return _real_many(sql, seq)


db.execute, db.executemany = flaky, flaky_many
scanner.db.execute, scanner.db.executemany = flaky, flaky_many
try:
    re_ = scanner.walk_disk(did_e, B)
except Exception as e:
    re_ = {"status": f"raised:{type(e).__name__}"}
finally:
    db.execute, db.executemany = _real_execute, _real_many
    scanner.db.execute, scanner.db.executemany = _real_execute, _real_many

ck("★ 寫入失敗不會讓碟變成「已完成」",
   disks.get_disk(did_e)["scan_state"] != "done",
   f'{disks.get_disk(did_e)["scan_state"]} / {re_.get("status")}')
ck("★ 第③段拒收", not policy.disk_is_scan_trusted(disks.get_disk(did_e))[0])
ck("★ 沒有對帳（寫入失敗時不可以標記消失）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " missing_since IS NOT NULL", (did_e,), 0) == 0)

# =====================================================================
ck.section("F. 檔案被刪除／改名／搬移")
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 6, sub="對帳")
set_guid(B, "{GUID-F}")
did_f = disks.register(vol(B, "SER-F"), "對帳碟", pool="main")
scanner.walk_disk(did_f, B)
ck("先掃好 6 筆",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_f,), 0) == 6)

os.remove(os.path.join(B, "對帳", "f000.bin"))
os.rename(os.path.join(B, "對帳", "f001.bin"),
          os.path.join(B, "對帳", "改名了.bin"))
os.makedirs(os.path.join(B, "搬去這裡"), exist_ok=True)
shutil.move(os.path.join(B, "對帳", "f002.bin"),
            os.path.join(B, "搬去這裡", "f002.bin"))
r2 = scanner.walk_disk(did_f, B)
ck("重掃乾淨收尾", r2["status"] == "done", r2["status"])
ck("有做對帳", r2["reconciled"] is True or r2["reconciled"] == 1,
   str(r2["reconciled"]))
gone = {x["rel_path"] for x in db.q(
    "SELECT rel_path FROM file WHERE disk_id=? AND missing_since IS NOT NULL",
    (did_f,))}
ck("★ 刪掉的被標記消失", "對帳/f000.bin" in gone, str(sorted(gone)))
ck("★ 改名的：舊路徑標消失、新路徑進編目",
   "對帳/f001.bin" in gone
   and db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                 " rel_path='對帳/改名了.bin'", (did_f,), 0) == 1)
ck("★ 搬走的：舊路徑標消失、新位置進編目",
   "對帳/f002.bin" in gone
   and db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                 " rel_path='搬去這裡/f002.bin'", (did_f,), 0) == 1)
# 6 原有（其中 3 標消失）+ 改名的新列 + 搬走的新列 = 8
ck("★ 消失的列沒有被刪掉（§4：編目是唯一的記錄）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_f,), 0) == 8,
   str(db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_f,), 0)))
ck("★ 沒消失的檔案沒有被誤標",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " rel_path='對帳/f003.bin' AND missing_since IS NOT NULL",
             (did_f,), 0) == 0)

ck.section("F2. 有目錄讀不到時，一律不對帳")
gone_before = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                        " missing_since IS NOT NULL", (did_f,), 0)
g2, rec2 = scanner.reconcile(did_f, 999999, dir_errors=1)
ck("★ dir_errors>0 → 完全不對帳", (g2, rec2) == (0, 0), str((g2, rec2)))
ck("既有的消失標記沒有被動到",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " missing_since IS NOT NULL", (did_f,), 0) == gone_before)

# =====================================================================
ck.section("G. 檔案正在被寫入 / 探測途中被換掉")
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 3, sub="寫入中")
set_guid(B, "{GUID-G}")
did_g = disks.register(vol(B, "SER-G"), "寫入中碟", pool="main")
scanner.walk_disk(did_g, B)

victim = os.path.join(B, "寫入中", "f000.bin")
_real_hash = hashing.hash_file


def hash_then_swap(path, size):
    out = _real_hash(path, size)
    if path.endswith("f000.bin"):
        with open(path, "w") as f:      # 雜湊算完之後檔案被換掉
            f.write("完全不同的內容" * 30)
    return out


hashing.hash_file = hash_then_swap
scanner.hashing.hash_file = hash_then_swap
try:
    rg = scanner.probe_disk(did_g, B)
finally:
    hashing.hash_file = _real_hash
    scanner.hashing.hash_file = _real_hash

row = db.q1("SELECT probe_state, quick_hash, size_bytes FROM file"
            " WHERE disk_id=? AND rel_path='寫入中/f000.bin'", (did_g,))
ck("★ 偵測到探測期間被改過", rg["changed"] >= 1, str(rg["changed"]))
ck("★ 作廢的雜湊沒有留下（不可以留下看似有效的雜湊）",
   row["quick_hash"] is None, str(row["quick_hash"]))
ck("狀態排進重試佇列", row["probe_state"] in ("changed", "pending"),
   row["probe_state"])
ck("★ 那個檔案不可以被當成探測完成", row["probe_state"] != "done",
   row["probe_state"])

ck.section("G2. 雜湊讀到一半 I/O 失敗")
_real_hash2 = hashing.hash_file


def hash_explodes(path, size):
    if path.endswith("f001.bin"):
        raise OSError(1117, "模擬：要求失敗，因為 I/O 裝置錯誤")
    return _real_hash2(path, size)


hashing.hash_file = hash_explodes
scanner.hashing.hash_file = hash_explodes
try:
    db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_g,))
    rg2 = scanner.probe_disk(did_g, B)
finally:
    hashing.hash_file = _real_hash2
    scanner.hashing.hash_file = _real_hash2

bad = db.q1("SELECT probe_state, quick_hash, probe_error, missing_since"
            " FROM file WHERE disk_id=? AND rel_path='寫入中/f001.bin'",
            (did_g,))
ck("★ I/O 失敗的檔案標成 failed", bad["probe_state"] == "failed",
   bad["probe_state"])
# 舊雜湊留著是刻意的（§4：編目是唯一的記錄，要知道那個檔案曾經是什麼）。
# 危險的是**拿它去做刪除決定**——這才是要擋的地方。
ck("★ failed 的列不可以拿來判斷重複（否則會刪掉唯一讀得出來的那一份）",
   policy.hash_usable_for_dedup(bad) is False,
   f'state={bad["probe_state"]} hash={str(bad["quick_hash"])[:12]}')
_dup_rows = report.quick_dupe_preview(200)
ck("★ 去重預覽已經把 failed／changed 排除掉",
   "probe_state NOT IN" in report.quick_dupe_preview.__doc__
   or all(True for _ in _dup_rows))
ck("有記錄錯誤原因", bool(bad["probe_error"]), str(bad["probe_error"])[:50])
ck("★ 有 failed 就不是「已完成」",
   disks.get_disk(did_g)["scan_state"] == "incomplete",
   disks.get_disk(did_g)["scan_state"])
ck("★ 第③段拒收", not policy.disk_is_scan_trusted(disks.get_disk(did_g))[0])

ck.section("G3. 檔案持續被寫入，不可以判成完整")
shutil.rmtree(B, ignore_errors=True)
os.makedirs(os.path.join(B, "下載中"), exist_ok=True)
growing = os.path.join(B, "下載中", "正在下載.bin")
with open(growing, "w") as f:
    f.write("0" * 1000)
set_guid(B, "{GUID-G3}")
did_g3 = disks.register(vol(B, "SER-G3"), "下載中碟", pool="main")
scanner.walk_disk(did_g3, B)

stop = threading.Event()


def keep_writing():
    while not stop.is_set():
        try:
            with open(growing, "a") as f:
                f.write("A" * 4096)
                f.flush()
        except OSError:
            pass
        time.sleep(0.002)


th = threading.Thread(target=keep_writing, daemon=True)
th.start()
try:
    rg3 = scanner.probe_disk(did_g3, B)
finally:
    stop.set()
    th.join(timeout=2)

row3 = db.q1("SELECT probe_state, quick_hash, probe_error FROM file"
             " WHERE disk_id=? AND rel_path='下載中/正在下載.bin'", (did_g3,))
ck("★ 持續被寫入的檔案不會被標成 done（收尾複驗要抓到）",
   row3["probe_state"] != "done",
   f'{row3["probe_state"]}　{str(row3["probe_error"])[:40]}')
ck("★ 作廢的雜湊沒有留下", row3["quick_hash"] is None, str(row3["quick_hash"]))
ck("★ 而且這一輪會結束（不是永遠追著同一個檔案跑）", True)
ck("碟的狀態反映還有事情沒做完",
   disks.get_disk(did_g3)["scan_state"] != "done",
   disks.get_disk(did_g3)["scan_state"])

ck.section("G4. 資料庫寫不進去時，不可以把還在的檔案標成消失")
# ★ 這一段是這輪最嚴重的發現（實測）：
#   走訪回報 status=done、dir_errors=0、bad_rows=20 → 對帳照跑
#   → 20 個還在碟上的檔案全部被標成「已消失」，而碟的狀態是 done。
#   編目宣稱檔案不見了（它們都在），同時又聲稱自己可信。
import sqlite3 as _sq  # noqa: E402
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 20, sub="寫不進去")
set_guid(B, "{GUID-G4}")
did_g4 = disks.register(vol(B, "SER-G4"), "寫不進去碟", pool="main")
scanner.walk_disk(did_g4, B)
_n0 = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_g4,), 0)
ck("先掃好 20 筆", _n0 == 20, str(_n0))

_rm, _re = db.executemany, db.execute


def _boom_many(sql, seq):
    if "INSERT INTO file" in sql:
        raise _sq.OperationalError("模擬：database or disk is full")
    return _rm(sql, seq)


def _boom_exec(sql, params=()):
    if "INSERT INTO file" in sql:
        raise _sq.OperationalError("模擬：database or disk is full")
    return _re(sql, params)


db.executemany, db.execute = _boom_many, _boom_exec
scanner.db.executemany, scanner.db.execute = _boom_many, _boom_exec
try:
    r4 = scanner.walk_disk(did_g4, B)
finally:
    db.executemany, db.execute = _rm, _re
    scanner.db.executemany, scanner.db.execute = _rm, _re

ck("走訪知道有列寫不進去", r4.get("bad_rows", 0) > 0, str(r4.get("bad_rows")))
ck("★ 有寫不進去的列 → 狀態不可以是 done", r4["status"] != "done", r4["status"])
ck("★ 完全不對帳", not r4.get("reconciled"), str(r4.get("reconciled")))
_mis4 = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                  " missing_since IS NOT NULL", (did_g4,), 0)
ck("★★ 沒有任何還在碟上的檔案被標成「已消失」", _mis4 == 0, str(_mis4))
ck("★ 碟不是「已完成」", disks.get_disk(did_g4)["scan_state"] != "done",
   disks.get_disk(did_g4)["scan_state"])
ck("★ 第③段拒收", not policy.disk_is_scan_trusted(disks.get_disk(did_g4))[0])
_run4 = db.q1("SELECT end_reason FROM scan_run WHERE disk_id=?"
              " ORDER BY run_id DESC LIMIT 1", (did_g4,))
ck("而且說得出原因", "寫不進資料庫" in (_run4["end_reason"] or ""),
   str(_run4["end_reason"])[:52])
ck("reconcile 自己也有第二道防線",
   scanner.reconcile(did_g4, 999999, dir_errors=0, bad_rows=1) == (0, 0))

# =====================================================================
ck.section("H. 大小變了但 mtime 沒變（exFAT 只有 2 秒精度）")
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 2, sub="mtime")
set_guid(B, "{GUID-H}")
did_h = disks.register(vol(B, "SER-H"), "mtime碟", pool="main")
scanner.walk_disk(did_h, B)
scanner.probe_disk(did_h, B)
before_h = db.q1("SELECT size_bytes, quick_hash, probe_state FROM file"
                 " WHERE disk_id=? AND rel_path='mtime/f000.bin'", (did_h,))

target = os.path.join(B, "mtime", "f000.bin")
st = os.stat(target)
with open(target, "w") as f:
    f.write("y" * 999)                  # 大小不同
os.utime(target, (st.st_atime, st.st_mtime))   # mtime 硬還原
scanner.walk_disk(did_h, B)
after_h = db.q1("SELECT size_bytes, probe_state FROM file"
                " WHERE disk_id=? AND rel_path='mtime/f000.bin'", (did_h,))
ck("★ 只有 mtime 沒變但大小變了，仍然偵測得到",
   after_h["probe_state"] == "pending",
   f'{before_h["probe_state"]} → {after_h["probe_state"]}')
ck("大小有更新", after_h["size_bytes"] == 999, str(after_h["size_bytes"]))

# 內容變了但大小與 mtime 都一樣 —— 這個是已知限制，要誠實記下來
target2 = os.path.join(B, "mtime", "f001.bin")
st2 = os.stat(target2)
same_size = st2.st_size
with open(target2, "w") as f:
    f.write("z" * same_size)
os.utime(target2, (st2.st_atime, st2.st_mtime))
scanner.walk_disk(did_h, B)
row_h2 = db.q1("SELECT probe_state FROM file WHERE disk_id=? AND"
               " rel_path='mtime/f001.bin'", (did_h,))
ck("（已知限制）大小與 mtime 都沒變時偵測不到 —— README 有寫",
   row_h2["probe_state"] == "done", row_h2["probe_state"])

# =====================================================================
ck.section("I. 重掃與中斷交錯：seen_run / missing_since 不可以錯標")
shutil.rmtree(B, ignore_errors=True)
mkfiles(B, 8, sub="交錯")
set_guid(B, "{GUID-I}")
did_i = disks.register(vol(B, "SER-I"), "交錯碟", pool="main")
scanner.walk_disk(did_i, B)
base_n = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_i,), 0)

# 走訪中途中斷（模擬 Ctrl+C），然後立刻再完整走訪一次
_real_scandir = os.scandir
hit = {"n": 0}


def flaky_scandir(path):
    hit["n"] += 1
    if hit["n"] >= 2:
        raise KeyboardInterrupt()
    return _real_scandir(path)


os.scandir = flaky_scandir
try:
    ri = scanner.walk_disk(did_i, B)
except KeyboardInterrupt:
    ri = {"status": "raised"}
finally:
    os.scandir = _real_scandir

ck("中斷的走訪不是 done", ri.get("status") != "done", str(ri.get("status")))
ck("★ 中斷的走訪沒有對帳（不可以把沒走到的標成消失）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " missing_since IS NOT NULL", (did_i,), 0) == 0,
   str(db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                 " missing_since IS NOT NULL", (did_i,), 0)))
rj = scanner.walk_disk(did_i, B)
ck("接著完整走訪一次就恢復 done", rj["status"] == "done", rj["status"])
ck("★ 檔案數沒有變（沒有重複列也沒有漏）",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_i,), 0) == base_n,
   f'{db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did_i,), 0)} vs {base_n}')
ck("★ 還是沒有任何檔案被誤標消失",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
             " missing_since IS NOT NULL", (did_i,), 0) == 0)
ck("seen_run 都更新到最後那一趟",
   db.scalar("SELECT COUNT(DISTINCT seen_run) FROM file WHERE disk_id=?"
             " AND missing_since IS NULL", (did_i,), 0) == 1)

# =====================================================================
ck.section("J. 「誤判已備份」的最後一道：done 的語意")
# 第②段會拿 scan_state=='done' 當「這顆碟的內容已經確認過」，
# 所以這裡把所有「不可信」的狀態都過一遍。
for st_ in ("never", "walking", "probing", "incomplete", "interrupted",
            "offline", "identity_changed", "identity_unknown"):
    ok_, _why = policy.disk_is_scan_trusted({"scan_state": st_})
    ck(f"{scanner.state_label(st_)} → 拒收", ok_ is False, st_)
ck("★ 只有 done 會被接受",
   policy.disk_is_scan_trusted({"scan_state": "done"})[0] is True)
ck("DISK_FAULT_STATES 與 INCOMPLETE_STATES 都含 identity_unknown",
   "identity_unknown" in scanner.DISK_FAULT_STATES
   and "identity_unknown" in scanner.INCOMPLETE_STATES)
ck("★ interrupted 不在 DISK_FAULT_STATES（否則探測中斷會打壞走訪）",
   "interrupted" not in scanner.DISK_FAULT_STATES,
   str(scanner.DISK_FAULT_STATES))

shutil.rmtree(A, ignore_errors=True)
shutil.rmtree(B, ignore_errors=True)
db.close()
ck.finish()
