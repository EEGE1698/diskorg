"""v0.9.1：爭議區。

使用者的原話：
    「算了，創建一個爭議區，後面再來處理」
    「這些爭議區一律備份，有疑慮都丟進來」

這一支問四件事：
  A 該進來的有沒有都進來（要決定的、有疑慮的、不用決定的）
  B 爭議區**從頭到尾沒有碰任何檔案**，也沒有寫 file 表
  C 「一律備份」：在爭議區裡的一律擋刪除、一律列為必須備份，做了決定也一樣
  D 你的決定不會因為重建而消失；重建失敗整個 ROLLBACK
  E 舊的 v8 編目升級得上來
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("dsp")
from diskorg import db, disks, disputes as dz, hashing, policy, report  # noqa: E402
from diskorg import scanner, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke14：爭議區（v0.9.1）")

config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
s = config.load_settings()
s["thumbs"]["enabled"] = False
config.save_settings(s)
db.connect()
db.init_db()
ck("schema 到 v10", db.SCHEMA_VERSION >= 10, str(db.SCHEMA_VERSION))

SB = _bootstrap.SANDBOX


def blob(tag: str, size: int) -> bytes:
    seed = hashlib.sha256(tag.encode()).digest()
    out = bytearray()
    while len(out) < size:
        seed = hashlib.sha256(seed).digest()
        out += seed
    return bytes(out[:size])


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


def disk_snapshot(*roots) -> dict:
    snap = {}
    for root in roots:
        for dp, _dn, fns in os.walk(root):
            for fn in fns:
                p = os.path.join(dp, fn)
                st = os.lstat(p)
                with open(p, "rb") as f:
                    h = hashlib.sha1(f.read()).hexdigest()
                snap[p] = (st.st_size, st.st_mtime_ns, h)
    return snap


def table_snapshot(name) -> list:
    return [tuple(r) for r in db.q(f"SELECT * FROM {name} ORDER BY 1")]


def group(kind, **where):
    rows = db.q("SELECT * FROM dispute WHERE kind=? ORDER BY dispute_id", (kind,))
    out = []
    for r in rows:
        if all(r[k] == v for k, v in where.items()):
            out.append(r)
    return out


def members_of(g) -> set:
    return {r["rel_path"] for r in dz.members(g["dispute_id"])}


def file_id(did, rel) -> int:
    return db.scalar("SELECT file_id FROM file WHERE disk_id=? AND path_key=?",
                     (did, rel.casefold()), None)


X, Y, C, H = blob("X", 20000), blob("Y", 20000), blob("C", 20000), blob("H", 20000)
BIG = blob("BIG", 9 * 1024 * 1024 + 123)          # > 8MB → 抽樣雜湊
Z1, Z2, Z3 = blob("Z1", 6000), blob("Z2", 6000), blob("Z3", 6000)
V, P1, P2, U = (blob("V", 10000), blob("P1", 30000), blob("P2", 31000),
                blob("U", 20000))

# ═══════════════════════════════════════════════ 造三顆假碟
A = os.path.join(SB, "_dsp_a")
B = os.path.join(SB, "_dsp_b")
Cd = os.path.join(SB, "_dsp_c")
for r in (A, B, Cd):
    shutil.rmtree(r, ignore_errors=True)

put(A, "照片/2019/家庭旅遊/IMG_0001.jpg", X)
put(A, "下載/婚禮_新娘入場.jpg", X)                  # 名字不同、內容相同
put(A, "照片/2020/IMG_0001.jpg", Y)                   # 名字相同、內容不同
put(A, "雜/desktop.ini", b"[.ShellClassInfo]\r\n")    # 小檔
put(A, "雜2/desktop.ini", b"[.ShellClassInfo]\r\n")
put(A, "大檔/備份映像.img", BIG)
put(A, "大檔2/備份映像_copy.img", BIG)
put(A, "專案/影片A/專案.prproj", b"<xml/>" * 10)
put(A, "專案/影片A/素材/clip.mp4", C)
put(A, "影片/clip.mp4", C)
put(A, "硬連結/a.bin", H)
HAVE_LINK = True
try:
    os.link(os.path.join(A, "硬連結", "a.bin"), os.path.join(A, "硬連結", "b.bin"))
except (OSError, AttributeError):
    HAVE_LINK = False
put(A, "解壓/z1.txt", Z1)
put(A, "解壓/z2.txt", Z2)
os.makedirs(os.path.join(A, "備份"), exist_ok=True)
with zipfile.ZipFile(os.path.join(A, "備份", "照片.zip"), "w") as z:
    z.writestr("照片/z1.txt", Z1)
    z.writestr("照片/z2.txt", Z2)
    z.writestr("照片/z3.txt", Z3)
put(A, "壞/壞掉.zip", b"PK\x03\x04" + b"\x00garbage" * 800)
put(A, "照片/Recovery/救回來的.jpg", blob("R", 9000))     # 第二層的 Recovery
put(A, "$RECYCLE.BIN/S-1-5/x.jpg", blob("bin", 9000))     # 最上層的系統資料夾
put(A, "found.000/file0001.chk", blob("chk", 9000))       # chkdsk 救回來的
put(A, "照片/2021/IMG_0100.jpg", P1)
put(A, "文件/只有這一份.docx", V)

put(B, "手機/IMG_0001_copy.jpg", X)                   # 跨碟、在媒體池
put(B, "手機/獨一份.jpg", U)

put(Cd, "衝突/Foo.JPG", blob("F1", 7000))
HAVE_CASE = True
try:
    put(Cd, "衝突/foo.jpg", blob("F2", 7000))
    HAVE_CASE = len(os.listdir(os.path.join(Cd, "衝突"))) == 2
except OSError:
    HAVE_CASE = False
put(Cd, "鎖住/a.txt", blob("La", 5000))
put(Cd, "鎖住/b.txt", blob("Lb", 5000))
put(Cd, "雲/placeholder.docx", blob("cloud", 5000))
put(Cd, "壞軌/讀不出來.jpg", blob("bad", 5000))
put(Cd, "變動/寫入中.log", blob("log", 5000))

did_a = register(A, "爭議A", "DSP-A", "NTFS", "main")
did_b = register(B, "爭議B", "DSP-B", "exFAT", "media")
did_c = register(Cd, "爭議C", "DSP-C", "NTFS", "main")

scanner.scan(did_a, A)
scanner.scan(did_b, B)

# C 碟：雲端佔位檔、讀不出來、探測時一直在變
_real_cloud = scanner._is_cloud_placeholder
_real_hash = hashing.hash_file
_real_changed = scanner._changed_during_probe
scanner._is_cloud_placeholder = lambda p: p.endswith("placeholder.docx") or _real_cloud(p)


def _bad_hash(path, size):
    if path.endswith("讀不出來.jpg"):
        raise OSError(5, "模擬：I/O error（壞軌）")
    return _real_hash(path, size)


scanner.hashing.hash_file = _bad_hash
scanner._changed_during_probe = (
    lambda p, st0: p.endswith("寫入中.log") or _real_changed(p, st0))
try:
    scanner.scan(did_c, Cd)
finally:
    scanner._is_cloud_placeholder = _real_cloud
    scanner.hashing.hash_file = _real_hash
    scanner._changed_during_probe = _real_changed

# C 碟第二趟：「鎖住」這個資料夾打不開
_real_scandir = os.scandir


def _deny(path):
    if str(path).rstrip("/\\").endswith("鎖住"):
        raise PermissionError(13, "模擬：Permission denied")
    return _real_scandir(path)


scanner.os.scandir = _deny
try:
    scanner.walk_disk(did_c, Cd)
finally:
    scanner.os.scandir = _real_scandir
scanner.refresh_disputes()

# ═══════════════════════════════════════════════ A：該進來的都進來
ck.section("A) 該進來的有沒有都進來")

gx = [g for g in group(dz.SAME_CONTENT)
      if "下載/婚禮_新娘入場.jpg" in members_of(g)]
ck("★ 名字不同、內容相同 → 同一組「內容相同」", len(gx) == 1, str(len(gx)))
if gx:
    gx = gx[0]
    ck("  這一組有 3 份（A 碟兩個名字 + B 碟一份）", gx["n_members"] == 3,
       str(members_of(gx)))
    ck("  跨碟", "cross_disk" in (gx["flags"] or ""), gx["flags"])
    ck("  全檔比對過（小檔）", gx["confirmed"] == 1)
    ck("  每一個名字與路徑都留著（名字也是資料）",
       {"照片/2019/家庭旅遊/IMG_0001.jpg", "下載/婚禮_新娘入場.jpg",
        "手機/IMG_0001_copy.jpg"} == members_of(gx), str(members_of(gx)))
    ck("  建議「可只留一份」", gx["suggest_action"] == "keep_one", gx["suggest_action"])
    ck("  有建議留哪一份", gx["suggested_file_id"] is not None)
    ck("  建議留的那份在已完整掃描的碟上",
       disks.get_disk(db.scalar("SELECT disk_id FROM file WHERE file_id=?",
                                (gx["suggested_file_id"],)))["scan_state"] == "done")

gbig = [g for g in group(dz.SAME_CONTENT) if "大檔/備份映像.img" in members_of(g)]
ck("★ 大檔（抽樣雜湊）也進來，但標成還不確定", len(gbig) == 1
   and gbig[0]["confirmed"] == 0 and "sampled" in (gbig[0]["flags"] or ""),
   str([dict(g) for g in gbig])[:200])
ck("★ 大檔的建議是「全部保留」（還沒全檔比對不能當重複）",
   gbig and gbig[0]["suggest_action"] == "keep_all",
   gbig[0]["suggest_action"] if gbig else "")

gproj = [g for g in group(dz.SAME_CONTENT) if "影片/clip.mp4" in members_of(g)]
ck("★ 專案資料夾裡的那份被標出來，建議全部保留",
   len(gproj) == 1 and "in_project" in (gproj[0]["flags"] or "")
   and gproj[0]["suggest_action"] == "keep_all",
   str([(g["flags"], g["suggest_action"]) for g in gproj]))

if HAVE_LINK and os.name == "nt":
    # 已知限制：Windows 走訪拿不到 inode，認不出硬連結。要標「不確定」，不可以當成確定是複本
    ghl = [g for g in group(dz.SAME_CONTENT) if "硬連結/a.bin" in members_of(g)]
    ck("★ Windows：硬連結認不出來 → 標成 hardlink_unknown",
       len(ghl) == 1 and "hardlink_unknown" in (ghl[0]["flags"] or ""),
       str([(g["flags"], g["suggest_action"]) for g in ghl]))
elif HAVE_LINK:
    ghl = [g for g in group(dz.SAME_CONTENT) if "硬連結/a.bin" in members_of(g)]
    ck("★ 硬連結被認出來：不是複本，建議全部保留、可省 0",
       len(ghl) == 1 and "hardlink" in (ghl[0]["flags"] or "")
       and ghl[0]["suggest_action"] == "keep_all" and ghl[0]["waste_bytes"] == 0,
       str([(g["flags"], g["suggest_action"], g["waste_bytes"]) for g in ghl]))

small = [g for g in group(dz.SAME_CONTENT) if "雜/desktop.ini" in members_of(g)]
ck("小於 4KB 的相同小檔不列（但報表會說有幾組）", small == [] and
   dz.small_dupe_groups() >= 1, str(dz.small_dupe_groups()))

ga = group(dz.ARCHIVE_COPY)
ck("★ 壓縮檔裡外各一份 → 進來", len(ga) == 1, str(len(ga)))
if ga:
    roles = {(m["rel_path"], m["role"]) for m in dz.members(ga[0]["dispute_id"])}
    ck("  成員：壓縮檔本身 + 外面兩份", roles == {
        ("備份/照片.zip", "archive"), ("解壓/z1.txt", "loose"),
        ("解壓/z2.txt", "loose")}, str(roles))
    ck("  建議是「由你選」（規格 §7）", ga[0]["suggest_action"] == "user_choice")
    ck("  說得出壓縮檔裡有 3 個、外面找得到 2 個",
       "3" in (ga[0]["suggest_why"] or "") and "2" in (ga[0]["suggest_why"] or ""),
       ga[0]["suggest_why"])

gn = [g for g in group(dz.SAME_NAME) if g["group_key"] == "img_0001.jpg"]
ck("★ 檔名相同、內容不同 → 進來，而且是「不用決定」", len(gn) == 1
   and gn[0]["status"] == "auto", str([dict(g) for g in gn])[:200])

gu = group(dz.ARCHIVE_UNREAD)
ck("★ 讀不到內容的壓縮檔 → 有疑慮", any(g["subject"] == "壞/壞掉.zip" for g in gu),
   str([g["subject"] for g in gu]))

gs = group(dz.SKIPPED_DIR)
subj = {g["subject"] for g in gs}
ck("★ 第二層的 Recovery 被跳過 → 有疑慮（可能是你的資料夾）",
   "照片/Recovery" in subj, str(subj))
ck("★ found.000（chkdsk 救回來的）→ 有疑慮", "found.000" in subj, str(subj))
ck("最上層的 $RECYCLE.BIN 不算疑慮", "$RECYCLE.BIN" not in subj, str(subj))

ck("★ 讀不出來的檔案 → 有疑慮",
   any(g["disk_id"] == did_c and g["subject"] == "壞軌"
       for g in group(dz.UNREADABLE)), str([g["subject"] for g in group(dz.UNREADABLE)]))
ck("★ 雲端佔位檔 → 有疑慮",
   any(g["subject"] == "雲" for g in group(dz.CLOUD_ONLY)),
   str([g["subject"] for g in group(dz.CLOUD_ONLY)]))
ck("★ 探測時一直在變 → 有疑慮",
   any(g["subject"] == "變動" for g in group(dz.UNSTABLE)),
   str([g["subject"] for g in group(dz.UNSTABLE)]))
unseen = [g for g in group(dz.UNSEEN_DIR) if g["subject"] == "鎖住"]
ck("★ 打不開的資料夾 → 有疑慮", len(unseen) == 1,
   str([g["subject"] for g in group(dz.UNSEEN_DIR)]))
if unseen:
    ck("  之前編到的兩個檔案都掛在這一組（一律保護）",
       members_of(unseen[0]) == {"鎖住/a.txt", "鎖住/b.txt"},
       str(members_of(unseen[0])))
if HAVE_CASE:
    clash = group(dz.NAME_CLASH)
    ck("★ 同一個資料夾兩個名字只差大小寫 → 有疑慮", len(clash) == 1,
       str([g["subject"] for g in clash]))
    ck("  而且那顆碟不會被當成「已完成」",
       disks.get_disk(did_c)["scan_state"] != "done",
       disks.get_disk(did_c)["scan_state"])

# ═══════════════════════════════════════════════ B：從頭到尾沒碰檔案
ck.section("B) 爭議區從頭到尾沒有碰任何檔案，也沒有寫 file 表")

before_disk = disk_snapshot(A, B, Cd)
before_file = table_snapshot("file")
before_sig = table_snapshot("file_signal")
st1 = dz.rebuild()
if gx:
    dz.decide(gx["dispute_id"], "keep_one", gx["suggested_file_id"])
for g in group(dz.UNREADABLE):
    dz.decide(g["dispute_id"], "noted")
csv_path = os.path.join(config.EXPORT_DIR, "爭議區_test.csv")
dz.export_csv(csv_path)
report.build_html(os.path.join(config.EXPORT_DIR, "r.html"))
dz.rebuild()
ck("★★ 硬碟上每一個檔案的內容、大小、時間都沒變",
   disk_snapshot(A, B, Cd) == before_disk)
ck("★★ file 表一個欄位都沒變（包括 replaceable）",
   table_snapshot("file") == before_file)
ck("file_signal 也沒變", table_snapshot("file_signal") == before_sig)
with open(csv_path, encoding="utf-8-sig") as f:
    lines = f.read().splitlines()
n_members = db.scalar("SELECT COUNT(*) FROM dispute_member", (), 0)
n_empty = db.scalar("SELECT COUNT(*) FROM dispute d WHERE NOT EXISTS"
                    " (SELECT 1 FROM dispute_member m WHERE m.dispute_id=d.dispute_id)",
                    (), 0)
ck("CSV 每個成員一列（沒有成員的組也有一列）",
   len(lines) - 1 == n_members + n_empty, f"{len(lines) - 1} vs {n_members}+{n_empty}")
html = open(os.path.join(config.EXPORT_DIR, "r.html"), encoding="utf-8").read()
ck("報表有爭議區一節", "爭議區" in html and "一律保留並備份" in html)
ck("報表有「可以格式化嗎」一節", "可以格式化嗎" in html)

# ═══════════════════════════════════════════════ C：一律備份
ck.section("C) 「一律備份」：在爭議區就擋刪除、就必須備份，做了決定也一樣")

fb_copy = db.q1("SELECT * FROM file WHERE disk_id=? AND name='IMG_0001_copy.jpg'",
                (did_b,))
fb_only = db.q1("SELECT * FROM file WHERE disk_id=? AND name='獨一份.jpg'", (did_b,))
ck("前提：媒體池的檔案被判成可再取得", fb_copy["replaceable"] == 1
   and fb_only["replaceable"] == 1)
mb, why = policy.must_backup(fb_copy)
ck("★ 在爭議區 → 必須備份（即使判成可再取得）", mb and "爭議區" in why, why)
ck("不在爭議區、可再取得 → 不必備份", policy.must_backup(fb_only)[0] is False)
blk = policy.deletion_blocker(fb_copy, disks.get_disk(did_b))
ck("★ 在爭議區 → 擋刪除", any("爭議區" in w for w in blk), str(blk))
ck("★ 「只留一份」決定了、而且這份不是被留的那份 → 照樣擋",
   gx and gx["suggested_file_id"] != fb_copy["file_id"]
   and any("爭議區" in w for w in blk))
ck("不在爭議區、可再取得、全檔雜湊、碟已完成 → 這一層不擋",
   policy.deletion_blocker(fb_only, disks.get_disk(did_b)) == [],
   str(policy.deletion_blocker(fb_only, disks.get_disk(did_b))))
fmt_b = {w["code"] for w in policy.format_blocker(did_b)}
ck("★ 碟上有爭議區的檔案 → 不能格式化", "dispute" in fmt_b, str(fmt_b))
fmt_a = {w["code"] for w in policy.format_blocker(did_a)}
ck("★ 有被跳過沒編目的東西 → 不能格式化", "skipped" in fmt_a, str(fmt_a))
ck("★ 永遠要求格式化前重新走訪比對", "live_listing" in fmt_a and "live_listing" in fmt_b)
fmt_c = {w["code"] for w in policy.format_blocker(did_c)}
ck("★ 有讀不到的地方 → 不能格式化", "unseen" in fmt_c, str(fmt_c))
ck("★ 有雲端佔位檔 → 不能格式化", "cloud" in fmt_c, str(fmt_c))
prot = dz.protected_totals()
ck("保護統計數得出「原本可再取得、因為爭議區才要備份」的",
   prot["replaceable_files"] >= 1, str(prot))

# ═══════════════════════════════════════════════ D：決定不會消失
ck.section("D) 決定不會因為重建而消失；成員變了會退回待處理")

g_now = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gx["dispute_id"],))
ck("重建之後「只留一份」還在", g_now["status"] == "keep_one", g_now["status"])

# 多一份 → 退回待處理，原本的決定記著
put(A, "照片/2019/家庭旅遊/IMG_0001 (2).jpg", X)
scanner.scan(did_a, A)
g_now = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gx["dispute_id"],))
ck("★ 成員變了 → 退回待處理", g_now["status"] == "open", g_now["status"])
ck("★ 原本的決定記在 prev_status", g_now["prev_status"] == "keep_one",
   str(g_now["prev_status"]))
ck("成員變成 4 份", g_now["n_members"] == 4, str(g_now["n_members"]))

# 整組不成立 → 標成「已不成立」而不是刪掉；回來了決定也回來
put(A, "照片/2020/IMG_0001 的複本.jpg", Y)
scanner.scan(did_a, A)
gy = [g for g in group(dz.SAME_CONTENT) if "照片/2020/IMG_0001.jpg" in members_of(g)]
ck("準備：Y 有兩份 → 一組", len(gy) == 1, str(len(gy)))
if gy:
    gy_id = gy[0]["dispute_id"]
    dz.decide(gy_id, "keep_all", note="兩份都要")
    os.remove(os.path.join(A, "照片", "2020", "IMG_0001 的複本.jpg"))
    scanner.scan(did_a, A)
    g2 = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gy_id,))
    ck("★ 另一份被刪了 → 這一組「已不成立」，但紀錄還在",
       g2 is not None and g2["status"] == "gone", g2["status"] if g2 else "被刪掉了")
    ck("  原本的決定與備註都在", g2 is not None and g2["prev_status"] == "keep_all"
       and g2["note"] == "兩份都要")
    put(A, "照片/2020/IMG_0001 的複本.jpg", Y)       # 同一個路徑放回來
    scanner.scan(did_a, A)
    g3 = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gy_id,))
    ck("★ 同一組回來了（成員一樣）→ 決定自動回來",
       g3 is not None and g3["status"] == "keep_all", g3["status"] if g3 else "")

# 從來沒處理過的組不成立 → 直接拿掉
if HAVE_LINK:
    hl_key = [g["group_key"] for g in group(dz.SAME_CONTENT)
              if "硬連結/a.bin" in members_of(g)]
    os.remove(os.path.join(A, "硬連結", "b.bin"))
    scanner.scan(did_a, A)
    ck("沒處理過的組不成立了 → 直接拿掉（沒有決定可以丟）",
       hl_key and db.scalar("SELECT COUNT(*) FROM dispute WHERE group_key=?",
                            (hl_key[0],), 0) == 0)

# ★ 重建途中失敗 → 整個 ROLLBACK，決定原封不動
before_dispute = table_snapshot("dispute")
before_member = table_snapshot("dispute_member")
_real_set_meta = db.set_meta


def _boom(*a, **k):
    raise RuntimeError("模擬：重建最後一步失敗")


db.set_meta = _boom
put(A, "照片/2019/家庭旅遊/IMG_0001 (3).jpg", X)     # 讓重建一定有東西要改
scanner.walk_disk(did_a, A)
scanner.probe_disk(did_a, A)
failed = False
try:
    dz.rebuild()
except RuntimeError:
    failed = True
finally:
    db.set_meta = _real_set_meta
ck("重建確實失敗了", failed)
ck("★★ 失敗 → dispute 表原封不動（決定都還在）",
   table_snapshot("dispute") == before_dispute)
ck("★★ 失敗 → 成員表原封不動", table_snapshot("dispute_member") == before_member)
ck("交易沒有留著", not db.connect().in_transaction)
dz.rebuild()

# 決定的規則：keep_one 要指定成員；有疑慮的不能選 keep_one
err = None
try:
    dz.decide(gx["dispute_id"], "keep_one", None)
except dz.DecisionError as e:
    err = str(e)
ck("「只留一份」沒指定留哪份 → 拒絕", err is not None, str(err))
err = None
try:
    dz.decide(group(dz.CLOUD_ONLY)[0]["dispute_id"], "keep_one", 1)
except dz.DecisionError as e:
    err = str(e)
ck("有疑慮的不能選「只留一份」", err is not None, str(err))

# ═══════════════════════════════════════════════ 消失、被換掉、舊雜湊
ck.section("A2) 不見了、被換掉：只有「別處也找不到」的才算疑慮")

os.remove(os.path.join(A, "文件", "只有這一份.docx"))
os.remove(os.path.join(A, "下載", "婚禮_新娘入場.jpg"))
with open(os.path.join(A, "照片", "2021", "IMG_0100.jpg"), "wb") as f:
    f.write(P2)                                     # 同一個檔名，換成另一張
scanner.scan(did_a, A)
van = group(dz.VANISHED)
van_members = set().union(*[members_of(g) for g in van]) if van else set()
ck("★ 只有這一份的檔案不見了 → 有疑慮", "文件/只有這一份.docx" in van_members,
   str(van_members))
ck("★ 不見了但別處還有同樣內容的 → 不算", "下載/婚禮_新娘入場.jpg" not in van_members,
   str(van_members))
rep = group(dz.REPLACED)
ck("★ 同一個檔名被換成另一張、舊的哪裡都找不到 → 有疑慮",
   any(g["subject"] == "照片/2021/IMG_0100.jpg" for g in rep),
   str([g["subject"] for g in rep]))
ver = db.q1("SELECT * FROM file_version WHERE rel_path='照片/2021/IMG_0100.jpg'")
ck("★ 舊版本的雜湊留在 file_version", ver is not None and ver["size_bytes"] == len(P1)
   and bool(ver["quick_hash"]), str(dict(ver)) if ver else "沒有")
cur = db.q1("SELECT * FROM file WHERE disk_id=? AND name='IMG_0100.jpg'", (did_a,))
ck("file 上是新內容的雜湊（重新探測過）",
   cur["size_bytes"] == len(P2) and cur["quick_hash"] != (ver["quick_hash"] if ver else None))

# 「改」不是「換」：拍攝時間與機身一樣 → 不算疑慮
if ver is not None:
    # 時間來源是 mtime（這個 fixture 的照片沒有 EXIF）→ 不能拿來判斷「是編輯」
    ck("★ 拍攝時間只來自修改時間 → 不拿來判斷「只是編輯」，照樣算疑慮",
       ver["capture_src"] != "exif" and any(
           g["subject"] == "照片/2021/IMG_0100.jpg" for g in group(dz.REPLACED)),
       str(ver["capture_src"]))
    db.execute("UPDATE file_version SET capture_time=1600000000, capture_src='exif',"
               " device_key='serial:X1' WHERE version_id=?", (ver["version_id"],))
    db.execute("UPDATE file SET capture_time=1600000000, capture_src='exif',"
               " device_key='serial:X1' WHERE file_id=?", (cur["file_id"],))
    dz.rebuild()
    ck("EXIF 拍攝時間與機身都一樣（是編輯不是換掉）→ 不算疑慮",
       not any(g["subject"] == "照片/2021/IMG_0100.jpg"
               for g in group(dz.REPLACED) if g["status"] != "gone"))

# ★ 內容變了、還沒重新探測：舊雜湊不可以被拿去湊「內容相同」
with open(os.path.join(A, "照片", "2020", "IMG_0001 的複本.jpg"), "wb") as f:
    f.write(blob("Y-edited", 20000))
scanner.walk_disk(did_a, A)            # 只走訪，不探測
row = db.q1("SELECT * FROM file WHERE disk_id=? AND name='IMG_0001 的複本.jpg'",
            (did_a,))
ck("★ 內容變了 → 走訪時就把舊雜湊清掉（舊版本搬到 file_version）",
   row["probe_state"] == "pending" and row["quick_hash"] is None,
   f'{row["probe_state"]} / {row["quick_hash"]}')
ck("★ policy：pending 的雜湊一律不能用",
   policy.hash_usable_for_dedup({"probe_state": "pending", "quick_hash": "abc",
                                 "missing_since": None}) is False)
dz.rebuild()
gy2 = [g for g in group(dz.SAME_CONTENT)
       if "照片/2020/IMG_0001 的複本.jpg" in members_of(g) and g["status"] != "gone"]
ck("★ 那一份不會再被算進「內容相同」", gy2 == [], str(len(gy2)))
# 保險：就算某條路徑忘了清雜湊，pending 的列也進不了任何一組
fid_x = file_id(did_a, "照片/2019/家庭旅遊/IMG_0001.jpg")
db.execute("UPDATE file SET probe_state='pending' WHERE file_id=?", (fid_x,))
dz.rebuild()
still = [g for g in group(dz.SAME_CONTENT) if g["status"] != "gone"
         and fid_x in {m["file_id"] for m in dz.members(g["dispute_id"])}]
ck("★ 雜湊還在但狀態是 pending → 也不會被湊進去", still == [], str(len(still)))
dupes = [r for r in report.quick_dupe_preview(100)]
ck("報表的重複預覽也用同一條規則（不會出現 pending 的）",
   all(db.scalar("SELECT COUNT(*) FROM file WHERE quick_hash=? AND probe_state='pending'",
                 (r["quick_hash"],), 0) == 0 or r["n"] >= 2 for r in dupes))
db.execute("UPDATE file SET probe_state='done' WHERE file_id=?", (fid_x,))

# ═══════════════════════════════════════════════ D2：決定在來回變動中不會消失
ck.section("D2) 決定過的組：成員變來變去、不成立又回來，決定都不可以消失")
W = blob("W", 12000)
put(A, "循環/w1.bin", W)
put(A, "循環/w2.bin", W)
scanner.scan(did_a, A)
gw = [g for g in group(dz.SAME_CONTENT) if "循環/w1.bin" in members_of(g)]
ck("準備：兩份 → 一組", len(gw) == 1)
if gw:
    gw_id = gw[0]["dispute_id"]
    dz.decide(gw_id, "keep_all")
    put(A, "循環/w3.bin", W)                     # 多一份 → 退回待處理
    scanner.scan(did_a, A)
    for rel in ("循環/w2.bin", "循環/w3.bin"):     # 只剩一份 → 不成立
        os.remove(os.path.join(A, *rel.split("/")))
    scanner.scan(did_a, A)
    g1 = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gw_id,))
    ck("★ 退回待處理之後又不成立 → 原本的決定還記著（以前會被蓋成 open）",
       g1 is not None and g1["status"] == "gone" and g1["prev_status"] == "keep_all",
       f'{g1["status"]} / {g1["prev_status"]}' if g1 else "被刪了")
    put(A, "循環/w2.bin", W)                     # 回來（成員跟當初決定時不一樣）
    scanner.scan(did_a, A)
    g2 = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gw_id,))
    ck("  回來了但成員不一樣 → 待處理，上次的決定照樣記著",
       g2 is not None and g2["status"] == "open" and g2["prev_status"] == "keep_all",
       f'{g2["status"]} / {g2["prev_status"]}' if g2 else "")
    os.remove(os.path.join(A, "循環", "w2.bin"))  # 又不成立
    scanner.scan(did_a, A)
    g3 = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (gw_id,))
    ck("★ 再不成立一次 → 這一組還在、決定還在（做過決定的組永遠不會被直接刪掉）",
       g3 is not None and g3["prev_status"] == "keep_all" and g3["decided_at"],
       str(dict(g3)) if g3 else "被刪了")

# ═══════════════════════════════════════════════ D3：沒被確認還在的那份，不可以被建議留
ck.section("D3) 最近一次走訪沒檢查到的那一份，不可以當成「留這份」")
# 被跳過的那一份先編進去（檔案編號比較小）：其他條件都一樣的時候，
# 「留這份」會排到編號小的——所以只有「沒被確認的排最後」這條規則擋得住它。
put(A, "舊專案X/q.bin", blob("Q", 15000))
scanner.scan(did_a, A)
put(A, "現用/q.bin", blob("Q", 15000))
scanner.scan(did_a, A)
ck("準備：沒被確認的那一份編號比較小（沒有那條規則的話，它會被建議留下）",
   file_id(did_a, "舊專案X/q.bin") < file_id(did_a, "現用/q.bin"))
cfg = config.load_settings(reload=True)
cfg["scan"]["skip_dir_names"] = list(cfg["scan"]["skip_dir_names"]) + ["舊專案X"]
config.save_settings(cfg)
scanner.scan(did_a, A)              # 這一趟「舊專案X」被跳過，那一列維持原狀
gq = [g for g in group(dz.SAME_CONTENT) if "現用/q.bin" in members_of(g)
      and g["status"] != "gone"]
ck("準備：兩份還是一組（被跳過的那一列沒有被標成消失）", len(gq) == 1)
if gq:
    fid_skipped = file_id(did_a, "舊專案X/q.bin")
    ck("★ 標出「有一份在最近一次走訪沒檢查到的地方」",
       "not_seen_last_walk" in (gq[0]["flags"] or ""), gq[0]["flags"])
    ck("★ 建議全部保留（不能確定那一份還在）", gq[0]["suggest_action"] == "keep_all",
       gq[0]["suggest_action"])
    ck("★ 「留這份」不會選到沒被確認的那一份", gq[0]["suggested_file_id"] != fid_skipped)
cfg["scan"]["skip_dir_names"] = [x for x in cfg["scan"]["skip_dir_names"] if x != "舊專案X"]
config.save_settings(cfg)

# ═══════════════════════════════════════════════ E：v8 → v9
ck.section("E) 舊的 v8 編目升級得上來")
db.close()
old = config.DATA_DIR / "old_v8.db"
if old.exists():
    old.unlink()
c = sqlite3.connect(str(old))
c.executescript(db.SCHEMA_SQL)
c.executescript("""
DROP TABLE dispute_member; DROP TABLE dispute; DROP TABLE file_version;
INSERT INTO disk(disk_id, nickname, filesystem) VALUES (1, '舊碟', 'NTFS');
INSERT INTO file(disk_id, rel_path, path_key, name, size_bytes, inode, nlink)
VALUES (1, 'a.jpg', 'a.jpg', 'a.jpg', 10, 0, 1);
INSERT INTO file(disk_id, rel_path, path_key, name, size_bytes, inode, nlink)
VALUES (1, 'b.jpg', 'b.jpg', 'b.jpg', 10, 12345, 1);
PRAGMA user_version=8;
""")
c.commit()
c.close()
_keep = config.DB_PATH
db._conn = None
db.DB_PATH = old
config.DB_PATH = old
try:
    n_bk_before = len([b for b in db.list_backups() if f"pre-v{db.SCHEMA_VERSION}" in b["name"]])
    conn = db.init_db()
    ck("升級後是最新版", conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION)
    tabs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    ck("★ 爭議區的表與 file_version 都建好了",
       {"dispute", "dispute_member", "file_version"} <= tabs, str(sorted(tabs))[:200])
    ck("★ 觸發器建好了", "trg_file_content_changed" in tabs)
    nl = {r[0]: r[1] for r in conn.execute("SELECT name, nlink FROM file")}
    ck("★ Windows 那批「nlink=1 但 inode=0」改回 NULL（不知道）",
       nl.get("a.jpg") is None, str(nl))
    ck("inode 有值的不動", nl.get("b.jpg") == 1, str(nl))
    pre = [b for b in db.list_backups() if f"pre-v{db.SCHEMA_VERSION}" in b["name"]]
    ck("★ 升級前先做了一份永久備份", len(pre) == n_bk_before + 1
       and pre[0]["keep"], str([b["name"] for b in pre]))
    if pre:
        ok_v, why_v = db.verify_backup(pre[0]["path"], 8)
        ck("  那份備份是 v8 的、驗得過", ok_v, why_v)
    st = dz.rebuild()
    ck("升級上來的編目可以直接整理爭議區", isinstance(st, dict))
finally:
    db.close()
    db._conn = None
    db.DB_PATH = _keep
    config.DB_PATH = _keep
    db.connect()

ck.finish()
