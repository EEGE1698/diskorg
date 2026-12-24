"""Windows 事件記錄裡的磁碟錯誤。

為什麼需要這個：USB 外接盒常常不把 SMART 傳出去，碟本身「無可奉告」。
但作業系統實際跟碟溝通時發生的逾時、重試、壞區塊，都會留在系統事件記錄裡。
外接碟讀不到 SMART 時，這往往是唯一的客觀證據。

錯誤訊息只寫「Harddisk 幾號」，而外接碟幾乎都是 1 號。以前只看編號，
幾個月前別顆碟的壞區塊會算到現在接著的每一顆頭上。所以要配合接碟紀錄
（Partition/Diagnostic 事件 1006）查出「那個時間點，那個編號是哪一顆」；
查不出來就說查不出來，不猜。

只讀，不改任何東西。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from .. import db, identity_v2, tools
from ..config import IS_WINDOWS

# 值得注意的事件（其餘一律忽略，免得雜訊蓋過訊號）
EVENT_MEANING = {
    7: "裝置有壞區塊（bad block）", 9: "裝置沒有在逾時內回應",
    11: "控制器錯誤", 15: "裝置尚未就緒", 51: "分頁作業期間發生錯誤",
    52: "SMART 預測此碟即將故障", 55: "檔案系統結構損毀（NTFS）",
    98: "磁碟區中繼資料損毀", 129: "重設裝置（I/O 逾時後重送）",
    153: "I/O 作業重試後才成功", 157: "磁碟被意外移除",
}
INTERESTING_IDS = tuple(EVENT_MEANING)
PROVIDERS = ("disk", "Disk", "storahci", "stornvme", "volmgr", "Ntfs",
             "iaStorA", "iaStorAC", "nvraid", "Microsoft-Windows-Ntfs",
             "Microsoft-Windows-DiskDiagnosis")

_PS = r"""
$ErrorActionPreference='Stop'
function Read-Events($log, $filter) {
  try { return @(Get-WinEvent -FilterHashtable $filter -MaxEvents 4000 -ErrorAction Stop) }
  catch { if ($_.FullyQualifiedErrorId -match 'NoMatchingEventsFound') { return @() }; throw }
}
$since = (Get-Date).AddDays(-[Math]::Abs(%DAYS%))
$oldSince = $since.AddDays(-60)
$ids = @(%IDS%)
try {
  $ev = Read-Events 'System' @{LogName='System'; Id=$ids; StartTime=$since; Level=1,2,3} |
    Where-Object { $ids -contains $_.Id -and $_.ProviderName -match '^(disk|Disk|storahci|stornvme|volmgr|Ntfs|iaStorA|iaStorAC|nvraid|Microsoft-Windows-Ntfs|Microsoft-Windows-DiskDiagnosis)$' }
  $connections = Read-Events 'Microsoft-Windows-Partition/Diagnostic' @{LogName='Microsoft-Windows-Partition/Diagnostic'; Id=1006; StartTime=$oldSince} |
    Where-Object { $_.Id -eq 1006 } | ForEach-Object {
      $x = [xml]$_.ToXml(); $fields = @{}
      foreach ($d in $x.Event.EventData.Data) { $fields[$d.Name] = $d.InnerText }
      $layout = [string]$fields['PartitionTable']
      [pscustomobject]@{ Time=$_.TimeCreated.ToString('yyyy-MM-ddTHH:mm:ss.fff'); DiskNumber=[int]$fields['DiskNumber']; Capacity=[int64]$fields['Capacity']; PartitionTable=$layout }
    }
  [pscustomobject]@{
    Events=@($ev | Select-Object @{n='Time';e={$_.TimeCreated.ToString('yyyy-MM-ddTHH:mm:ss.fff')}},@{n='Id';e={$_.Id}},@{n='Provider';e={$_.ProviderName}},@{n='Level';e={$_.LevelDisplayName}},@{n='Message';e={if ($_.Message) {$_.Message.Substring(0,[Math]::Min(400,$_.Message.Length))} else {''}}})
    Connections=@($connections); QueryOK=$true
  } | ConvertTo-Json -Compress -Depth 4
} catch { [pscustomobject]@{QueryOK=$false; Error=$_.Exception.Message} | ConvertTo-Json -Compress }
"""

_HARDDISK_RE = re.compile(r"Harddisk(\d+)", re.I)
_PD_RE = re.compile(r"PhysicalDrive(\d+)", re.I)
_cache: dict | None = None


def available() -> bool:
    return IS_WINDOWS


def _query(days: int = 180) -> dict:
    global _cache
    if _cache is not None:
        return _cache
    if not IS_WINDOWS:
        _cache = {"events": [], "connections": [], "ok": False}
        return _cache
    script = (_PS.replace("%DAYS%", str(abs(days)))
                 .replace("%IDS%", ",".join(str(i) for i in INTERESTING_IDS)))
    code, out, _ = tools.run(["powershell", "-NoProfile", "-NonInteractive",
                              "-ExecutionPolicy", "Bypass", "-Command", script], timeout=120)
    try:
        data = json.loads(out) if code == 0 and (out or "").strip() else {}
    except (TypeError, ValueError):
        data = {}
    if isinstance(data, dict) and data.get("QueryOK"):
        _cache = {"events": _as_list(data.get("Events")),
                  "connections": _as_list(data.get("Connections")), "ok": True}
    else:
        _cache = {"events": [], "connections": [], "ok": False}
    return _cache


def _as_list(value) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    return [item for item in value or [] if isinstance(item, dict)]


def clear_cache() -> None:
    global _cache
    _cache = None


def _table_id(raw_hex: str) -> tuple[str, str]:
    return identity_v2.table_id_from_layout(raw_hex)


def _connection_identity(record: dict) -> tuple[str, str]:
    try:
        return _table_id(str(record.get("PartitionTable") or ""))
    except (ValueError, TypeError):
        return "", ""


def connection_intervals(connections: list[dict]) -> list[dict]:
    """將事件記錄整理成可歸屬的連線區間。"""
    ordered = sorted(connections, key=lambda e: str(e.get("Time", "")))
    intervals, active = [], {}
    for event in ordered:
        try:
            number, capacity = int(event["DiskNumber"]), int(event["Capacity"])
            when = datetime.fromisoformat(event["Time"])
        except (KeyError, TypeError, ValueError):
            continue
        old = active.get(number)
        if capacity == 0:
            if old:
                intervals.append({**old, "end": when, "ambiguous": False})
                del active[number]
            continue
        style, table_id = _connection_identity(event)
        current = {"number": number, "start": when, "end": None,
                   "last": when, "table_id": table_id, "disk_bytes": capacity, "ambiguous": False}
        if old:
            if (old["table_id"], old["disk_bytes"]) == (table_id, capacity):
                old["last"] = when
                continue
            intervals.append({**old, "end": old["last"], "ambiguous": False})
            if old["last"] < when:
                intervals.append({**old, "start": old["last"], "end": when, "ambiguous": True})
        active[number] = current
    intervals.extend(active.values())
    return sorted(intervals, key=lambda i: i["start"])


def _disk_number_of(event: dict) -> int | None:
    msg = str(event.get("Message") or "")
    match = _HARDDISK_RE.search(msg) or _PD_RE.search(msg)
    return int(match.group(1)) if match else None


def attribute(error_events: list[dict], connections: list[dict], query_ok: bool = True) -> list[tuple]:
    if not query_ok:
        return [("unknown", "接碟紀錄查詢失敗") for _ in error_events]
    intervals = connection_intervals(connections)
    starts = [item["start"] for item in intervals]
    results = []
    for event in error_events:
        number = _disk_number_of(event)
        if number is None:
            results.append(("unknown", "訊息沒有磁碟編號")); continue
        try:
            when = datetime.fromisoformat(str(event.get("Time", "")))
        except ValueError:
            results.append(("unknown", "事件時間無法解析")); continue
        if not starts or when < min(starts):
            results.append(("unknown", "事件早於最早接碟紀錄")); continue
        match = next((item for item in intervals if item["number"] == number
                      and item["start"] <= when and (item["end"] is None or when < item["end"])), None)
        if match is None:
            grace = next((item for item in intervals if item["number"] == number
                          and timedelta(0) <= item["start"] - when <= timedelta(seconds=3)), None)
            if grace:
                # 同一個編號剛拔掉另一顆的話，這筆也可能是那一顆的
                other = any(i is not grace and i["number"] == number and i["end"]
                            and i["end"] >= when - timedelta(seconds=3) for i in intervals)
                if not other:
                    match = grace
        if match is None:
            results.append(("unknown", "事件不在磁碟連線區間")); continue
        if match["ambiguous"]:
            results.append(("unknown", "同編號磁碟身分變更，區間不明確")); continue
        if not match["table_id"]:
            results.append(("unknown", "磁碟分割表身分無法讀取")); continue
        results.append(("disk", match["table_id"], match["disk_bytes"]))
    return results


def collect(table_id: str, disk_bytes: int, disk_id: int | None = None,
            days: int = 180, store: bool = True) -> dict:
    result = _query(days)
    events, connections = result["events"], result["connections"]
    tagged = attribute(events, connections, result["ok"])
    if not table_id or not result["ok"]:
        return {"count": 0, "events": [], "attributable": False,
                "total_system_events": len(events), "unattributed": len(events), "query_ok": result["ok"]}
    mine = [{**event, "DiskNumber": _disk_number_of(event)} for event, owner in zip(events, tagged)
            if owner == ("disk", table_id, disk_bytes)]
    if store:
        _store(mine, disk_id)
    return {"count": len(mine), "events": mine[:50], "attributable": True,
            "total_system_events": len(events), "unattributed": sum(1 for x in tagged if x[0] == "unknown"),
            "query_ok": True}


def _store(events: list[dict], disk_id: int | None) -> None:
    for event in events:
        number = event.get("DiskNumber", _disk_number_of(event))
        # 舊版只存到秒；先按事件秒數找列，避免升級後同一事件再插一筆毫秒版。
        existing = db.q1("SELECT event_pk FROM disk_event WHERE substr(time_created,1,19)=? "
                         "AND event_id=? AND provider=? AND disk_number IS ?",
                         (str(event.get("Time", ""))[:19], event.get("Id"),
                          event.get("Provider"), number))
        if existing:
            continue
        db.execute("INSERT INTO disk_event(disk_id,disk_number,time_created,event_id,provider,level,message) "
                   "VALUES(?,?,?,?,?,?,?) ON CONFLICT(time_created,event_id,provider,disk_number) DO NOTHING",
                   (None, number, event.get("Time"), event.get("Id"), event.get("Provider"),
                    event.get("Level"), str(event.get("Message") or "")[:1000]))


def rebuild_attribution(disks: list[tuple[int, str, int]], days: int = 180) -> None:
    """重新寫一次「哪筆錯誤是哪顆碟的」。disks 要給**全部**有識別碼的登記：
    只給一顆的話，其他碟的事件會被改寫成「找不到對應的登記」。
    """
    query = _query(days)
    if not query["ok"]:
        return
    _store([{**event, "DiskNumber": _disk_number_of(event)} for event in query["events"]], None)
    assignments = attribute(query["events"], query["connections"], True)
    for event, owner in zip(query["events"], assignments):
        number = _disk_number_of(event)
        row = db.q("SELECT event_pk FROM disk_event WHERE substr(time_created,1,19)=? "
                   "AND event_id=? AND provider=? AND disk_number IS ?",
                   (str(event.get("Time", ""))[:19], event.get("Id"), event.get("Provider"), number))
        if not row:
            continue
        disk_id = None
        if owner[0] == "disk":
            disk_id = next((did for did, table_id, size in disks if (table_id, size) == (owner[1], owner[2])), None)
        detail = "" if disk_id is not None else (owner[1] if owner[0] == "unknown" else "找不到對應的已登錄磁碟")
        db.execute("INSERT INTO disk_event_attribution(event_pk,disk_id,status,detail) VALUES(?,?,?,?) "
                   "ON CONFLICT(event_pk) DO UPDATE SET disk_id=excluded.disk_id,status=excluded.status,detail=excluded.detail",
                   (row[0]["event_pk"], disk_id, owner[0] if disk_id is not None else "unknown", detail))


def recent_for_disk(disk_id: int, limit: int = 30):
    return db.q("SELECT e.* FROM disk_event e JOIN disk_event_attribution a ON a.event_pk=e.event_pk "
                "WHERE a.disk_id=? AND a.status='disk' ORDER BY e.time_created DESC LIMIT ?", (disk_id, limit))


def describe(event_id: int) -> str:
    return EVENT_MEANING.get(event_id, f"事件 {event_id}")
