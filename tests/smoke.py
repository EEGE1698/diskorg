"""端到端煙霧測試：登記假碟 → 走訪 → 探測 → 報表。

v0.7.2 之前這支**一個 assert 都沒有、也沒有 sys.exit**——只有崩潰才會失敗，
跑完印個 DONE 就被當成通過，而且還要先手動建 fixture 才跑得起來。
現在自備 fixture，而且每一步都有斷言。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bootstrap import Checker, ensure_fixture  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test")


import diskorg.db as db          # noqa: E402
import diskorg.probes.thumbs as pt  # noqa: E402
import diskorg.report as report  # noqa: E402


from diskorg import disks, scanner, tools, volumes  # noqa: E402

MOUNT = ensure_fixture(sys.argv[1] if len(sys.argv) > 1 else _bootstrap.FIX + "/testdisk")
ck = Checker()

config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

print("=" * 70)
print("工具狀態")
for r in tools.status_report():
    print(f"  {r['label']:<22} {'OK ' if r['found'] else '缺 '} {r['version'][:40]}")

v = volumes.Volume(mount=MOUNT, label="測試碟", serial="TEST-0001",
                   filesystem="exFAT", drive_type="removable",
                   capacity_bytes=500 * 1024**3, free_bytes=200 * 1024**3)
did = disks.register(v, "測試碟-500GB", pool="media", is_portable=True,
                     media_type="CMR", notes="煙霧測試")
print(f"\n登記 disk_id={did}")
ck("登記拿得到 disk_id", isinstance(did, int) and did > 0, str(did))

print("\n" + "=" * 70)
res = scanner.scan(did, MOUNT)
print("\n結果:", res)
ck.section("端到端斷言")
ck("走訪有跑", "walk" in res and res["walk"]["files"] > 0,
   str(res.get("walk", {}).get("files")))
ck("走訪乾淨收尾", res["walk"]["status"] == "done", res["walk"]["status"])
ck("沒有目錄讀不到", res["walk"]["dir_errors"] == 0, str(res["walk"]["dir_errors"]))
ck("沒有寫不進資料庫的列", res["walk"]["bad_rows"] == 0, str(res["walk"]["bad_rows"]))
ck("探測有跑", "probe" in res and res["probe"]["done"] > 0,
   str(res.get("probe", {}).get("done")))
ck("★ 掃完是「已完成」", disks.get_disk(did)["scan_state"] == "done",
   disks.get_disk(did)["scan_state"])
_st = disks.disk_stats(did)
ck("待探測歸零", _st["pending"] == 0, str(_st["pending"]))
ck("編目檔數與走訪一致", _st["files"] == res["walk"]["files"],
   f'{_st["files"]} vs {res["walk"]["files"]}')
ck("有算出雜湊",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND quick_hash IS NOT NULL",
             (did,), 0) > 0)
ck("雜湊都有帶配方",
   db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND quick_hash IS NOT NULL"
             " AND (hash_algo IS NULL OR hash_kind IS NULL)", (did,), 0) == 0)

print("\n" + "=" * 70)
print("編目內容")
rows = db.q("""SELECT f.rel_path, f.kind, f.size_bytes, f.probe_state,
                      f.quick_hash, f.crc32, f.thumb_path,
                      m.duration_sec, m.width, m.height, m.audio_tracks,
                      i.camera_model, i.has_exif, i.gps_lat,
                      o.creator, o.pages,
                      a.format, a.entry_count
               FROM file f
               LEFT JOIN media_meta m ON m.file_id=f.file_id
               LEFT JOIN image_meta i ON i.file_id=f.file_id
               LEFT JOIN doc_meta  o ON o.file_id=f.file_id
               LEFT JOIN archive_meta a ON a.file_id=f.file_id
               ORDER BY f.rel_path""")
for r in rows:
    bits = [f"{r['size_bytes']:>9,}", f"{r['kind']:<9}", f"{r['probe_state']:<7}"]
    extra = []
    if r["duration_sec"]:
        extra.append(f"{r['duration_sec']:.1f}s {r['width']}x{r['height']} "
                     f"a={r['audio_tracks']}")
    if r["camera_model"]:
        extra.append(f"cam={r['camera_model']} gps={r['gps_lat']}")
    elif r["has_exif"] is not None:
        extra.append(f"exif={r['has_exif']}")
    if r["creator"]:
        extra.append(f"author={r['creator']} pages={r['pages']}")
    if r["format"]:
        extra.append(f"archive={r['format']} entries={r['entry_count']}")
    if r["thumb_path"]:
        extra.append("thumb✓")
    if r["crc32"]:
        extra.append(f"crc={r['crc32']}")
    print("  " + " ".join(bits) + "  " + r["rel_path"])
    if extra:
        print("             └─ " + " | ".join(extra))

print("\n" + "=" * 70)
print("資料夾彙總（前 12）")
for r in db.q("SELECT rel_path, depth, file_count, total_bytes, tree_files, tree_bytes"
              " FROM folder ORDER BY tree_bytes DESC LIMIT 12"):
    print(f"  L{r['depth']} {r['rel_path'] or '(根)':<45} "
          f"直屬 {r['file_count']:>3}/{r['total_bytes']:>9,}  "
          f"子樹 {r['tree_files']:>3}/{r['tree_bytes']:>9,}")

print("\n" + "=" * 70)
print("壓縮檔內容（測 §7 壓縮檔 vs 解壓資料夾）")
for r in db.q("SELECT f.rel_path, a.entry_path, a.entry_size, a.entry_crc"
              " FROM archive_entry a JOIN file f ON f.file_id=a.file_id"
              " WHERE a.is_dir=0 ORDER BY f.rel_path, a.entry_path"):
    print(f"  {r['rel_path']}  ->  {r['entry_path']}  "
          f"{r['entry_size']}  crc={r['entry_crc']}")

print("\n實體檔案的 CRC32（可與上面對照）")
for r in db.q("SELECT rel_path, size_bytes, crc32 FROM file"
              " WHERE rel_path LIKE '解壓後的資料夾%' ORDER BY rel_path"):
    print(f"  {r['rel_path']}  {r['size_bytes']}  crc={r['crc32']}")

print("\n" + "=" * 70)
print("重複預覽")
for r in report.quick_dupe_preview(10):
    print(f"  份數={r['n']} 大小={r['sz']:,} 可省={r['waste']:,} hash={r['quick_hash'][:12]}")

print("\n錯誤")
for e in report.scan_errors(20):
    print(f"  [{e['stage']}] {e['path']}: {e['message']}")

print("\n" + "=" * 70)
p = report.build_html(str(config.EXPORT_DIR / "報表.html"))
print("HTML:", p, os.path.getsize(p), "bytes")
ck("HTML 報表產得出來且不是空的", os.path.getsize(p) > 2000, str(os.path.getsize(p)))
_csvs = report.export_csvs()
for f in _csvs:
    print("CSV :", f, os.path.getsize(f), "bytes")
ck("CSV 至少三份（硬碟／檔案／資料夾）", len(_csvs) >= 3, str(len(_csvs)))
ck("每份 CSV 都有內容", all(os.path.getsize(f) > 50 for f in _csvs))
_snap = report.export_disk_snapshot(did)
print("快照:", _snap)
ck("快照產得出來", os.path.getsize(_snap) > 100, str(os.path.getsize(_snap)))

thumbs = list(config.THUMB_DIR.rglob("*.jpg"))
print(f"\n縮圖 {len(thumbs)} 張")
for t in thumbs:
    print("  ", t.relative_to(config.THUMB_DIR), os.path.getsize(t))

db.close()
ck.finish()
