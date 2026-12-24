"""硬碟登記表：新增／編輯／停用，以及「現在插著的碟是哪一顆」的比對。

識別的規則集中在 identity_v2.judge()：磁碟區 GUID、分割表識別碼加精確容量、
硬碟本身序號是強依據；轉接器回報的序號只記錄，不拿來判定。
格式化之後磁碟區 GUID 與卷序號會變，「重新綁定」讓它接回原本的登記資料。

★ 使用者的原則：**所有內容都是移動和複製，沒有刪除鍵。**
  這個模組沒有「刪除硬碟」也沒有「清編目」——v0.9.1 以前有
  delete_disk() 與 wipe_catalog_keep_disk()，現在整個拿掉了：
    * 不想再看到某顆碟 → deactivate()（編目整份留著，隨時 reactivate()）
    * 碟被格式化、舊編目不再對應實體內容 → archive_catalog()
      （舊編目整份搬到一筆停用的「封存」登記底下，一筆都不刪）
  smoke15 的 P 段會掃過整個程式，任何新的刪除動作都會讓測試失敗。
"""
from __future__ import annotations

import os
import sqlite3

from . import db, identity_v2
from .volumes import Volume, list_volumes

POOLS = {
    "main": "主池 NTFS（含所有要備份的）",
    "media": "媒體池 exFAT（大檔、不備份、可直插電視）",
    "backup": "備份專用",
    "unassigned": "未指定",
}

MEDIA_TYPES = ["unknown", "CMR", "SMR", "SSD"]


# ---------------------------------------------------------------- 查詢
def list_disks(active_only: bool = True) -> list[sqlite3.Row]:
    sql = "SELECT * FROM disk"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY disk_id"
    return db.q(sql)


def get_disk(disk_id: int) -> sqlite3.Row | None:
    return db.q1("SELECT * FROM disk WHERE disk_id=?", (disk_id,))


def get_by_nickname(nickname: str) -> sqlite3.Row | None:
    return db.q1("SELECT * FROM disk WHERE nickname=?", (nickname,))


def get_by_serial(serial: str) -> sqlite3.Row | None:
    if not serial:
        return None
    return db.q1("SELECT * FROM disk WHERE volume_serial=?", (serial,))


def _guid_of(vol: Volume) -> str:
    from . import identity
    try:
        return identity.volume_guid_for(vol.mount) or ""
    except Exception:
        return ""


def observed(vol: Volume) -> dict:
    """這一刻從磁碟區讀到的身分資料。讀不到的就是空的，不拿登記值來補。"""
    x = vol.extra
    table_id = identity_v2.table_id_from_getdisk(
        x.get("partition_style"), x.get("disk_guid"), x.get("disk_signature"))
    return {
        "partition_style": x.get("partition_style"),
        "table_id": table_id,
        "disk_bytes": x.get("disk_size"),
        "partition_offset": x.get("partition_offset"),
        "partition_size": x.get("partition_size"),
        "partition_guid": x.get("partition_guid"),
        "volume_guid": _guid_of(vol),
        "volume_serial": vol.serial,
        "capacity_bytes": vol.capacity_bytes,
        "filesystem": vol.filesystem,
        "label": vol.label,
        "cluster_bytes": x.get("cluster_bytes"),
        "drive_serial": x.get("drive_serial"),
        "adapter_serial": x.get("disk_serial"),
        "adapter_model": vol.model,
        "adapter_bus": vol.bus_type,
        "physical_disk": x.get("disk_number"),
    }


def _registered(d: sqlite3.Row) -> dict:
    return {
        "disk_id": d["disk_id"],
        "volume_guid": d["volume_guid"],
        "table_id": d["table_id"],
        "disk_bytes": d["disk_bytes"],
        "partition_offset": d["partition_offset"],
        "drive_serial": d["smart_serial"],
        "volume_serial": d["volume_serial"],
        "label": d["volume_label"],
        "capacity_bytes": d["capacity_bytes"],
        "adapter_serial": d["disk_serial"],
    }


