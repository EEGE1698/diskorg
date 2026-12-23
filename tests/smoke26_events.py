"""磁碟事件必須依當時的分割表身分歸屬。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap
from diskorg import config

config = _bootstrap.isolate("test26")
from diskorg import db
from diskorg.health import winevent

config.ensure_dirs()
db.init_db()
FAIL = []


def check(name, condition):
    print(f"  {'PASS' if condition else 'FAIL'}  {name}")
    if not condition:
        FAIL.append(name)


def layout(guid_byte):
    raw = bytearray(24)
    raw[:4] = (1).to_bytes(4, "little")
    raw[8:24] = bytes([guid_byte]) * 16
    return raw.hex()


def connected(time, number, capacity, guid):
    return {"Time": time, "DiskNumber": number, "Capacity": capacity,
            "PartitionTable": layout(guid) if capacity else ""}


def error(time, number):
    return {"Time": time, "Id": 7, "Provider": "disk", "Level": "Error",
            "Message": f"磁碟 Harddisk{number} 發生錯誤"}


connections = [connected("2026-01-01T00:00:00.000", 1, 1000, 1),
               connected("2026-02-01T00:00:00.000", 1, 0, 0),
               connected("2026-02-02T00:00:00.000", 1, 2000, 2)]
old_err = error("2026-01-15T00:00:00.111", 1)
new_err = error("2026-02-03T00:00:00.222", 1)
owners = winevent.attribute([old_err, new_err], connections)
check("錯誤時接甲、現在接乙且編號同為 1", owners == [("disk", f"GPT:{__import__('uuid').UUID(bytes_le=bytes([1]) * 16)}", 1000),
      ("disk", f"GPT:{__import__('uuid').UUID(bytes_le=bytes([2]) * 16)}", 2000)])
check("缺少磁碟編號不能誤歸給磁碟", winevent.attribute([{"Time": old_err["Time"], "Message": "無編號錯誤"}], connections)[0][0] == "unknown")

three = [connected("2026-01-01T00:00:00.000", 2, 1000, 1),
         connected("2026-01-02T00:00:00.000", 2, 0, 0),
         connected("2026-01-03T00:00:00.000", 2, 2000, 2),
         connected("2026-01-04T00:00:00.000", 2, 0, 0),
         connected("2026-01-05T00:00:00.000", 2, 3000, 3)]
check("同一編號依拔除紀錄切成三顆", len(winevent.connection_intervals(three)) == 3)
gap = [connected("2026-01-01T00:00:00.000", 4, 1000, 1), connected("2026-01-01T00:01:00.000", 4, 0, 0),
       connected("2026-01-01T00:01:02.000", 4, 2000, 2)]
check("換碟空檔的錯誤：剛拔掉一顆又接上一顆，不猜是哪一顆",
      winevent.attribute([error("2026-01-01T00:01:01.000", 4)], gap)[0][0] == "unknown")
check("  前面沒有別顆時，接上前一秒內的錯誤算這一顆",
      winevent.attribute([error("2026-01-01T00:01:01.000", 4)],
                         [connected("2025-12-01T00:00:00.000", 9, 1, 9)] + gap[2:])[0][0] == "disk")
uncertain = [connected("2026-01-01T00:00:00.000", 3, 1000, 1),
             connected("2026-01-02T00:00:00.000", 3, 2000, 2)]
check("沒有拔除且身分改變時區間不明", winevent.attribute([error("2026-01-01T12:00:00.000", 3)], uncertain)[0][0] == "unknown")
check("事件早於接碟紀錄", winevent.attribute([error("2025-12-31T23:59:59.000", 1)], connections)[0][0] == "unknown")
check("接碟查詢失敗", winevent.attribute([old_err], connections, False)[0][0] == "unknown")
saved_query = winevent._query
winevent._query = lambda days=180: {"events": [], "connections": [], "ok": False}
failed_query = winevent.collect("x", 1000)
winevent._query = saved_query
check("錯誤查詢失敗不會當成沒有錯誤", failed_query["query_ok"] is False
      and failed_query["attributable"] is False and failed_query["count"] == 0)
winevent._cache = {"events": [], "connections": [], "ok": True}
check("table_id 空不會當成沒有錯誤", winevent.collect("", 1000)["attributable"] is False)

winevent._cache = {"events": [], "connections": connections, "ok": True}
empty = winevent.collect(f"GPT:{__import__('uuid').UUID(bytes_le=bytes([2]) * 16)}", 2000)
check("查詢成功但沒有錯誤", empty["count"] == 0 and empty["attributable"] is True and empty["query_ok"] is True)

winevent._cache = {"events": [old_err], "connections": connections, "ok": True}
missed = winevent.collect(f"GPT:{__import__('uuid').UUID(bytes_le=bytes([2]) * 16)}", 2000)
found = winevent.collect(f"GPT:{__import__('uuid').UUID(bytes_le=bytes([1]) * 16)}", 1000)
check("舊錯誤不計到現在接著的乙、而計到當時的甲", missed["count"] == 0 and found["count"] == 1)

# 使用全新假資料庫列驗證重新歸屬；舊 disk_id 不再作為查詢依據。
db.execute("INSERT INTO disk(nickname) VALUES('甲')")
first_id = db.scalar("SELECT last_insert_rowid()")
db.execute("INSERT INTO disk(nickname) VALUES('乙')")
second_id = db.scalar("SELECT last_insert_rowid()")
db.executemany("INSERT INTO disk_event(disk_id,disk_number,time_created,event_id,provider,level,message) VALUES(?,?,?,?,?,?,?)",
               [(first_id, 1, new_err["Time"], 7, "disk", "Error", new_err["Message"])])
before = db.scalar("SELECT COUNT(*) FROM disk_event")
winevent._cache = {"events": [old_err, new_err], "connections": connections, "ok": True}
ids = [f"GPT:{__import__('uuid').UUID(bytes_le=bytes([n]) * 16)}" for n in (1, 2)]
old_pk = db.scalar("SELECT event_pk FROM disk_event WHERE time_created=?", (old_err["Time"],))
db.execute("UPDATE disk_event_attribution SET disk_id=?,status='disk',detail=? WHERE event_pk=?",
           (second_id, "舊版錯誤歸屬", old_pk))
winevent.rebuild_attribution([(first_id, ids[0], 1000), (second_id, ids[1], 2000)])
check("重建後舊的錯誤歸屬消失且甲乙各一筆", len(winevent.recent_for_disk(first_id)) == 1
      and len(winevent.recent_for_disk(second_id)) == 1
      and db.scalar("SELECT disk_id FROM disk_event_attribution WHERE event_pk=?", (old_pk,)) == first_id)
winevent.rebuild_attribution([(first_id, ids[0], 1000), (second_id, ids[1], 2000)])
check("重跑結果一致且 disk_event 筆數不變", db.scalar("SELECT COUNT(*) FROM disk_event") == before
      and db.scalar("SELECT COUNT(*) FROM disk_event_attribution WHERE status='disk'") == 2)

# PowerShell 那一段用假的 Get-WinEvent 真的跑一次：假資料測不出「整批事件被當成一筆」
if winevent.IS_WINDOWS:
    from unittest.mock import patch
    fake = r"""
