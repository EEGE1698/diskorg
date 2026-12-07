"""Windows 事件記錄裡的磁碟錯誤。

為什麼需要這個：USB 外接盒常常不把 SMART 傳出去，碟本身「無可奉告」。
但作業系統實際跟碟溝通時發生的逾時、重試、壞區塊，都會留在系統事件記錄裡。
外接碟讀不到 SMART 時，這往往是唯一的客觀證據。

只讀，不改任何東西。
"""
from __future__ import annotations

import json
import re

from .. import db, tools
from ..config import IS_WINDOWS

# 值得注意的事件（其餘一律忽略，免得雜訊蓋過訊號）
EVENT_MEANING = {
    7: "裝置有壞區塊（bad block）",
    9: "裝置沒有在逾時內回應",
    11: "控制器錯誤",
    15: "裝置尚未就緒",
    51: "分頁作業期間發生錯誤",
    52: "SMART 預測此碟即將故障",
    55: "檔案系統結構損毀（NTFS）",
    98: "磁碟區中繼資料損毀",
    129: "重設裝置（I/O 逾時後重送）",
    153: "I/O 作業重試後才成功",
    157: "磁碟被意外移除",
}
INTERESTING_IDS = tuple(EVENT_MEANING.keys())

PROVIDERS = ("disk", "Disk", "storahci", "stornvme", "volmgr", "Ntfs",
             "iaStorA", "iaStorAC", "nvraid", "Microsoft-Windows-Ntfs",
             "Microsoft-Windows-DiskDiagnosis")

_PS = r"""
$ErrorActionPreference='SilentlyContinue'
$since = (Get-Date).AddDays(%DAYS%)
$ids   = @(%IDS%)
$ev = Get-WinEvent -FilterHashtable @{
        LogName='System'; StartTime=$since; Level=1,2,3
      } -MaxEvents 4000 -ErrorAction SilentlyContinue |
      Where-Object { $ids -contains $_.Id -and $_.ProviderName -match
        '^(disk|Disk|storahci|stornvme|volmgr|Ntfs|iaStorA|iaStorAC|nvraid|Microsoft-Windows-Ntfs|Microsoft-Windows-DiskDiagnosis)$' }
$ev | Select-Object @{n='Time';e={$_.TimeCreated.ToString('s')}},
                    @{n='Id';e={$_.Id}},
                    @{n='Provider';e={$_.ProviderName}},
                    @{n='Level';e={$_.LevelDisplayName}},
                    @{n='Message';e={
                        if ($_.Message) { $_.Message.Substring(0,[Math]::Min(400,$_.Message.Length)) } else { '' } }} |
    ConvertTo-Json -Compress -Depth 3
"""

_HARDDISK_RE = re.compile(r"Harddisk(\d+)", re.I)
_PD_RE = re.compile(r"PhysicalDrive(\d+)", re.I)

_cache: dict | None = None


def available() -> bool:
    return IS_WINDOWS


def _query(days: int = 180) -> list[dict]:
    global _cache
    if _cache is not None:
        return _cache
    if not IS_WINDOWS:
        _cache = []
        return _cache
    script = (_PS.replace("%DAYS%", str(-abs(days)))
                 .replace("%IDS%", ",".join(str(i) for i in INTERESTING_IDS)))
    code, out, err = tools.run(
        ["powershell", "-NoProfile", "-NonInteractive",
         "-ExecutionPolicy", "Bypass", "-Command", script], timeout=120)
    if code != 0 or not (out or "").strip():
        _cache = []
        return _cache
    try:
        data = json.loads(out)
    except Exception:
        _cache = []
        return _cache
    if isinstance(data, dict):
        data = [data]
    _cache = [d for d in data if isinstance(d, dict)]
    return _cache


def clear_cache() -> None:
    global _cache
    _cache = None


def collect(disk_number: int | None, disk_id: int | None = None,
            days: int = 180) -> dict:
    """撈出跟這顆碟有關的事件，順便寫進 disk_event 表。"""
    events = _query(days)

    # 認不出這顆碟是 Windows 的第幾號實體碟，就沒辦法把事件歸給它。
    # 這種情況一定要誠實回報「無法判斷」，不能回 0 讓人以為沒事。
    if disk_number is None:
        return {
            "count": 0,
            "events": [],
            "attributable": False,
            "total_system_events": len(events),
            "unattributed": len(events),
        }

    mine: list[dict] = []
    for e in events:
        n = _disk_number_of(e)
        if n is not None and n == disk_number:
            mine.append({**e, "DiskNumber": n})

    _store(mine, disk_id)
    return {
        "count": len(mine),
        "events": mine[:50],
        "attributable": True,
        "total_system_events": len(events),
        "unattributed": sum(1 for e in events if _disk_number_of(e) is None),
    }


def _disk_number_of(e: dict) -> int | None:
    msg = str(e.get("Message") or "")
    m = _HARDDISK_RE.search(msg) or _PD_RE.search(msg)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _store(events: list[dict], disk_id: int | None) -> None:
    if not events:
        return
    rows = [(disk_id, e.get("DiskNumber"), e.get("Time"), e.get("Id"),
             e.get("Provider"), e.get("Level"),
             str(e.get("Message") or "")[:1000]) for e in events]
    try:
        db.executemany(
            "INSERT INTO disk_event(disk_id,disk_number,time_created,event_id,"
            " provider,level,message) VALUES(?,?,?,?,?,?,?)"
            " ON CONFLICT(time_created,event_id,provider,disk_number) DO NOTHING",
            rows)
    except Exception:
        pass


def recent_for_disk(disk_id: int, limit: int = 30):
    return db.q("SELECT * FROM disk_event WHERE disk_id=?"
                " ORDER BY time_created DESC LIMIT ?", (disk_id, limit))


def describe(event_id: int) -> str:
    return EVENT_MEANING.get(event_id, f"事件 {event_id}")
