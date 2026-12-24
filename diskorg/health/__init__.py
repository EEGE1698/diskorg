"""硬碟健康檢查。

三個獨立的資料來源，任何一個掛掉都不影響其他兩個：

  1. SMART 讀值（smartctl）── 碟自己回報的壞軌數、通電時數、溫度
  2. Windows 事件記錄       ── 系統層看到的 I/O 錯誤，外接碟 SMART 讀不到時是唯一證據
  3. 掃描時的讀取失敗       ── 我們自己讀過每個檔案，讀不出來的就記在 scan_error

外接碟的現實：USB 外接盒常常不把 SMART 指令傳給裡面的碟。
所以 smartctl 要輪試好幾種 -d 型別，成功的那個記在 disk.smart_type，下次直接用。
真的傳不出去也沒關係，還有 2 和 3。
"""
from __future__ import annotations

import json

from .. import db, disks, identity_v2
from ..config import load_settings
from . import smartctl, verdict, winevent

__all__ = ["check_disk", "check_volume", "adopt", "history", "latest", "delta", "available",
           "smartctl", "verdict", "winevent"]


def available() -> dict:
    """目前有哪些資料來源可用。"""
    return {
        "smartctl": smartctl.found(),
        "smartctl_admin": smartctl.is_admin(),
        "winevent": winevent.available(),
    }


# ---------------------------------------------------------------- 主流程
def check_disk(disk_id: int, mount: str | None = None,
               quiet: bool = False) -> dict:
    """對一顆碟做一次完整健康檢查，寫入 disk_health 並回傳結果。"""
    d = disks.get_disk(disk_id)
    if d is None:
        raise ValueError(f"沒有 disk_id={disk_id}")

    snap: dict = {
        "disk_id": disk_id,
        "checked_at": db.now_iso(),
        "source": "none",
        "scan_read_errors": scan_read_errors(disk_id),
    }
    snap["_read_errors_lifetime"] = scan_read_errors_lifetime(disk_id)

    # --- 1) SMART
    smart = smartctl.read_for_disk(d, mount, quiet=quiet)
    if smart:
        snap.update(smart)
        snap["source"] = "smartctl"
        if smart.get("serial") and not d["smart_serial"]:
            disks.update_disk(disk_id, smart_serial=smart["serial"])
        if smart.get("device_type") and smart["device_type"] != d["smart_type"]:
            disks.update_disk(disk_id, smart_type=smart["device_type"])

    # --- 2) Windows 事件記錄
    table_id, disk_bytes = _event_key(d, mount, snap.get("serial"))
    _add_events(snap, table_id, disk_bytes)

    # --- 3) 判定（含跟上一次比較）
    prev = latest(disk_id)
    v, reasons = verdict.judge(snap, prev, d)
    snap["verdict"] = v
    snap["reasons"] = reasons

    _insert(snap)
    disks.update_disk(disk_id, health_verdict=v,
                      health_checked_at=snap["checked_at"])
    snap["prev"] = dict(prev) if prev else None
    return snap


class _Unregistered(dict):
    """還沒建檔的碟：長得像登記列，沒有的欄位都是空的。"""

    def __missing__(self, key):
        return None


def check_volume(vol, quiet: bool = False) -> dict:
    """還沒建檔的碟也能先健檢。**不寫資料庫**；建檔之後再用 adopt() 存。"""
    seen = disks.observed(vol)
    d = _Unregistered(nickname=vol.label or vol.mount, volume_serial=vol.serial,
                      capacity_bytes=vol.capacity_bytes)
    snap: dict = {"disk_id": None, "checked_at": db.now_iso(), "source": "none",
                  "scan_read_errors": 0, "_read_errors_lifetime": 0, "prev": None}
    smart = smartctl.read_for_disk(d, vol.mount, quiet=quiet)
    if smart:
        snap.update(smart)
        snap["source"] = "smartctl"
    ev = winevent.collect(seen["table_id"], seen["disk_bytes"], days=_event_days(),
                          store=False)
    _note_events(snap, ev)
    snap["_identity"] = (seen["table_id"], seen["disk_bytes"], seen["volume_guid"])
    snap["verdict"], snap["reasons"] = verdict.judge(snap, None, d)
    return snap


