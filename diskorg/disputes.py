"""爭議區：要你決定、但現在不想決定的，以及所有「有疑慮」的東西。

使用者的原話：
    「算了，創建一個爭議區，後面再來處理」
    「這些爭議區一律備份，有疑慮都丟進來」

所以這個模組只做三件事：
  1. 找出來（rebuild）——從編目裡把該進來的全部撈出來分組
  2. 記下來（decide）——你的決定只是**註記**，給之後的階段看
  3. 保護住——policy.deletion_blocker() / must_backup() / format_blocker()
     只要檔案還在爭議區（不管做了什麼決定），一律擋刪除、一律列為必須備份

★★ 這裡沒有任何一行會刪檔案、搬檔案、改檔案，也不會寫 file 表。
   唯一會寫的是 dispute / dispute_member 兩張表，而且整次重建在一個交易裡，
   失敗就整個 ROLLBACK，上一次的內容（包括你的決定）原封不動。

★ 規格 §3：檔名可能是亂碼。所以「內容相同」只看雜湊、「最適合留的那份」
  只看碟的狀況與雜湊種類，**不看檔名也不看路徑名稱**。
"""
from __future__ import annotations

import hashlib
import os
from collections import Counter, defaultdict
from datetime import datetime

from . import csvsafe, db, policy
from .pathkey import key as _pk

# ---------------------------------------------------------------- 種類
SAME_CONTENT = "same_content"
ARCHIVE_COPY = "archive_copy"
SAME_NAME = "same_name"
UNREADABLE = "unreadable"
UNSTABLE = "unstable"
CLOUD_ONLY = "cloud_only"
VANISHED = "vanished"
REPLACED = "replaced"
UNSEEN_DIR = "unseen_dir"
SKIPPED_DIR = "skipped_dir"
NAME_CLASH = "name_clash"
ARCHIVE_UNREAD = "archive_unread"

DECIDE_KINDS = (SAME_CONTENT, ARCHIVE_COPY)
DOUBT_KINDS = (UNREADABLE, UNSTABLE, CLOUD_ONLY, VANISHED, REPLACED,
               UNSEEN_DIR, SKIPPED_DIR, NAME_CLASH, ARCHIVE_UNREAD)
AUTO_KINDS = (SAME_NAME,)
ALL_KINDS = DECIDE_KINDS + DOUBT_KINDS + AUTO_KINDS

KIND_LABELS = {
    SAME_CONTENT: "內容相同",
    ARCHIVE_COPY: "壓縮檔裡外各一份",
    SAME_NAME: "檔名相同、內容不同",
    UNREADABLE: "讀不出來",
    UNSTABLE: "探測時一直在變",
    CLOUD_ONLY: "雲端佔位檔",
    VANISHED: "不見了，別處也找不到",
    REPLACED: "同一個檔名被換成另一個",
    UNSEEN_DIR: "讀不到的資料夾或檔案",
    SKIPPED_DIR: "被跳過、可能是你的資料夾",
    NAME_CLASH: "兩個名字只差大小寫",
    ARCHIVE_UNREAD: "壓縮檔內容看不到",
}

KIND_HELP = {
    SAME_CONTENT: "位元完全相同的檔案（檔名同不同都算）。要不要只留一份，之後再決定。",
    ARCHIVE_COPY: "壓縮檔裡有、外面也解開了一份（規格 §7：留哪一種由你決定）。",
    SAME_NAME: "不用決定：內容不同的每一份都會留下，之後搬到同一處時自動改名。",
    UNREADABLE: "探測時讀不出來。可能是壞軌、權限或路徑問題——內容現在沒有任何驗證過的紀錄。",
    UNSTABLE: "探測時檔案還在被寫入（下載中、程式開著）。等它穩定後再掃一次。",
    CLOUD_ONLY: "OneDrive 之類的佔位檔：內容在雲端，不在這顆碟上。換碟、格式化前先確認雲端那份還在。",
    VANISHED: "編目裡有、碟上已經沒有了，而且其他碟上也找不到同樣的內容。不是你刪的話，這就是遺失。",
    REPLACED: "同一個路徑上的照片／影片／錄音被換成另一個，舊的那個在任何碟上都找不到了。",
    UNSEEN_DIR: "這些地方打不開，底下現在有什麼不知道。之前編到的檔案先一律保護。",
    SKIPPED_DIR: "被「系統資料夾」規則跳過，但它不在碟的最上層，很可能是你自己取的同名資料夾。",
    NAME_CLASH: "同一個資料夾裡兩個檔名只差大小寫，編目只記得到其中一個（另一個沒有任何紀錄）。",
    ARCHIVE_UNREAD: "壓縮檔的目錄表讀不到（沒裝 7-Zip、加密、損壞）或只讀到一部分，裡面有什麼不知道。",
}

STATUS_LABELS = {
    "open": "待處理",
    "later": "稍後再說",
    "keep_all": "全部保留",
    "keep_one": "只留一份（仍全部備份）",
    "noted": "看過了（照樣保護）",
    "auto": "不用決定",
    "gone": "已不成立",
}
PENDING_STATUSES = ("open", "later")
DECIDED_STATUSES = ("keep_all", "keep_one", "noted")

# 每一種可以做的決定（keep_one 只有「內容相同」與「壓縮檔裡外」可以選）
ALLOWED_DECISIONS = {k: ("later", "noted", "open") for k in DOUBT_KINDS + AUTO_KINDS}
ALLOWED_DECISIONS[SAME_CONTENT] = ("keep_all", "keep_one", "later", "open")
ALLOWED_DECISIONS[ARCHIVE_COPY] = ("keep_all", "keep_one", "later", "open")

