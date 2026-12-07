"""v0.9.3：第 12 輪審查（v0.9.2_CONTINUED 報告）逐條驗證。

每一段都是「修之前會發生的事」，拆掉對應的修正就會失敗：
  A 第二份複製到一半失敗：正式檔名不可以出現（以前留下幾個位元組的同名殘檔，
    之後每次都「同名不覆蓋」、永遠補不回來）；同名但內容不同的不動它、要說出來；
    一模一樣的就是它；暫存檔不會被當成備份
  B fsync 失敗不可以算成功：本機那份、第二份、還原都一樣
  C 第二份一定要「確認過」是另一顆實體碟：讀不到磁碟資訊（vols=[]、沒有實體碟編號）
    不可以當成「可以」；換電腦從外接碟還原後，不可以把同一顆碟上的資料夾綁成第二份
  D 沒有待探測也要先確認插著的是這顆碟（以前直接回報「探測完成」）
  E 碟出事之後，收尾複驗不可以再讀掛載點、改這顆碟的列（以前會拿換上來那顆碟的
    同名檔案，把這顆碟的列標成 changed、清掉上一次完整探測的雜湊）；
    收尾複驗 stat 完要再驗一次身分
  F 重探時檔案剛好在變、這一列被作廢：上一次完整探測的雜湊要先搬進舊版本紀錄
"""
from __future__ import annotations

import builtins
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("audit12")
from diskorg import app, db, disks, identity, scanner, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke17：第 12 輪審查（v0.9.3）")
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
    db.execute("UPDATE disk SET notes=COALESCE(notes,'')||'.' WHERE disk_id=?", (did,))


def temps_in(folder):
    try:
        return sorted(n for n in os.listdir(folder) if db._TMP_MARK in n)
    except OSError:
        return []


def official_in(folder):
    return sorted(b["name"] for b in db.list_backups(folder))


def read(p):
    with open(p, "rb") as f:
        return f.read()


D0 = os.path.join(SB, "_a12_d0")
shutil.rmtree(D0, ignore_errors=True)
put(D0, "a.txt", os.urandom(3000))
did0 = register(D0, "十二", "AUD12-0")
scanner.scan(did0, D0)
ok0, msg0, made0 = db.backup_catalog(reason="base", second_copy_dir="")
SRC = made0[0]
ck("準備：有一份本機備份", ok0 and os.path.isfile(SRC), msg0[:60])

# ═══════════════════════════════════════════════ A：第二份複製到一半失敗
ck.section("A) 第二份複製到一半失敗：正式檔名不可以出現在沒驗過的狀態")
EXT = os.path.join(SB, "_a12_ext")
shutil.rmtree(EXT, ignore_errors=True)
os.makedirs(EXT)
DST = os.path.join(EXT, os.path.basename(SRC))
import shutil as _sh  # noqa: E402
_real_copyfile = _sh.copyfile            # copy2 也是透過它複製內容


def half_copy(a, b, *args, **kw):
    """外接碟在複製途中掉線：寫了 4 個位元組就失敗。"""
    with open(a, "rb") as fa, open(b, "wb") as fb:
        fb.write(fa.read(4))
    raise OSError("裝置已移除（模擬拔碟）")


_sh.copyfile = half_copy
try:
    r1 = db._copy_verified(SRC, DST)
finally:
    _sh.copyfile = _real_copyfile
ck("複製到一半失敗 → 回報失敗", r1[0] is False, str(r1))
ck("★ 正式檔名沒有出現（以前留下 4 個位元組的同名殘檔）", not os.path.exists(DST))
ck("  放到一半的暫存檔也收掉了", temps_in(EXT) == [], str(temps_in(EXT)))
r2 = db._copy_verified(SRC, DST)
ck("★ 外接碟接回來再試一次 → 放得進去（以前永遠「同名不覆蓋」）", r2[0] is True, str(r2))
ck("  放進去的那份跟本機一模一樣、打得開",
   db._same_bytes(SRC, DST) and db.verify_backup(DST)[0])
r3 = db._copy_verified(SRC, DST)
ck("★ 那裡已經有一模一樣的一份 → 就是它（成功，不重複放）",
   r3[0] is True and temps_in(EXT) == [], str(r3))

