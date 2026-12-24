"""磁碟區接上後的事實整理：辨識分類、比較欄位與第一層資料夾。"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("arrive")
from diskorg import arrive, db, disks, identity, volumes  # noqa: E402

ck = _bootstrap.Checker("smoke29：接上磁碟區後整理事實")
config.ensure_dirs()
db.init_db()

GUIDS: dict[str, str] = {}
identity.volume_guid_for = lambda mount: GUIDS.get(str(mount), "")
TABLE = 12345
SIZE = 500_000_000_000


def vol(mount="E:\\", serial="VOL-0001", guid="{ARRIVE-A}", sig=TABLE,
        label="資料碟", free=300_000_000_000, read_status="ok",
        win32_error=None, **extra):
    GUIDS[mount] = guid
    details = {"partition_style": "MBR", "disk_signature": str(sig),
               "disk_size": SIZE, "disk_number": 7, "partition_offset": 1_048_576,
               "drive_serial": "DRIVE-REAL-1", "disk_serial": "BRIDGE-1",
               **extra}
    return volumes.Volume(mount=mount, label=label, serial=serial, filesystem="NTFS",
                          drive_type="fixed", capacity_bytes=500_000_000_000,
                          free_bytes=free, extra=details, read_status=read_status,
                          win32_error=win32_error)


registered = vol()
did = disks.register(registered, "測試碟")
db.execute("INSERT INTO folder(disk_id,rel_path,path_key,parent_path,name,depth) "
           "VALUES(?, '文件', '文件', '', '文件', 1)", (did,))
disks.update_disk(did, scan_state="done", walk_status="done",
                  scan_completed_at="2026-12-24T12:30:00", free_bytes=300_000_000_000,
                  scanned_used_bytes=200_000_000_000)


def snapshot():
    tables = [row["name"] for row in db.q(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name")]
    return [(name, [tuple(row) for row in db.q(f'SELECT * FROM "{name}"')])
            for name in tables]


ck.section("A) 每一種分類、尚未掃描與資料庫純查詢")
before = snapshot()
new = arrive.classify(vol(mount="F:\\", serial="VOL-NEW", guid="{ARRIVE-NEW}", sig=999,
                          label="新碟", drive_serial="DRIVE-NEW"), [])
ck("未登記磁碟區是 new", new.kind == "new")
uncertain_vol = vol(mount="G:\\", serial="VOL-0001", guid="", sig=0,
                    label="資料碟", drive_serial=None, disk_number=None,
                    partition_style=None, disk_signature=None, disk_size=None,
                    partition_offset=None)
uncertain = arrive.classify(uncertain_vol, [uncertain_vol])
ck("只有弱依據時是 uncertain 並列出候選", uncertain.kind == "uncertain"
   and did in uncertain.candidates, str(uncertain.candidates))
known = arrive.classify(registered, [registered])
ck("已完成掃描的磁碟區是 known 並列日期", known.kind == "known"
   and known.disk_id == did and "上次掃描 12/24" in known.facts, str(known.facts))
ck("classify 前後資料庫內容完全相同", snapshot() == before)
unscanned_id = disks.register(vol(mount="H:\\", serial="VOL-NEVER",
                                   guid="{ARRIVE-NEVER}", sig=8765,
                                   drive_serial="DRIVE-NEVER", disk_number=8), "未掃描碟")
never_vol = vol(mount="H:\\", serial="VOL-NEVER", guid="{ARRIVE-NEVER}", sig=8765,
                drive_serial="DRIVE-NEVER", disk_number=8)
never = arrive.classify(never_vol, [never_vol])
ck("只登記過的磁碟區仍是 known", never.kind == "known" and never.disk_id == unscanned_id
   and never.facts == ["尚未掃描"], str(never.facts))
disks.update_disk(did, scan_state="interrupted", walk_status="done")
unfinished = arrive.classify(registered, [registered])
ck("未完成掃描是 unfinished", unfinished.kind == "unfinished"
   and "上次掃描沒有完成" in unfinished.facts)
disks.update_disk(did, scan_state="done", walk_status="done")
locked_vol = vol(read_status="locked", win32_error=0x80310000)
locked = arrive.classify(locked_vol, [locked_vol])
ck("上鎖磁碟區是 locked", locked.kind == "locked" and "E: 已上鎖,解鎖後會自動辨識" in locked.facts)
bad_vol = vol(read_status="unreadable", win32_error=5)
unreadable = arrive.classify(bad_vol, [bad_vol])
ck("讀不到的磁碟區是 unreadable", unreadable.kind == "unreadable"
   and "錯誤碼 5" in unreadable.facts[0])
state = snapshot()
arrive.classify(registered, [registered])
ck("其他 classify 呼叫也不改資料庫", snapshot() == state)

ck.section("B) 已用空間三種說法與同一顆硬碟的其他分割區")
more = arrive.classify(vol(free=250_000_000_000), [])
less = arrive.classify(vol(free=350_000_000_000), [])
same = arrive.classify(vol(free=300_050_000_000), [])
ck("已用空間增加", any("已用空間比上次掃描多" in fact for fact in more.facts), str(more.facts))
ck("已用空間減少", any("已用空間比上次掃描少" in fact for fact in less.facts), str(less.facts))
ck("100 MB 內寫沒有明顯變化", "已用空間沒有明顯變化" in same.facts, str(same.facts))
disks.touch_seen(did, vol(free=250_000_000_000))
again = arrive.classify(vol(free=250_000_000_000), [])
ck("★ 接上時更新過登記的剩餘空間，還是跟上次掃描比", any("已用空間比上次掃描多" in f for f in again.facts),
   str(again.facts))
disks.touch_seen(did, vol())
disks.update_disk(did, scanned_used_bytes=None)
ck("  以前的掃描沒記過已用空間：不比，也不亂說", not any("已用空間" in f for f in arrive.classify(vol(), []).facts))
disks.update_disk(did, scanned_used_bytes=200_000_000_000)
partition = vol(mount="J:\\", serial="VOL-2", guid="{ARRIVE-B}", sig=TABLE,
                partition_offset=200_000_000_000)
joined = arrive.classify(registered, [registered, partition])
ck("同硬碟號與分割表的其他掛載點會列出", joined.same_disk == [partition])

ck.section("C) 比較欄位、硬碟本身序號與資料夾結果")
rows = arrive.compare(registered, did, ["文件"])
ck("比較欄位順序固定", [row[0] for row in rows]
   == ["容量", "已用空間", "標籤", "硬碟序號", "最上層資料夾", "上次掃描日期"])
ck("同一筆資料的四項相同", all(rows[i][3] == "相同" for i in (0, 1, 2, 3, 4)))
ck("日期永遠無法比對且現在欄為破折號", rows[5][2:] == ("－", "無法比對"))
bridge_only = vol(drive_serial=None)
bridge_rows = arrive.compare(bridge_only, did, ["文件"])
ck("不拿相同的轉接器序號當硬碟序號", bridge_rows[3][2:] == ("讀不到", "無法比對"))
ck("資料夾完全相同", arrive.compare(registered, did, ["文件"])[4][3] == "相同")
ck("資料夾完全不同", arrive.compare(registered, did, ["相片"])[4][3] == "不同")
ck("資料夾部分相同", arrive.compare(registered, did, ["文件", "相片"])[4][3] == "部分相同")
ck("現在資料夾讀不到", arrive.compare(registered, did, None)[4][3] == "無法比對")
long_names = [f"目錄{i}" for i in range(7)]
shown = arrive.compare(registered, did, long_names)[4][2]
ck("資料夾兩邊最多列五個並標示剩餘數", "等 2 個" in shown and "目錄5" not in shown)

ck.section("D) 只讀第一層資料夾，跳過隱藏與系統項目")
mount = Path(_bootstrap.SANDBOX) / "arrive_mount"
shutil.rmtree(mount, ignore_errors=True)
mount.mkdir(parents=True)
(mount / "頂層").mkdir()
(mount / ".隱藏").mkdir()
(mount / "$RECYCLE.BIN").mkdir()
(mount / "System Volume Information").mkdir()
(mount / "檔案.txt").write_text("資料", encoding="utf-8")
try:
    (mount / "連結").symlink_to(mount / "頂層", target_is_directory=True)
except (OSError, NotImplementedError):
    pass
ck("只回傳一般最上層資料夾", arrive.top_folders(str(mount)) == ["頂層"],
   str(arrive.top_folders(str(mount))))
ck("無法讀取掛載點回傳 None", arrive.top_folders(str(mount / "missing")) is None)

ck.section("容易誤導的情況")
disks.update_disk(did, scan_state="incomplete", walk_status="done")
db.execute("INSERT INTO file(disk_id,rel_path,path_key,name,size_bytes,probe_state)"
           " VALUES(?,'壞.jpg','壞.jpg','壞.jpg',1,'failed')", (did,))
got = arrive.classify(vol(), [])
ck("★ 走完了只是有檔案讀不到：不說沒掃完，說有幾個讀不到",
   got.kind == "known" and "上次掃描有 1 個檔案讀不到" in got.facts, str(got.facts))
disks.update_disk(did, scan_completed_at=None)
got = arrive.classify(vol(), [])
ck("  從來沒有完整掃完過的，也不會說成尚未掃描",
   got.kind == "known" and "尚未掃描" not in got.facts, str(got.facts))
disks.update_disk(did, scan_state="offline", walk_status="offline", active=0)
got = arrive.classify(vol(), [])
ck("  掃到一半拔掉：沒掃完；停用的有註明",
   got.kind == "unfinished" and got.facts == ["已停用", "上次掃描沒有完成"], str(got.facts))
manual = disks.register_manual("手動建檔")
rows = {r[0]: r for r in arrive.compare(vol(), manual, ["文件"])}
ck("★ 登記那邊沒資料（沒填容量、沒掃過）：無法比對，不說不同",
   rows["容量"][3] == rows["最上層資料夾"][3] == "無法比對"
   and rows["最上層資料夾"][1] == "尚未掃描", str(rows))
seen = []
real, disks.judge_volume = disks.judge_volume, lambda *a, **k: seen.append(1)
arrive.classify(vol(read_status="locked"), [])
disks.judge_volume = real
ck("  上鎖的硬碟不去判定是哪一顆", not seen)

db.close()
sys.exit(ck.finish())