FLAG_LABELS = {
    "cross_disk": "分散在不同碟",
    "same_disk": "同一顆碟上有好幾份",
    "hardlink": "有幾個路徑是同一份實體資料（硬連結）",
    "hardlink_unknown": "同一顆 NTFS 碟上：Windows 判不出是不是硬連結",
    "sampled": "大檔只比對了頭中尾，還不確定",
    "in_project": "在專案資料夾裡",
    "untrusted_disk": "有一份在還沒完整掃描的碟上",
    "danger_disk": "有一份在健檢結果「建議備份」的碟上",
    "archive_truncated": "壓縮檔目錄表只讀到一部分",
    "unknown_content": "消失前沒有雜湊，無法確認別處有沒有",
    "not_seen_last_walk": "有一份在最近一次走訪沒檢查到的地方",
    "found_elsewhere": "別處有同樣的內容",
}

# 小檔（desktop.ini、Thumbs.db 之類）不列：數量極大、沒有決定可做。
# 不列不等於不保護——它們照樣受 replaceable 的規則保護；報表會寫出有幾組沒列。
MIN_BYTES = 4096

# 「檔名相同」刻意略過的系統雜檔名。只影響「不用決定」那一類，不影響任何保護。
GENERIC_NAMES = frozenset({
    "desktop.ini", "thumbs.db", ".ds_store", "ehthumbs.db", "folder.jpg",
    "albumartsmall.jpg", "cover.jpg", "icon\r", ".nomedia",
})

# 走訪時「讀不到」的那幾種錯誤（跳過不算，見 SKIP_STAGES）
UNSEEN_STAGES = ("walk", "walk-iter", "is_dir", "stat", "reparse-unknown",
                 "dirkey-unknown", "walk-loop")

# 可以拿來比「是不是同一張」的拍攝時間來源（mtime 與檔名推的不算）
_TRUSTED_TIME = ("exif", "video", "doc")

_USABLE_F = policy.hash_usable_sql("f")
_USABLE_G = policy.hash_usable_sql("g")


# ================================================================ 共用
def _context() -> dict:
    """各碟的狀況（健康、有沒有完整掃描、檔案系統）與專案資料夾清單。"""
    disks_info = {}
    for d in db.q("SELECT * FROM disk"):
        ok, _why = policy.disk_is_scan_trusted(d)
        disks_info[d["disk_id"]] = {
            "nick": d["nickname"], "fs": d["filesystem"], "trusted": ok,
            "verdict": policy._verdict(d), "pool": d["pool"],
        }
    # 規格 §3：出現專案檔的資料夾整個視為專案包。
    # 碟的最上層不算（一顆碟根目錄放了一個 .psd，不代表整顆碟是一個專案）。
    proj = set()
    for r in db.q("SELECT DISTINCT disk_id, parent_path FROM file"
                  " WHERE kind='project' AND missing_since IS NULL"
                  "   AND COALESCE(parent_path,'') <> ''"):
        proj.add((r["disk_id"], _pk(r["parent_path"])))
    # 每顆碟最後一次「走完全程」的走訪（完成或完成但有讀不到的地方）
    last_walk = {r["disk_id"]: (r["run_id"], r["mount_point"]) for r in db.q(
        "SELECT disk_id, run_id, mount_point FROM scan_run s"
        " WHERE phase='walk' AND status IN ('done','incomplete')"
        "   AND run_id = (SELECT MAX(run_id) FROM scan_run t"
        "                 WHERE t.disk_id=s.disk_id AND t.phase='walk'"
        "                   AND t.status IN ('done','incomplete'))")}
    return {"disks": disks_info, "proj": proj, "last_walk": last_walk}


def _in_project(ctx, disk_id, parent_path) -> bool:
    if not ctx["proj"]:
        return False
    parts = _pk(parent_path).split("/")
    for i in range(len(parts), 0, -1):
        if (disk_id, "/".join(parts[:i])) in ctx["proj"]:
            return True
    return False


def _not_seen_last_walk(ctx, m) -> bool:
    lw = ctx["last_walk"].get(m["disk_id"])
    if not lw:
        return False                    # 沒有完整走訪過的碟另外有 untrusted_disk
    try:
        return m["seen_run"] is None or int(m["seen_run"]) < int(lw[0])
    except (TypeError, ValueError, IndexError, KeyError):
        return False


def _sig(members) -> str:
    body = ",".join(sorted(f"{fid}:{role or ''}" for fid, role, _d in members))
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]


def _parent_of(rel: str) -> str:
    rel = str(rel or "")
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _group(kind, key, members, **kw) -> dict:
    g = {"kind": kind, "key": key, "members": members, "disk_id": None,
         "subject": "", "confirmed": None, "flags": [], "n_disks": None,
         "bytes_each": None, "waste": None, "suggest_action": None,
         "suggest_why": "", "suggested_file_id": None, "best_why": ""}
    g.update(kw)
    return g


def _files_under(disk_id: int, rel: str) -> list:
    """這顆碟上某個資料夾底下（含子資料夾）編目裡有的檔案。"""
    pk = _pk(rel)
    esc = pk.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return db.q("SELECT file_id FROM file WHERE disk_id=?"
                " AND (path_key = ? OR path_key LIKE ? ESCAPE '\\')",
                (disk_id, pk, esc + "/%"))


