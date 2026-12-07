"""v0.9.2：第 11 輪審查（CONTINUED 報告 + Grok 報告）逐條驗證。

每一段都是「修之前會發生的事」，拆掉對應的修正就會失敗：
  A 開掃那一刻身分不符：不可以留下 running 的場次、不可以把碟卡在走訪中／探測中、
    不可以把 partial 打回 pending、身分確認不過之前不可以補登記 GUID
  B 第二份備份綁定到「你選的那個位置」：別顆碟剛好有同名資料夾、舊版設定、
    識別檔對不上 → 不放第二份，也不把本機的舊備份當成「已經搬過去」
  C 第二份那次沒放成：外接碟接回來之後，下一次（就算編目沒變）要補上
  D 第二份一定是另一顆實體碟：同一個磁碟區、同一顆硬碟的另一個分割區都不行，
    自己打的路徑也一樣要過這一關
  E keep_aside 全有或全無：-wal 移不動時 catalog.db 不可以已經被移走
  F 大小與修改時間都沒變、內容卻換了：重探時舊雜湊與 metadata 搬進 file_version；
    v0.9.1 建的編目用新版打開要補上這個觸發器
  G 移開本機備份之前的比對：不可以用 filecmp（會拿快取的結果回答）
  H 測試假碟：沒裝外部工具也要建得完整；半套的假碟要重建
  I 備份寫完要 fsync（真的落到碟上才算有這一份）
"""
from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("audit11")
from diskorg import app, db, disks, disputes, identity, scanner, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke16：第 11 輪審查（v0.9.2）")
config.ensure_dirs()
s0 = config.load_settings()
s0["thumbs"]["enabled"] = False
config.save_settings(s0)
db.init_db()
SB = _bootstrap.SANDBOX


def put(root, rel, data: bytes):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


def register(root, nick, serial):
    v = volumes.Volume(mount=root, label=nick, serial=serial, filesystem="NTFS",
                       drive_type="removable", capacity_bytes=10 ** 12,
                       free_bytes=10 ** 11)
    return disks.register(v, nick, pool="main")


def set_second(where, sid):
    s = config.load_settings(reload=True)
    s["backup"]["second_copy_dir"] = where
    s["backup"]["second_copy_id"] = sid
    config.save_settings(s)


def touch_catalog(did):
    """讓編目有一點變化（備份才不會因為「跟上一份一樣」而跳過）。"""
    db.execute("UPDATE disk SET notes=COALESCE(notes,'')||'.' WHERE disk_id=?", (did,))
    db.execute("INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status,"
               "finished_at) VALUES(?, '', 'walk', ?, 'done', ?)",
               (did, db.now_iso(), db.now_iso()))


# ═══════════════════════════════════════════════ A：開掃身分不符
ck.section("A) 開掃那一刻身分不符：什麼都不該動")
DA = os.path.join(SB, "_a11_a")
shutil.rmtree(DA, ignore_errors=True)
put(DA, "a.txt", os.urandom(5000))
put(DA, "b.jpg", b"\xff\xd8\xff" + os.urandom(5000))
did_a = register(DA, "身分A", "AUD-A")
scanner.scan(did_a, DA)
before = disks.get_disk(did_a)
ck("準備：這顆碟先掃完", before["scan_state"] == "done", before["scan_state"])
db.execute("UPDATE file SET probe_state='partial' WHERE disk_id=? AND name='b.jpg'",
           (did_a,))
db.execute("UPDATE disk SET volume_guid='G_EXPECT' WHERE disk_id=?", (did_a,))
n_runs = db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=?", (did_a,), 0)
_real_snap = identity.snapshot
identity.snapshot = lambda mount, full=False: identity.Fingerprint(
    volume_guid="G_ACTUAL", volume_serial="AUD-A", capacity_bytes=10 ** 12, dev_id=1)
raised = []
try:
    for fn, kw in ((scanner.walk_disk, {}), (scanner.probe_disk, {"retry_partial": True})):
        try:
            fn(did_a, DA, **kw)
            raised.append(None)
        except identity.DiskIdentityChanged:
            raised.append("changed")
finally:
    identity.snapshot = _real_snap
