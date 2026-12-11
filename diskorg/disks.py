"""硬碟登記表：新增／編輯／停用，以及「現在插著的碟是哪一顆」的比對。

識別靠卷序號（volume serial）。注意：格式化之後序號會變，
所以提供「重新綁定」功能，讓格式化過的碟接回原本的登記資料。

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

from . import db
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


def match_volume(vol: Volume) -> tuple[sqlite3.Row | None, str]:
    """這個在線的磁碟區對應到哪一筆登記？回傳 (登記列, 依據)。

    比對順序是刻意的：

      1. volume_guid   —— 最可靠。不隨碟機代號變動；克隆碟被插上時
                          Windows 會因磁碟簽章衝突重新簽章，通常得到不同 GUID。
      2. disk_serial   —— 實體碟自己的序號。外接盒可能不傳，有就很準。
      3. volume_serial —— 只能當備援。FAT/exFAT 的 VolumeID 是格式化當下
                          由時間戳導出的 32 位數，**克隆碟必然相同**，
                          同批同工具格式化的 exFAT 碟也可能撞號。
                          規格的媒體池正好就是多顆同級距 exFAT。

    舊版整套認碟只看第 3 項，撞號時兩顆碟的檔案會混進同一個 disk_id，
    事後無從分辨。
    """
    guid = ""
    try:
        from . import identity
        guid = identity.volume_guid_for(vol.mount)
    except Exception:
        pass
    if guid:
        d = db.q1("SELECT * FROM disk WHERE volume_guid=? AND volume_guid<>''",
                  (guid,))
        if d is not None:
            return d, "guid"

    ds = str(vol.extra.get("disk_serial") or "").strip()
    if ds:
        # 外接盒回報盒子自己的序號時，好幾筆登記會是同一個碟序號：卷序號也對得上的優先
        d = db.q1("SELECT * FROM disk WHERE disk_serial=? AND disk_serial<>''"
                  " ORDER BY (volume_serial=?) DESC, disk_id", (ds, vol.serial or ""))
        if d is not None:
            return d, "disk_serial"

    if vol.serial:
        d = db.q1("SELECT * FROM disk WHERE volume_serial=?", (vol.serial,))
        if d is not None:
            return d, "volume_serial"
    return None, ""


def same_serial_other_volume(d: sqlite3.Row, vol: Volume) -> bool:
    """只有實體碟序號對得上，卷序號與磁碟區 GUID 兩個都不同。

    程式分不出是哪一種，要使用者選：
      * USB 外接盒／底座回報的是盒子自己的序號——放哪顆碟進去都一樣
      * 同一顆碟被格式化過
    克隆碟（卷序號相同）、讀不到 GUID 的，都不算：那些不能放心登記成另一顆。
    """
    from . import identity
    ds = str(vol.extra.get("disk_serial") or "").strip()
    old_ds = (d["disk_serial"] or "").strip()
    if not (ds and old_ds) or identity.differs("disk_serial", old_ds, ds):
        return False
    old_vs, vs = d["volume_serial"] or "", vol.serial or ""
    if not (old_vs and vs) or old_vs == vs:
        return False
    try:
        guid = identity.volume_guid_for(vol.mount)
    except Exception:
        return False
    old_guid = d["volume_guid"] or ""
    return bool(guid and old_guid and identity.differs("volume_guid", old_guid, guid))


# ---------------------------------------------------------------- 登記
def register(vol: Volume, nickname: str, pool: str = "unassigned",
             is_portable: bool = False, media_type: str = "unknown",
             form_factor: str = "", notes: str = "") -> int:
    """登記一顆在線的碟。

    GUID 與實體碟序號**一定要在這裡就寫進去**。舊版這兩欄是空的，
    要等第一次掃描才補——而克隆碟／序號碰撞造成的傷害正好發生在
    第一次掃描那一刻，補得太晚等於沒補。
    """
    from . import identity
    guid = identity.volume_guid_for(vol.mount)
    disk_serial = str(vol.extra.get("disk_serial") or "")
    cur = db.execute(
        """INSERT INTO disk(nickname, volume_serial, volume_label, filesystem,
                            capacity_bytes, free_bytes, drive_type, pool,
                            is_portable, media_type, form_factor, notes,
                            volume_guid, disk_serial,
                            registered_at, last_seen_at, last_mount, scan_state, active)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'never',1)""",
        (nickname, vol.serial, vol.label, vol.filesystem,
         vol.capacity_bytes, vol.free_bytes, vol.drive_type, pool,
         1 if is_portable else 0, media_type, form_factor, notes,
         guid, disk_serial,
         db.now_iso(), db.now_iso(), vol.mount),
    )
    return int(cur.lastrowid)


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

    ★ 一定要連 volume_guid 一起換。格式化之後 GUID **必然**改變
      （實體碟序號不變），舊版只改卷序號的結果是：
      重新綁定看起來成功了 → 下次認碟時 identity_conflict() 發現
      「登記的 GUID 跟現在讀到的不一樣」→ 掃描選單顯示「⚠身分不符」
      → 這顆碟從此掃不了，而且使用者完全不知道為什麼。

    這裡覆寫身分是安全的，因為**這是使用者明確按 Y 同意的動作**，
    跟 _make_guard() 裡「掃描途中偷偷蓋掉」完全是兩回事：
    那邊沒有人在看，是克隆碟偷天換日的入口；這邊是使用者主動宣告
    「這顆就是原本那顆，只是被我格式化過」。
    """
    from . import identity
    fields = {"volume_serial": vol.serial}
    try:
        guid = identity.volume_guid_for(vol.mount)
    except Exception:
        guid = ""
    ds = str(vol.extra.get("disk_serial") or "").strip()

    # ★ 兩欄要用**同一套語意**：讀得到就寫、讀不到就清。
    #
    # 舊版是 guid 無條件寫（讀不到就寫空字串）、disk_serial 只在讀得到時才寫。
    # 那個不對稱有實際後果：實體碟序號要跑 PowerShell 才拿得到，而外接碟
    # 常常逾時（25 秒）。逾時那次 rebind 會留著**舊碟的**實體序號，
    # 等下一次 PowerShell 成功讀到新碟真正的序號，identity_conflict() 就報
    # 「實體碟序號不符」→ 這顆碟又變成「⚠身分不符」掃不了。
    # 也就是 v0.7.1 修掉的那個 bug，只是換到另一欄重演一次。
    #
    # 「讀不到就清空」是刻意的：留著舊值一定會擋，清空只是少一道比對，
    # 而使用者明確按 Y 說「這就是同一顆」時，少一道比對是可接受的代價。
    # 清空之後下一次 match_online() 的 _backfill_identity() 會把讀得到的補回來。
    fields["volume_guid"] = guid
    fields["disk_serial"] = ds
    update_disk(disk_id, **fields)
    touch_seen(disk_id, vol)
    if not guid and not ds:
        # 兩個都讀不到 → 這顆碟之後只能靠卷序號認，而卷序號擋不住克隆碟。
        # 不要無聲接受，讓呼叫端有機會告訴使用者。
        return False
    return True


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
def identity_conflict(d: sqlite3.Row, vol: Volume, how: str = "") -> str | None:
    """比 serial_conflict 更早、更硬的一關：登記的身分欄位有沒有被打臉。

    只靠卷序號配對上的時候特別要查——克隆碟與 exFAT 撞號都長這樣：
    卷序號一模一樣，但 GUID 或實體碟序號不同。那就不是同一顆碟。
    """
    from . import identity
    try:
        guid = identity.volume_guid_for(vol.mount)
    except Exception:
        guid = ""
    old_guid = (d["volume_guid"] or "") if "volume_guid" in d.keys() else ""
    if old_guid and guid and identity.differs("volume_guid", old_guid, guid):
        return (f"磁碟區 GUID 不符：登記的是 {old_guid[:24]}…，"
                f"現在這顆是 {guid[:24]}…（很可能是克隆碟或序號碰撞）")

    ds = str(vol.extra.get("disk_serial") or "").strip()
    old_ds = (d["disk_serial"] or "") if "disk_serial" in d.keys() else ""
    if old_ds and ds and identity.differs("disk_serial", old_ds, ds):
        return (f"實體碟序號不符：登記的是 {old_ds}，現在這顆是 {ds}"
                "（這是另一顆實體硬碟）")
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
        d, how = match_volume(v)
        if d is None:
            unknown.append(v)
            continue
        why = identity_conflict(d, v, how) or serial_conflict(d, v)
        if why:
            # 不自動採用，也不自動當成新碟——交給使用者判斷
            suspect.append((d, v, why))
            continue
        known.append((d, v))
        if write:
            touch_seen(d["disk_id"], v)
            _backfill_identity(d, v)
    return known, unknown, suspect


def _backfill_identity(d: sqlite3.Row, vol: Volume) -> None:
    """登記時沒抓到的 GUID／實體碟序號，之後看到了就補上。

    只補空的，不覆寫既有值——覆寫就是克隆碟偷天換日的入口。
    """
    from . import identity
    fields = {}
    try:
        guid = identity.volume_guid_for(vol.mount)
    except Exception:
        guid = ""
    if guid and not (d["volume_guid"] or ""):
        fields["volume_guid"] = guid
    ds = str(vol.extra.get("disk_serial") or "").strip()
    if ds and not (d["disk_serial"] or ""):
        fields["disk_serial"] = ds
    if fields:
        update_disk(d["disk_id"], **fields)


def online_mount(disk_id: int) -> str | None:
    """這顆碟現在掛在哪？沒插、或身分對不上，都回 None。"""
    d = get_disk(disk_id)
    if d is None:
        return None
    for v in list_volumes():
        cand, how = match_volume(v)
        if cand is None or cand["disk_id"] != disk_id:
            continue
        if identity_conflict(d, v, how) or serial_conflict(d, v):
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
    的那一邊，之後要改到「更多功能 → 硬碟管理 → 編輯」。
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
