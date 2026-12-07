"""第二輪測試：影片聯絡表、中斷續作、OOXML 作者、exiftool 常駐效能。"""
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from _bootstrap import ensure_fixture  # noqa: E402
ensure_fixture(_bootstrap.FIX + "/testdisk")   # 不再假設別人先跑過 make_fixture.py

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test2")


import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402


from diskorg import disks, scanner, volumes  # noqa: E402
from diskorg.probes import office, exif_session  # noqa: E402

MOUNT = _bootstrap.FIX + "/testdisk2"

# --- 造一個比較大的測試碟：100 張照片 + 幾支影片
shutil.rmtree(MOUNT, ignore_errors=True)
os.makedirs(f"{MOUNT}/照片/2023", exist_ok=True)
os.makedirs(f"{MOUNT}/影片", exist_ok=True)
from PIL import Image  # noqa: E402
for i in range(100):
    Image.new("RGB", (800, 600), (i * 2 % 255, 90, 160)).save(
        f"{MOUNT}/照片/2023/IMG_{i:04d}.jpg", quality=80)
os.system(f'ffmpeg -y -loglevel error -f lavfi -i testsrc=size=640x360:rate=25:duration=20 '
          f'-f lavfi -i sine=frequency=440:duration=20 -c:v libx264 -preset ultrafast '
          f'-c:a aac "{MOUNT}/影片/長片測試.mp4" 2>/dev/null')
shutil.copytree(_bootstrap.FIX + "/testdisk/文件", f"{MOUNT}/文件")

# --- 設定：影片縮圖門檻降到 0，讓聯絡表一定會產生
s = config.load_settings()
s["thumbs"]["video_min_mb"] = 0
s["thumbs"]["video_frames"] = 4
config.save_settings(s)

config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

v = volumes.Volume(mount=MOUNT, label="測試碟2", serial="TEST-0002",
                   filesystem="NTFS", drive_type="fixed",
                   capacity_bytes=1024**4, free_bytes=500 * 1024**3)
did = disks.register(v, "測試碟2", pool="main")

print("=" * 70)
print("A. 只走訪")
w = scanner.walk_disk(did, MOUNT)
print("  ", w)
pend = db.scalar("SELECT COUNT(*) FROM file WHERE probe_state='pending'", (), 0)
print("   待探測:", pend)

print("\nB. 探測 20 筆就停（模擬中斷 / 測速）")
t0 = time.time()
r1 = scanner.probe_disk(did, MOUNT, limit=20)
print("  ", r1, f"{time.time()-t0:.2f}s")
assert r1["done"] + r1["failed"] == 20, r1
assert r1["status"] == "interrupted", r1["status"]
d = disks.get_disk(did)
print("   碟狀態:", d["scan_state"], "（應該還是 probing）")

print("\nC. 繼續探測剩下的")
t0 = time.time()
r2 = scanner.probe_disk(did, MOUNT)
el = time.time() - t0
print("  ", r2, f"{el:.2f}s")
d = disks.get_disk(did)
print("   碟狀態:", d["scan_state"], "（應該變 done）")
assert d["scan_state"] == "done", d["scan_state"]
assert r2["left"] == 0

total = db.scalar("SELECT COUNT(*) FROM file", (), 0)
print(f"\n   共 {total} 檔，第二段 {r2['done']} 檔耗時 {el:.2f}s "
      f"→ 每檔 {el/max(1,r2['done']):.3f}s")

print("\nD. 影片聯絡表")
for r in db.q("SELECT rel_path, thumb_path, size_bytes FROM file"
              " WHERE kind='video'"):
    p = config.THUMB_DIR / (r["thumb_path"] or "")
    ok = r["thumb_path"] and p.exists()
    size = os.path.getsize(p) if ok else 0
    print(f"   {r['rel_path']}: thumb={'OK' if ok else '無'} {size:,} bytes")
    if ok:
        from PIL import Image as I
        with I.open(p) as im:
            print(f"     尺寸 {im.size}（4 格聯絡表應該是寬高比約 2:1 的拼圖）")

print("\nE. OOXML 內嵌作者")
d = office.probe(f"{MOUNT}/文件/報告/年度報告.docx", ".docx")
print("  ", d)
assert d and d["creator"] == "王小明", d
assert d["pages"] == 12, d
assert d["company"] == "某某公司", d
print("   OK：作者／頁數／公司都抓到了")

row = db.q1("SELECT o.creator, o.pages, o.company FROM doc_meta o"
            " JOIN file f ON f.file_id=o.file_id WHERE f.name='年度報告.docx'")
print("   DB 裡:", dict(row) if row else None)
assert row and row["creator"] == "王小明"

print("\nF. 照片縮圖數")
n = db.scalar("SELECT COUNT(*) FROM file WHERE thumb_path IS NOT NULL", (), 0)
print("   有縮圖的檔案:", n)
thumbs = list(config.THUMB_DIR.rglob("*.jpg"))
print("   實體縮圖檔:", len(thumbs))
assert n == len(thumbs), (n, len(thumbs))

print("\nG2. 聯絡表拼圖不會洩漏 file descriptor")
import glob as _glob  # noqa: E402
from diskorg.probes import thumbs as _th  # noqa: E402


def _fds():
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return -1


_shots = []
from PIL import Image as _I  # noqa: E402
for _i in range(4):
    _p = f"{MOUNT}/shot{_i}.jpg"
    _I.new("RGB", (320, 180), (_i * 60, 90, 120)).save(_p)
    _shots.append(_p)
_b = _fds()
for _ in range(150):
    _th._tile(_shots, f"{MOUNT}/sheet.jpg", 512, 78)
# 中途壞掉也不能洩漏
with open(f"{MOUNT}/bad.jpg", "wb") as _f:
    _f.write(b"not an image")
for _ in range(150):
    _th._tile(_shots[:2] + [f"{MOUNT}/bad.jpg"], f"{MOUNT}/sheet2.jpg", 512, 78)
_a = _fds()
print(f"   拼 300 次（含 150 次失敗）：fd {_b} → {_a}")
assert _b < 0 or _a <= _b + 2, (_b, _a)
for _p in _shots + [f"{MOUNT}/bad.jpg", f"{MOUNT}/sheet.jpg", f"{MOUNT}/sheet2.jpg"]:
    if os.path.exists(_p):
        os.remove(_p)

print("\nG. EXIF 常駐行程有沒有被正確關掉")
print("   session dead =", exif_session.session().dead,
      " proc =", exif_session.session().proc)

print("\nH. 重掃（第二次 walk 不應該重複建立）")
w2 = scanner.walk_disk(did, MOUNT)
total2 = db.scalar("SELECT COUNT(*) FROM file", (), 0)
print("  ", w2, "→ 檔案總數", total2)
assert total2 == total, (total, total2)
pend2 = db.scalar("SELECT COUNT(*) FROM file WHERE probe_state='pending'", (), 0)
print("   重掃後待探測:", pend2, "（沒改過檔案應該是 0）")
assert pend2 == 0

print("\nI. 改動一個檔案 → 應該自動標回 pending")
with open(f"{MOUNT}/文件/報告/筆記.txt", "a", encoding="utf-8") as f:
    f.write("新增一行\n")
scanner.walk_disk(did, MOUNT)
pend3 = db.scalar("SELECT COUNT(*) FROM file WHERE probe_state='pending'", (), 0)
print("   待探測:", pend3, "（應該是 1）")
assert pend3 == 1, pend3

db.close()
print("\n全部通過。")