_STRONG = ("volume_guid", "table_id", "drive_serial")


def judge_volume(vol: Volume, seen: dict | None = None) -> dict:
    """認碟的唯一入口：這個在線的磁碟區是哪一筆登記？（格式見 identity_v2.judge）"""
    seen = seen or observed(vol)
    # 封存的登記是舊清單，不對應任何實體硬碟；它留著原碟的標籤與容量，
    # 拿來比的話原碟會永遠「像兩顆」。
    rows = [d for d in list_disks(active_only=False) if d["scan_state"] != "archived"]
    res = identity_v2.judge(seen, [_registered(d) for d in rows])
    if res["status"] == "uncertain" and not any(seen[k] for k in _STRONG) \
            and seen["physical_disk"] is None:
        # 網路磁碟機這類磁碟區，兩邊都永遠讀不到任何強依據。照「只有卷序號＝無法確定」
        # 處理的話，使用者確認過之後下一次還是無法確定，永遠掃不了。
        # 只在登記與現在**都沒有**強依據時沿用以前的做法：卷序號相同就算，
        # 容量和標籤仍由 serial_conflict() 把關。知道是第幾號實體硬碟的不適用：
        # 那種本來就該讀得到，這次讀不到要問使用者。
        weak = [d for d in rows if vol.serial and d["volume_serial"] == vol.serial]
        if len(weak) == 1 and not any(_registered(weak[0])[k] for k in _STRONG):
            return {**res, "status": "known", "disk_id": weak[0]["disk_id"]}
    return res


def match_volume(vol: Volume) -> tuple[sqlite3.Row | None, str]:
    """這個在線的磁碟區**確定**是哪一筆登記？回傳 (登記列, 判定)。

    無法確定時回 (None, "uncertain")：不可以當成已登記，也不可以當成新碟。
    """
    res = judge_volume(vol)
    return (get_disk(res["disk_id"]) if res["disk_id"] else None), res["status"]


# ---------------------------------------------------------------- 登記
def register(vol: Volume, nickname: str, pool: str = "unassigned",
             is_portable: bool = False, media_type: str = "unknown",
             form_factor: str = "", notes: str = "") -> int:
    """登記一顆在線的碟。

    識別資料**一定要在這裡就寫進去**。舊版要等第一次掃描才補——而複製碟／
    序號碰撞造成的傷害正好發生在第一次掃描那一刻，補得太晚等於沒補。
    """
    seen = observed(vol)
    cur = db.execute(
        """INSERT INTO disk(nickname, volume_serial, volume_label, filesystem,
                            capacity_bytes, free_bytes, drive_type, pool,
                            is_portable, media_type, form_factor, notes,
                            volume_guid, disk_serial,
                            table_id, disk_bytes, partition_offset, smart_serial,
                            registered_at, last_seen_at, last_mount, scan_state, active)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'never',1)""",
        (nickname, vol.serial, vol.label, vol.filesystem,
         vol.capacity_bytes, vol.free_bytes, vol.drive_type, pool,
         1 if is_portable else 0, media_type, form_factor, notes,
         seen["volume_guid"], str(seen["adapter_serial"] or ""),
         seen["table_id"], seen["disk_bytes"], seen["partition_offset"],
         seen["drive_serial"],
         db.now_iso(), db.now_iso(), vol.mount),
    )
    did = int(cur.lastrowid)
    identity_v2.record(did, "known", seen)
    return did


def register_manual(nickname: str, capacity_bytes: int = 0,
                    filesystem: str = "", pool: str = "unassigned",
                    notes: str = "") -> int:
    """碟目前不在線也可以先登記（規格說顆數不可寫死、可手動新增）。"""
    cur = db.execute(
        """INSERT INTO disk(nickname, volume_serial, volume_label, filesystem,
                            capacity_bytes, free_bytes, drive_type, pool,
                            is_portable, media_type, notes,
                            registered_at, scan_state, active)
           VALUES(?,'','',?,?,0,'unknown',?,0,'unknown',?,?,'never',1)""",
        (nickname, filesystem, capacity_bytes, pool, notes, db.now_iso()),
    )
    return int(cur.lastrowid)