after = disks.get_disk(did_a)
ck("走訪與探測都在開始前就擋下來", raised == ["changed", "changed"], str(raised))
ck("★ 沒有留下 running 的場次（以前要等下次開程式才收拾）",
   db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=? AND status='running'",
             (did_a,), 0) == 0)
ck("★ 也沒有多出一筆假的場次（報表與格式化檢查看的是「最近一次走訪」）",
   db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=?", (did_a,), 0) == n_runs)
ck("★ 碟的狀態沒被動（插的不是這顆碟，這顆碟的編目沒有任何改變）",
   after["scan_state"] == before["scan_state"]
   and after["walk_status"] == before["walk_status"],
   f"{before['scan_state']}/{before['walk_status']} → "
   f"{after['scan_state']}/{after['walk_status']}")
ck("★ 探測開始前翻成 pending 的 partial 已經翻回去",
   db.scalar("SELECT probe_state FROM file WHERE disk_id=? AND name='b.jpg'",
             (did_a,)) == "partial")
db.execute("UPDATE disk SET volume_guid='' WHERE disk_id=?", (did_a,))

# 身分確認不過（卷序號這一刻讀不到）之前，不可以先把「這一刻插著的碟」的 GUID 補進登記
identity.snapshot = lambda mount, full=False: identity.Fingerprint(
    volume_guid="G_WHO_KNOWS", volume_serial="", capacity_bytes=10 ** 12, dev_id=1)
_real_can = identity.patrol_can_read
identity.patrol_can_read = lambda f: True
try:
    try:
        scanner.walk_disk(did_a, DA)
        unk = False
    except identity.DiskIdentityUnknown:
        unk = True
finally:
    identity.snapshot = _real_snap
    identity.patrol_can_read = _real_can
ck("卷序號讀不到 → 開始前就停（identity_unknown）", unk)
ck("★ 而且沒有先把那一刻讀到的 GUID 補進登記表",
   (disks.get_disk(did_a)["volume_guid"] or "") == "",
   str(disks.get_disk(did_a)["volume_guid"]))

# ═══════════════════════════════════════════════ B：第二份綁定
ck.section("B) 第二份備份綁定到你選的位置：對不上就不放、也不搬")
M1 = os.path.join(SB, "_a11_ext1")                     # 你選的那顆
M2 = os.path.join(SB, "_a11_ext2")                     # 之後佔了同一個代號的別顆碟
for m in (M1, M2):
    shutil.rmtree(m, ignore_errors=True)
F1 = os.path.join(M1, app.SECOND_COPY_FOLDER)
os.makedirs(F1)
sid = db.bind_second_copy(F1)
ck("綁定：資料夾裡寫了識別檔", os.path.exists(os.path.join(F1, db.SECOND_COPY_MARKER))
   and len(sid) == 32, sid)
ck("  再綁一次沿用同一個識別碼（不覆寫）", db.bind_second_copy(F1) == sid)
set_second(F1, sid)
touch_catalog(did_a)
ok1, msg1, made1 = db.backup_catalog(reason="bound")
ck("對得上 → 第二份放進去", ok1 and len(made1) == 2 and made1[1].startswith(F1),
   msg1[-60:])

# 外接碟拔掉，同一個代號換成另一顆碟，而那顆碟上剛好也有同名資料夾
os.replace(M1, M1 + "_unplugged")                     # 測試自己的沙盒
os.makedirs(F1)
open(os.path.join(F1, "別顆碟自己的東西.txt"), "w").write("B")
touch_catalog(did_a)
ok2, msg2, made2 = db.backup_catalog(reason="swapped")
ck("★ 同一個路徑換成別顆碟 → 第二份不放（以前照樣寫進去）",
   ok2 and len(made2) == 1 and not any(n.startswith("catalog_") for n in os.listdir(F1)),
   msg2[-70:])
ck("  訊息說得出「不是你選的那個位置」", "不是你選的" in msg2, msg2[-70:])

# 整理舊備份：那個位置對不上，就不可以拿那裡的檔案當「已經搬過去」
old = [b for b in db.list_backups() if not b["keep"]][-1]
shutil.copy2(old["path"], os.path.join(F1, old["name"]))       # 一模一樣的副本
moved = db.prune_backups(keep_recent=1)
ck("★ 位置對不上 → 一份都不搬（就算那裡剛好有一模一樣的檔案）",
   moved == 0 and os.path.exists(old["path"]), str(moved))
_s1 = config.load_settings(reload=True)
_s1["backup"]["keep_recent"] = 1            # 讓 old 落在保留規則以外
config.save_settings(_s1)
touch_catalog(did_a)
db.backup_catalog(reason="swapped2")        # 備份完順手整理那一步也一樣
ck("★ 備份完順手整理舊備份時也一樣不搬", os.path.exists(old["path"]))
_s1["backup"]["keep_recent"] = 6
config.save_settings(_s1)
shutil.rmtree(M1)
os.replace(M1 + "_unplugged", M1)                     # 你的碟接回來了
shutil.copy2(old["path"], os.path.join(F1, old["name"]))
moved2 = db.prune_backups(keep_recent=1)
ck("  你選的那顆接回來 → 照常整理（有一模一樣副本的才從本機移開）",
   moved2 >= 1 and not os.path.exists(old["path"])
   and os.path.exists(os.path.join(F1, old["name"])), str(moved2))

# 舊版設定：只有路徑、沒有識別碼
set_second(F1, "")
touch_catalog(did_a)
ok3, msg3, made3 = db.backup_catalog(reason="unbound")
ck("★ 舊版設定（沒有識別碼）→ 不放第二份，請你重選一次",
   ok3 and len(made3) == 1 and "重選" in msg3, msg3[-70:])
ck("  而且不整理（不把本機的副本移開）", db.second_copy_target()[1] == "unbound")
set_second(F1, sid)

# ═══════════════════════════════════════════════ C：補做第二份
ck.section("C) 第二份那次沒放成：接回來之後，下一次要補上")
M3 = os.path.join(SB, "_a11_ext3")
shutil.rmtree(M3, ignore_errors=True)
F3 = os.path.join(M3, app.SECOND_COPY_FOLDER)
os.makedirs(F3)
sid3 = db.bind_second_copy(F3)
set_second(F3, sid3)
os.replace(M3, M3 + "_away")                          # 外接碟沒接上
touch_catalog(did_a)
ok4, msg4, made4 = db.backup_catalog(reason="away", skip_if_unchanged=True)
ck("準備：外接碟不在 → 只有本機一份", ok4 and len(made4) == 1 and "找不到" in msg4,
   msg4[-60:])
last_name = os.path.basename(made4[0]) if made4 else ""
os.replace(M3 + "_away", M3)                          # 接回來了
ok5, msg5, made5 = db.backup_catalog(reason="back", skip_if_unchanged=True)
ck("★ 編目沒變（跳過新備份），但上一份的第二份補上了",
   ok5 and os.path.exists(os.path.join(F3, last_name)), msg5[-70:])
ck("  補上的那份打得開、而且跟本機那份一模一樣",
   db.verify_backup(os.path.join(F3, last_name))[0]
   and db._same_bytes(made4[0], os.path.join(F3, last_name)))
ok6, msg6, made6 = db.backup_catalog(reason="again", skip_if_unchanged=True)
ck("  已經補過了 → 不會重複放", made6 == [], msg6[-50:])

# ═══════════════════════════════════════════════ D：另一顆實體碟
ck.section("D) 第二份一定要在另一顆實體碟上")
here_dev = os.stat(str(config.DATA_DIR)).st_dev
cands = [p for p in ("/dev/shm", "/proc", "/sys", "/run") if os.path.isdir(p)
         and os.stat(p).st_dev != here_dev]
if len(cands) >= 2:
    other_a, other_b = cands[0], cands[1]
    vols = [volumes.Volume(mount="/", label="系統", extra={"disk_number": 0}),
            volumes.Volume(mount=other_a, label="同一顆硬碟的另一個分割區",
                           extra={"disk_number": 0}),
            volumes.Volume(mount=other_b, label="真的另一顆碟", extra={"disk_number": 1})]
    ck("★ 同一個磁碟區 → 不行", bool(app._second_copy_problem(str(config.DATA_DIR), vols)))
    ck("★ 同一顆實體硬碟的另一個分割區（C: 與 D:）→ 不行",
       "同一顆實體硬碟" in app._second_copy_problem(other_a, vols),
       app._second_copy_problem(other_a, vols))
    ck("  另一顆實體碟 → 可以", app._second_copy_problem(other_b, vols) == "",
       app._second_copy_problem(other_b, vols))
    _real_lv = app.list_volumes
    app.list_volumes = lambda: vols
    try:
        listed = [v.mount for v, _n in app._second_copy_candidates()]
    finally:
        app.list_volumes = _real_lv
    ck("★ 選碟清單只列另一顆實體碟", listed == [other_b], str(listed))
else:
    ck("（這個環境找不到兩個不同的檔案系統可以模擬，略過）", True)
ck("★ 自己打的路徑在本機備份那一顆上 → 一樣不行（以前可以打 C:\\ 繞過）",
   bool(app._second_copy_problem(str(config.BACKUP_DIR), [])))
# 走一遍真的選單：選「自己輸入資料夾路徑」、打本機備份那一顆上的資料夾
import builtins  # noqa: E402
_typed = os.path.join(str(config.DATA_DIR), "我打的第二份")
os.makedirs(_typed, exist_ok=True)
_before_cfg = dict(config.load_settings(reload=True)["backup"])
_ans = ["1", _typed, ""]                     # 1) 自己輸入 → 路徑 → 按 Enter 繼續
_real_input, _real_lv2 = builtins.input, app.list_volumes
builtins.input = lambda prompt="": _ans.pop(0) if _ans else ""
app.list_volumes = lambda: []                # 沒有其他碟：清單只剩「自己輸入」與「只放本機」
try:
    app._choose_second_copy(test_backup=False)
finally:
    builtins.input, app.list_volumes = _real_input, _real_lv2
_after_cfg = config.load_settings(reload=True)["backup"]
ck("★ 選單裡自己打的路徑在同一顆碟上 → 拒絕，設定沒被改",
   _after_cfg.get("second_copy_dir") == _before_cfg.get("second_copy_dir")
   and not os.path.exists(os.path.join(_typed, db.SECOND_COPY_MARKER)),
   str(_after_cfg.get("second_copy_dir")))

# ═══════════════════════════════════════════════ E：keep_aside 全有或全無
ck.section("E) 把編目移到一旁：一組三個檔案要嘛全移、要嘛全不動")
db.close()
wal = str(config.DB_PATH) + "-wal"
if not os.path.exists(wal):
    with open(wal, "wb") as f:
        f.write(b"last minutes of writes")
_real_replace = os.replace
_calls = []


def _fail_second(a, b):
    _calls.append(a)
    if len(_calls) == 2:
        raise OSError("模擬：-wal 被防毒鎖住")
    return _real_replace(a, b)


os.replace = _fail_second
err = None
try:
    db.keep_aside("e11")
except OSError as e:
    err = str(e)
finally:
    os.replace = _real_replace
ck("移到一半失敗 → 錯誤有往外丟", err is not None, str(err))
ck("★ catalog.db 還在原位（以前已經被移走、-wal 留在原處，一組拆成兩半）",
   os.path.exists(str(config.DB_PATH)) and os.path.exists(wal))
ck("  備份資料夾裡沒有留下半組", not any("e11" in n for n in os.listdir(config.BACKUP_DIR)),
   str([n for n in os.listdir(config.BACKUP_DIR) if "e11" in n]))
db._conn = None
db.init_db()

# ═══════════════════════════════════════════════ F：同大小同時間換內容
ck.section("F) 大小與修改時間都沒變、內容卻換了：舊的搬走，不是蓋掉")
DF = os.path.join(SB, "_a11_f")
shutil.rmtree(DF, ignore_errors=True)
put(DF, "照片/a.jpg", b"OLD!" * 4000)
put(DF, "照片/b.jpg", b"SAME" * 4000)
did_f = register(DF, "換內容", "AUD-F")
scanner.scan(did_f, DF)
fid_a = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='a.jpg'", (did_f,))
old_q = db.scalar("SELECT quick_hash FROM file WHERE file_id=?", (fid_a,))
old_f = db.scalar("SELECT full_hash FROM file WHERE file_id=?", (fid_a,))
p_a = os.path.join(DF, "照片", "a.jpg")
st = os.stat(p_a)
with open(p_a, "wb") as f:
    f.write(b"NEW!" * 4000)                    # 一樣大
os.utime(p_a, ns=(st.st_atime_ns, st.st_mtime_ns))   # 修改時間也一樣
scanner.walk_disk(did_f, DF)
ck("準備：走訪看不出來（它只看大小與時間——這是已知限制）",
   db.scalar("SELECT quick_hash FROM file WHERE file_id=?", (fid_a,)) == old_q)
n_ver0 = db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_a,), 0)
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_f,))  # 重設探測狀態
res_f = scanner.probe_disk(did_f, DF)
new_q = db.scalar("SELECT quick_hash FROM file WHERE file_id=?", (fid_a,))
ck("重探算出新的雜湊", new_q and new_q != old_q)
v = db.q1("SELECT * FROM file_version WHERE file_id=? ORDER BY version_id DESC LIMIT 1",
          (fid_a,))
