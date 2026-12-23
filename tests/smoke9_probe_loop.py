"""v0.7.1：探測不可以無限迴圈、partial 不可以永久卡住碟、
重新綁定要換 GUID、雜湊驗證指令要寫對。

核心是使用者實測抓到的 P0：批次查詢撈 pending+partial，一個檔案探測完
變 partial，下一批又撈出來，永遠跑不完。實測 2 個檔案的碟被打了 3001 次。
"""
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test9")


import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402

s = config.load_settings()
s["thumbs"]["enabled"] = True          # 要讓縮圖失敗才產生 partial
config.save_settings(s)
config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

from diskorg import disks, hashing, identity, policy, scanner, volumes  # noqa: E402

MOUNT = _bootstrap.FIX + "/testdisk9"
FAIL = []


def check(name, cond, extra=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


_FAKE_GUIDS: dict[str, str] = {}
identity.volume_guid_for = lambda m: _FAKE_GUIDS.get(
    os.path.normpath(str(m)).rstrip("/\\"), "")


def set_guid(mount, guid):
    _FAKE_GUIDS[os.path.normpath(str(mount)).rstrip("/\\")] = guid


def counted(limit=3000):
    """包住 _probe_one 並計數，超過上限就直接爆掉（代表無限迴圈）。"""
    box = {"n": 0}
    orig = scanner._probe_one

    def wrapper(*a, **k):
        box["n"] += 1
        if box["n"] > limit:
            raise AssertionError(f"_probe_one 被呼叫超過 {limit} 次 → 無限迴圈")
        return orig(*a, **k)
    return box, wrapper, orig


# ===================================================== A. 無限迴圈
print("\nA. 一張壞圖不可以讓探測永遠跑不完（使用者實測的 P0）")
shutil.rmtree(MOUNT, ignore_errors=True)
os.makedirs(MOUNT, exist_ok=True)
# 副檔名是 .jpg 但內容不是圖片 → 縮圖與 EXIF 都拿不到 → partial
with open(os.path.join(MOUNT, "Foo.JPG"), "w") as f:
    f.write("x")
with open(os.path.join(MOUNT, "壞圖2.jpg"), "w") as f:
    f.write("not an image either")
for i in range(3):
    with open(os.path.join(MOUNT, f"好檔{i}.txt"), "w") as f:
        f.write("hello" * 10)

vol = volumes.Volume(mount=MOUNT, label="測9", serial="S9-0001",
                     filesystem="NTFS", drive_type="removable",
                     capacity_bytes=500 * 1000**3, free_bytes=250 * 1000**3)
set_guid(MOUNT, r"\\?\Volume{99999999-9999-9999-9999-999999999999}\\")
did = disks.register(vol, "測試碟9", pool="main")
scanner.walk_disk(did, MOUNT)
n_files = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (did,), 0)
check("走訪 5 個檔案", n_files == 5, str(n_files))

box, wrapper, orig = counted(3000)
scanner._probe_one = wrapper
try:
    r = scanner.probe_disk(did, MOUNT)
    looped = False
except AssertionError as e:
    looped = str(e)
finally:
    scanner._probe_one = orig

check("★ 探測會結束（不是無限迴圈）", looped is False, str(looped))
check("★ 每個檔案只被探測一次", box["n"] == 5, f'{box["n"]} 次 / 5 個檔案')

partials = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                     " probe_state='partial'", (did,), 0)
check("兩張壞圖被標成 partial", partials == 2, str(partials))

# ===================================================== B. partial 不能永久卡住碟
print("\nB. 壞圖不可以讓整顆碟永遠進不了第③段")
d = disks.get_disk(did)
check("★ 有 partial 但走訪乾淨 → 狀態是 done",
      d["scan_state"] == "done", str(d["scan_state"]))
ok, why = policy.disk_is_scan_trusted(d)
check("★ 第③段收得下這顆碟", ok, why)
st = disks.disk_stats(did)
check("待探測歸零", st["pending"] == 0, str(st["pending"]))
check("但 metadata 缺的筆數看得到（不是被藏起來）",
      st["partial"] == 2, str(st["partial"]))

print("\nB2. 真的讀不出來的檔案（failed）還是要擋住 done")
db.execute("UPDATE file SET probe_state='failed' WHERE disk_id=? AND"
           " rel_path='好檔0.txt'", (did,))
scanner._refresh_scan_state(did)
check("★ failed 仍然讓狀態變 incomplete",
      disks.get_disk(did)["scan_state"] == "incomplete",
      str(disks.get_disk(did)["scan_state"]))
db.execute("UPDATE file SET probe_state='done' WHERE disk_id=? AND"
           " rel_path='好檔0.txt'", (did,))