# ================================================================ 各類收集
def _collect_same_content(ctx) -> list[dict]:
    db.execute("DROP TABLE IF EXISTS temp._dk")
    db.execute("CREATE TEMP TABLE _dk(quick_hash TEXT, hash_algo TEXT)")
    db.execute(
        f"INSERT INTO _dk SELECT f.quick_hash, f.hash_algo FROM file f"
        f" WHERE {_USABLE_F} AND f.size_bytes >= ?"
        f" GROUP BY f.quick_hash, f.hash_algo HAVING COUNT(*) > 1",
        (MIN_BYTES,))
    rows = db.q(
        f"SELECT f.file_id, f.disk_id, f.rel_path, f.parent_path, f.name,"
        f"       f.size_bytes, f.inode, f.nlink, f.hash_kind, f.quick_hash,"
        f"       f.hash_algo, f.capture_time, f.seen_run"
        f" FROM _dk k JOIN file f ON f.quick_hash = k.quick_hash"
        f"                       AND f.hash_algo IS k.hash_algo"
        f" WHERE {_USABLE_F} AND f.size_bytes >= ?"
        f" ORDER BY f.quick_hash, f.hash_algo, f.file_id", (MIN_BYTES,))
    db.execute("DROP TABLE IF EXISTS temp._dk")

    out = []
    buckets: dict[tuple, list] = defaultdict(list)
    for r in rows:
        buckets[(r["quick_hash"], r["hash_algo"])].append(r)
    for (qh, algo), ms in buckets.items():
        if len(ms) < 2:
            continue
        out.append(_same_content_group(ctx, qh, algo, ms))
    return out


def _same_content_group(ctx, qh, algo, ms) -> dict:
    disks_of = Counter(m["disk_id"] for m in ms)
    size = int(ms[0]["size_bytes"] or 0)
    confirmed = all(m["hash_kind"] == "full" for m in ms)
    flags = []
    if len(disks_of) > 1:
        flags.append("cross_disk")
    physical = 0
    for did, n in disks_of.items():
        here = [m for m in ms if m["disk_id"] == did]
        fs = ctx["disks"].get(did, {}).get("fs")
        known = {m["inode"] for m in here
                 if policy.hardlink_state(m, fs) != policy.HARDLINK_UNKNOWN
                 and m["inode"]}
        unknown = [m for m in here
                   if policy.hardlink_state(m, fs) == policy.HARDLINK_UNKNOWN]
        if policy.fs_can_hardlink(fs) is False:
            physical += len(here)
        else:
            physical += len(known) + len(unknown)
            if n > 1:
                inodes = [m["inode"] for m in here if m["inode"]]
                if len(inodes) != len(set(inodes)):
                    flags.append("hardlink")
                if unknown:
                    flags.append("hardlink_unknown")
        if n > 1 and "same_disk" not in flags:
            flags.append("same_disk")
    if not confirmed:
        flags.append("sampled")
    if any(_in_project(ctx, m["disk_id"], m["parent_path"]) for m in ms):
        flags.append("in_project")
    if any(not ctx["disks"].get(m["disk_id"], {}).get("trusted") for m in ms):
        flags.append("untrusted_disk")
    if any(ctx["disks"].get(m["disk_id"], {}).get("verdict") == "danger"
           for m in ms):
        flags.append("danger_disk")
    # 最後一次完整走訪沒有看到的列（多半在被跳過規則擋住的地方，
    # 對帳刻意不判斷它們）：存在與否沒有被確認過，不能當成「這一份還在」。
    unseen = {m["file_id"] for m in ms if _not_seen_last_walk(ctx, m)}
    if unseen:
        flags.append("not_seen_last_walk")
    flags = sorted(set(flags), key=list(FLAG_LABELS).index)

    # 「如果只留一份，最適合的是哪一份」——只看碟的狀況與雜湊，不看名字
    def rank(m):
        di = ctx["disks"].get(m["disk_id"], {})
        return (1 if m["file_id"] in unseen else 0,
                0 if di.get("trusted") else 1,
                policy.PREFERENCE.get(di.get("verdict") or "unknown", 50),
                0 if m["hash_kind"] == "full" else 1,
                0 if m["capture_time"] is not None else 1,
                m["file_id"])
    best = min(ms, key=rank)
    bdi = ctx["disks"].get(best["disk_id"], {})
    best_why = (f"在「{bdi.get('nick', '?')}」上："
                + ("已完整掃描" if bdi.get("trusted") else "這顆碟還沒完整掃描")
                + f"、健康判定「{bdi.get('verdict') or 'unknown'}」")

    if "hardlink" in flags and len(disks_of) == 1 and physical <= 1:
        act, why = "keep_all", "這幾個路徑是同一份實體資料（硬連結），不是複本，本來就只佔一份空間"
    elif not confirmed:
        act, why = "keep_all", "大檔只比對了頭中尾，還不能確定內容相同（要先全檔比對）"
    elif "in_project" in flags:
        act, why = "keep_all", "在專案資料夾裡：專案檔靠路徑找素材，拿掉任何一份，專案可能就打不開"
    elif "untrusted_disk" in flags:
        act, why = "keep_all", "有一份在還沒完整掃描的碟上，那顆碟的編目還不能當定論"
    elif "not_seen_last_walk" in flags:
        act, why = "keep_all", ("有一份在最近一次走訪沒有檢查到的地方（被跳過的資料夾），"
                                "不能確定它還在")
    else:
        act, why = "keep_one", ("內容位元完全相同（全檔比對）。可以只留一份——"
                                "但爭議區一律備份，這個決定只是註記")
    return _group(
        SAME_CONTENT, f"{qh}|{algo or ''}",
        [(m["file_id"], None, None) for m in ms],
        subject=f"{best['name']}（共 {len(ms)} 份）",
        confirmed=1 if confirmed else 0, flags=flags, n_disks=len(disks_of),
        bytes_each=size, waste=max(0, physical - 1) * size,
        suggest_action=act, suggest_why=why,
        suggested_file_id=best["file_id"], best_why=best_why)


