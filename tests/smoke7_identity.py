"""v0.6：認碟（克隆／撞號）、身分巡檢不准退化、重新綁定不刪登記、
壓縮檔假成功、雜湊可攜性、匯出消失列、探測中斷不打壞走訪。"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test7")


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

from diskorg import disks, hashing, identity, scanner, volumes  # noqa: E402
from diskorg.probes import archive as p_archive                 # noqa: E402

MOUNT = _bootstrap.FIX + "/testdisk7"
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


def vol(mount=MOUNT, serial="S7-0001", guid="", disk_serial="",
        cap=100 * 1024**3, label="測試7", fs="NTFS"):
    v = volumes.Volume(mount=mount, label=label, serial=serial, filesystem=fs,
                       drive_type="removable", capacity_bytes=cap,
                       free_bytes=cap // 2)
    if disk_serial:
        v.extra["disk_serial"] = disk_serial
    if guid:
        v.extra["_guid"] = guid
    return v


# 在非 Windows 上 volume_guid_for() 一律回空字串，所以用假的替身，
# 讓「GUID 比對」這條路在測試裡真的跑得到。
_FAKE_GUIDS: dict[str, str] = {}
identity.volume_guid_for = lambda m: _FAKE_GUIDS.get(
    os.path.normpath(str(m)).rstrip("/\\"), "")


def set_guid(mount, guid):
    _FAKE_GUIDS[os.path.normpath(str(mount)).rstrip("/\\")] = guid


# ===================================================== A. 登記就要寫入身分
print("\nA. 登記當下就要把 GUID／實體碟序號存起來")
shutil.rmtree(MOUNT, ignore_errors=True)
w("資料/a.txt", "aaa")
set_guid(MOUNT, r"\\?\Volume{11111111-1111-1111-1111-111111111111}\\")
v1 = vol(disk_serial="WD-AAAA1111")
did = disks.register(v1, "原碟", pool="main")
d = disks.get_disk(did)
check("登記就有 volume_guid（不是等第一次掃描才補）",
      bool(d["volume_guid"]), str(d["volume_guid"])[:30])
check("登記就有 disk_serial", d["disk_serial"] == "WD-AAAA1111",
      str(d["disk_serial"]))

# ===================================================== B. 克隆碟 / 撞號
print("\nB. 卷序號相同但 GUID 不同（克隆碟、exFAT 撞號）→ 不可以當成同一顆")
CLONE = _bootstrap.FIX + "/testdisk7_clone"
shutil.rmtree(CLONE, ignore_errors=True)
os.makedirs(os.path.join(CLONE, "資料"), exist_ok=True)
with open(os.path.join(CLONE, "資料", "b.txt"), "w") as f:
    f.write("bbb")
set_guid(CLONE, r"\\?\Volume{22222222-2222-2222-2222-222222222222}\\")
# 克隆碟：卷序號、容量、標籤全部一樣，只有 GUID 與實體碟序號不同
v_clone = vol(mount=CLONE, serial="S7-0001", disk_serial="WD-BBBB2222")

why = disks.identity_conflict(disks.get_disk(did), v_clone)
check("identity_conflict 抓得出來", bool(why), str(why)[:70])
check("理由講的是 GUID 不符", "GUID" in (why or ""), str(why)[:70])

# 舊的 serial_conflict 對這種情況是完全無感的——容量標籤都一樣
check("（對照）只看容量／標籤的舊檢查確實放行，所以才需要上面那關",
      disks.serial_conflict(disks.get_disk(did), v_clone) is None)

d2, how = disks.match_volume(v_clone)
check("match_volume 不會把克隆碟配到原碟身上",
      d2 is None or d2["disk_id"] != did or how != "guid",
      f"配到 {d2['disk_id'] if d2 else None} 依據={how}")

# ===================================================== C. 掃描不准覆寫身分
print("\nC. 掃描到克隆碟時，不可以把登記的身分改掉")
before_guid = disks.get_disk(did)["volume_guid"]
raised = None
try:
    scanner._make_guard(did, CLONE)
except identity.DiskIdentityChanged as e:
    raised = str(e)
except Exception as e:
    raised = f"{type(e).__name__}: {e}"
check("開掃前就擋下來（丟 DiskIdentityChanged）",
      raised is not None and "GUID" in (raised or ""), str(raised)[:80])
check("登記的 GUID 沒有被克隆碟蓋掉",
      disks.get_disk(did)["volume_guid"] == before_guid,
      str(disks.get_disk(did)["volume_guid"])[:40])

# ===================================================== D. 巡檢不准退化
print("\nD. 讀不到 GUID／卷序號時，不可以當成「通過」")
expect = identity.Fingerprint(
    volume_guid=r"\\?\Volume{11111111-1111-1111-1111-111111111111}\\",
    volume_serial="S7-0001", capacity_bytes=100 * 1024**3, dev_id=77)
# 模擬舊版的 fallback 指紋：只有 st_dev 與容量，GUID／卷序號都空的
degraded = identity.Fingerprint(dev_id=77, capacity_bytes=100 * 1024**3,
                                fallback=True)
res, why = identity.compare(expect, degraded)
check("退化指紋不會回 ok", res != identity.OK, f"{res} / {why}")
check("而是回 identity_unknown", res == identity.UNKNOWN, res)
check("說得出是哪些欄位讀不到",
      "GUID" in why and "卷序號" in why, why)

ok_fp = identity.Fingerprint(
    volume_guid=expect.volume_guid, volume_serial="S7-0001",
    capacity_bytes=100 * 1024**3, dev_id=77)
check("該有的都讀到就正常通過",
      identity.compare(expect, ok_fp)[0] == identity.OK)

# 換碟仍然要判定為 changed，不能被新的 unknown 分支吃掉
other = identity.Fingerprint(
    volume_guid=r"\\?\Volume{22222222-2222-2222-2222-222222222222}\\",
    volume_serial="S7-0001", capacity_bytes=100 * 1024**3, dev_id=77)
check("真的換碟還是 identity_changed",
      identity.compare(expect, other)[0] == identity.CHANGED)

check("identity_unknown 也算「編目不完整」的狀態",
      "identity_unknown" in scanner.INCOMPLETE_STATES)

# ===================================================== E. 重新綁定不刪登記
# v0.9.1：舊編目不再「清掉」，而是整份搬到一筆封存的登記底下（沒有刪除）。
print("\nE. 封存舊編目時，登記本身必須留著，舊編目一筆都不少")
w("資料/c.txt", "ccc")
scanner.walk_disk(did, MOUNT)
n_before = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)
check("先有編目", n_before > 0, str(n_before))
nick_before = disks.get_disk(did)["nickname"]
n_all_before = db.scalar("SELECT COUNT(*) FROM file", (), 0)

arch_id, n = disks.archive_catalog(did)
check("回報搬了幾筆", n == n_before, f"{n} vs {n_before}")
check("這顆碟底下已經沒有舊編目",
      db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0) == 0)
check("★ 舊編目整份在封存登記底下（一筆都沒刪）",
      db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (arch_id,), 0) == n_before
      and db.scalar("SELECT COUNT(*) FROM file", (), 0) == n_all_before)
d = disks.get_disk(did)
check("★ 登記那一列還在（舊版會連這個一起刪掉）", d is not None)
check("暱稱沒變", d is not None and d["nickname"] == nick_before)
check("卷序號還在", d is not None and d["volume_serial"] == "S7-0001")
check("狀態回到未掃描", d is not None and d["scan_state"] == "never",
      str(d["scan_state"]) if d else "")
a = disks.get_disk(arch_id)
check("封存登記是停用的、沒有任何識別欄位（永遠不會被認成實體碟）",
      a is not None and a["active"] == 0 and not a["volume_serial"]
      and not a["volume_guid"] and not a["disk_serial"])

# ===================================================== F. 探測中斷不打壞走訪
print("\nF. 走訪已完成、探測到一半當機 → 不可以逼人整顆重走訪")
scanner.walk_disk(did, MOUNT)
d = disks.get_disk(did)
check("走訪完 walk_status 是 done", d["walk_status"] == "done", str(d["walk_status"]))
# 模擬：探測跑到一半被強制結束（scan_run 留在 running、碟是 probing）
db.execute("INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status)"
           " VALUES(?,?,'probe',?,'running')", (did, MOUNT, db.now_iso()))
disks.update_disk(did, scan_state="probing")
scanner.close_orphan_runs()
d = disks.get_disk(did)
check("★ walk_status 仍然是 done（舊版會被改成 interrupted）",
      d["walk_status"] == "done", str(d["walk_status"]))
check("只要補探測就能回到 done，不必重新走訪",
      d["scan_state"] in ("probing", "done"), str(d["scan_state"]))

# 走訪途中被打斷的才該改
disks.update_disk(did, walk_status="walking", scan_state="walking")
db.execute("INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status)"
           " VALUES(?,?,'walk',?,'running')", (did, MOUNT, db.now_iso()))
scanner.close_orphan_runs()
check("走訪途中當機才標成 interrupted",
      disks.get_disk(did)["walk_status"] == "interrupted",
      str(disks.get_disk(did)["walk_status"]))

# ===================================================== G. 檔案 stat 失敗
print("\nG. 單一檔案 stat 失敗 → 不可以還去對帳")
disks.update_disk(did, walk_status="done", scan_state="done")
gone, reconciled = scanner.reconcile(did, 999999, dir_errors=1)
check("dir_errors>0 就完全不對帳", (gone, reconciled) == (0, 0), str((gone, reconciled)))

# ===================================================== H. 壓縮檔假成功
print("\nH. 壓縮檔目錄表讀不到 → 不可以標成探測完成")
bad = p_archive._parse_slt("這不是 7z 的輸出\n隨便幾行\n", 100)
check("_parse_slt 回得出「沒解析成功」", bad[-1] is False, str(bad[-1]))

good = p_archive._parse_slt(
    "7-Zip 24.0\n\n----------\nPath = a.txt\nSize = 10\n\n", 100)
check("正常輸出解析得出來", good[-1] is True and good[3] == 1, str(good[3]))

meta, entries = p_archive.probe(os.path.join(MOUNT, "資料/a.txt"), ".rar", 10)
check("沒裝 7-Zip / 讀不到時 list_ok=0",
      meta["list_ok"] == 0, str(meta["list_ok"]))
check("而且說得出原因", bool(meta["error"]), str(meta["error"])[:60])
check("★ 呼叫端的判準是 list_ok，不是「有沒有回傳值」",
      bool(meta) and not meta["list_ok"])

# ===================================================== I. 雜湊可攜性
print("\nI. CSV 裡的全檔雜湊要能用別的工具算出同一個值")
import hashlib  # noqa: E402
fp = os.path.join(MOUNT, "資料/a.txt")
r = hashing.hash_file(fp, os.path.getsize(fp))
raw = open(fp, "rb").read()
ref = hashlib.blake2b(raw, digest_size=16).hexdigest()
check("★ full 就是標準 blake2b-128(內容)",
      r["full"] == ref, f'{r["full"][:16]} vs {ref[:16]}')
# 真的去跑 b2sum，而不是只跟 hashlib 自己比（README 教使用者的就是這條指令）
import shutil as _sh, subprocess as _sp  # noqa: E402
if _sh.which("b2sum"):
    out = _sp.run(["b2sum", "-l", "128", fp], capture_output=True, text=True)
    # Windows 路徑含反斜線時，GNU b2sum 會在雜湊前面多印一個 \\
    got = (out.stdout or "").split()[0].lstrip("\\") if out.stdout else ""
    check("★ `b2sum -l 128` 真的算出同一個值", got == r["full"],
          f'{got[:16]} vs {r["full"][:16]}')
    out512 = _sp.run(["b2sum", fp], capture_output=True, text=True)
    got512 = (out512.stdout or "").split()[0].lstrip("\\") if out512.stdout else ""
    check("預設的 b2sum（512 位元）對不上 —— 文件一定要寫 -l 128",
          got512 != r["full"], got512[:16])
else:
    print("     （沒有 b2sum，跳過外部工具驗證）")
check("full_hash() 走另一條路也得到同一個值",
      hashing.full_hash(fp)[0] == ref)
check("quick 仍然含大小前綴（內部去重用，本來就不該可攜）",
      r["quick"] != r["full"])
check("配方帶版本號，新舊不會被混在一起比",
      r["algo"].endswith("/" + hashing.RECIPE_VERSION), r["algo"])

# ===================================================== J. 匯出消失列
print("\nJ. 已消失的檔案要出現在機器可讀的輸出裡")
scanner.walk_disk(did, MOUNT)
os.remove(os.path.join(MOUNT, "資料/c.txt"))
scanner.walk_disk(did, MOUNT)
miss = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                 " missing_since IS NOT NULL", (did,), 0)
check("對帳標出消失的檔案", miss == 1, str(miss))

paths = report.export_csvs()
gone_csv = [p for p in paths if "已消失" in p]
check("★ 有「已消失檔案」CSV（舊版只有 HTML 看得到）",
      len(gone_csv) == 1, str([os.path.basename(p) for p in paths]))
if gone_csv:
    body = open(gone_csv[0], encoding="utf-8-sig").read()
    check("裡面有那個檔案", "c.txt" in body)
    check("帶得出雜湊欄位（§4：要知道丟了什麼）", "快速雜湊" in body)

main_csv = [p for p in paths if "檔案清單" in p][0]
head = open(main_csv, encoding="utf-8-sig").readline()
check("主清單帶探測狀態", "探測狀態" in head, head.strip()[:80])

snap = report.export_disk_snapshot(did)
lines = open(snap, encoding="utf-8").read().splitlines()
kinds_in_snap = set()
import json  # noqa: E402
for ln in lines:
    try:
        kinds_in_snap.add(json.loads(ln).get("_type", "file"))
    except Exception:
        pass
check("快照含資料夾", "folder" in kinds_in_snap, str(sorted(kinds_in_snap)))
check("快照含消失的列（DB 壞了也重建得回來）",
      any('"missing_since"' in ln for ln in lines))

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