ck("★ 舊的雜湊搬進 file_version（以前直接被新的蓋掉，哪裡都沒留）",
   v is not None and v["quick_hash"] == old_q and v["full_hash"] == old_f
   and db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_a,), 0)
   == n_ver0 + 1)
ck("  搬過去那筆記成當時完整探測的狀態（不是「待探測」）",
   v is not None and v["probe_state"] == "done", str(v and v["probe_state"]))
ck("★ 探測結果說得出有幾個「內容偷換」", res_f.get("silent_changes") == 1,
   str(res_f.get("silent_changes")))
ck("  沒換的那個不算", db.scalar(
    "SELECT COUNT(*) FROM file_version v JOIN file f ON f.file_id=v.file_id"
    " WHERE f.disk_id=? AND f.name='b.jpg'", (did_f,), 0) == 0)
disputes.rebuild()
rep = [g for g in db.q("SELECT * FROM dispute WHERE kind=? AND status <> 'gone'",
                       (disputes.REPLACED,))
       if db.scalar("SELECT COUNT(*) FROM dispute_member WHERE dispute_id=? AND file_id=?",
                    (g["dispute_id"], fid_a), 0)]
ck("★ 舊內容在任何碟上都找不到 → 爭議區「同一個檔名被換成另一個」列出來", len(rep) == 1,
   str(len(rep)))