def _collect_archive_copy(ctx) -> list[dict]:
    usable_a = policy.hash_usable_sql("a")
    rows = db.q(
        f"SELECT a.file_id AS arch_id, a.disk_id AS arch_disk,"
        f"       a.quick_hash AS aq, a.hash_algo AS aa, a.name AS aname,"
        f"       ae.entry_path, g.file_id AS loose_id,"
        f"       g.disk_id AS loose_disk, g.parent_path AS loose_parent"
        f" FROM archive_entry ae"
        f" JOIN file a ON a.file_id = ae.file_id"
        f" JOIN file g ON g.crc32 = ae.entry_crc AND g.size_bytes = ae.entry_size"
        f" WHERE ae.is_dir = 0 AND COALESCE(ae.entry_crc,'') <> ''"
        f"   AND ae.entry_size >= ?"
        f"   AND {usable_a} AND {_USABLE_G} AND g.file_id <> a.file_id",
        (MIN_BYTES,))
    by_arch: dict[tuple, dict] = {}
    for r in rows:
        k = (r["aq"], r["aa"])
        b = by_arch.setdefault(k, {"archives": set(), "loose": {},
                                   "entries": set(), "name": r["aname"],
                                   "folders": set(), "disks": set()})
        b["archives"].add(r["arch_id"])
        b["disks"].add(r["arch_disk"])
        b["loose"].setdefault(r["loose_id"], r["entry_path"])
        b["entries"].add(r["entry_path"])
        b["folders"].add((r["loose_disk"], r["loose_parent"]))
        b["disks"].add(r["loose_disk"])
    out = []
    for (aq, aa), b in by_arch.items():
        # 同一份壓縮檔的所有複本都算進來（內容一樣，留哪個是同一個問題）
        copies = db.q(f"SELECT f.file_id, f.disk_id FROM file f"
                      f" WHERE f.quick_hash=? AND f.hash_algo IS ? AND {_USABLE_F}",
                      (aq, aa))
        arch_ids = {r["file_id"] for r in copies} | b["archives"]
        b["disks"] |= {r["disk_id"] for r in copies}
        first = min(b["archives"])
        meta = db.q1("SELECT entry_count, truncated FROM archive_meta"
                     " WHERE file_id=?", (first,))
        n_entries = db.scalar(
            "SELECT COUNT(*) FROM archive_entry WHERE file_id=? AND is_dir=0",
            (first,), 0)
        members = [(fid, "archive", None) for fid in sorted(arch_ids)]
        members += [(fid, "loose", ep) for fid, ep in sorted(b["loose"].items())
                    if fid not in arch_ids]
        flags = []
        if len(b["disks"]) > 1:
            flags.append("cross_disk")
        if meta is not None and int(meta["truncated"] or 0):
            flags.append("archive_truncated")
        why = (f"壓縮檔裡 {n_entries:,} 個檔案，其中 {len(b['entries']):,} 個"
               f"在外面也有一份（{len(b['folders'])} 個資料夾）。"
               "比對用的是 CRC32 + 大小（壓縮檔目錄表只給這兩個）。")
        out.append(_group(
            ARCHIVE_COPY, f"{aq}|{aa or ''}", members,
            subject=f"{b['name']}", confirmed=1, flags=flags,
            n_disks=len(b["disks"]), suggest_action="user_choice",
            suggest_why=why))
    return out


def _collect_same_name(ctx) -> list[dict]:
    db.execute("DROP TABLE IF EXISTS temp._nk")
    db.execute("CREATE TEMP TABLE _nk(nk TEXT PRIMARY KEY)")
    db.execute(
        f"INSERT INTO _nk SELECT lower(f.name) FROM file f"
        f" WHERE {_USABLE_F} AND f.size_bytes >= ?"
        f" GROUP BY lower(f.name)"
        f" HAVING COUNT(DISTINCT f.quick_hash || '|' || COALESCE(f.hash_algo,'')) > 1",
        (MIN_BYTES,))
    rows = db.q(
        f"SELECT f.file_id, lower(f.name) AS nk, f.name, f.disk_id,"
        f"       f.quick_hash, f.hash_algo"
        f" FROM file f WHERE {_USABLE_F} AND f.size_bytes >= ?"
        f"   AND lower(f.name) IN (SELECT nk FROM _nk)"
        f" ORDER BY lower(f.name), f.file_id", (MIN_BYTES,))
    db.execute("DROP TABLE IF EXISTS temp._nk")
    buckets: dict[str, list] = defaultdict(list)
    for r in rows:
        if r["nk"] in GENERIC_NAMES:
            continue
        buckets[r["nk"]].append(r)
    out = []
    for nk, ms in buckets.items():
        contents = {(m["quick_hash"], m["hash_algo"]) for m in ms}
        if len(contents) < 2:
            continue
        out.append(_group(
            SAME_NAME, nk, [(m["file_id"], None, None) for m in ms],
            subject=ms[0]["name"], n_disks=len({m["disk_id"] for m in ms}),
            suggest_action="rename",
            suggest_why=(f"{len(contents)} 個不同的內容用同一個名字；"
                         "每一個都會留下，之後放到同一處時自動改名")))
    return out