# 來源是唯讀的（燒成光碟的備份、自己設成唯讀的檔案）：複製過去的暫存檔不可以也是唯讀——
# Windows 要有寫入權限才能 fsync，唯讀的話第二份永遠放不上去
EXT_RO = os.path.join(SB, "_a12_ext_ro")
shutil.rmtree(EXT_RO, ignore_errors=True)
os.makedirs(EXT_RO)
SRC_RO = os.path.join(SB, "_a12_ro_src.db")
shutil.copyfile(SRC, SRC_RO)
os.chmod(SRC_RO, 0o444)
r_ro = db._copy_verified(SRC_RO, os.path.join(EXT_RO, "catalog_20250101_000009_ro.db"))
_ro_dst = os.path.join(EXT_RO, "catalog_20250101_000009_ro.db")
ck("★ 唯讀的來源也放得進去，而且放過去的那份不是唯讀（不帶唯讀屬性）",
   r_ro[0] is True and os.path.isfile(_ro_dst) and bool(os.stat(_ro_dst).st_mode & 0o200),
   str(r_ro) + oct(os.stat(_ro_dst).st_mode if os.path.exists(_ro_dst) else 0))
ck("  修改時間照舊帶過去（在外接碟上看得出是什麼時候的備份）",
   abs(os.stat(_ro_dst).st_mtime - os.stat(SRC_RO).st_mtime) < 2
   if os.path.exists(_ro_dst) else False)

# 舊版留下的殘檔：正式檔名、只有前幾個位元組
EXT_OLD = os.path.join(SB, "_a12_ext_old")
shutil.rmtree(EXT_OLD, ignore_errors=True)
os.makedirs(EXT_OLD)
LEFT = os.path.join(EXT_OLD, os.path.basename(SRC))
with open(LEFT, "wb") as f:
    f.write(read(SRC)[:4])
left_bytes = read(LEFT)
r4 = db._copy_verified(SRC, LEFT)
ck("★ 同名、內容不一樣（舊版的殘檔）→ 回報失敗、說得出原因",
   r4[0] is False and "內容不一樣" in r4[1], str(r4))
ck("  那個檔案一個位元組都沒被動（外接碟上的東西程式不改、不覆蓋）",
   read(LEFT) == left_bytes)
# 補做第二份那條路：看到殘檔要說出來（以前安靜地當成「已經有了」）
sid_old = db.bind_second_copy(EXT_OLD)
set_second(EXT_OLD, sid_old)
db.set_meta("backup_mark", db._catalog_mark())
db.set_meta("backup_mark_file", os.path.basename(SRC))
okc, msgc, madec = db.backup_catalog(reason="scan", skip_if_unchanged=True)
ck("★ 補做第二份時看到同名殘檔 → 說出來（以前什麼都不說，第二份就一直缺著）",
   okc and madec == [] and "內容不一樣" in msgc, msgc[-90:])
ck("  殘檔還是沒被動", read(LEFT) == left_bytes)
ck("  本機那份還在（外接碟上沒有一模一樣的一份，不會被當成已經搬過去）",
   os.path.isfile(SRC))
# 暫存檔不會被當成備份
_fake_tmp = os.path.join(EXT, os.path.basename(SRC) + db._TMP_MARK + "0123abcd")
with open(_fake_tmp, "wb") as f:
    f.write(read(SRC))
ck("★ 暫存檔（.寫入中_…）不會出現在備份清單／還原清單裡",
   os.path.basename(_fake_tmp) not in [b["name"] for b in db.list_backups(EXT)])
db._discard_tmp(DST)
ck("★ 丟暫存檔的函式只認暫存檔的名字（正式檔名交給它也不動）", os.path.isfile(DST))
db._discard_tmp(_fake_tmp)
ck("  是暫存檔的才丟", not os.path.exists(_fake_tmp))
# 改成正式檔名的那一步：目的地已經有東西就不動它
_t_src = put(EXT, "改名測試.db" + db._TMP_MARK + "89abcdef", b"NEW")
_t_dst = put(EXT, "改名測試.db", b"OLD")
try:
    db._rename_no_clobber(_t_src, _t_dst)
    _clobbered = True
except FileExistsError:
    _clobbered = False
ck("★ 改成正式檔名時，目的地已經有檔案 → 不覆蓋、原本的一個位元組都沒變",
   not _clobbered and read(_t_dst) == b"OLD" and os.path.exists(_t_src))
db._discard_tmp(_t_src)