def update_disk(disk_id: int, **fields) -> None:
    allowed = {
        "nickname", "volume_serial", "volume_label", "filesystem",
        "capacity_bytes", "free_bytes", "drive_type", "pool", "is_portable",
        "media_type", "form_factor", "notes", "last_seen_at", "last_mount",
        "scan_state", "scan_completed_at", "active",
        "smart_serial", "smart_type", "health_verdict", "health_checked_at",
        "volume_guid", "disk_serial", "walk_status",
        "table_id", "disk_bytes", "partition_offset", "health_stale",
        "scanned_used_bytes",
    }
    sets, vals = [], []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k}=?")
            vals.append(v)
    if not sets:
        return
    vals.append(disk_id)
    db.execute(f"UPDATE disk SET {', '.join(sets)} WHERE disk_id=?", vals)


def touch_seen(disk_id: int, vol: Volume) -> None:
    update_disk(
        disk_id,
        volume_label=vol.label,
        filesystem=vol.filesystem,
        capacity_bytes=vol.capacity_bytes,
        free_bytes=vol.free_bytes,
        drive_type=vol.drive_type,
        last_seen_at=db.now_iso(),
        last_mount=vol.mount,
    )


def rebind(disk_id: int, vol: Volume) -> bool:
    """格式化後身分變了，把登記資料接到新身分上。

    ★ 所有識別欄位要一起換，而且用**同一套語意**：讀得到就寫、讀不到就清。
      只換其中幾欄的話，留著的舊值下一次會跟新的矛盾，這顆碟就永遠掃不了，
      而且使用者不知道為什麼（v0.7.1 修過 GUID 那一欄）。清空只是少一道比對，
      之後讀得到時會問使用者一次是不是同一顆，確認後補上。

    這裡覆寫身分是安全的，因為**這是使用者明確同意的動作**，
    跟 _make_guard() 裡「掃描途中偷偷蓋掉」完全是兩回事：
    那邊沒有人在看，是複製碟偷天換日的入口；這邊是使用者主動宣告
    「這顆就是原本那顆」。

    回傳 False = 這次一個強依據都讀不到，之後只能靠卷序號認。
    """
    seen = observed(vol)
    fields = {
        "volume_serial": vol.serial,
        "volume_guid": seen["volume_guid"],
        "disk_serial": str(seen["adapter_serial"] or ""),
        "table_id": seen["table_id"],
        "disk_bytes": seen["disk_bytes"],
        "partition_offset": seen["partition_offset"],
    }
    if seen["drive_serial"]:
        fields["smart_serial"] = seen["drive_serial"]
    update_disk(disk_id, **fields)
    touch_seen(disk_id, vol)
    identity_v2.record(disk_id, "known", seen)
    return bool(seen["volume_guid"] or seen["table_id"])


def deactivate(disk_id: int) -> None:
    update_disk(disk_id, active=0)


class BackupFailed(RuntimeError):
    """封存之前的備份沒做成——那就不動。"""


def _backup_before(reason: str) -> str:
    """大動作之前，先做一份**永久保留**的備份。回傳備份路徑。

    ★ 封存雖然一筆都不刪，但它會把整顆碟的編目改掛到另一筆登記——
      萬一哪裡判斷錯了，要有一份「搬之前」的樣子可以還原。
      一般備份會被搬到外接碟，所以這一份一定要標成永久保留（KEEP），
      永遠留在本機。
    ★ 備份做不成就不動。兩邊代價不對稱：不動只是晚一點做，做錯了要能回頭。
    """
    ok, msg, made = db.backup_catalog(reason=reason, keep=True)
    if not ok or not made:
        raise BackupFailed("動手之前的備份沒有成功，所以這次不動：" + msg)
    return made[0]