def adopt(disk_id: int, snap: dict) -> bool:
    """把建檔前的健檢結果存到剛建檔的這一顆。身分對不上就不存，回傳 False。"""
    d = disks.get_disk(disk_id)
    if d is None or latest(disk_id) is not None:
        return False
    table_id, size, guid = snap.get("_identity") or ("", None, "")
    same = (guid and guid == d["volume_guid"]) or (
        table_id and table_id == d["table_id"] and size == d["disk_bytes"])
    if not same or (table_id and d["table_id"] and table_id != d["table_id"]):
        return False
    _insert({**snap, "disk_id": disk_id})
    fields = {"health_verdict": snap["verdict"], "health_checked_at": snap["checked_at"]}
    if snap.get("serial") and not d["smart_serial"]:
        fields["smart_serial"] = snap["serial"]
    if snap.get("device_type"):
        fields["smart_type"] = snap["device_type"]
    disks.update_disk(disk_id, **fields)
    return True


def _event_key(d, mount: str | None, drive_serial: str | None = None) -> tuple[str, int | None]:
    """拿來找「這顆碟的錯誤」的識別：分割表識別碼加精確容量。

    登記裡有就用登記的；沒有的話，掛載點上確定就是這一顆時用現在讀到的。
    """
    vol = smartctl.volume_for(d, mount, disks.list_volumes())
    seen = None
    if vol is not None:
        seen = disks.observed(vol)
        if drive_serial:
            seen["drive_serial"] = drive_serial
            identity_v2.record(d["disk_id"], "known", seen)
    if d["table_id"]:
        return _known_key(d)
    if seen and seen["table_id"] and seen["volume_guid"] \
            and seen["volume_guid"] == d["volume_guid"]:
        return seen["table_id"], seen["disk_bytes"]
    return "", None


def _known_key(d) -> tuple[str, int | None]:
    """登記的識別。整顆複製出來、兩顆都登記過的碟識別完全相同，接碟紀錄分不出
    是哪一顆，所以當成沒有（同一顆硬碟的不同分割區不算：錯誤本來就是同一顆的）。
    """
    twins = db.scalar("SELECT COUNT(*) FROM disk WHERE table_id=? AND disk_bytes IS ?"
                      " AND partition_offset IS ? AND disk_id<>?",
                      (d["table_id"], d["disk_bytes"], d["partition_offset"], d["disk_id"]))
    return ("", None) if twins or not d["table_id"] else (d["table_id"], d["disk_bytes"])


def _event_days() -> int:
    # 設定檔的 health.event_days 以前沒接上，改了也沒用（永遠是預設 180 天）
    return int(load_settings()["health"].get("event_days", 180))


def _add_events(snap: dict, table_id: str, disk_bytes: int | None) -> None:
    ev = winevent.collect(table_id, disk_bytes, disk_id=snap["disk_id"],
                          days=_event_days())
    if ev["query_ok"]:
        winevent.rebuild_attribution([(x["disk_id"], *_known_key(x))
                                      for x in disks.list_disks(active_only=False)
                                      if _known_key(x)[0]])
    _note_events(snap, ev)


def _note_events(snap: dict, ev: dict) -> None:
    snap["win_event_errors"] = ev["count"] if ev["attributable"] else None
    snap["_events"] = ev["events"]
    snap["_events_attributable"] = ev["attributable"]
    snap["_events_system_total"] = ev["total_system_events"]


def refresh_stale() -> list[int]:
    """重算以前歸錯磁碟錯誤的健康判定。回傳這次重算了哪幾顆。

    舊的那幾筆保留，只標上被取代的時間。分割表識別碼還沒讀到的碟，先把來源不明的
    磁碟錯誤拿掉重算；health_stale 留著，等下次接上讀到識別碼再算一次完整的。
    """
    done = []
    for d in disks.list_disks(active_only=False):
        if not d["health_stale"]:
            continue
        did = d["disk_id"]
        src = db.q1("SELECT * FROM disk_health WHERE disk_id=?"
                    " ORDER BY checked_at DESC, health_id DESC LIMIT 1", (did,))
        if src is None:
            disks.update_disk(did, health_stale=0)
            continue
        table_id, disk_bytes = _known_key(d)
        if not table_id and src["superseded_at"] is None \
                and not src["win_event_errors"]:
            continue        # 已經先算過一次了，還在等識別碼
        snap = {k: src[k] for k in _COLUMNS if k in src.keys()}
        snap["_read_errors_lifetime"] = scan_read_errors_lifetime(did)
        _add_events(snap, table_id, disk_bytes)
        if table_id and not snap["_events_attributable"]:
            continue        # 這次查不到事件記錄：不要用「不知道」蓋掉現在的判定
        snap["verdict"], snap["reasons"] = verdict.judge(snap, None, d)
        with db.transaction():
            db.execute("UPDATE disk_health SET superseded_at=?"
                       " WHERE disk_id=? AND superseded_at IS NULL"
                       " AND (COALESCE(win_event_errors,0)>0 OR health_id=?)",
                       (db.now_iso(), did, src["health_id"]))
            _insert(snap)
            disks.update_disk(did, health_verdict=snap["verdict"],
                              health_stale=0 if table_id else 1)
        done.append(did)
    return done