# 識別檔也一樣：寫到一半被拔掉，正式檔名不可以留著一個讀不懂的
MK = os.path.join(SB, "_a12_marker")
shutil.rmtree(MK, ignore_errors=True)
os.makedirs(MK)
import json as _json  # noqa: E402
_real_dump = _json.dump


def dump_then_fail(obj, f, *a, **kw):
    f.write('{"diskorg_second')                 # 寫到一半
    raise OSError("裝置已移除（模擬拔碟）")


_json.dump = dump_then_fail
try:
    try:
        db.bind_second_copy(MK)
        mk_raised = False
    except OSError:
        mk_raised = True
finally:
    _json.dump = _real_dump
ck("識別檔寫到一半失敗 → 回報失敗", mk_raised)
ck("★ 正式的識別檔沒有以「讀不懂」的樣子留下來（以前會擋住之後每一次）",
   not os.path.exists(os.path.join(MK, db.SECOND_COPY_MARKER)) and temps_in(MK) == [],
   str(os.listdir(MK)))
_mid = db.bind_second_copy(MK)
ck("  接回來再選一次 → 綁得上", bool(_mid) and db.read_second_copy_id(MK) == _mid)
MK2 = os.path.join(SB, "_a12_marker2")
shutil.rmtree(MK2, ignore_errors=True)
os.makedirs(MK2)
_broken = put(MK2, db.SECOND_COPY_MARKER, b'{"diskorg_sec')
try:
    db.bind_second_copy(MK2)
    mk2_msg = ""
except OSError as e:
    mk2_msg = str(e)
ck("★ 那裡已經有一個讀不懂的識別檔 → 不覆蓋它、說得出怎麼辦",
   "讀不懂" in mk2_msg and read(_broken) == b'{"diskorg_sec', mk2_msg[:60])

# 本機這份也一樣：驗不過、或改名失敗，正式檔名都不可以出現
set_second("", "")
before_off = official_in(config.BACKUP_DIR)
_real_verify = db.verify_backup
db.verify_backup = lambda path, expect_version=None: (False, "模擬：驗不過")
try:
    touch_catalog(did0)
    okv, msgv, madev = db.backup_catalog(reason="bad")
finally:
    db.verify_backup = _real_verify
ck("本機這份驗不過 → 回報失敗", okv is False, msgv[:60])
ck("★ 驗不過的那份沒有用正式檔名留下來（以前是先寫成正式檔名、驗不過才刪）",
   official_in(config.BACKUP_DIR) == before_off and temps_in(config.BACKUP_DIR) == [],
   str(sorted(set(official_in(config.BACKUP_DIR)) - set(before_off)))
   + str(temps_in(config.BACKUP_DIR)))
_real_ren = db._rename_no_clobber


def ren_fail(a, b):
    raise OSError("模擬：改名時碟滿了")


db._rename_no_clobber = ren_fail
try:
    touch_catalog(did0)
    okr, msgr, mader = db.backup_catalog(reason="ren")
finally:
    db._rename_no_clobber = _real_ren
ck("  改不成正式檔名 → 回報失敗、不留暫存檔",
   okr is False and official_in(config.BACKUP_DIR) == before_off
   and temps_in(config.BACKUP_DIR) == [], msgr[:60])

# ═══════════════════════════════════════════════ B：fsync 失敗
ck.section("B) fsync 失敗不可以算成功")
_real_fsync = os.fsync


def fsync_fails(fd):
    raise OSError(5, "模擬：裝置拒絕 flush")


os.fsync = fsync_fails
try:
    try:
        db._fsync_file(SRC)
        raised = False
    except OSError:
        raised = True
finally:
    os.fsync = _real_fsync
ck("★ _fsync_file 失敗會丟出來（以前吞掉，照樣回報成功）", raised)

mark_before = db.get_meta("backup_mark", "")
before_off = official_in(config.BACKUP_DIR)
os.fsync = fsync_fails
try:
    touch_catalog(did0)
    okf, msgf, madef = db.backup_catalog(reason="nofsync")
finally:
    os.fsync = _real_fsync
ck("★ 本機那份確認不了寫到碟上 → 這份不算數", okf is False and madef == [], msgf[:70])
ck("  沒有留下正式檔名的檔案、也沒有暫存檔",
   official_in(config.BACKUP_DIR) == before_off and temps_in(config.BACKUP_DIR) == [])