scanner._refresh_scan_state(did)

# ===================================================== C. 下一輪會重試 partial
print("\nC. 下一輪「只補探測」會重試 partial（工具修好就補得回來）")
# v0.7.2：重試 partial 要明確要求（retry_partial=True）。
# 預設不重試是因為「翻了卻沒跑完」會把碟從 done 打成 probing——
# 測速的 limit、Ctrl+C、掃到一半拔碟都是那種情況。
box, wrapper, orig = counted(200)
scanner._probe_one = wrapper
try:
    scanner.probe_disk(did, MOUNT, retry_partial=True)
    looped2 = False
except AssertionError as e:
    looped2 = str(e)
finally:
    scanner._probe_one = orig
check("★ 只重試那兩張壞圖，而且會結束",
      looped2 is False and box["n"] == 2, f'{box["n"]} 次')

print("\nC2. 不明確要求就不要動 partial（否則沒跑完會把碟打成 probing）")
box, wrapper, orig = counted(200)
scanner._probe_one = wrapper
try:
    scanner.probe_disk(did, MOUNT)          # 預設 retry_partial=False
finally:
    scanner._probe_one = orig
check("預設不重試 partial", box["n"] == 0, f'{box["n"]} 次')
check("碟的狀態沒有被打成 probing",
      disks.get_disk(did)["scan_state"] == "done",
      str(disks.get_disk(did)["scan_state"]))

print("\nC3. ★ 翻了卻沒跑完 → 收尾要還原，不可以把 done 打成 probing")
before = disks.get_disk(did)["scan_state"]
n_partial_before = disks.disk_stats(did)["partial"]
# limit=1：翻 2 個 partial 但只跑 1 個，另一個必須被還原成 partial
scanner.probe_disk(did, MOUNT, limit=1, retry_partial=True)
after = disks.get_disk(did)
st_after = disks.disk_stats(did)
check("★ 狀態還是 done（舊版會變 probing → 第③段從此拒收這顆碟）",
      after["scan_state"] == "done", f'{before} → {after["scan_state"]}')
check("沒跑到的那個被還原成 partial",
      st_after["partial"] == n_partial_before,
      f'{n_partial_before} → {st_after["partial"]}')
check("待探測沒有殘留", st_after["pending"] == 0, str(st_after["pending"]))
check("還是 partial（檔案本身真的壞）",
      db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                " probe_state='partial'", (did,), 0) == 2)
check("重試完狀態還是 done，不會在 done/probing 之間跳",
      disks.get_disk(did)["scan_state"] == "done",
      str(disks.get_disk(did)["scan_state"]))

# ===================================================== D. 結構性保險
print("\nD. 萬一有哪條路徑忘了寫狀態，也不能變成無限迴圈")
#
# 這一段測的是防禦性程式碼本身。目前每條路徑都會寫狀態，所以正常情況下
# 撈不出「已處理過還被撈出來」——要驗保險，就直接製造那個條件：
# 讓批次查詢永遠回同一列（等同「狀態沒被寫掉」的效果）。
# 這個類別的 bug 已經出現兩次（v0.4 的 changed、v0.7 的 partial），
# 所以保險本身值得有測試。
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did,))
stuck = db.q("SELECT file_id, rel_path, name, ext, size_bytes, kind FROM file"
             " WHERE disk_id=? LIMIT 1", (did,))
orig_q = db.q
calls = {"n": 0}


def always_same(sql, params=()):
    # 只攔探測那一條批次查詢，其他查詢照常
    if "probe_state='pending'" in sql and "ORDER BY parent_path" in sql:
        calls["n"] += 1
        if calls["n"] > 500:
            raise AssertionError("保險沒作用，批次查詢被呼叫 500 次以上")
        return stuck
    return orig_q(sql, params)


db.q = always_same
scanner_db_q = scanner.db.q
scanner.db.q = always_same
try:
    r = scanner.probe_disk(did, MOUNT)
    guarded = True
except AssertionError as e:
    guarded = str(e)
finally:
    db.q = orig_q
    scanner.db.q = scanner_db_q
check("★ 迴圈保險擋下來了（不是跑到天荒地老）", guarded is True, str(guarded))
check("批次查詢只多跑一次就停（第二次發現全是處理過的）",
      calls["n"] <= 3, f'{calls["n"]} 次')
check("這一輪被標成不完整（不可以說「已完成」）",
      isinstance(r, dict) and r.get("status") == "incomplete",
      str(r.get("status") if isinstance(r, dict) else r))
errs = db.q("SELECT stage, message FROM scan_error WHERE disk_id=? AND"
            " stage='probe-loop'", (did,))