n_ver1 = db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_a,), 0)
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_f,))
scanner.probe_disk(did_f, DF)
ck("  內容沒再變 → 重探不會多搬一筆",
   db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_a,), 0) == n_ver1)
# 換雜湊配方（設定改了）不是內容變了：不可以搬
db.execute("UPDATE file SET quick_hash='deadbeef', hash_algo='blake2b/c9/f9/v2'"
           " WHERE file_id=?", (fid_a,))
ck("  配方不同的雜湊互換不算「內容變了」", db.scalar(
    "SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_a,), 0) == n_ver1)
tabs = {r[0] for r in db.q("SELECT name FROM sqlite_master WHERE type='trigger'")}
ck("兩個觸發器都在", {"trg_file_content_changed", "trg_file_hash_changed"} <= tabs,
   str(tabs))
# v0.9.1 建的編目也是 v9，但沒有第二個觸發器。schema 沒升版就不會跑 migration，
# 所以只能靠 init_db 每次開都 CREATE TRIGGER IF NOT EXISTS——這條升級路徑要測。
db.execute("DROP TRIGGER trg_file_hash_changed")          # 模擬 v0.9.1 建的編目
db.close()
db.init_db()                                             # 用新版第一次打開
tabs = {r[0] for r in db.q("SELECT name FROM sqlite_master WHERE type='trigger'")}
ck("★ v0.9.1 的編目用新版打開：第二個觸發器自動補上（不用升 schema）",
   "trg_file_hash_changed" in tabs, str(tabs))
fid_b = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='b.jpg'", (did_f,))
nb = db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_b,), 0)
db.execute("UPDATE file SET quick_hash='0123abcd' WHERE file_id=?", (fid_b,))
ck("  補上的觸發器真的會動（舊雜湊搬進 file_version）", db.scalar(
    "SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_b,), 0) == nb + 1)

# ═══════════════════════════════════════════════ G：比對不可以用快取
ck.section("G) 移開本機備份之前的比對：每次都真的讀")
L = os.path.join(SB, "_a11_g_local")
X = os.path.join(SB, "_a11_g_ext")
for d in (L, X):
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
src_bk = db.list_backups()[0]["path"]
name_g = "catalog_20250101_000001_g.db"
shutil.copy2(src_bk, os.path.join(L, name_g))
shutil.copy2(src_bk, os.path.join(X, name_g))
pa, pb = os.path.join(L, name_g), os.path.join(X, name_g)
ck("準備：兩份一模一樣", filecmp.cmp(pa, pb, shallow=False))
stx = os.stat(pb)
# 外接碟那份壞了一個字（位元衰減）：大小、時間都不變，而且壞在資料裡、不在結構上
# ——SQLite 自己的 quick_check 看不出來，只有逐位元組比對抓得到
with open(pb, "rb") as f:
    _blob = f.read()
_mark = "身分A".encode("utf-8")
_at = _blob.find(_mark)
with open(pb, "r+b") as f:
    f.seek(_at + len(_mark) - 1)
    f.write(b"B")
os.utime(pb, ns=(stx.st_atime_ns, stx.st_mtime_ns))
ck("準備：壞的地方 SQLite 自己檢查不出來（內容壞了、結構沒壞）",
   _at >= 0 and db.verify_backup(pb)[0], str(_at))
ck("（示範：filecmp 會拿上一次的結果回答「一樣」）", filecmp.cmp(pa, pb, shallow=False))
ck("★ 自己逐塊比 → 不一樣", db._same_bytes(pa, pb) is False)
row = next(b for b in db.list_backups(L) if b["name"] == name_g)
ck("★ 所以不會被當成「外接碟上已經有一模一樣的一份」",
   db._external_copy_ok(row, X) is False)

# ═══════════════════════════════════════════════ H：測試假碟
ck.section("H) 測試假碟：沒裝外部工具也建得完整；半套的會重建")
FXT = os.path.join(_bootstrap.FIX, "a11_notools")
env = dict(os.environ)
env["PATH"] = os.path.join(SB, "_a11_empty_path")      # 找不到 ffmpeg／exiftool／7z
os.makedirs(env["PATH"], exist_ok=True)
r = subprocess.run([sys.executable, os.path.join(_bootstrap.TESTS, "make_fixture.py"), FXT],
                   capture_output=True, text=True, env=env, timeout=300)
ck("★ 沒有 ffmpeg／exiftool／7-Zip 也建得完（以前建到「影片」就崩了）",
   r.returncode == 0 and os.path.isdir(os.path.join(FXT, "文件"))
   and os.path.isdir(os.path.join(FXT, "照片")), (r.stdout + r.stderr)[-150:])
ck("  建完才有「完成」記號", _bootstrap._fixture_ok(FXT))
os.remove(_bootstrap.fixture_marker(FXT))               # 模擬：上一次建到一半就崩了
shutil.rmtree(os.path.join(FXT, "文件"))
ck("準備：半套的假碟（資料夾在、不是空的，但沒有「完成」記號）",
   os.path.isdir(FXT) and os.listdir(FXT) and not _bootstrap._fixture_ok(FXT))
_bootstrap.ensure_fixture(FXT)
ck("★ ensure_fixture 不把半套的當成可以用，會重建",
   os.path.isdir(os.path.join(FXT, "文件")) and _bootstrap._fixture_ok(FXT))
ck("  「完成」記號放在假碟旁邊，不會被當成假碟上的檔案",
   not os.path.exists(os.path.join(FXT, ".complete"))
   and os.path.exists(FXT + ".complete"))

# ═══════════════════════════════════════════════ I：fsync
ck.section("I) 備份寫完要 fsync")
_real_fsync = os.fsync
_synced = []
os.fsync = lambda fd: (_synced.append(fd), _real_fsync(fd))[1]
try:
    touch_catalog(did_a)
    ok9, msg9, made9 = db.backup_catalog(reason="fsync")
finally:
    os.fsync = _real_fsync
ck("★ 本機那份與第二份都 fsync 過", ok9 and len(made9) == 2 and len(_synced) >= 2,
   f"{len(_synced)} 次 / {msg9[-40:]}")

ck.finish()