ck("  「編目跟上一份一樣」的記號沒有更新（下次會再做，不會跳過）",
   db.get_meta("backup_mark", "") == mark_before)

# 只有外接碟那邊 fsync 失敗
EXTF = os.path.join(SB, "_a12_extf")
shutil.rmtree(EXTF, ignore_errors=True)
os.makedirs(EXTF)
set_second(EXTF, db.bind_second_copy(EXTF))
_ext_real = os.path.normcase(os.path.realpath(EXTF))
_real_ff = db._fsync_file


def fsync_fails_on_ext(path):
    if os.path.normcase(os.path.realpath(str(path))).startswith(_ext_real):
        raise OSError(5, "模擬：外接碟拒絕 flush")
    return _real_ff(path)


s = config.load_settings(reload=True)
s["backup"]["keep_recent"] = 1
config.save_settings(s)
db._fsync_file = fsync_fails_on_ext
try:
    touch_catalog(did0)
    oke, msge, madee = db.backup_catalog(reason="extfsync")
finally:
    db._fsync_file = _real_ff
ck("本機那份照常", oke and len(madee) == 1, msge[:60])
FIRST = madee[0] if madee else ""
ck("★ 外接碟那份確認不了寫到碟上 → 第二份不算數（以前照樣說「第二份已放到」）",
   "第二份已放到" not in msge and "第二份沒放成" in msge, msge[:120])
ck("  外接碟上沒有留下正式檔名的檔案、也沒有暫存檔",
   official_in(EXTF) == [] and temps_in(EXTF) == [],
   str(official_in(EXTF)) + str(temps_in(EXTF)))
# 下一份照常放進去，順手整理舊備份：上一份（外接碟上沒有確實寫進去的）不可以被移開
import time as _time  # noqa: E402
_time.sleep(1.1)                                 # 備份檔名到秒，讓下一份確實比較新
touch_catalog(did0)
ok2b, msg2b, made2b = db.backup_catalog(reason="after")
ck("準備：下一份的第二份照常放進去", ok2b and len(made2b) == 2, msg2b[:80])
ck("★ 上一份（第二份沒確實寫進去）還留在本機，沒有被當成「已經搬過去」",
   bool(FIRST) and os.path.isfile(FIRST), os.path.basename(FIRST))
s = config.load_settings(reload=True)
s["backup"]["keep_recent"] = 6
config.save_settings(s)
set_second("", "")

# 還原：換上去之前一定要確認寫到碟上
db_bytes = read(str(config.DB_PATH))
os.fsync = fsync_fails
try:
    okz, msgz = db.restore_backup(SRC)
finally:
    os.fsync = _real_fsync
    db.init_db()
ck("★ 還原時確認不了暫存複本寫到碟上 → 不換上去", okz is False, msgz[:70])
ck("  現在的編目沒有被動",
   os.path.isfile(str(config.DB_PATH))
   and not os.path.exists(str(config.DB_PATH) + ".restoring"))
# 從唯讀的備份還原：換上去的編目一定要寫得進去
okro, msgro = db.restore_backup(SRC_RO)
db.init_db()
ck("★ 從唯讀的備份還原 → 成功，換上去的編目不是唯讀（以前會帶著唯讀屬性換上去）",
   okro and bool(os.stat(str(config.DB_PATH)).st_mode & 0o200), msgro[:60])

# ═══════════════════════════════════════════════ C：確認不了就不行
ck.section("C) 第二份一定要「確認過」是另一顆實體碟")
here_dev = os.stat(str(config.DATA_DIR)).st_dev
cands = [p for p in ("/dev/shm", "/proc", "/sys", "/run") if os.path.isdir(p)
         and os.stat(p).st_dev != here_dev]