function Get-WinEvent($FilterHashtable, $MaxEvents) {
  if ($FilterHashtable.LogName -eq 'System') {
    1..3 | ForEach-Object { [pscustomobject]@{Id=7; ProviderName='disk'; LevelDisplayName='E'
      TimeCreated=[datetime]'2026-01-15T00:00:00'; Message='Harddisk1'} }
  } else {
    $x = '<Event><EventData><Data Name="DiskNumber">1</Data><Data Name="Capacity">1000</Data><Data Name="PartitionTable">00</Data></EventData></Event>'
    1..2 | ForEach-Object { $o = [pscustomobject]@{Id=1006; TimeCreated=[datetime]'2026-01-01T00:00:00'}
      $o | Add-Member -PassThru ScriptMethod ToXml ([scriptblock]::Create("'$x'")) }
  }
}
"""
    winevent.clear_cache()
    with patch.object(winevent, "_PS", fake + winevent._PS):
        got = winevent._query()
    check("★ PowerShell 查詢真的跑一次：3 筆錯誤、2 筆接碟紀錄各自分開",
          got["ok"] and len(got["events"]) == 3 and len(got["connections"]) == 2
          and got["connections"][0]["Capacity"] == 1000)
    winevent.clear_cache()
    with patch.object(winevent, "_PS", "function Get-WinEvent { throw '模擬：沒有權限' }\n" + winevent._PS):
        got = winevent._query()
    check("★ 查詢真的失敗：說得出是失敗，不是「沒有錯誤」", got["ok"] is False)
    winevent.clear_cache()

db.close()
print("\n" + ("全部通過" if not FAIL else f"失敗：{FAIL}"))
sys.exit(1 if FAIL else 0)
