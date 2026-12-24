"""v9 → v10：舊編目升級、每次認碟都記一列、以前歸錯的健檢結果重算、一行提醒。"""
from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("upg10")
from diskorg import db, disks, health, identity, identity_v2, volumes  # noqa: E402
from diskorg.health import smartctl, verdict, winevent  # noqa: E402

ck = _bootstrap.Checker("smoke24：升級到 v10、身分紀錄、健檢重算")
config.ensure_dirs()

GUIDS: dict = {}
PLUGGED: list = []
identity.volume_guid_for = lambda m: GUIDS.get(str(m), "")
disks.list_volumes = lambda: list(PLUGGED)
volumes.list_volumes = lambda: list(PLUGGED)
smartctl.read_for_disk = lambda *a, **k: None
SIZE = 500107862016


def vol(mount, serial, guid, sig, label="", **extra):
    GUIDS[mount] = guid
    x = {"disk_serial": "BRIDGE-1", "partition_style": "MBR", "disk_signature": str(sig),
         "disk_size": SIZE, "disk_number": 1, "partition_offset": 1048576,
         "partition_size": SIZE - 1048576, "partition_guid": "", "cluster_bytes": 4096, **extra}
    return volumes.Volume(mount=mount, label=label, serial=serial, filesystem="NTFS",
                          drive_type="fixed", capacity_bytes=5 * 10 ** 11, free_bytes=10 ** 11,
                          model="FAKE BRIDGE", bus_type="USB",
                          extra={k: v for k, v in x.items() if v is not None})


# ---- 做一份真正的 v9 編目：把 v10 新增的表和欄位拿掉
NEW = {"disk": ("table_id", "disk_bytes", "partition_offset", "health_stale",
                "scanned_used_bytes"),
       "disk_health": ("superseded_at",)}
c = sqlite3.connect(str(config.DB_PATH))
c.executescript(db.SCHEMA_SQL)
c.executescript("DROP TABLE disk_identity_observation; DROP TABLE disk_event_attribution;")
for table, cols in NEW.items():
    for col in cols:
        c.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
for i, name in ((1, "甲"), (2, "乙")):
    c.execute("INSERT INTO disk(disk_id,nickname,volume_guid,volume_serial,volume_label,"
              "capacity_bytes,disk_serial,health_verdict) VALUES(?,?,?,?,?,?,'BRIDGE-1','danger')",
              (i, name, f"{{G{i}}}", f"V{i}", name, 5 * 10 ** 11))
    c.execute("INSERT INTO disk_health(disk_id,checked_at,source,win_event_errors,verdict,reasons)"
              " VALUES(?,'2026-06-01T10:00:00','none',2,'danger','[\"舊的理由\"]')", (i,))
    for n in range(3):
        c.execute("INSERT INTO file(disk_id,rel_path,path_key,name,size_bytes,inode,nlink)"
                  " VALUES(?,?,?,?,?,1,1)", (i, f"f{n}", f"f{n}", f"f{n}", n))
# 兩顆都是 1 號，舊版把錯誤全記在乙名下
BAD = datetime.now().replace(microsecond=0) - timedelta(days=90)
c.execute("INSERT INTO disk_event(disk_id,disk_number,time_created,event_id,provider,message)"
          " VALUES(2,1,?,7,'disk','Harddisk1')", (BAD.isoformat(),))
c.execute("PRAGMA user_version=9")
c.commit()
c.row_factory = sqlite3.Row
OLD = {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")]
       for t in ("disk", "file", "disk_health", "disk_event")}