def archive_catalog(disk_id: int, backup: bool = True) -> tuple[int, int]:
    """把這顆碟目前的編目**整份搬**到一筆封存的登記下，一筆都不刪。

    回傳 (封存登記的 disk_id, 搬過去的檔案數)。

    給「重新綁定之後，舊編目已經不對應實體內容」用（碟被格式化過）。
    使用者的原則：**所有動作都是移動和複製，沒有刪除。**
    以前這裡是 wipe_catalog_keep_disk()——把舊編目整份 DELETE（v0.9.1 拿掉了）。
    現在改成搬家：
      * 舊的檔案列、資料夾列、掃描紀錄、爭議區的組，改掛到一筆新的
        「封存」登記（停用、沒有任何識別欄位，所以永遠不會被認成實體碟）
      * 那些檔案已經不在任何碟上了（碟格式化過），所以標成「已消失」——
        爭議區會把「別處也找不到同樣內容」的列出來，那正是
        「格式化之前有、現在哪裡都沒有」的清單
      * 縮圖不用動：路徑裡的碟號資料夾不變，新掃描的檔案編號一定比較大，
        不會蓋到舊的
      * 健康紀錄與事件記錄屬於實體碟，留在原本的登記上
    """
    disk_id = _checked_id(disk_id)
    d = get_disk(disk_id)
    if d is None:
        raise ValueError(f"沒有 disk_id={disk_id}")
    n = int(db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?", (disk_id,), 0) or 0)
    if backup:
        _backup_before(f"archive-disk{disk_id}")
    now = db.now_iso()
    base = f"{d['nickname']}（封存 {now[:10]}）"
    nick, i = base, 2
    while get_by_nickname(nick) is not None:
        nick = f"{base}-{i}"
        i += 1
    with db.transaction():
        cur = db.execute(
            """INSERT INTO disk(nickname, volume_serial, volume_label, filesystem,
                                capacity_bytes, free_bytes, drive_type, pool,
                                is_portable, media_type, form_factor, notes,
                                volume_guid, disk_serial, registered_at,
                                last_seen_at, last_mount, scan_state, walk_status,
                                scan_completed_at, active)
               VALUES(?,'',?,?,?,?,?,?,?,?,?,?,'','',?,?,?,'archived','archived',?,0)""",
            (nick, d["volume_label"], d["filesystem"], d["capacity_bytes"],
             d["free_bytes"], d["drive_type"], d["pool"], d["is_portable"],
             d["media_type"], d["form_factor"],
             f"[{d['disk_id']}] {d['nickname']} 重新綁定（格式化）之前的編目，"
             f"{now[:16].replace('T', ' ')} 封存。這些檔案已經不在任何碟上。",
             now, d["last_seen_at"], d["last_mount"], d["scan_completed_at"]))
        new_id = int(cur.lastrowid)
        for t in ("file", "folder", "scan_run", "scan_error", "dispute",
                  "file_version"):
            db.execute(f"UPDATE {t} SET disk_id=? WHERE disk_id=?", (new_id, disk_id))
        db.execute("UPDATE file SET missing_since=COALESCE(missing_since, ?)"
                   " WHERE disk_id=?", (now, new_id))
        db.execute("UPDATE folder SET missing_since=COALESCE(missing_since, ?)"
                   " WHERE disk_id=?", (now, new_id))
        db.execute("UPDATE disk SET scan_state='never', walk_status='never',"
                   " scan_completed_at=NULL WHERE disk_id=?", (disk_id,))
    return new_id, n


def reactivate(disk_id: int) -> None:
    update_disk(disk_id, active=1)


def _checked_id(disk_id) -> int:
    """disk_id 一定要是正整數（True、''、'..'、0 這些都不行）。"""
    if isinstance(disk_id, bool) or not isinstance(disk_id, int) or disk_id <= 0:
        raise ValueError(f"disk_id 必須是正整數，收到 {disk_id!r}")
    return disk_id


# ---------------------------------------------------------------- 在線比對
def identity_conflict(d: sqlite3.Row, vol: Volume, seen: dict | None = None) -> str | None:
    """認得是這一顆，但磁碟區換過了 → 回傳原因，要使用者確認才能掃。

    硬碟是同一顆（分割表或硬碟序號相符）、磁碟區 GUID 卻不同，多半是格式化過。
    直接掃的話，舊的檔案清單會整份被標成「已消失」；而整顆複製出來的碟
    分割表也一樣，同樣長這樣。所以這裡不能自動放行。
    """
    from . import identity
    guid = (seen or observed(vol))["volume_guid"]
    old = d["volume_guid"] or ""
    if not (old and guid and identity.differs("volume_guid", old, guid)):
        return None
    if vol.serial and d["volume_serial"] and vol.serial != d["volume_serial"]:
        return "是同一顆硬碟，但裡面的磁碟區換過了（通常是格式化過）"
    return ("磁碟區 GUID 不符：硬碟和卷序號都一樣，但磁碟區 GUID 不同"
            "（可能在別台電腦重新接過，或這是整顆複製出來的硬碟）")


def table_mismatch(d: sqlite3.Row, mount: str) -> str | None:
    """這個掛載點現在的分割表或整顆容量跟登記的不同 → 回傳說明。讀不到的不比。"""
    target = os.path.normcase(os.path.normpath(str(mount)))
    for v in list_volumes():
        if os.path.normcase(os.path.normpath(v.mount)) != target:
            continue
        seen = observed(v)
        now, old = seen["table_id"], d["table_id"] or ""
        if old and now and old != now:
            return f"硬碟的分割表跟登記的不一樣（登記 {old}，現在 {now}）。"
        if d["disk_bytes"] and seen["disk_bytes"] and d["disk_bytes"] != seen["disk_bytes"]:
            return (f"整顆硬碟的容量跟登記的不一樣（登記 {d['disk_bytes']:,}，"
                    f"現在 {seen['disk_bytes']:,} 位元組）。")
    return None


def serial_conflict(d: sqlite3.Row, vol: Volume) -> str | None:
    """序號對上了，但容量或標籤明顯不符——可能是克隆碟或序號碰撞。

    FAT/exFAT 的 VolumeID 是格式化當下由時間戳導出的 32 位數，所以
    (a) 磁碟複製工具做出來的克隆碟，序號必然跟來源相同；
    (b) 同一批、同一個工具、在很接近的時間格式化的 exFAT 碟可能撞號。
    規格的媒體池正好就是 exFAT。撞號而不檢查的話，兩顆碟的檔案會用
    ON CONFLICT(disk_id, rel_path) 互相覆蓋，混進同一個 disk_id，事後無從分辨。
    """
    cap, vcap = d["capacity_bytes"] or 0, vol.capacity_bytes or 0
    if cap and vcap and abs(cap - vcap) / max(cap, vcap) > 0.01:
        from .ui import fmt_size
        return (f"容量不符：登記時是 {fmt_size(cap)}，現在讀到 {fmt_size(vcap)}")
    old_label = (d["volume_label"] or "").strip()
    new_label = (vol.label or "").strip()
    if old_label and new_label and old_label != new_label:
        return f"磁碟區標籤不符：登記時是「{old_label}」，現在是「{new_label}」"
    return None


def match_online(write: bool = True) -> tuple[
        list[tuple[sqlite3.Row, Volume]], list[Volume],
        list[tuple[sqlite3.Row, Volume, str]]]:
    """回傳 (已登記且在線的, 在線但沒登記的, 序號對上但資料不符的)。

    `write=False` 是**純查詢**版：不呼叫 touch_seen()、也不補身分欄位。
    純顯示的畫面（硬碟清單、選碟、健康總覽）要用這個。

    為什麼要分：v0.7.1 把三個畫面的「在線」燈統一改走這裡之後，
    每次畫面重繪都變成 8 顆碟 × (touch_seen + 可能的身分回填) 筆 UPDATE，
    而且 synchronous=FULL 之下每筆各自 fsync。更要緊的是「補身分欄位」
    這件事本來是偵測／掃描／重新綁定這些**刻意動作**才該發生的，
    變成「看一眼清單」就會發生——那是不該被畫面重繪觸發的副作用。
    """
    vols = list_volumes()
    known: list[tuple[sqlite3.Row, Volume]] = []
    unknown: list[Volume] = []
    suspect: list[tuple[sqlite3.Row, Volume, str]] = []
    for v in vols:
        d, why = identify(v, write)
        if d is None:
            unknown.append(v)
        elif why:
            suspect.append((d, v, why))
        else:
            known.append((d, v))
    return known, unknown, suspect


def identify(v: Volume, write: bool = True) -> tuple[sqlite3.Row | None, str]:
    """這個磁碟區是哪一筆登記？(登記列, "") 確定；(登記列, 原因) 要問使用者；(None, "") 沒登記過。

    `write=True` 會記一筆辨識紀錄；確定是哪一顆時，也更新容量並補上空著的識別欄位。
    """
    seen = observed(v)
    res = judge_volume(v, seen)
    if write:
        identity_v2.record(res["disk_id"], res["status"], seen)
    if res["status"] == "new":
        return None, ""
    if res["status"] == "uncertain":
        # 不自動採用，也不自動當成新碟——交給使用者判斷
        return get_disk(res["candidates"][0]["disk_id"]), _uncertain_why(res)
    d = get_disk(res["disk_id"])
    why = identity_conflict(d, v, seen) or serial_conflict(d, v)
    if why:
        return d, why
    if write:
        touch_seen(d["disk_id"], v)
        _backfill_identity(d, seen)
        d = get_disk(d["disk_id"])
    return d, ""


def _uncertain_why(res: dict) -> str:
    parts = [f"像「{get_disk(c['disk_id'])['nickname']}」：{c['why']}"
             for c in res["candidates"]]
    return "無法確定是哪一顆。" + "；".join(parts)


def _backfill_identity(d: sqlite3.Row, seen: dict) -> None:
    """登記時沒抓到的識別資料，之後看到了就補上。

    只補空的，不覆寫既有值——覆寫就是複製碟偷天換日的入口。
    分割表識別碼只在磁碟區 GUID 相符時補：那才證明現在讀到的分割表是這一顆的。
    """
    fields = {}
    if seen["volume_guid"] and not (d["volume_guid"] or ""):
        fields["volume_guid"] = seen["volume_guid"]
    if seen["adapter_serial"] and not (d["disk_serial"] or ""):
        fields["disk_serial"] = str(seen["adapter_serial"])
    guid_ok = seen["volume_guid"] and seen["volume_guid"] == (d["volume_guid"] or "")
    if guid_ok and seen["table_id"] and not (d["table_id"] or ""):
        fields.update(table_id=seen["table_id"], disk_bytes=seen["disk_bytes"],
                      partition_offset=seen["partition_offset"])
    if fields:
        update_disk(d["disk_id"], **fields)


def online_mount(disk_id: int) -> str | None:
    """這顆碟現在掛在哪？沒插、或身分對不上，都回 None。"""
    d = get_disk(disk_id)
    if d is None:
        return None
    for v in list_volumes():
        cand, _status = match_volume(v)
        if cand is None or cand["disk_id"] != disk_id:
            continue
        if identity_conflict(d, v) or serial_conflict(d, v):
            return None
        touch_seen(disk_id, v)
        return v.mount
    return None


def rebind_candidates(vol: Volume) -> list[sqlite3.Row]:
    """這顆沒登記過的碟，可能是哪一顆已登記的碟被格式化了？

    比對容量（±3%）且目前不在線的碟。
    """
    online_serials = {v.serial for v in list_volumes()}
    out = []
    for d in list_disks(active_only=True):
        if d["volume_serial"] and d["volume_serial"] in online_serials:
            continue
        cap = d["capacity_bytes"] or 0
        if cap and vol.capacity_bytes:
            if abs(cap - vol.capacity_bytes) / max(cap, vol.capacity_bytes) <= 0.03:
                out.append(d)
        elif not cap:
            out.append(d)
    return out


# ---------------------------------------------------------------- 統計
def disk_stats(disk_id: int) -> dict:
    """這顆碟的編目統計。已標記 missing 的列一律不算——它們在碟上不存在了。"""
    row = db.q1(
        "SELECT COUNT(*) c, COALESCE(SUM(size_bytes),0) b FROM file"
        " WHERE disk_id=? AND missing_since IS NULL", (disk_id,))
    # pending 與 partial 分開算。partial 是「檔案好好的，只是某個 metadata
    # 沒拿到」（壞圖、假副檔名、冷門格式），重跑幾次都會是 partial，
    # 所以它不算「待探測」也不影響 scan_state——但要看得到，不然使用者
    # 不知道有一批檔案的 metadata 是缺的。
    pend = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL"
        " AND probe_state IN ('pending','changed')", (disk_id,), 0)
    partial = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL"
        " AND probe_state='partial'", (disk_id,), 0)
    failed = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL"
        " AND probe_state='failed'", (disk_id,), 0)
    missing = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NOT NULL",
        (disk_id,), 0)
    errs = db.scalar("SELECT COUNT(*) FROM scan_error WHERE disk_id=?", (disk_id,), 0)
    return {
        "files": row["c"] if row else 0,
        "bytes": row["b"] if row else 0,
        "pending": pend,
        "partial": partial,
        "failed": failed,
        "missing": missing,
        "errors": errs,
    }