if cands:
    other = cands[0]
    p_empty = app._second_copy_problem(other, [])
    ck("★ 讀不到任何磁碟資訊（vols=[]）→ 不行（以前當成可以）",
       bool(p_empty) and app._UNSURE_MARK in p_empty, repr(p_empty))
    v_sys = volumes.Volume(mount="/", label="系統", drive_type="fixed")
    v_oth = volumes.Volume(mount=other, label="外接", drive_type="removable")
    p_nodn = app._second_copy_problem(other, [v_sys, v_oth])
    ck("★ 讀得到碟、讀不到實體硬碟編號（PowerShell 沒回應）→ 不行",
       bool(p_nodn) and app._UNSURE_MARK in p_nodn, repr(p_nodn))
    v_sys.extra["disk_number"] = 0
    v_oth.extra["disk_number"] = 1
    ck("  兩邊的實體硬碟編號都讀得到、而且不同 → 可以",
       app._second_copy_problem(other, [v_sys, v_oth]) == "")
    v_oth.extra["disk_number"] = 0
    ck("  編號相同（同一顆硬碟的另一個分割區）→ 不行",
       "同一顆實體硬碟" in app._second_copy_problem(other, [v_sys, v_oth]))
    v_net = volumes.Volume(mount=other, label="NAS", drive_type="network")
    ck("  對應的網路磁碟機（另一台機器上）→ 可以",
       app._second_copy_problem(other, [v_sys, v_net]) == "")
    v_ram = volumes.Volume(mount=other, label="RAM", drive_type="ramdisk",
                           extra={"disk_number": 7})
    ck("  RAM 碟（關機就沒了）→ 不行",
       "RAM" in app._second_copy_problem(other, [v_sys, v_ram]))
    ok_list, refused = app._second_copy_scan([v_sys, volumes.Volume(
        mount=other, label="外接", drive_type="removable")])
    ck("★ 選碟清單不列確認不了的碟，而且說得出為什麼不能選",
       ok_list == [] and len(refused) == 1 and app._UNSURE_MARK in refused[0][1],
       str(refused))
else:
    ck("（這個環境找不到另一個檔案系統可以模擬，略過）", True)
ck("  UNC 網路路徑認得出來", app._is_network_path(r"\\NAS\備份")
   and app._is_network_path(r"\\?\UNC\NAS\備份")
   and not app._is_network_path(r"\\?\D:\備份") and not app._is_network_path("D:\\備份"))

# 所有設定第二份的路都經過同一關
_before_cfg = dict(config.load_settings(reload=True)["backup"])
SAME = os.path.join(str(config.DATA_DIR), "_a12_same")
os.makedirs(SAME, exist_ok=True)
_real_input = builtins.input
builtins.input = lambda prompt="": ""
try:
    saved = app._save_second_copy(SAME, [])
finally:
    builtins.input = _real_input
_after_cfg = config.load_settings(reload=True)["backup"]
ck("★ 設定第二份的共同入口：跟本機同一顆碟 → 拒絕、設定沒改、沒寫識別檔",
   saved is False and _after_cfg.get("second_copy_dir") == _before_cfg.get("second_copy_dir")
   and not os.path.exists(os.path.join(SAME, db.SECOND_COPY_MARKER)))

# 換電腦從外接碟還原：備份是在同一顆碟上找到的 → 還原照做，但不問、不綁成以後的第二份
QM = os.path.join(SB, "_a12_q_mount")
QX = os.path.join(QM, app.SECOND_COPY_FOLDER)
shutil.rmtree(QM, ignore_errors=True)
os.makedirs(QX)
QNAME = "catalog_20250101_000001_scan.db"
shutil.copy2(SRC, os.path.join(QX, QNAME))
_real_app_lv = app.list_volumes
app.list_volumes = lambda: [volumes.Volume(mount=QM, label="EXT", serial="EXT-Q")]
real_db = str(config.DB_PATH)
aside = real_db + ".a12_aside"
_real_bk = config.BACKUP_DIR
prompts = []
db.close()
for suf in ("", "-wal", "-shm"):
    if os.path.exists(real_db + suf):
        os.replace(real_db + suf, aside + suf)
config.BACKUP_DIR = config.DATA_DIR / "_a12_new_pc_backups"
_ans = ["1", "y"]


def fake_input(prompt=""):
    prompts.append(prompt)
    return _ans.pop(0) if _ans else ""


builtins.input = fake_input
try:
    ok_q = app._startup_catalog_check()
finally:
    builtins.input = _real_input
    app.list_volumes = _real_app_lv
    config.BACKUP_DIR = _real_bk
cfg_q = config.load_settings(reload=True)["backup"]
ck("準備：新電腦第一次開，從外接碟上的備份還原了", ok_q is True and os.path.exists(real_db))
ck("★ 那個位置跟 data 在同一顆碟上 → 不問「以後第二份也放那裡嗎」",
   not any("以後編目備份的第二份" in p for p in prompts), str(prompts)[-120:])