_COLUMNS = [
    "disk_id", "checked_at", "source", "device", "device_type", "model",
    "serial", "firmware", "rotation_rpm", "smart_supported", "smart_ok",
    "power_on_hours", "power_cycles", "load_cycles", "start_stops",
    "temperature_c", "reallocated", "pending", "uncorrectable", "crc_errors",
    "reported_uncorrect", "command_timeout", "spin_retry", "realloc_events",
    "ssd_life_pct", "media_errors", "unsafe_shutdowns",
    "win_event_errors", "scan_read_errors", "verdict", "reasons", "raw_json",
]


def _insert(snap: dict) -> int:
    row = []
    for c in _COLUMNS:
        v = snap.get(c)
        if c == "reasons":
            v = json.dumps(v or [], ensure_ascii=False)
        row.append(v)
    cur = db.execute(
        f"INSERT INTO disk_health({','.join(_COLUMNS)})"
        f" VALUES({','.join('?' * len(_COLUMNS))})", row)
    return int(cur.lastrowid)


# ---------------------------------------------------------------- 查詢
def latest(disk_id: int):
    return db.q1("SELECT * FROM disk_health WHERE disk_id=? AND superseded_at IS NULL"
                 " ORDER BY checked_at DESC, health_id DESC LIMIT 1", (disk_id,))


def history(disk_id: int, limit: int = 30):
    """全部的紀錄，包含已被重算取代的（superseded_at 有值），畫面要標出來。"""
    return db.q("SELECT * FROM disk_health WHERE disk_id=?"
                " ORDER BY checked_at DESC, health_id DESC LIMIT ?",
                (disk_id, limit))


def delta(disk_id: int) -> dict:
    """最新一筆跟上一筆的差異。空的代表沒有可比的歷史。"""
    rows = db.q("SELECT * FROM disk_health WHERE disk_id=? AND superseded_at IS NULL"
                " ORDER BY checked_at DESC, health_id DESC LIMIT 2", (disk_id,))
    if len(rows) < 2:
        return {}
    now, prev = rows[0], rows[1]
    out = {}
    for k in verdict.TREND_KEYS:
        a, b = now[k], prev[k]
        if a is not None and b is not None and a != b:
            out[k] = (b, a, a - b)
    return out


_IO_PATTERNS = (
    "  message LIKE '%WinError 1117%'"          # I/O device error
    "  OR message LIKE '%WinError 23%'"         # CRC data error
    "  OR message LIKE '%WinError 1127%'"       # 無法從磁碟讀取
    "  OR message LIKE '%Errno 5%'"             # POSIX EIO
    "  OR message LIKE '%I/O device error%'"
    "  OR message LIKE '%cyclic redundancy check%'"
    "  OR message LIKE '%循環冗餘檢查%'"
    "  OR message LIKE '%資料錯誤%'"
)

RECENT_RUNS = 3


def scan_read_errors_lifetime(disk_id: int) -> int:
    """有史以來的讀取失敗總數。只當參考，不拿來判定。"""
    return int(db.scalar(
        f"SELECT COUNT(*) FROM scan_error WHERE disk_id=? AND ({_IO_PATTERNS})",
        (disk_id,), 0) or 0)


def scan_read_errors(disk_id: int, recent_runs: int = RECENT_RUNS) -> int:
    """**最近幾次掃描**的讀取失敗數。判定用這個。

    為什麼不用歷史總數：某天 USB 線接觸不良讓一個檔案讀失敗，換條線之後
    一切正常——但 scan_error 從不清除，歷史總數永遠 > 0，這顆碟就會
    永遠顯示「危險」。一次性的接觸不良不該變成永久的判決。
    """
    runs = db.q("SELECT run_id FROM scan_run WHERE disk_id=?"
                " ORDER BY run_id DESC LIMIT ?", (disk_id, recent_runs))
    if not runs:
        return 0
    ids = [r["run_id"] for r in runs]
    ph = ",".join("?" * len(ids))
    return int(db.scalar(
        f"SELECT COUNT(*) FROM scan_error WHERE disk_id=? AND run_id IN ({ph})"
        f" AND ({_IO_PATTERNS})", [disk_id] + ids, 0) or 0)


def _scan_read_errors_old(disk_id: int) -> int:
    """掃描過程中讀不出來的檔案數。

    這是我們自己量到的，不靠碟回報，外接盒擋掉 SMART 也照樣有效。
    """
    return scan_read_errors(disk_id)


def parse_reasons(row) -> list[str]:
    try:
        return json.loads(row["reasons"] or "[]")
    except Exception:
        return []