def suggested_nickname(vol: Volume) -> str:
    from .ui import fmt_size
    base = vol.label.strip() or vol.model.strip() or "碟"
    base = "".join(ch for ch in base if ch not in '\\/:*?"<>|').strip()
    size = fmt_size(vol.capacity_bytes).replace(".0", "")
    name = f"{base}-{size}"
    if get_by_nickname(name) is None:
        return name
    i = 2
    while get_by_nickname(f"{name}-{i}") is not None:
        i += 1
    return f"{name}-{i}"


def guess_pool(vol: Volume) -> str:
    fs = (vol.filesystem or "").upper()
    if fs == "EXFAT":
        return "media"
    if fs == "NTFS":
        return "main"
    return "unassigned"


def quick_pool(vol: Volume) -> str:
    """首頁一鍵登記新碟時用的池：只會是「主池」或「未指定」，**絕不是媒體池**。

    guess_pool() 對 exFAT 的建議是媒體池；那個建議在「登記」選單裡有一道確認
    （_confirm_media_pool），因為媒體池會把整顆碟的檔案標成「可再取得」，
    而重掃不會收回——私人照片被當成弄丟也沒關係，是整套系統最危險的那個方向。
    一鍵流程不問池，所以不能照 guess_pool() 走。主池／未指定都是「未判定＝不可再生」
    的那一邊，之後要改到「已建檔的硬碟 → 選這顆 → 硬碟資料」。
    """
    return "main" if (vol.filesystem or "").upper() == "NTFS" else "unassigned"


def guess_portable(vol: Volume) -> bool:
    if vol.drive_type == "removable":
        return True
    bt = (vol.bus_type or "").upper()
    return bt in ("USB", "SD", "MMC")


def is_system_volume(vol: Volume) -> bool:
    sysdrive = os.environ.get("SystemDrive", "C:")
    return vol.mount.upper().startswith(sysdrive.upper())
