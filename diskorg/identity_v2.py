"""認碟：這個磁碟區是哪一顆登記過的硬碟？

USB 轉接器回報的序號是**轉接器自己的**，後面換哪顆硬碟都一樣，所以只記錄、
不拿來判定。真正跟著硬碟走的是：磁碟區 GUID、分割表識別碼（GPT 的磁碟 GUID
或 MBR 簽章）加整顆的精確容量、smartctl 讀到的硬碟本身序號。
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Mapping


def table_id_from_layout(raw_hex: str) -> tuple[str, str]:
    """讀取 DRIVE_LAYOUT_INFORMATION_EX 的分割表識別資料。"""
    if not isinstance(raw_hex, str) or len(raw_hex) % 2:
        return "", ""
    if not re.fullmatch(r"[0-9a-fA-F]+", raw_hex):
        return "", ""
    try:
        raw = bytes.fromhex(raw_hex)
    except ValueError:
        return "", ""
    if len(raw) < 4:
        return "", ""

    style_id = int.from_bytes(raw[0:4], "little")
    if style_id == 0:
        if len(raw) < 12:
            return "MBR", ""
        signature = int.from_bytes(raw[8:12], "little")
        return "MBR", f"MBR:{signature:08X}" if signature else ""
    if style_id == 1:
        if len(raw) < 24:
            return "GPT", ""
        disk_guid = uuid.UUID(bytes_le=raw[8:24])
        return "GPT", f"GPT:{str(disk_guid)}" if disk_guid.int else ""
    if style_id == 2:
        return "RAW", ""
    return "", ""


def table_id_from_getdisk(style: str, guid: str | None,
                          signature: int | None) -> str:
    """把 Get-Disk 欄位轉成與 layout 相同的磁碟識別字串。"""
    if not isinstance(style, str):
        return ""
    normalized = style.strip().upper()
    if normalized == "GPT":
        if not isinstance(guid, str):
            return ""
        try:
            disk_guid = uuid.UUID(guid.strip().strip("{}").strip())
        except (ValueError, AttributeError):
            return ""
        return f"GPT:{str(disk_guid)}" if disk_guid.int else ""
    if normalized == "MBR":
        if signature is None or isinstance(signature, bool):
            return ""
        try:
            value = int(signature) & 0xFFFFFFFF
        except (TypeError, ValueError, OverflowError):
            return ""
        return f"MBR:{value:08X}" if value else ""
    return ""


_FIELDS = (
    ("volume_guid", "磁碟區 GUID"),
    ("table_id", "分割表識別碼"),
    ("disk_bytes", "整顆硬碟容量"),
    ("drive_serial", "硬碟本身序號"),
    ("volume_serial", "卷序號"),
    ("label", "磁碟區標籤"),
    ("capacity_bytes", "磁碟區容量"),
    ("partition_offset", "分割區起始位置"),
    ("adapter_serial", "轉接器序號"),
    ("adapter_model", "轉接器型號"),
    ("adapter_bus", "轉接器匯流排"),
)


def _value(row: Mapping, field: str):
    value = row.get(field)
    return None if value is None or value == "" else value


def _same(a, b) -> bool:
    return str(a).strip().casefold() == str(b).strip().casefold()


def _serial(value) -> str:
    return re.sub(r"[^0-9a-z]", "", str(value).casefold())


def _evaluate(registered: Mapping, actual: Mapping) -> dict:
    same, different, unknown = "相同", "不同", "無法比對"
    rows = []
    values = {}
    for field, label in _FIELDS:
        old, new = _value(registered, field), _value(actual, field)
        values[field] = (old, new)
        if old is None or new is None:
            result = unknown
        elif field == "drive_serial":
            old_serial, new_serial = _serial(old), _serial(new)
            result = (unknown if not old_serial or not new_serial else
                      same if old_serial == new_serial else different)
        else:
            result = same if _same(old, new) else different
        rows.append({"field": field, "label": label,
                     "registered": old, "actual": new, "result": result})

    def available(field):
        return values[field][0] is not None and values[field][1] is not None

    def equal(field):
        return available(field) and _same(*values[field])

    def different_value(field):
        if field == "drive_serial" and available(field):
            old_serial, new_serial = map(_serial, values[field])
            return bool(old_serial and new_serial and old_serial != new_serial)
        return available(field) and not _same(*values[field])

    offset_ok = not available("partition_offset") or equal("partition_offset")
    guid_match = equal("volume_guid")
    table_match = equal("table_id") and equal("disk_bytes") and offset_ok
    old_drive_serial, new_drive_serial = map(_serial, values["drive_serial"])
    drive_match = (available("drive_serial") and old_drive_serial
                   and old_drive_serial == new_drive_serial and offset_ok)
    strong = guid_match or table_match or drive_match
    conflict = (different_value("drive_serial") or different_value("table_id")
                or (equal("table_id") and different_value("disk_bytes")))

    weak_fields = []
    if equal("volume_serial"):
        weak_fields.append("volume_serial")
    if (equal("label") and str(values["label"][0]).strip()
            and available("capacity_bytes")):
        try:
            old_cap, new_cap = (float(values["capacity_bytes"][0]),
                                float(values["capacity_bytes"][1]))
            if max(abs(old_cap), abs(new_cap)) > 0 and abs(old_cap - new_cap) / max(abs(old_cap), abs(new_cap)) <= 0.01:
                weak_fields.append("label+capacity_bytes")
        except (TypeError, ValueError, OverflowError):
            pass

    if strong and not conflict:
        status = "known"
    elif strong and conflict:
        status = "uncertain"
    elif weak_fields:
        status = "uncertain"
    else:
        status = "new"

    # 轉接器的三項換轉接器就會變，寫進理由只會誤導
    def names(result):
        return "、".join(r["label"] for r in rows
                        if r["result"] == result and not r["field"].startswith("adapter_"))

    why = "；".join(f"{word}：{text}" for word, text in
                   (("相同", names(same)), ("不同", names(different))) if text)
    return {"status": status, "why": why, "rows": rows, "strong": strong,
            "guid": guid_match, "guid_differs": different_value("volume_guid")}


def judge(actual: Mapping, registered_list) -> dict:
    """逐筆判定已登記磁碟，並彙整唯一可確認的磁碟身分。"""
    evaluated = []
    for registered in registered_list:
        result = _evaluate(registered, actual)
        result["disk_id"] = registered.get("disk_id")
        evaluated.append(result)

    known = [item for item in evaluated if item["status"] == "known"]
    uncertain = [item for item in evaluated if item["status"] == "uncertain"]
    if len(known) > 1:
        # 整顆複製出來的硬碟分割表相同。兩顆都登記過之後，磁碟區 GUID 分得出來；
        # 不看這一項的話，這兩顆會永遠「無法確定」。
        exact = [item for item in known if item["guid"]]
        if len(exact) == 1 and all(item["guid_differs"] for item in known
                                   if item is not exact[0]):
            known = exact
    if len(known) > 1:
        status, disk_id = "uncertain", None
    elif len(known) == 1:
        # 只有卷序號或標籤像的，不影響已經有強依據的那一筆
        other_ambiguous = any(item["strong"] for item in uncertain)
        status = "uncertain" if other_ambiguous else "known"
        disk_id = known[0]["disk_id"] if status == "known" else None
    elif uncertain:
        status, disk_id = "uncertain", None
    else:
        status, disk_id = "new", None

    candidates = [{"disk_id": item["disk_id"], "status": item["status"],
                   "why": item["why"], "rows": item["rows"]}
                  for item in evaluated if item["status"] in ("known", "uncertain")]
    return {"status": status, "disk_id": disk_id, "candidates": candidates}


_RECORDED = ("partition_style", "table_id", "disk_bytes", "partition_layout",
             "volume_guid", "volume_serial", "volume_bytes", "filesystem", "label",
             "cluster_bytes", "drive_serial", "adapter_serial", "adapter_model",
             "adapter_bus", "physical_disk")


def record(disk_id: int | None, status: str, seen: Mapping) -> int:
    """把這次認碟讀到的全部記一列。讀不到的留空，不拿以前的值填。"""
    from . import db
    layout = {k: seen.get(k) for k in
              ("partition_offset", "partition_size", "partition_guid")
              if _value(seen, k) is not None}
    row = {**seen,
           "volume_bytes": seen.get("capacity_bytes"),
           "partition_layout": json.dumps(layout) if layout else None}
    cur = db.execute(
        "INSERT INTO disk_identity_observation(disk_id,status,observed_at,"
        + ",".join(_RECORDED) + ") VALUES(" + ",".join("?" * (len(_RECORDED) + 3)) + ")",
        (disk_id, status, db.now_iso(), *(_value(row, k) for k in _RECORDED)))
    return int(cur.lastrowid)