ck("★ 也沒有被綁成第二份（以前直接綁）",
   (cfg_q.get("second_copy_dir") or "") == "" and not os.path.exists(
       os.path.join(QX, db.SECOND_COPY_MARKER)), str(cfg_q.get("second_copy_dir")))
db.close()
for suf in ("-wal", "-shm", ""):
    if os.path.exists(aside) and os.path.exists(real_db + suf):
        os.remove(real_db + suf)                  # 測試自己的沙盒：換回原本那份
for suf in ("", "-wal", "-shm"):
    if os.path.exists(aside + suf):
        os.replace(aside + suf, real_db + suf)
db.init_db()

# ═══════════════════════════════════════════════ D：沒有待探測也要驗身分
ck.section("D) 沒有待探測的檔案，也要先確認插著的就是這顆碟")
st_before = disks.get_disk(did0)
n_runs = db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=?", (did0,), 0)
ck("準備：這顆碟沒有待探測的檔案",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND probe_state='pending'",
             (did0,), 0) == 0)
db.execute("UPDATE disk SET volume_guid='G_A12' WHERE disk_id=?", (did0,))
_real_snap = identity.snapshot
identity.snapshot = lambda mount, full=False: identity.Fingerprint(
    volume_guid="G_SOMEONE_ELSE", volume_serial="AUD12-0", capacity_bytes=10 ** 12,
    dev_id=1)
try:
    try:
        rd = scanner.probe_disk(did0, D0)
        exc = None
    except identity.DiskIdentityChanged as e:
        rd, exc = None, e
finally:
    identity.snapshot = _real_snap
ck("★ 插著的是別顆碟 → 身分不符，不回報「探測完成」（以前直接回 done）",
   exc is not None and rd is None, str(rd and rd.get("status")))
ck("  沒有多出場次、碟的狀態沒變",
   db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=?", (did0,), 0) == n_runs
   and disks.get_disk(did0)["scan_state"] == st_before["scan_state"])
identity.snapshot = lambda mount, full=False: identity.Fingerprint(
    volume_guid="G_A12", volume_serial="AUD12-0", capacity_bytes=10 ** 12, dev_id=1)
try:
    rd2 = scanner.probe_disk(did0, D0)
finally:
    identity.snapshot = _real_snap
ck("  是同一顆碟 → 照常回報沒有東西要做",
   rd2["status"] == "done" and rd2.get("identity_ok") is True, str(rd2.get("status")))
db.execute("UPDATE disk SET volume_guid='' WHERE disk_id=?", (did0,))

# ═══════════════════════════════════════════════ E：碟出事之後不碰掛載點
ck.section("E) 碟出事之後，收尾複驗不可以再讀掛載點、改這顆碟的列")
DE = os.path.join(SB, "_a12_e")
shutil.rmtree(DE, ignore_errors=True)
p_fresh = put(DE, "fresh.txt", b"A" * 5000)       # mtime 很新 → 會進收尾複驗
put(DE, "z_other.txt", b"B" * 5000)
did_e = register(DE, "出事", "AUD12-E")
scanner.scan(did_e, DE)
fid_e = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='fresh.txt'", (did_e,))
h1 = db.scalar("SELECT quick_hash FROM file WHERE file_id=?", (fid_e,))
ck("準備：fresh.txt 有上一次完整探測的雜湊", bool(h1))
db.execute("UPDATE disk SET volume_guid='{G-A12E}' WHERE disk_id=?", (did_e,))
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_e,))  # 重設探測狀態
os.utime(p_fresh, None)                          # 讓它的 mtime 是「剛剛」→ 一定會進收尾複驗
st = {"flip": False, "swapped": False}
_real_probe_one = scanner._probe_one


def probe_then_mark(disk_id, fid, abs_path, *a, **kw):
    out = _real_probe_one(disk_id, fid, abs_path, *a, **kw)
    if fid == fid_e:
        st["flip"] = True                        # 探完這個檔案之後，碟被換掉了
    return out


