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

from .. import db, disks
from ..config import load_settings
from . import smartctl, verdict, winevent

__all__ = ["check_disk", "history", "latest", "delta", "available",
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
    disk_number = _disk_number_of(d, mount)
    # 設定檔的 health.event_days 以前沒接上，改了也沒用（永遠是預設 180 天）
    ev = winevent.collect(disk_number=disk_number, disk_id=disk_id,
                          days=int(load_settings()["health"].get("event_days", 180)))
    snap["win_event_errors"] = ev["count"]
    snap["_events"] = ev["events"]
    snap["_events_attributable"] = ev.get("attributable", True)
    snap["_events_system_total"] = ev.get("total_system_events", 0)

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


def _disk_number_of(d, mount: str | None) -> int | None:
    """跟 smartctl.read_for_disk 用同一個認法（volume_for），不要各寫一套。

    以前這裡是「卷序號相同就取」排在「掛載點相同」前面：克隆碟／撞號時，
    事件記錄會查到另一顆碟的實體編號。
    """
    from ..volumes import list_volumes
    vol = smartctl.volume_for(d, mount, list_volumes())
    if vol is None:
        return None
    n = vol.extra.get("disk_number")
    return int(n) if n is not None else None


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
    return db.q1("SELECT * FROM disk_health WHERE disk_id=?"
                 " ORDER BY checked_at DESC, health_id DESC LIMIT 1", (disk_id,))


def history(disk_id: int, limit: int = 30):
    return db.q("SELECT * FROM disk_health WHERE disk_id=?"
                " ORDER BY checked_at DESC, health_id DESC LIMIT ?",
                (disk_id, limit))


def delta(disk_id: int) -> dict:
    """最新一筆跟上一筆的差異。空的代表沒有可比的歷史。"""
    rows = db.q("SELECT * FROM disk_health WHERE disk_id=?"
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