def _per_folder(kind, rows, why, flags_of=None) -> list[dict]:
    """有疑慮的檔案按「哪顆碟的哪個資料夾」分組：一個資料夾一個決定。"""
    buckets: dict[tuple, list] = defaultdict(list)
    for r in rows:
        buckets[(r["disk_id"], r["parent_path"] or "")].append(r)
    out = []
    for (did, parent), ms in buckets.items():
        flags = sorted({f for m in ms for f in (flags_of(m) if flags_of else [])})
        out.append(_group(
            kind, f"{did}|{_pk(parent)}",
            [(m["file_id"], None, (m["probe_error"] or "")[:300]
              if "probe_error" in m.keys() else None) for m in ms],
            disk_id=did, subject=(parent or "（碟的最上層）"), flags=flags,
            n_disks=1, bytes_each=None, suggest_action="look",
            suggest_why=why))
    return out


def _collect_probe_doubts(ctx) -> list[dict]:
    out = []
    for kind, state in ((UNREADABLE, "failed"), (UNSTABLE, "changed"),
                        (CLOUD_ONLY, "skipped")):
        rows = db.q("SELECT file_id, disk_id, parent_path, probe_error FROM file"
                    " WHERE probe_state=? AND missing_since IS NULL", (state,))
        out += _per_folder(kind, rows, KIND_HELP[kind])
    return out


def _collect_vanished(ctx) -> list[dict]:
    rows = db.q(
        f"SELECT f.file_id, f.disk_id, f.parent_path, f.quick_hash, f.hash_algo,"
        f"       f.probe_state"
        f" FROM file f WHERE f.missing_since IS NOT NULL"
        f"   AND NOT (f.quick_hash IS NOT NULL"
        f"        AND f.probe_state IN ({','.join(repr(s) for s in policy.HASH_USABLE_STATES)})"
        f"        AND EXISTS (SELECT 1 FROM file g WHERE g.quick_hash = f.quick_hash"
        f"                    AND g.hash_algo IS f.hash_algo AND {_USABLE_G}))")

    def flags_of(m):
        if not m["quick_hash"] or m["probe_state"] not in policy.HASH_USABLE_STATES:
            return ["unknown_content"]
        return []
    return _per_folder(VANISHED, rows, KIND_HELP[VANISHED], flags_of)


def _collect_replaced(ctx) -> list[dict]:
    rows = db.q(
        f"SELECT v.version_id, v.file_id, v.disk_id, v.rel_path, v.size_bytes,"
        f"       v.mtime, v.capture_time AS old_cap, v.device_key AS old_dev,"
        f"       v.capture_src AS old_src, f.capture_src AS new_src,"
        f"       f.capture_time AS new_cap, f.device_key AS new_dev"
        f" FROM file_version v JOIN file f ON f.file_id = v.file_id"
        f" WHERE v.kind IN ('image','video','audio') AND v.quick_hash IS NOT NULL"
        f"   AND v.probe_state IN ({','.join(repr(s) for s in policy.HASH_USABLE_STATES)})"
        f"   AND NOT EXISTS (SELECT 1 FROM file g WHERE g.quick_hash = v.quick_hash"
        f"                   AND g.hash_algo IS v.hash_algo AND {_USABLE_G})")
    out = []
    for r in rows:
        # 同一張照片被編輯過（加了標籤、修了色）：拍攝時間與機身都一樣，
        # 那是「改」不是「換」，舊版本不見是正常的。
        # ★ 只有「可信的」拍攝時間可以拿來這樣比（EXIF／影片容器／文件）。
        #   修改時間、檔名推出來的時間不算——那等於拿 mtime 判斷，
        #   而 mtime 本來就會隨著內容一起變。判不出來就當成「換掉」（有疑慮）。
        trusted = (r["old_src"] in _TRUSTED_TIME and r["new_src"] in _TRUSTED_TIME)
        if (trusted and r["old_cap"] is not None and r["new_cap"] is not None
                and abs(float(r["old_cap"]) - float(r["new_cap"])) <= 2
                and (r["old_dev"] or "") == (r["new_dev"] or "")):
            continue
        when = ""
        if r["old_cap"] is not None:
            try:
                when = datetime.fromtimestamp(float(r["old_cap"])).strftime(
                    "%Y-%m-%d %H:%M")
            except (OverflowError, OSError, ValueError):
                when = ""
        detail = (f"舊版本：{int(r['size_bytes'] or 0):,} bytes"
                  + (f"，拍攝時間 {when}" if when else "")
                  + (f"，裝置 {r['old_dev']}" if r["old_dev"] else ""))
        out.append(_group(
            REPLACED, str(r["version_id"]), [(r["file_id"], None, detail)],
            disk_id=r["disk_id"], subject=r["rel_path"], n_disks=1,
            suggest_action="look", suggest_why=KIND_HELP[REPLACED]))
    return out


def _collect_walk_doubts(ctx) -> list[dict]:
    out = []
    for did, (run_id, mount) in ctx["last_walk"].items():
        errs = db.q("SELECT path, stage, message, cause FROM scan_error"
                    " WHERE run_id=? AND stage IN (%s, 'skip-dir', 'name-clash')"
                    % ",".join("?" * len(UNSEEN_STAGES)),
                    (run_id,) + UNSEEN_STAGES)
        for e in errs:
            rel = _rel_of(e["path"], mount)
            if e["stage"] == "skip-dir":
                if not _skip_is_doubtful(rel):
                    continue
                kind = SKIPPED_DIR
            elif e["stage"] == "name-clash":
                kind = NAME_CLASH
            else:
                kind = UNSEEN_DIR
            if kind == NAME_CLASH:
                sib = db.q("SELECT file_id FROM file WHERE disk_id=? AND path_key=?",
                           (did, _pk(rel)))
                members = [(r["file_id"], None, None) for r in sib]
            else:
                members = [(r["file_id"], None, None)
                           for r in _files_under(did, rel)] if rel else []
            why = KIND_HELP[kind]
            if kind == UNSEEN_DIR and e["cause"]:
                why = f"原因：{e['cause']}。" + why
            out.append(_group(
                kind, f"{did}|{_pk(rel)}", members,
                disk_id=did, subject=rel or "（碟的最上層）", n_disks=1,
                suggest_action="look", suggest_why=why))
    return out