def snap(mount, full=False):
    # 只有「探完那個檔案之後的下一次身分檢查」看到別顆碟；之後碟又接回來了。
    # 這樣收尾複驗（如果它還跑的話）stat 完的身分檢查會通過——
    # 要抓的是「碟出事之後根本不該再做收尾複驗」這一關本身，不靠後面那一關。
    fp = _real_snap(mount, full=full)
    wrong = st["flip"] and not st["swapped"]
    if fp is not None:
        fp.volume_guid = "{別顆碟}" if wrong else "{G-A12E}"
    if wrong:
        st["swapped"] = True
        with open(p_fresh, "ab") as f:           # 這段時間裡，同一個路徑的檔案變了
            f.write(b"B-disk")
    return fp


scanner._probe_one = probe_then_mark
identity.snapshot = snap
try:
    re1 = scanner.probe_disk(did_e, DE)
finally:
    scanner._probe_one = _real_probe_one
    identity.snapshot = _real_snap
row_e = db.q1("SELECT probe_state, quick_hash FROM file WHERE file_id=?", (fid_e,))
ck("準備：探測途中碟被換掉 → 收尾狀態是身分不符",
   re1["status"] == "identity_changed", re1["status"])
ck("★ 收尾複驗沒有依換上來那顆碟的檔案改這顆碟的列（以前被標成 changed）",
   row_e["probe_state"] == "pending", row_e["probe_state"])
ck("★ 上一次完整探測的雜湊還在（以前被清掉，而且沒有搬進舊版本紀錄）",
   row_e["quick_hash"] == h1, str(row_e["quick_hash"])[:12])

# 正常跑完、但收尾複驗那一刻碟被換掉：stat 完再驗一次身分，驗不過就不拿結果改列
with open(p_fresh, "wb") as f:
    f.write(b"C" * 5000)                         # 讓它的 mtime 又是新的
scanner.walk_disk(did_e, DE)
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_e,))
st2 = {"loop_done": False, "flip": False}
n_files_e = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL",
                      (did_e,), 0)
seen_e = []


def probe_count(disk_id, fid, abs_path, *a, **kw):
    out = _real_probe_one(disk_id, fid, abs_path, *a, **kw)
    seen_e.append(fid)
    if len(seen_e) >= n_files_e:
        st2["loop_done"] = True
    return out


_real_stat = os.stat


def stat_then_swap(path, *a, **kw):
    # 探測全部跑完之後、收尾複驗 stat 這個檔案的那一刻：碟被換掉了，
    # 同一個路徑的檔案不一樣大
    if st2["loop_done"] and not st2["flip"] and str(path).endswith("fresh.txt"):
        st2["flip"] = True
        with open(p_fresh, "ab") as f:
            f.write(b"D-disk")
    return _real_stat(path, *a, **kw)


def snap2(mount, full=False):
    fp = _real_snap(mount, full=full)
    if fp is not None:
        fp.volume_guid = "{別顆碟}" if st2["flip"] else "{G-A12E}"
    return fp


scanner._probe_one = probe_count
identity.snapshot = snap2
os.stat = stat_then_swap
try:
    re2 = scanner.probe_disk(did_e, DE)
finally:
    os.stat = _real_stat
    scanner._probe_one = _real_probe_one
    identity.snapshot = _real_snap
row_e2 = db.q1("SELECT probe_state, quick_hash FROM file WHERE file_id=?", (fid_e,))
ck("準備：換碟發生在收尾複驗的那一刻", st2["flip"], str(st2))
ck("★ stat 完再驗身分 → 驗不過，收尾狀態不可以是「完成」",
   re2["status"] in scanner.DISK_FAULT_STATES, re2["status"])
ck("★ 而且沒有拿換上來那顆碟的檔案改這顆碟的列",
   row_e2["probe_state"] == "done" and row_e2["quick_hash"] is not None,
   f"{row_e2['probe_state']} {str(row_e2['quick_hash'])[:10]}")
db.execute("UPDATE disk SET volume_guid='' WHERE disk_id=?", (did_e,))

# ═══════════════════════════════════════════════ F：探測途中作廢，舊的先搬走
ck.section("F) 重探時檔案剛好在變：作廢之前，上一次完整探測的雜湊先搬進舊版本紀錄")
DF = os.path.join(SB, "_a12_f")
shutil.rmtree(DF, ignore_errors=True)
p_f = put(DF, "影片/v.bin", os.urandom(6000))
did_f = register(DF, "作廢", "AUD12-F")
scanner.scan(did_f, DF)
fid_f = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='v.bin'", (did_f,))
h_old = db.scalar("SELECT quick_hash FROM file WHERE file_id=?", (fid_f,))
nv0 = db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_f,), 0)
db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_f,))  # 重設探測狀態
from diskorg import hashing  # noqa: E402
_real_hash = hashing.hash_file