check("而且留下可以回報的紀錄", len(errs) >= 1,
      str(errs[0]["message"])[:60] if errs else "沒有紀錄")
db.execute("UPDATE file SET probe_state='done' WHERE disk_id=?", (did,))
db.execute("DELETE FROM scan_error WHERE disk_id=?", (did,))
disks.update_disk(did, walk_status="done")
scanner._refresh_scan_state(did)

# ===================================================== E. 重新綁定要換 GUID
print("\nE. 格式化後重新綁定：GUID 一定要跟著換")
NEW = _bootstrap.FIX + "/testdisk9_fmt"
shutil.rmtree(NEW, ignore_errors=True)
os.makedirs(NEW, exist_ok=True)
with open(os.path.join(NEW, "新.txt"), "w") as f:
    f.write("z")
# 格式化過：卷序號變了、GUID 變了，實體碟序號不變
set_guid(NEW, r"\\?\Volume{AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA}\\")
newvol = volumes.Volume(mount=NEW, label="重格", serial="S9-9999",
                        filesystem="exFAT", drive_type="removable",
                        capacity_bytes=500 * 1000**3, free_bytes=499 * 1000**3)

old_guid = disks.get_disk(did)["volume_guid"]
disks.rebind(did, newvol)
d = disks.get_disk(did)
check("卷序號換了", d["volume_serial"] == "S9-9999", str(d["volume_serial"]))
check("★ GUID 也換了（舊版只改卷序號）",
      d["volume_guid"] != old_guid and "AAAA" in (d["volume_guid"] or ""),
      str(d["volume_guid"])[:40])

# 最要緊的一關：綁完之後不可以再被自己的身分檢查擋下來
why = disks.identity_conflict(d, newvol)
check("★ 綁完之後身分檢查不再擋（舊版會永遠顯示⚠身分不符）",
      why is None, str(why))
cand, how = disks.match_volume(newvol)
check("認碟認得出來，而且是靠 GUID",
      cand is not None and cand["disk_id"] == did and how == "guid",
      f"{cand['disk_id'] if cand else None} / {how}")
try:
    scanner._make_guard(did, NEW)
    guard_ok = True
except Exception as e:
    guard_ok = f"{type(e).__name__}: {e}"
check("★ 掃描開得起來（不再丟 DiskIdentityChanged）", guard_ok is True,
      str(guard_ok)[:70])

# ===================================================== F. 雜湊驗證指令
print("\nF. 文件教的驗證指令要真的能驗")
fp = os.path.join(MOUNT, "好檔1.txt")
mine = hashing.full_hash(fp)[0]
if shutil.which("b2sum"):
    got = subprocess.run(["b2sum", "-l", "128", fp],
                         capture_output=True, text=True).stdout.split()
    check("★ `b2sum -l 128` 算出同一個值",
          got and got[0].lstrip("\\") == mine, f'{got[0][:17] if got else "?"} vs {mine[:16]}')
    got512 = subprocess.run(["b2sum", fp],
                            capture_output=True, text=True).stdout.split()
    check("預設 b2sum（512 位元）對不上 → 文件一定要寫 -l 128",
          got512 and got512[0] != mine, (got512[0][:16] if got512 else "?"))
else:
    print("     （沒有 b2sum，跳過）")
# v0.9.4：README 只寫安裝與使用，技術說明搬到 docs/技術說明.md
readme = (config.ROOT / "docs" / "技術說明.md").read_text(encoding="utf-8")
check("技術說明有寫 -l 128", "-l 128" in readme)
check("技術說明有講預設的對不上", "512" in readme)

# ===================================================== G. 媒體池的警告
print("\nG. 選媒體池會把整碟標成可再取得 → 選的時候要問清楚")
src = (config.ROOT / "diskorg" / "app.py").read_text(encoding="utf-8")
check("登記流程裡有媒體池的提醒", "媒體池的定義是「不備份」" in src)
check("而且說得出後果（會放到危險的碟上）",
      "危險" in src and "可再取得" in src)
check("不確定時可以退回「未指定」", 'return "unassigned"' in src)
check("★ 登記、手動新增、事後改池三處都會問",
      src.count("_confirm_media_pool(") >= 4,
      f'{src.count("_confirm_media_pool(")} 處')

print("\nG2. 在線判定不可以還在用卷序號自己配表")
import re  # noqa: E402
bad = re.findall(r"online\s*=\s*\{v\.serial", src)
check("★ app.py 不再有 {v.serial: ...} 的配表", not bad, str(bad))
check("清單與選碟都走 match_online()", src.count("_online_maps()") >= 2,
      str(src.count("_online_maps()")))

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