def _rel_of(path: str, mount: str | None) -> str:
    """scan_error.path 有時是絕對路徑（打不開的資料夾），有時是相對路徑。"""
    p = str(path or "")
    m = str(mount or "")
    if m and p.startswith(m):
        p = p[len(m):]
    return p.replace("\\", "/").strip("/")


def _skip_is_doubtful(rel: str) -> bool:
    """被系統資料夾規則跳過的，哪些「可能是你的」？

    系統資料夾只會出現在碟的最上層（$RECYCLE.BIN、System Volume Information、
    Recovery……）。在第二層以下看到同名的，八成是使用者自己取的名字
    （例如「照片/Recovery」放救回來的照片）。
    found.000 是 chkdsk 救回來的檔案碎片——那裡面可能是唯一的一份。
    """
    rel = str(rel or "")
    if "/" in rel:
        return True
    name = rel.casefold()
    return name.startswith("found.") and name[6:].isdigit()


def _collect_archive_unread(ctx) -> list[dict]:
    from . import kinds as _k
    exts = sorted(e for e in _k.ARCHIVE_LISTABLE if e != ".iso")
    rows = db.q(
        f"SELECT f.file_id, f.disk_id, f.rel_path, f.name, a.list_ok,"
        f"       a.truncated, a.error, a.entry_count"
        f" FROM file f LEFT JOIN archive_meta a ON a.file_id = f.file_id"
        f" WHERE f.ext IN ({','.join('?' * len(exts))}) AND {_USABLE_F}"
        f"   AND (a.file_id IS NULL OR a.list_ok = 0 OR a.truncated = 1)",
        tuple(exts))
    out = []
    for r in rows:
        if r["list_ok"] is None:
            why = "還沒讀過目錄表（壓縮檔探測沒開、或還沒探測到）"
        elif int(r["truncated"] or 0):
            why = f"目錄表只讀到一部分（共 {int(r['entry_count'] or 0):,} 筆）"
        else:
            why = f"目錄表讀不到：{(r['error'] or '原因不明')[:200]}"
        out.append(_group(
            ARCHIVE_UNREAD, f"{r['disk_id']}|{_pk(r['rel_path'])}",
            [(r["file_id"], None, None)], disk_id=r["disk_id"],
            subject=r["rel_path"], n_disks=1, suggest_action="look",
            suggest_why=why,
            flags=["archive_truncated"] if int(r["truncated"] or 0) else []))
    return out


COLLECTORS = (
    _collect_same_content, _collect_archive_copy, _collect_same_name,
    _collect_probe_doubts, _collect_vanished, _collect_replaced,
    _collect_walk_doubts, _collect_archive_unread,
)