OLD_COLS = {t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")] for t in OLD}
c.close()

ck.section("A) 升級")
db.init_db()
for t, rows in OLD.items():
    now = [tuple(r) for r in db.q(f"SELECT {','.join(OLD_COLS[t])} FROM {t} ORDER BY 1")]
    ck(f"★ {t}：筆數和每一欄的內容都跟升級前一樣", now == rows, f"{len(now)}/{len(rows)}")
pre = [b for b in db.list_backups() if f"pre-v{db.SCHEMA_VERSION}" in b["name"]]
ck("★ 升級前先做了一份永久備份，而且驗得過",
   len(pre) == 1 and pre[0]["keep"] and db.verify_backup(pre[0]["path"], 9)[0], str(pre))
ck("有事件錯誤的健檢結果標成要重算",
   [d["health_stale"] for d in disks.list_disks()] == [1, 1])
db.close()
db.init_db()
ck("再開一次不會重複升級", len([b for b in db.list_backups() if f"pre-v{db.SCHEMA_VERSION}" in b["name"]]) == 1)

ck.section("B) 還沒接上硬碟：先把來源不明的錯誤拿掉")
CONN: list = []
EVENTS = [{"Time": BAD.isoformat() + ".000", "Id": 7, "Provider": "disk", "Level": "E",
           "Message": r"\Device\Harddisk1\DR1"}] * 2


def layout(sig):
    return ((0).to_bytes(4, "little") + bytes(4) + sig.to_bytes(4, "little") + bytes(12)).hex()


def plug(when, sig, size=SIZE):
    return {"Time": when.isoformat() + ".000", "DiskNumber": 1, "Capacity": size,
            "PartitionTable": layout(sig) if size else ""}


# 出錯那時接的是甲（簽章 101），現在接的是乙（簽章 102），編號都是 1
winevent._query = lambda days=180: {"ok": True, "events": EVENTS, "connections": [
    plug(BAD - timedelta(hours=1), 101), plug(BAD + timedelta(hours=1), 0, 0),
    plug(BAD + timedelta(days=80), 102)]}
ck("兩顆都重算了", health.refresh_stale() == [1, 2])
ck("★ 沒有證據就不說「建議備份」，也不說正常",
   [d["health_verdict"] for d in disks.list_disks()] == ["unknown", "unknown"])
ck("★ 舊紀錄還在，標上已被取代",
   db.scalar("SELECT COUNT(*) FROM disk_health WHERE verdict='danger'"
             " AND superseded_at IS NOT NULL") == 2)
ck("還在等分割表：不會每次開程式都重算一遍", health.refresh_stale() == [])

ck.section("C) 接上之後補識別資料，錯誤算到對的那一顆")
PLUGGED[:] = [vol("M1:", "V1", "{G1}", 101, "甲"), vol("M2:", "V2", "{G2}", 102, "乙")]
known, unknown, suspect = disks.match_online()
ck("★ 舊登記靠磁碟區 GUID 認得，分割表識別碼補上了",
   len(known) == 2 and [d["table_id"] for d in disks.list_disks()]
   == ["MBR:00000065", "MBR:00000066"], str((unknown, suspect)))
health.refresh_stale()
a, b = disks.list_disks()
ck("★ 甲（出錯時接著的）算得到 2 筆、三個月前的 → 有過紀錄",
   health.latest(1)["win_event_errors"] == 2 and verdict.label(a["health_verdict"]) == "有過紀錄")
ck("★ 乙（現在接著、編號相同）0 筆、不再是建議備份",
   health.latest(2)["win_event_errors"] == 0 and b["health_verdict"] == "unknown")
ck("★ 舊版記在乙名下的那筆事件，現在查甲才看得到",
   len(winevent.recent_for_disk(1)) == 1 and not winevent.recent_for_disk(2))
ck("重算完就不再重算", health.refresh_stale() == [])
line = verdict.reminder(a["health_verdict"], health.parse_reasons(health.latest(1)))
ck("★ 提醒只有一行、寫日期和事實",
   line == f"{BAD.month}/{BAD.day} 曾有壞區塊紀錄，重要檔案請另存一份", line)
ck("  乙沒有要提醒的", verdict.reminder(b["health_verdict"], []) == "")

ck.section("D) 查不到事件記錄時，不拿「不知道」蓋掉原本的判定")
ok_query = winevent._query
disks.update_disk(1, health_stale=1)
winevent._query = lambda days=180: {"ok": False, "events": [], "connections": []}
ck("★ 不重算、判定不變、之後還會再試",
   health.refresh_stale() == [] and disks.get_disk(1)["health_verdict"] == "watch"
   and disks.get_disk(1)["health_stale"] == 1)
snap = health.check_disk(1, "M1:", quiet=True)
ck("  手動健檢：說這一項沒有結論，錯誤數是「不知道」不是 0",
   snap["win_event_errors"] is None and any("沒有結論" in r for r in snap["reasons"]))
winevent._query = ok_query

ck.section("E) 壞區塊的時間：30 天內建議備份，更早只是有過紀錄")
for days, want in ((1, "danger"), (29, "danger"), (31, "watch"), (300, "watch")):
    t = datetime.now() - timedelta(days=days)
    v, _r = verdict.judge({"win_event_errors": 1, "checked_at": db.now_iso(),
                           "_events": [{"Id": 7, "Time": t.isoformat()}]})
    ck(f"  {days} 天前 → {verdict.label(want)}", v == want, v)
v, _r = verdict.judge({"source": "smartctl", "pending": 1, "smart_ok": 1})
ck("  SMART 現在有讀不出來的磁區 → 建議備份", v == "danger")
ck("  四種說法和沒做過的說法", [verdict.label(x) for x in ("good", "watch", "danger", "unknown", None)]
   == ["正常", "有過紀錄", "建議備份", "無法讀取", "未健檢"])

ck.section("F) 每次認碟都記一列，讀不到的留空")
db.execute("DELETE FROM disk_identity_observation")
PLUGGED[:] = [vol("M1:", "V1", "{G1}", 101, "甲", drive_serial="FAKE-DRIVE-1")]
disks.match_online()
row = dict(db.q1("SELECT * FROM disk_identity_observation"))
WANT = {"disk_id": 1, "status": "known", "partition_style": "MBR", "table_id": "MBR:00000065",
        "disk_bytes": SIZE, "volume_guid": "{G1}", "volume_serial": "V1",
        "volume_bytes": 5 * 10 ** 11, "filesystem": "NTFS", "label": "甲", "cluster_bytes": 4096,
        "drive_serial": "FAKE-DRIVE-1", "adapter_serial": "BRIDGE-1",
        "adapter_model": "FAKE BRIDGE", "adapter_bus": "USB", "physical_disk": "1"}
bad = {k: (row[k], w) for k, w in WANT.items() if row[k] != w}
ck("★ 每個欄位都寫進去而且值正確", not bad and "1048576" in row["partition_layout"], str(bad))
PLUGGED[:] = [vol("M1:", "V1", "{G1}", None, "甲", partition_style=None, disk_size=None,
                  partition_offset=None, partition_size=None, partition_guid=None,
                  cluster_bytes=None, disk_serial=None, disk_number=None)]
disks.match_online()
rows = db.q("SELECT * FROM disk_identity_observation ORDER BY observation_id")
EMPTY = ("partition_style", "table_id", "disk_bytes", "partition_layout", "cluster_bytes",
         "drive_serial", "adapter_serial", "physical_disk")
ck("★ 第二次多一列、各有時間；讀不到的是空的，不沿用上一次",
   len(rows) == 2 and all(r["observed_at"] for r in rows)
   and all(rows[1][k] is None for k in EMPTY), str(dict(rows[1])))
ck("  登記裡原本讀到的不會因為這次讀不到就被清掉", disks.get_disk(1)["table_id"] == "MBR:00000065")
n = len(rows)
disks.match_online(write=False)
ck("  純顯示的畫面不寫入", db.scalar("SELECT COUNT(*) FROM disk_identity_observation") == n)

ck.section("G) 只在磁碟區 GUID 相符時才補分割表識別碼")
db.execute("UPDATE disk SET table_id=NULL, disk_bytes=NULL WHERE disk_id=2")
PLUGGED[:] = [vol("M2:", "V2", "{OTHER}", 999, "乙")]
known, unknown, suspect = disks.match_online()
ck("★ 只有卷序號和標籤像：無法確定、不補",
   not known and len(suspect) == 1 and not disks.get_disk(2)["table_id"])
PLUGGED[:] = [vol("M2:", "V2", "{G2}", 102, "乙")]
disks.match_online()
ck("★ GUID 相符：補上", disks.get_disk(2)["table_id"] == "MBR:00000066")

ck.section("G2) 整顆複製出來、兩顆都登記過：分不出錯誤是哪一顆的，就不算在任何一顆頭上")
c1 = disks.register(vol("C1:", "VC", "{C1}", 101), "原碟")
db.execute("UPDATE disk SET table_id=NULL WHERE disk_id=1")      # 甲的簽章也是 101，先拿開
n1 = health.check_disk(c1, "C1:", quiet=True)["win_event_errors"]
c2 = disks.register(vol("C2:", "VC", "{C2}", 101), "複製碟")
snaps = [health.check_disk(i, m, quiet=True) for i, m in ((c1, "C1:"), (c2, "C2:"))]
ck("★ 只有一顆時算得到 2 筆；出現分不開的第二顆之後，兩顆都說沒有結論",
   n1 == 2 and [x["win_event_errors"] for x in snaps] == [None, None]
   and not winevent.recent_for_disk(c1) and not winevent.recent_for_disk(c2), str((n1, snaps)))
c3 = vol("C3:", "VP", "{C3}", 102, partition_offset=9 * 10 ** 9)
disks.register(c3, "乙的第二個分割區")
ck("  同一顆硬碟的兩個分割區不算複製碟，照樣查得到",
   health.check_disk(2, "M2:", quiet=True)["win_event_errors"] == 0)

ck.section("G3) 開掃前的最後一關：分割表或整顆容量不同就停")
PLUGGED[:] = [vol("M2:", "V2", "{G2}", 102, "乙")]
ck("  一樣：放行", disks.table_mismatch(disks.get_disk(2), "M2:") is None)
PLUGGED[:] = [vol("M2:", "V2", "{G2}", 103, "乙")]
ck("★ 分割表不同：停", "分割表" in (disks.table_mismatch(disks.get_disk(2), "M2:") or ""))
PLUGGED[:] = [vol("M2:", "V2", "{G2}", 102, "乙", disk_size=SIZE * 2)]
ck("★ 整顆容量不同：停", "容量" in (disks.table_mismatch(disks.get_disk(2), "M2:") or ""))

ck.section("H) 換轉接器、封存、網路磁碟機")
PLUGGED[:] = [vol("M2:", "V2", "{G2}", 102, "乙", disk_serial="BRIDGE-9")]
ck("★ 同一顆換了轉接器照樣認得", [d["disk_id"] for d, _v in disks.match_online()[0]] == [2])
disks.archive_catalog(2, backup=False)
ck("★ 封存過舊清單之後，原碟還是認得（封存的那筆不會跟它搶）",
   [d["disk_id"] for d, _v in disks.match_online()[0]] == [2])
twin = disks.judge_volume(vol("M9:", "V9", "{G9}", 909, "乙"))
ck("★ 只是標籤和容量像：請使用者選的時候只列現用的那筆，不列封存的舊清單",
   twin["status"] == "uncertain" and [c["disk_id"] for c in twin["candidates"]] == [2],
   str([(c["disk_id"], c["why"]) for c in twin["candidates"]]))
net = volumes.Volume(mount="N:", label="共用", serial="NET-1", filesystem="NTFS",
                     drive_type="network", capacity_bytes=10 ** 12)
nid = disks.register(net, "網路碟")
PLUGGED[:] = [net]
ck("★ 永遠讀不到 GUID 和分割表的磁碟區，跟以前一樣用卷序號認",
   [d["disk_id"] for d, _v in disks.match_online()[0]] == [nid])

bare = {"partition_style": None, "disk_size": None, "partition_offset": None}
hid = disks.register(vol("P:", "PS", "", None, "實體", **bare), "讀不到識別的硬碟")
PLUGGED[:] = [vol("P:", "PS", "", None, "實體", **bare)]
known, unknown, suspect = disks.match_online()
ck("★ 知道是實體硬碟、卻只剩卷序號相同：不自動放行，要問使用者",
   not known and not unknown and suspect[0][0]["disk_id"] == hid)

ck.section("I) 還沒建檔就先健檢，建檔之後才存")


def everything():
    return [[tuple(r) for r in db.q(f"SELECT * FROM {t}")] for t in
            ("disk", "disk_health", "disk_event", "disk_event_attribution",
             "disk_identity_observation")]


winevent._query = lambda days=180: {
    "ok": True, "connections": [plug(BAD - timedelta(days=3), 777)],
    "events": [{**EVENTS[0], "Time": (BAD - timedelta(days=2)).isoformat() + ".000"}]}
fresh = vol("F1:", "VF", "{F1}", 777, "新碟")
PLUGGED[:] = [fresh]
before = everything()
snap = health.check_volume(fresh, quiet=True)
ck("★ 查得到這顆的 1 筆錯誤，而且完全沒寫資料庫",
   snap["win_event_errors"] == 1 and snap["verdict"] == "watch" and everything() == before,
   str(snap["reasons"]))
fid = disks.register(fresh, "新碟")
other = disks.register(vol("F2:", "VG", "{F2}", 888, "別顆"), "別顆")
ck("★ 建檔後存進去；別顆不會被存到",
   health.adopt(fid, snap) and health.latest(fid)["win_event_errors"] == 1
   and disks.get_disk(fid)["health_verdict"] == "watch"
   and not health.adopt(other, snap) and health.latest(other) is None)
ck("  已經有健檢紀錄的不會再被蓋一次", not health.adopt(fid, snap))

db.close()
sys.exit(ck.finish())
