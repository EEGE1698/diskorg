"""整理新接上磁碟區的事實，供終端機介面決定要顯示哪一頁。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import db, disks, scanner
from .ui import fmt_size
from .volumes import Volume


@dataclass
class Arrival:
    kind: str
    volume: Volume
    disk_id: int | None = None
    candidates: list[int] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    same_disk: list[Volume] = field(default_factory=list)


def _used(capacity, free):
    try:
        if capacity is None or free is None:
            return None
        capacity, free = int(capacity), int(free)
        if capacity < 0 or free < 0 or free > capacity:
            return None
        return capacity - free
    except (TypeError, ValueError, OverflowError):
        return None


def _size(value: int) -> str:
    text = fmt_size(value).replace(".0", "")
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB", "B"):
        if text.endswith(unit):
            return f"{text[:-len(unit)]} {unit}"
    return text


def scan_date(value) -> str:
    text = str(value or "")
    try:
        if len(text) >= 10 and text[4] == "-":
            return f"{int(text[5:7])}/{int(text[8:10])}"
    except ValueError:
        pass
    return ""


def _mount_label(mount: str) -> str:
    text = str(mount)
    if len(text) >= 2 and text[1] == ":":
        return text[:2]
    return text.rstrip("/\\") or text


def _unfinished(disk) -> bool:
    state = disk["scan_state"] or "never"
    walk = disk["walk_status"] or "never"
    if state == "never" and walk == "never":
        return False
    if walk == "done" and state == "incomplete":
        return False        # 走完了，只是有檔案讀不到；說「沒掃完」會讓人一直重掃
    return state != "done" or walk in scanner.INCOMPLETE_STATES or walk in (
        "walking", "probing", "aborted")


def _same_disk(vol: Volume, online: list[Volume]) -> list[Volume]:
    number = vol.extra.get("disk_number")
    table_id = disks.observed(vol).get("table_id")
    if number is None or not table_id:
        return []
    matches = []
    for other in online:
        if other is vol or os.path.normcase(other.mount) == os.path.normcase(vol.mount):
            continue
        if (other.extra.get("disk_number") == number
                and disks.observed(other).get("table_id") == table_id):
            matches.append(other)
    return matches


def classify(vol: Volume, online: list[Volume]) -> Arrival:
    if vol.read_status == "locked":
        return Arrival("locked", vol, facts=[f"{_mount_label(vol.mount)} 已上鎖,解鎖後會自動辨識"])
    if vol.read_status != "ok":
        return Arrival("unreadable", vol,
                       facts=[f"{_mount_label(vol.mount)} 讀不到（錯誤碼 {vol.win32_error}）"])
    judged = disks.judge_volume(vol)
    peers = _same_disk(vol, online)
    kind = judged["status"]
    if kind == "uncertain":
        candidates = sorted(
            judged["candidates"],
            key=lambda item: (-sum(row["result"] == "相同" for row in item["rows"]),
                              item["disk_id"]),
        )
        return Arrival("uncertain", vol,
                       candidates=[item["disk_id"] for item in candidates],
                       facts=["身分資料無法確定"], same_disk=peers)
    if kind == "new":
        return Arrival("new", vol, facts=["尚未登記"], same_disk=peers)

    disk_id = judged["disk_id"]
    disk = disks.get_disk(disk_id)
    if disk is None:
        return Arrival("uncertain", vol, facts=["找不到對應的登記資料"], same_disk=peers)
    # 是同一顆硬碟，但磁碟區換過了（格式化）：直接掃會把整份舊清單標成消失
    why = disks.identity_conflict(disk, vol) or disks.serial_conflict(disk, vol)
    if why:
        return Arrival("uncertain", vol, candidates=[disk_id], facts=[why], same_disk=peers)
    facts = [] if disk["active"] else ["已停用"]
    if _unfinished(disk):
        return Arrival("unfinished", vol, disk_id=disk_id,
                       facts=facts + ["上次掃描沒有完成"], same_disk=peers)

    when = scan_date(disk["scan_completed_at"])
    if when:
        facts.append(f"上次掃描 {when}")
        old_used = disk["scanned_used_bytes"]
        now_used = _used(vol.capacity_bytes, vol.free_bytes)
        if old_used is not None and now_used is not None:
            delta = now_used - old_used
            if abs(delta) < 100 * 1024 * 1024:
                facts.append("已用空間沒有明顯變化")
            elif delta > 0:
                facts.append(f"已用空間比上次掃描多 {_size(delta)}")
            else:
                facts.append(f"已用空間比上次掃描少 {_size(-delta)}")
    elif disk["scan_state"] != "incomplete":
        facts.append("尚未掃描")
    if disk["scan_state"] == "incomplete":
        failed = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND probe_state='failed'"
                           " AND missing_since IS NULL", (disk_id,), 0)
        facts.append(f"上次掃描有 {failed:,} 個檔案讀不到")
    return Arrival("known", vol, disk_id=disk_id, facts=facts, same_disk=peers)


def _shown_names(names: list[str]) -> str:
    shown = names[:5]
    text = "、".join(shown) if shown else "（無）"
    return text + (f"、等 {len(names) - 5} 個" if len(names) > 5 else "")


def _folder_names(disk_id: int) -> list[str]:
    rows = db.q("SELECT name FROM folder WHERE disk_id=? AND missing_since IS NULL "
                "AND rel_path<>'' AND instr(rel_path, '/')=0 ORDER BY rel_path COLLATE NOCASE",
                (disk_id,))
    return [str(row["name"] or row["rel_path"]) for row in rows]


def _value_text(value) -> str:
    return "讀不到" if value is None else str(value)


def _result(old, new, *, casefold=False, tolerance=0) -> str:
    if old is None or new is None:
        return "無法比對"
    if tolerance:
        try:
            return "相同" if abs(int(old) - int(new)) < tolerance else "不同"
        except (TypeError, ValueError, OverflowError):
            return "無法比對"
    a, b = str(old).strip(), str(new).strip()
    if casefold:
        a, b = a.casefold(), b.casefold()
    return "相同" if a == b else "不同"


def compare(vol: Volume, disk_id: int, top_names: list[str] | None = None
            ) -> list[tuple[str, str, str, str]]:
    disk = disks.get_disk(disk_id)
    if disk is None:
        raise ValueError(f"找不到硬碟登記：{disk_id}")
    registered_capacity = disk["capacity_bytes"] or None      # 手動建檔沒填就是 0
    current_capacity = vol.capacity_bytes if vol.read_status == "ok" and vol.capacity_bytes else None
    old_used = None
    if registered_capacity is not None and disk["free_bytes"] is not None:
        old_used = _used(registered_capacity, disk["free_bytes"])
    new_used = (_used(vol.capacity_bytes, vol.free_bytes)
                if vol.read_status == "ok" else None)
    old_serial = disk["smart_serial"] or None
    new_serial = vol.extra.get("drive_serial") or vol.extra.get("smart_serial") or None
    old_folders = _folder_names(disk_id)
    rows = [
        ("容量", _size(int(registered_capacity)) if registered_capacity is not None else "讀不到",
         _size(int(current_capacity)) if current_capacity is not None else "讀不到",
         _result(registered_capacity, current_capacity, tolerance=0)),
        ("已用空間", _size(old_used) if old_used is not None else "讀不到",
         _size(new_used) if new_used is not None else "讀不到",
         _result(old_used, new_used, tolerance=100 * 1024 * 1024)),
        ("標籤", _value_text(disk["volume_label"] or None),
         _value_text(vol.label or None if vol.read_status == "ok" else None),
         _result(disk["volume_label"] or None,
                 vol.label or None if vol.read_status == "ok" else None,
                 casefold=True)),
        ("硬碟序號", _value_text(old_serial), _value_text(new_serial),
         _result(old_serial, new_serial, casefold=True)),
    ]
    if not old_folders and not disk["scan_completed_at"]:
        now_folder_text = "讀不到" if top_names is None else _shown_names(top_names)
        folder_result = "無法比對"      # 登記那邊沒掃過，空的不代表沒有資料夾
    elif top_names is None:
        now_folder_text = "讀不到"
        folder_result = "無法比對"
    else:
        now_names = [str(name) for name in top_names]
        old_set = {name.casefold() for name in old_folders}
        new_set = {name.casefold() for name in now_names}
        folder_result = ("相同" if old_set == new_set else
                         "部分相同" if old_set & new_set else "不同")
        now_folder_text = _shown_names(now_names)
    rows.extend([
        ("最上層資料夾", _shown_names(old_folders) if old_folders or disk["scan_completed_at"]
         else "尚未掃描", now_folder_text, folder_result),
        ("上次掃描日期", scan_date(disk["scan_completed_at"]) or "讀不到", "－", "無法比對"),
    ])
    return rows


def top_folders(mount: str) -> list[str] | None:
    names = []
    try:
        with os.scandir(mount) as entries:
            for index, entry in enumerate(entries):
                if index >= 1000:
                    break
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                name = entry.name
                if name.casefold() in ("$recycle.bin", "system volume information"):
                    continue
                if name.startswith("."):
                    continue
                info = entry.stat(follow_symlinks=False)
                attributes = getattr(info, "st_file_attributes", 0)
                if attributes & (0x2 | 0x4):
                    continue
                names.append(name)
    except OSError:
        return None
    return sorted(names, key=str.casefold)