# ================================================================ 重建
def rebuild() -> dict:
    """從編目重新整理爭議區。回傳統計。

    ★ 你做過的決定不會因為重建而消失：
      * 群組還在、成員沒變 → 決定照舊
      * 成員變了（多了或少了一份）→ 退回「待處理」，原本的決定記在 prev_status
      * 群組不成立了（例如另一份被刪了）→ 標成「已不成立」而不是刪掉，
        之後又成立、而且成員跟當初一樣的話，決定自動回來
      * 只有「從來沒被處理過」的群組不成立時才直接拿掉
    ★ 整個重建是一個交易：中途出錯就全部 ROLLBACK，舊的內容原封不動。
    """
    ctx = _context()
    groups: dict[tuple, dict] = {}
    for fn in COLLECTORS:
        for g in fn(ctx):
            groups[(g["kind"], g["key"])] = g

    now = db.now_iso()
    st: Counter = Counter()
    with db.transaction():
        existing = {(r["kind"], r["group_key"]): r
                    for r in db.q("SELECT * FROM dispute")}
        for (kind, key), g in groups.items():
            sig = _sig(g["members"])
            ex = existing.get((kind, key))
            fields = (g["disk_id"], g["subject"], g["confirmed"],
                      ",".join(g["flags"]) or None, len(g["members"]),
                      g["n_disks"], g["bytes_each"], g["waste"],
                      g["suggest_action"], g["suggest_why"],
                      g["suggested_file_id"], g["best_why"], sig, now)
            if ex is None:
                status = "auto" if kind in AUTO_KINDS else "open"
                cur = db.execute(
                    "INSERT INTO dispute(disk_id, subject, confirmed, flags,"
                    " n_members, n_disks, bytes_each, waste_bytes, suggest_action,"
                    " suggest_why, suggested_file_id, best_why, members_sig,"
                    " last_built, kind, group_key, status, first_seen)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    fields + (kind, key, status, now))
                did = int(cur.lastrowid)
                st["new"] += 1
            else:
                did = ex["dispute_id"]
                status, prev = ex["status"], ex["prev_status"]
                last = _last_decision(ex)
                if status == "gone":
                    if sig == ex["members_sig"] and last:
                        status, prev = last, None       # 同一組回來了，決定也回來
                    elif sig == ex["members_sig"] and prev == "later":
                        status, prev = "later", None
                    else:
                        status = "auto" if kind in AUTO_KINDS else "open"
                        prev = last                     # 決定留著給你看
                    st["back"] += 1
                elif status in DECIDED_STATUSES and sig != ex["members_sig"]:
                    prev, status = status, "open"
                    st["reopened"] += 1
                db.execute(
                    "UPDATE dispute SET disk_id=?, subject=?, confirmed=?, flags=?,"
                    " n_members=?, n_disks=?, bytes_each=?, waste_bytes=?,"
                    " suggest_action=?, suggest_why=?, suggested_file_id=?,"
                    " best_why=?, members_sig=?, last_built=?, status=?,"
                    " prev_status=? WHERE dispute_id=?",
                    fields + (status, prev, did))
                db.execute("DELETE FROM dispute_member WHERE dispute_id=?", (did,))
            if g["members"]:
                db.executemany(
                    "INSERT OR IGNORE INTO dispute_member(dispute_id, file_id,"
                    " role, detail) VALUES(?,?,?,?)",
                    [(did, fid, role, detail)
                     for fid, role, detail in g["members"]])
            st[kind] += 1
        for key, ex in existing.items():
            if key in groups:
                continue
            # ★ 只有「你從來沒碰過」的組才可以直接拿掉。
            #   碰過 = 做過任何決定（decided_at 有值）、寫過備註、或者
            #   現在／之前的狀態裡有一個決定。以前只看 prev_status，
            #   於是「決定過 → 成員變了退回待處理 → 不成立 → 回來 → 又不成立」
            #   這一串之後，prev_status 被蓋成 open，決定就消失了，
            #   最後整組被當成沒處理過而刪掉。
            touched = bool(ex["decided_at"] or ex["note"] or _last_decision(ex)
                           or ex["status"] == "later" or ex["prev_status"] == "later")
            if not touched and ex["status"] in ("open", "auto"):
                db.execute("DELETE FROM dispute WHERE dispute_id=?",
                           (ex["dispute_id"],))
                st["dropped"] += 1
            elif ex["status"] != "gone":
                keep_prev = _last_decision(ex) or (
                    "later" if "later" in (ex["status"], ex["prev_status"]) else None)
                db.execute("UPDATE dispute SET status='gone', prev_status=?,"
                           " last_built=? WHERE dispute_id=?",
                           (keep_prev, now, ex["dispute_id"]))
                st["gone"] += 1
        db.set_meta("dispute_built_at", now)
        db.set_meta("dispute_built_run", str(_last_finished_run()))
    return dict(st)


def _last_decision(ex) -> str | None:
    """這一組最近一次真的做過的決定（全部保留／只留一份／看過了）。沒有回 None。"""
    if ex["status"] in DECIDED_STATUSES:
        return ex["status"]
    if ex["prev_status"] in DECIDED_STATUSES:
        return ex["prev_status"]
    return None


def _last_finished_run() -> int:
    return int(db.scalar("SELECT MAX(run_id) FROM scan_run"
                         " WHERE finished_at IS NOT NULL", (), 0) or 0)


def rebuild_reason() -> str:
    """爭議區要不要重新整理：""（不用）／"never"（從來沒整理過，而且有掃描結束過）／
    "changed"（上次整理之後又有掃描結束過）。

    用場次編號比，不用時間字串比：時間只到秒，同一秒內結束的走訪會被漏掉。

    ★ v0.9.5（第 13 輪審查）：以前「從來沒整理過」一律當成要整理——全新的編目、
      一顆碟都還沒掃，第一次進爭議區就說「編目在上次整理爭議區之後有變動
      （有掃描結束過）」，兩句都不是真的。
    """
    last = _last_finished_run()
    built = db.get_meta("dispute_built_run", "")
    if not built:
        return "never" if last > 0 else ""
    try:
        return "changed" if last > int(built) else ""
    except ValueError:
        return "never" if last > 0 else ""


def needs_rebuild() -> bool:
    """編目在上次整理爭議區之後有沒有變過（有掃描結束過）。"""
    return bool(rebuild_reason())


# ================================================================ 決定
class DecisionError(ValueError):
    pass


def decide(dispute_id: int, status: str, file_id: int | None = None,
           note: str | None = None) -> None:
    """記下你的決定。**只寫 dispute 這一列**——不動任何檔案、不動 file 表。"""
    g = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (dispute_id,))
    if g is None:
        raise DecisionError("沒有這一組")
    if g["status"] == "gone":
        raise DecisionError("這一組已經不成立了，不能再做決定")
    allowed = ALLOWED_DECISIONS.get(g["kind"], ())
    if status not in allowed:
        raise DecisionError(f"「{KIND_LABELS.get(g['kind'], g['kind'])}」"
                            f"不能選「{STATUS_LABELS.get(status, status)}」")
    if status == "keep_one":
        if file_id is None or not db.scalar(
                "SELECT 1 FROM dispute_member WHERE dispute_id=? AND file_id=?",
                (dispute_id, file_id), None):
            raise DecisionError("「只留一份」要指定留哪一份（而且要是這一組裡的）")
    else:
        file_id = None
    db.execute(
        "UPDATE dispute SET status=?, decided_file_id=?, decided_at=?,"
        " prev_status=NULL, note=COALESCE(?, note) WHERE dispute_id=?",
        (status, file_id, db.now_iso(), note, dispute_id))