def hash_then_write(path, size):
    h = _real_hash(path, size)
    if path.endswith("v.bin"):
        with open(p_f, "ab") as f:               # 雜湊算完的那一刻，檔案又被寫了一段
            f.write(b"more")
    return h


hashing.hash_file = hash_then_write
try:
    rf = scanner.probe_disk(did_f, DF)
finally:
    hashing.hash_file = _real_hash
row_f = db.q1("SELECT probe_state, quick_hash FROM file WHERE file_id=?", (fid_f,))
ck("準備：探測途中被改 → 這一列作廢", rf["changed"] >= 1 and row_f["probe_state"] == "changed"
   and row_f["quick_hash"] is None, f"{rf['changed']} {row_f['probe_state']}")
v_f = db.q1("SELECT * FROM file_version WHERE file_id=? ORDER BY version_id DESC LIMIT 1",
            (fid_f,))
ck("★ 作廢之前，上一次完整探測的雜湊搬進了舊版本紀錄（以前直接清掉）",
   db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_f,), 0) == nv0 + 1
   and v_f is not None and v_f["quick_hash"] == h_old and v_f["probe_state"] == "done",
   str(v_f and (v_f["quick_hash"] or "")[:10]))
ck("  這不算「大小與時間沒變、內容卻換了」", not rf.get("silent_changes"),
   str(rf.get("silent_changes")))
# 這一輪才剛探完、收尾複驗發現還在變而作廢的：雜湊是這一輪算的（寫到一半的內容），
# 不是值得留的舊版本——不可以搬進舊版本紀錄
p_g = put(DF, "下載中/g.bin", os.urandom(4000))
scanner.walk_disk(did_f, DF)
fid_g2 = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='g.bin'", (did_f,))
nvg = db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_g2,), 0)
db.execute("UPDATE file SET probe_state='done' WHERE disk_id=? AND file_id<>?",
           (did_f, fid_g2))
st3 = {"loop_done": False, "wrote": False, "seen": 0}


def probe_mark3(disk_id, fid, abs_path, *a, **kw):
    out = _real_probe_one(disk_id, fid, abs_path, *a, **kw)
    if fid == fid_g2:
        st3["loop_done"] = True
    return out


def stat_then_write(path, *a, **kw):
    # 探完之後：第一次 stat 是登記「mtime 很新、收尾要複驗」，第二次才是收尾複驗。
    # 在第二次之前，檔案又被寫了一段（下載中）。
    if st3["loop_done"] and not st3["wrote"] and str(path).endswith("g.bin"):
        st3["seen"] += 1
        if st3["seen"] >= 2:
            st3["wrote"] = True
            with open(p_g, "ab") as f:
                f.write(b"more")
    return _real_stat(path, *a, **kw)


scanner._probe_one = probe_mark3
os.stat = stat_then_write
try:
    rg = scanner.probe_disk(did_f, DF)
finally:
    os.stat = _real_stat
    scanner._probe_one = _real_probe_one
row_g2 = db.q1("SELECT probe_state, quick_hash FROM file WHERE file_id=?", (fid_g2,))
ck("準備：收尾複驗發現還在變 → 作廢", st3["wrote"] and row_g2["probe_state"] == "changed"
   and row_g2["quick_hash"] is None, f"{st3} {row_g2['probe_state']}")
ck("  這一輪才算的雜湊（寫到一半的內容）沒有被當成舊版本搬進去",
   db.scalar("SELECT COUNT(*) FROM file_version WHERE file_id=?", (fid_g2,), 0) == nvg)
tr = {r[0] for r in db.q("SELECT name FROM sqlite_master WHERE type='trigger'")}
ck("  三個觸發器都在",
   {"trg_file_content_changed", "trg_file_hash_changed", "trg_file_probe_voided"} <= tr,
   str(sorted(tr)))
db.execute("DROP TRIGGER trg_file_probe_voided")         # 模擬 v0.9.2 建的編目
db.close()
db.init_db()
tr = {r[0] for r in db.q("SELECT name FROM sqlite_master WHERE type='trigger'")}
ck("★ 舊版建的編目用新版打開：新的觸發器自動補上", "trg_file_probe_voided" in tr)

ck.finish()