# ================================================================ 查詢
def summary() -> list[dict]:
    """每一種 × 每一種狀態：幾組、幾個檔案。"""
    rows = db.q("SELECT kind, status, COUNT(*) n, COALESCE(SUM(n_members),0) m,"
                " COALESCE(SUM(waste_bytes),0) w FROM dispute"
                " GROUP BY kind, status")
    by: dict[str, dict] = {}
    for r in rows:
        k = by.setdefault(r["kind"], {"kind": r["kind"], "groups": 0,
                                      "pending": 0, "decided": 0, "auto": 0,
                                      "gone": 0, "members": 0, "waste": 0})
        if r["status"] != "gone":
            k["groups"] += r["n"]
            k["members"] += r["m"]
            k["waste"] += r["w"]
        if r["status"] in PENDING_STATUSES:
            k["pending"] += r["n"]
        elif r["status"] in DECIDED_STATUSES:
            k["decided"] += r["n"]
        elif r["status"] == "auto":
            k["auto"] += r["n"]
        elif r["status"] == "gone":
            k["gone"] += r["n"]
    return [by[k] for k in ALL_KINDS if k in by]


def protected_totals() -> dict:
    """爭議區保護了多少東西（一律備份的量）。"""
    row = db.q1(
        "SELECT COUNT(DISTINCT m.file_id) n,"
        "       COALESCE(SUM(f.size_bytes),0) b,"
        "       COALESCE(SUM(CASE WHEN f.replaceable=1 THEN 1 ELSE 0 END),0) rn,"
        "       COALESCE(SUM(CASE WHEN f.replaceable=1 THEN f.size_bytes ELSE 0 END),0) rb"
        " FROM (SELECT DISTINCT m.file_id FROM dispute_member m"
        "       JOIN dispute d ON d.dispute_id=m.dispute_id"
        "       WHERE d.status <> 'gone') m"
        " JOIN file f ON f.file_id = m.file_id"
        " WHERE f.missing_since IS NULL")
    return {"files": row["n"] if row else 0, "bytes": row["b"] if row else 0,
            "replaceable_files": row["rn"] if row else 0,
            "replaceable_bytes": row["rb"] if row else 0}


def small_dupe_groups() -> int:
    """小於 MIN_BYTES 的相同檔案有幾組（沒列進爭議區，報表要說出來）。"""
    return db.scalar(
        f"SELECT COUNT(*) FROM (SELECT 1 FROM file f WHERE {_USABLE_F}"
        f" AND f.size_bytes > 0 AND f.size_bytes < ?"
        f" GROUP BY f.quick_hash, f.hash_algo HAVING COUNT(*) > 1)",
        (MIN_BYTES,), 0)


def list_groups(kind: str | None = None, statuses=None, limit: int = 20,
                offset: int = 0) -> list:
    sql = "SELECT * FROM dispute WHERE 1=1"
    params: list = []
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    if statuses:
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        params += list(statuses)
    sql += (" ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'later' THEN 1"
            " ELSE 2 END, COALESCE(waste_bytes,0) DESC, n_members DESC,"
            " dispute_id LIMIT ? OFFSET ?")
    params += [limit, offset]
    return db.q(sql, params)


def count_groups(kind: str | None = None, statuses=None) -> int:
    sql = "SELECT COUNT(*) FROM dispute WHERE 1=1"
    params: list = []
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    if statuses:
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        params += list(statuses)
    return db.scalar(sql, params, 0)


def members(dispute_id: int) -> list:
    return db.q(
        "SELECT m.role, m.detail, f.file_id, f.disk_id, d.nickname, f.rel_path,"
        "       f.size_bytes, f.hash_kind, f.probe_state, f.missing_since,"
        "       f.mtime, f.capture_time, f.device_key, f.replaceable"
        " FROM dispute_member m JOIN file f ON f.file_id = m.file_id"
        " JOIN disk d ON d.disk_id = f.disk_id"
        " WHERE m.dispute_id=? ORDER BY m.role DESC, f.disk_id, f.rel_path",
        (dispute_id,))


def export_csv(path: str) -> str:
    """每個成員一列。沒有成員的（例如整個讀不到的資料夾）也有一列。"""
    headers = ["群組編號", "種類", "狀態", "主題", "碟", "相對路徑", "大小(bytes)",
               "角色", "說明", "雜湊種類", "探測狀態", "已消失", "建議",
               "建議理由", "建議留的那份", "你的決定留的那份", "標記", "備註"]
    with open(path, "x", newline="", encoding="utf-8-sig") as fp:
        w = csvsafe.writer(fp)      # Excel 打開時不當成公式（見 csvsafe.py）
        w.writerow(headers)
        for g in db.q("SELECT * FROM dispute ORDER BY kind, dispute_id"):
            flags = "、".join(FLAG_LABELS.get(f, f)
                             for f in (g["flags"] or "").split(",") if f)
            base = [g["dispute_id"], KIND_LABELS.get(g["kind"], g["kind"]),
                    STATUS_LABELS.get(g["status"], g["status"]), g["subject"]]
            tail = [g["suggest_action"] or "", g["suggest_why"] or "",
                    g["suggested_file_id"] or "", g["decided_file_id"] or "",
                    flags, g["note"] or ""]
            ms = members(g["dispute_id"])
            if not ms:
                nick = db.scalar("SELECT nickname FROM disk WHERE disk_id=?",
                                 (g["disk_id"],), "") if g["disk_id"] else ""
                w.writerow(base + [nick, "", "", "", "", "", "", ""] + tail)
                continue
            for m in ms:
                w.writerow(base + [
                    m["nickname"], m["rel_path"], m["size_bytes"],
                    m["role"] or "", m["detail"] or "", m["hash_kind"] or "",
                    m["probe_state"] or "", "是" if m["missing_since"] else "",
                ] + tail)
    return path


def is_member(file_id: int) -> bool:
    return bool(policy.dispute_groups_of(file_id))
