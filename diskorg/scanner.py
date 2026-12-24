"""掃描器：階段①讀檔。

分兩段，兩段都可以隨時 Ctrl+C 中斷，下次接著跑：
  walk  ── 走訪目錄樹，把每個檔案登記成 pending（快，只讀目錄資訊）
  probe ── 逐檔做重活：雜湊、ffprobe、EXIF、Office 作者、壓縮檔目錄表、縮圖

為什麼分兩段：先知道總共有幾個檔案，才能給出有意義的進度與剩餘時間；
而且 walk 很快，中斷後重跑成本低，重活的進度則精確記在每一列上。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import sys
import time

from . import db, disks, hashing, identity, kinds, policy, signals, tools, ui
from . import pathkey as _pathkey
from .config import load_settings, long_path
from .identity import (DiskIdentityChanged, DiskIdentityUnknown,
                       DiskVanished)
from .probes import archive as p_archive
from .probes import exif_session
from .probes import image as p_image
from .probes import media as p_media
from .probes import office as p_office
from .probes import thumbs as p_thumbs

# 掃描狀態。核心規則：**任何非完整掃描都不能產生 done。**
STATES = {
    "never": "未掃描",
    "walking": "走訪中",
    "probing": "探測中",
    "done": "已完成",
    "incomplete": "不完整",          # 有目錄讀不到，或有檔案探測失敗
    "interrupted": "中斷",           # 使用者中斷，或程式被強制結束
    "offline": "掃到一半碟不見了",
    "identity_changed": "掃到一半換成別顆碟",
    "identity_unknown": "掃到一半認不出是哪顆碟",
    # 走訪途中出錯（例如最後一批寫不進資料庫、讀到意外的東西）而停下。
    # 已經寫進去的部分保留，但這一趟不算完整。scan_run 的 status 也用同一個字。
    # ★ v0.9.5 以前這個字不在這張表裡：畫面直接顯示英文 aborted，
    #   而且不在 INCOMPLETE_STATES 裡——「編目不完整的碟」清單看不到它。
    "aborted": "掃到一半出錯停止",
    # 重新綁定（格式化過）時，舊的編目整份搬到一筆封存的登記下。
    # 那些檔案已經不在任何碟上了，所以這個狀態永遠不會被當成可信。
    "archived": "已封存（舊編目）",
}
# 這些狀態代表「這顆碟的編目不能當成完整」
INCOMPLETE_STATES = ("incomplete", "interrupted", "aborted", "offline",
                     "identity_changed", "identity_unknown")

# 「碟本身出問題」——跟「這一段沒跑完」是兩件事，不要混用。
#
# 探測階段出這三種，代表走訪當時的「完整」保證也不再成立（碟不見了／
# 換了一顆／認不出來），所以要把 walk_status 一起降級。
# 但 interrupted / incomplete **不屬於這裡**：那是探測這一段的事，
# 走訪早就完整跑完了。混進來的話就是 v0.6 修掉的那個 bug 重演——
# 探測按 Ctrl+C 會把 walk_status 打成 interrupted，使用者非得整顆重走訪。
# （我用 INCOMPLETE_STATES 取代手寫白名單時真的踩了一次，smoke2 抓到。）
DISK_FAULT_STATES = ("offline", "identity_changed", "identity_unknown")
# 身分守衛丟的例外 → 收尾狀態（跟上面三種一一對應）
_FAULT_STATUS = {DiskVanished: "offline", DiskIdentityChanged: "identity_changed",
                 DiskIdentityUnknown: "identity_unknown"}

# 收尾複驗前至少要讓這麼久過去，才看得出檔案還在不在變。
# 只在「有 mtime 很新的檔案」時付這個代價，而且整輪只付一次。
SETTLE_MIN_GAP = 0.4


def state_label(state: str) -> str:
    return STATES.get(state, state or "?")


FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# OneDrive / 雲端「線上可用」佔位檔。碰到它們就會觸發下載，
# 幾 GB 的影片會被默默拉下來，所以一律跳過不做雜湊與探測。
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
CLOUD_MASK = (FILE_ATTRIBUTE_OFFLINE
              | FILE_ATTRIBUTE_RECALL_ON_OPEN
              | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)


def _dir_key(entry):
    """目錄的唯一身分，用來偵測連結造成的循環。"""
    try:
        st = entry.stat(follow_symlinks=True)
        if st.st_ino:
            return (st.st_dev, st.st_ino)
    except OSError:
        pass
    return None


def _changed_during_probe(path: str, before) -> bool:
    """探測期間這個檔案有沒有被動過。讀不到也算「動過」（保守）。"""
    try:
        after = os.stat(long_path(path))
    except OSError:
        return True
    return (int(after.st_size) != int(before.st_size)
            or abs(after.st_mtime - before.st_mtime) > 0.000001)


def _is_cloud_placeholder(path: str) -> bool:
    if os.name != "nt":
        return False
    try:
        attrs = os.stat(long_path(path), follow_symlinks=False).st_file_attributes
    except (OSError, AttributeError):
        return False
    return bool(attrs & CLOUD_MASK)


class Interrupted(Exception):
    pass


# ---------------------------------------------------------------- 共用
def _norm_rel(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _split_parent(rel: str) -> tuple[str, str]:
    if "/" not in rel:
        return "", rel
    p, _, n = rel.rpartition("/")
    return p, n


def _skip_set() -> set[str]:
    return {s.lower() for s in load_settings()["scan"].get("skip_dir_names", [])}


def _skip_exts() -> set[str]:
    return {s.lower() for s in load_settings()["scan"].get("skip_extensions", [])}


REPARSE_YES = "yes"
REPARSE_NO = "no"
REPARSE_UNKNOWN = "unknown"


def reparse_state(entry) -> str:
    """這個項目是不是連結？回 `yes` / `no` / **`unknown`**。

    ★ 為什麼一定要有第三個值。

    舊版是 `_is_reparse() -> bool`，讀不到屬性時 `except OSError: return False`
    ——也就是**判不出來就當成「不是連結」**。後果：

        follow_links=false（預設）→ 以為不是連結 → 走進去
        → 那其實是個 junction，指向**另一顆碟**
        → 別卷的檔案被寫進這顆碟的 disk_id

    而身分守衛擋不住這件事：它驗的是「掛載點還是同一顆碟嗎」，
    掛載點從頭到尾沒變，變的是我們自己走到了別的卷上。
    編目從此宣稱這顆碟有一批它根本沒有的檔案——③會據此分配，
    ④會據此產生複製腳本。

    這跟原則 29 是同一句話：**缺少的實際資訊不可以用預設值填**。
    判不出來就是 `unknown`，呼叫端必須明確處理（見走訪迴圈：不進去、
    而且計入 dir_errors 以擋掉對帳）。

    ★ 刻意不用 `entry.is_symlink()` 判 Windows。
    Windows 的 junction 是 `IO_REPARSE_TAG_MOUNT_POINT`、符號連結是
    `IO_REPARSE_TAG_SYMLINK`，Python 對這兩者的 `is_symlink()` 回值
    跨版本有差異。`FILE_ATTRIBUTE_REPARSE_POINT` 這個位元對兩者都是 1，
    是唯一穩定的判準。
    """
    if os.name != "nt":
        try:
            return REPARSE_YES if entry.is_symlink() else REPARSE_NO
        except OSError:
            return REPARSE_UNKNOWN
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return REPARSE_UNKNOWN
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is None:
        # 這個平台的 stat 沒有這個欄位 —— 判不出來，不可以當成「不是連結」。
        return REPARSE_UNKNOWN
    return (REPARSE_YES if attrs & FILE_ATTRIBUTE_REPARSE_POINT
            else REPARSE_NO)


def _link_is_dir(entry) -> bool:
    """這個連結指向的是資料夾嗎？（決定要記成「連結目錄」還是「檔案連結」）"""
    try:
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", None)
        if attrs is not None:
            return bool(attrs & 0x10)          # FILE_ATTRIBUTE_DIRECTORY
    except OSError:
        pass
    try:
        return entry.is_dir(follow_symlinks=True)
    except OSError:
        return False


def _is_reparse(entry) -> bool:
    """舊介面，保留給只需要「是不是」的呼叫端。

    **走訪迴圈不要用這個** —— 它把 unknown 併進 False，正是上面說的 fail-open。
    """
    return reparse_state(entry) == REPARSE_YES


class DirIdentityUnavailable(Exception):
    """這個平台拿不到目錄的唯一身分，所以不能安全地跟隨連結。"""


def _dir_identity_available(mount: str) -> bool:
    """這個平台／這顆碟拿得到目錄身分（st_dev + st_ino）嗎？

    只探一次（拿掛載點本身試），不逐目錄問。
    """
    try:
        st = os.stat(long_path(mount))
    except OSError:
        return False
    return bool(getattr(st, "st_ino", 0))


def _in_tx() -> bool:
    try:
        return db.connect().in_transaction
    except Exception:
        return False


def _safe_commit() -> bool:
    """只有真的在交易中才 COMMIT。回傳有沒有成功收尾。"""
    if not _in_tx():
        return True
    try:
        db.execute("COMMIT")
        return True
    except Exception:
        try:
            db.execute("ROLLBACK")
        except Exception:
            pass
        return False


def _safe_rollback() -> bool:
    """只有真的在交易中才 ROLLBACK。回傳有沒有成功丟掉。

    ★ 失敗路徑要用這個，不要用 `_safe_commit()`。
    `_safe_commit()` 的語意是「把目前的交易收下來」——在 except 裡呼叫它，
    等於把**半套完成的修改寫進資料庫**，然後回報給呼叫端說「這件事沒做」。
    呼叫端與資料庫從此不一致，而且沒有任何地方會發現。
    跟 `db.transaction()` 的語意保持一致（成功 COMMIT、例外 ROLLBACK）。
    """
    if not _in_tx():
        return True
    try:
        db.execute("ROLLBACK")
        return True
    except Exception:
        return False


def _safe_begin() -> None:
    if not _in_tx():
        db.execute("BEGIN")


def path_key(rel: str) -> str:
    """路徑的唯一鍵。

    NTFS 與 exFAT 都不分大小寫，但 SQLite 的 UNIQUE 是 binary collation。
    不做正規化的話，使用者把 Foo.JPG 改名成 foo.jpg，資料庫就會多出一列，
    同一個實體檔案被算成兩份——第③段的容量規劃直接算錯。

    用 casefold() 而不是 lower()：lower() 只處理得好 ASCII。
    但**不是完整的 casefold**——那會把 NTFS 認為不同的 `straße`／`strasse`
    摺成同一個鍵。見 pathkey.py。
    """
    return _pathkey.key(rel)


def _clean(text):
    """洗掉未配對的 UTF-16 代理字元。

    Windows 允許檔名帶這種位元組序列，sqlite3 遇到會丟
    UnicodeEncodeError: surrogates not allowed，一顆老鼠屎就讓整趟走訪爆掉。
    """
    if not isinstance(text, str):
        return text
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


def _start_run(disk_id: int, mount: str, phase: str) -> int:
    cur = db.execute(
        "INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status)"
        " VALUES(?,?,?,?,'running')",
        (disk_id, mount, phase, db.now_iso()))
    return int(cur.lastrowid)


def _end_run(run_id: int, status: str, files: int, nbytes: int, note: str = "",
             dir_errors: int = 0, reconciled: int = 0, gone: int = 0,
             identity_ok: int = 1, end_reason: str = "",
             skipped: dict | None = None) -> None:
    """收尾一個掃描場次。

    `skipped` 是走訪各類跳過的筆數；給了就一併寫入並把 skip_accounted 設成 1
    （代表這一趟真的有在數，對帳式才成立）。探測階段不傳，維持 0。
    """
    sk = skipped or {}
    db.execute(
        "UPDATE scan_run SET finished_at=?, status=?, files_seen=?, bytes_seen=?,"
        " note=?, dir_errors=?, reconciled=?, gone_files=?, identity_ok=?,"
        " end_reason=?, skipped_dirs=?, skipped_ext=?, skipped_reparse=?,"
        " skipped_other=?, skip_accounted=? WHERE run_id=?",
        (db.now_iso(), status, files, nbytes, note,
         dir_errors, reconciled, gone, identity_ok, end_reason[:500],
         int(sk.get("dirs", 0)), int(sk.get("ext", 0)),
         int(sk.get("reparse", 0)), int(sk.get("other", 0)),
         1 if skipped is not None else 0,
         run_id))


def close_orphan_runs() -> int:
    """啟動時收拾上次沒有正常結束的掃描場次。

    程式被工作管理員結束、Windows 強制重開、斷電——這些都不會跑到 finally，
    所以 scan_run 會永遠停在 status='running'，碟也會停在 'walking'。
    不收拾的話歷史紀錄是錯的，而且碟看起來像「正在掃描中」。
    """
    rows = db.q("SELECT run_id, disk_id FROM scan_run WHERE status='running'")
    if not rows:
        return 0
    db.execute(
        "UPDATE scan_run SET status='aborted', finished_at=?,"
        " end_reason='程式上次非正常結束（強制關閉／斷電／當機）'"
        " WHERE status='running'", (db.now_iso(),))
    for disk_id in {r["disk_id"] for r in rows}:
        d = disks.get_disk(disk_id)
        if d is None:
            continue
        # ★ 只有「走訪當時真的被打斷」才可以改 walk_status。
        #
        # 舊版連 probing / done 都一起改成 interrupted：走訪明明已經完整跑完、
        # 只是探測到一半斷電，結果走訪狀態被打成中斷，畫面永遠不會是「已完成」，
        # 而且只補探測救不回來——非得整顆重走訪一次不可（大碟要好幾十分鐘）。
        # 探測中斷本來就有自己的表達方式：walk_status 維持 done，
        # 由 pending 的數量讓 _refresh_scan_state() 推導出 probing／interrupted。
        if d["scan_state"] == "walking" or d["walk_status"] == "walking":
            disks.update_disk(disk_id, walk_status="interrupted")
        _refresh_scan_state(disk_id)
    return len(rows)


def repair_stuck_walks() -> list[tuple[int, str]]:
    """開程式時：碟停在「走訪中」，卻沒有任何進行中的走訪場次——收拾掉。回傳 [(disk_id, 新狀態)]。

    程式一次只能開一個（lock.py），開程式的這一刻不可能有走訪在跑，
    所以停在 walking 的一定是上次沒收好的。close_orphan_runs() 只看
    status='running' 的場次；場次已經收成 aborted、碟卻沒收的（v0.9.4 以前
    走訪途中出一般錯誤就會這樣），它看不到——碟會一直顯示「走訪中」，
    之後「只補探測」還會把它翻成「已完成」。
    最後一次走訪場次是 aborted 的記成 aborted，其他記成 interrupted。
    """
    out: list[tuple[int, str]] = []
    rows = db.q("SELECT disk_id FROM disk WHERE scan_state='walking' OR walk_status='walking'")
    for r in rows:
        did = r["disk_id"]
        if db.scalar("SELECT COUNT(*) FROM scan_run WHERE disk_id=? AND status='running'",
                     (did,), 0):
            continue                      # 那是 close_orphan_runs() 的事
        last = db.q1("SELECT status FROM scan_run WHERE disk_id=? AND phase='walk'"
                     " ORDER BY run_id DESC LIMIT 1", (did,))
        ws = "aborted" if last is not None and last["status"] == "aborted" else "interrupted"
        disks.update_disk(did, walk_status=ws)
        _refresh_scan_state(did)
        d = disks.get_disk(did)
        out.append((did, d["scan_state"] if d is not None else ws))
    return out


def _last_batch_identity_ok(guard, disk_id: int, run_id: int, mount: str) -> bool:
    """中斷／意外收尾前，最後一批要寫進去之前的身分確認。任何例外都算不通過。"""
    if guard is None:
        return False
    try:
        guard.check(force=True)
        return True
    except BaseException as e:      # 包含 KeyboardInterrupt：再按一次也算不通過
        try:
            db.log_error(disk_id, run_id, mount, "identity",
                         f"收尾前身分確認沒通過，最後一批不寫入：{e}")
        except Exception:
            pass
        return False


def _make_guard(disk_id: int, mount: str):
    """建立這趟掃描的身分守衛。

    基準指紋優先用**現在讀到的實際狀態**（而不是資料庫裡的登記值），
    因為登記值可能是好幾週前的，容量／標籤都可能已經被使用者改過。
    我們要防的是「掃描途中換了一顆碟」，所以基準就該是掃描開始那一刻。
    """
    # 開始掃描這一刻要拿完整指紋（含實體碟序號），所以這裡用 full=True。
    # 之後守衛每次巡檢走的是便宜的 probe_mount()，不會再開 PowerShell。
    actual = identity.snapshot(mount, full=True)
    if actual is None:
        raise DiskVanished(f"開始掃描前就讀不到 {mount}")

    d = disks.get_disk(disk_id)
    if d is not None:
        expect = identity.from_disk_row(d)
        # ★ 登記表裡已經有 GUID／實體碟序號時，**先比對再說**。
        #
        # 舊版是無條件把「現在掛載點讀到的身分」蓋回登記表。
        # 那等於：插上一顆克隆碟（卷序號相同、GUID 不同）→ 掃描選單只比
        # 卷序號所以放行 → 這裡又把登記的 GUID 改成克隆碟的 →
        # 檔案寫進錯的 disk_id，連身分都被改掉，原碟之後永遠對不上。
        # 覆寫只在「本來就空的」時候才做，那是純粹的補登記。
        # 轉接器回報的序號（disk_serial）不比：換一個轉接器它就會變，
        # 而同一個轉接器後面換了硬碟它又不變。改比分割表識別碼。
        exp_val, act_val = expect.volume_guid, actual.volume_guid
        if exp_val and act_val and identity.differs("volume_guid", exp_val, act_val):
            raise DiskIdentityChanged(
                f"這顆碟的磁碟區 GUID 跟登記的不一樣："
                f"登記是 {exp_val}，現在讀到 {act_val}。"
                f"可能是克隆碟或序號碰撞，已停止以免寫進錯的編目。")
        why = disks.table_mismatch(d, mount)
        if why:
            raise DiskIdentityChanged(why + "已停止以免寫進錯的編目。")

        # ★ 不從登記表把「實際讀不到的識別欄位」補回基準指紋。
        #
        # 舊版會補 volume_guid 與 disk_serial，理由是「不補的話巡檢時那些
        # 欄位是空的，等於把防護關掉」。這個顧慮是真的，但作法是錯的：
        # 把資料庫裡的舊值搬進「實際讀到的指紋」，等於宣稱驗過了一件
        # 其實沒驗的事，而且**把「不知道」這個資訊洗掉了**。
        #
        # （實測補 disk_serial 完全沒有作用：巡檢走 probe_mount，它根本
        #   不讀實體碟序號，compare() 的「兩邊都有值才比」永遠跳過那一關。）
        #
        # 正確的作法是往前一步：**開始掃描前就無法確認身分，就不要開始。**
        # 登記表有、而巡檢在這個平台讀得到、但現在讀不出來 —— 那是
        # 「這一刻不知道」，不是「沒問題」。停下來讓使用者重插比較便宜。
        unverifiable = [
            identity.FIELD_NAMES[f]
            for f, got in (("volume_guid", actual.volume_guid),
                           ("volume_serial", actual.volume_serial))
            if getattr(expect, f) and identity.patrol_can_read(f) and not got
        ]
        if unverifiable:
            raise DiskIdentityUnknown(
                "開始掃描前無法確認這顆碟的身分：讀不到"
                + "、".join(unverifiable)
                + "（登記表裡有這些值，現在讀不出來）。"
                "請重新插拔一次再試——在身分未確認的情況下寫入既有編目，"
                "萬一插的是另一顆碟就分不出來了。")

        # 補登記空著的識別欄位——**所有檢查都通過之後**才補（v0.9.2 改的順序）。
        # 以前補在「確認不了身分」那一關之前：卷序號讀不到、身分還沒確認，
        # 就已經先把這一刻插著的碟的 GUID 寫進登記表了。
        fields = {}
        if actual.volume_guid and not expect.volume_guid:
            fields["volume_guid"] = actual.volume_guid
        if actual.disk_serial and not expect.disk_serial:
            fields["disk_serial"] = actual.disk_serial
        if fields:
            disks.update_disk(disk_id, **fields)

    return identity.IdentityGuard(mount, actual)


# ================================================================ 第一段：走訪
def walk_disk(disk_id: int, mount: str, on_tick=None) -> dict:
    """走訪整顆碟，登記檔案與資料夾。回傳統計。"""
    skip_dirs = _skip_set()
    skip_exts = _skip_exts()
    follow = bool(load_settings()["scan"].get("follow_links", False))
    commit_every = int(load_settings()["scan"].get("commit_every", 200))
    walk_batch = max(1, commit_every) * max(1, int(
        load_settings()["scan"].get("walk_batch_multiplier", 5)))

    # ★ 開掃前就檢查：這個平台拿得到目錄身分嗎？
    #
    # `follow_links=true` 的安全性完全靠 `_dir_key()` 的迴圈偵測，
    # 而 `_dir_key()` 用的 st_dev/st_ino 在 Windows 上恆為 0
    # （Python 官方文件：DirEntry.stat 的這幾個欄位 "always set to zero"）。
    # 也就是說在 Windows 上這個保險是死的，A→B→A 的 junction 會無界走訪。
    #
    # 原則 29 的同一句話：無法確認就不要開始。與其一邊走一邊出錯，
    # 不如在這裡講清楚。
    if follow and not _dir_identity_available(mount):
        raise DirIdentityUnavailable(
            "設定裡開了「跟隨連結目錄」（follow_links），但這個系統拿不到"
            "目錄的唯一身分，防止「A→B→B→A 無限繞」的保險會失效。\n"
            "請把設定裡的 follow_links 改回 false 再掃。\n"
            "（技術原因：Windows 上 Python 的 DirEntry.stat() 不提供 "
            "st_ino/st_dev，要等 FileId 那一版才能安全開啟。）")

    # ★ 先確認身分，**才**開場次、才把碟標成「走訪中」（v0.9.2）。
    #
    #   以前順序反過來：先 _start_run() + scan_state='walking'，再 _make_guard()，
    #   而 _make_guard() 在下面那個 try 外面。開掃那一刻就認出「插的不是這顆碟」
    #   （克隆碟、GUID 不符、讀不到）時例外直接往外丟，留下
    #   scan_run.status='running' + disk.scan_state='walking'，要等下次開程式
    #   close_orphan_runs() 才收拾——而且它會把 walk_status 改成 interrupted，
    #   等於因為**插錯碟**，把這顆碟上次完整的走訪打成「中斷」。
    #   插在那裡的不是這顆碟，這顆碟的編目沒有任何改變，所以什麼都不該動。
    guard = _make_guard(disk_id, mount)

    run_id = _start_run(disk_id, mount, "walk")
    disks.update_disk(disk_id, scan_state="walking", last_mount=mount)
    identity_ok = 1
    end_reason = ""

    prog = ui.Progress(label="走訪目錄")
    n_files = n_dirs = 0
    n_bytes = 0
    n_dir_errors = 0     # 打不開的目錄數。>0 就不能對帳，見下方 reconcile。
    n_bad = 0            # 寫不進 DB 的列數
    # 這一趟各類「刻意跳過」的筆數。
    #
    # ★ 這不是裝飾，是對帳的前提。走訪有四處 continue，以前一個數字都沒留，
    #   於是真機用 `dir /s /b /a-d 2>nul | find /c /v ""` 對帳時，
    #   差額出來沒有任何欄位說得出差在哪（實測：50,000 檔的碟編目只有
    #   45,908，差的 4,092 是 .tmp，但當時看不出來）。
    #
    # ★ 跳過**不是**錯誤，所以絕對不可以併進 n_dir_errors——
    #   那會擋掉對帳（原則 3 / 26），把一個正常的掃描變成不完整。
    n_skip = {"dirs": 0, "ext": 0, "reparse": 0, "other": 0}
    folder_buf: list[tuple] = []
    file_buf: list[tuple] = []
    stack: list[str] = [""]          # 相對路徑
    # 跟隨連結時一定要記住走過哪些目錄，否則 A→B、B→A 會無限繞。
    #
    # ★ 身分用 `_dir_key()` = (st_dev, st_ino)，而**這兩個欄位在 Windows 上
    #   拿不到**：Python 官方文件明寫 `os.DirEntry.stat()` 的
    #   `st_ino` / `st_dev` / `st_nlink` 在 Windows「always set to zero」。
    #   所以 `_dir_key()` 在 Windows 永遠回 None，這個迴圈保險是**死的**
    #   ——follow_links=true 時 A→B→A 會一直繞下去。
    #   （這個缺陷的正式修法是《整合計畫》N3-a：改用 `entry.inode()` 或
    #   Win32 的 FileId。在那之前，下面的前置檢查直接拒絕開始。）
    visited_dirs: set[tuple] = set()
    status = "done"
    now = db.now_iso()

    # 衝突目標是 path_key（大小寫無關），不是 rel_path。
    # 改名大小寫時會更新同一列並修正 rel_path 的寫法，不會多長一列。
    FOLDER_SQL = ("INSERT INTO folder(disk_id,rel_path,path_key,parent_path,name,"
                  "                    depth,seen_at,seen_run)"
                  " VALUES(?,?,?,?,?,?,?,?)"
                  " ON CONFLICT(disk_id,path_key) DO UPDATE SET"
                  "   rel_path=excluded.rel_path,"
                  "   parent_path=excluded.parent_path, name=excluded.name,"
                  "   seen_at=excluded.seen_at, seen_run=excluded.seen_run,"
                  "   missing_since=NULL")
    FILE_SQL = """INSERT INTO file(disk_id,rel_path,path_key,parent_path,name,ext,
                                   size_bytes,mtime,ctime,inode,nlink,kind,
                                   seen_at,seen_run,probe_state)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending')
                  ON CONFLICT(disk_id,path_key) DO UPDATE SET
                    rel_path=excluded.rel_path,
                    parent_path=excluded.parent_path,
                    name=excluded.name,
                    size_bytes=excluded.size_bytes,
                    mtime=excluded.mtime,
                    inode=excluded.inode,
                    nlink=excluded.nlink,
                    seen_at=excluded.seen_at,
                    seen_run=excluded.seen_run,
                    missing_since=NULL,
                    -- 什麼情況要重新探測：檔案**內容可能變了**。
                    --
                    -- ★ 以前這裡還有一條 `OR file.quick_hash IS NULL`。
                    --   那條的原意是「沒有雜湊的列補跑一次」，但實際效果只有
                    --   一個：**把 skipped 的列永遠復活**。
                    --   因為 done 的列一定有雜湊（_probe_one 先寫雜湊才回傳），
                    --   而 pending/partial/changed/failed 本來就會被重探——
                    --   唯一 quick_hash IS NULL 又不是上述狀態的，就是 skipped。
                    --
                    --   skipped 目前只有一個來源：**雲端佔位檔**。
                    --   於是每次重走訪都把它打回 pending → 探測再開一次檔
                    --   → 再標回 skipped。白開一輪檔案，而且萬一
                    --   _is_cloud_placeholder() 哪次漏判，那一開就會真的
                    --   觸發 OneDrive 把整個檔案下載下來。
                    --
                    --   這條也是 v0.9.0 `nohash` 的陷阱：那個狀態刻意沒有雜湊，
                    --   留著這條就會被無限復活。所以直接拿掉。
                    --
                    -- 佔位檔後來被下載到本機（hydrate）時，size/mtime 通常會變，
                    -- 上面三個條件就會接手。真的沒變的話用選單的
                    -- 「重設探測狀態」重跑；N2-c 會在走訪階段直接判佔位屬性，
                    -- 到時候這個狀態轉換就有正式的處理。
                    probe_state=CASE
                       WHEN file.size_bytes IS NOT excluded.size_bytes
                         OR file.mtime IS NOT excluded.mtime
                         OR file.rel_path IS NOT excluded.rel_path
                       THEN 'pending' ELSE file.probe_state END"""

    def _write_batch(sql, rows, stage):
        """整批寫；失敗就退回逐列寫，把壞掉的那一列記下來跳過。

        不這樣做的話，一個檔名怪異的檔案會讓整趟走訪 ROLLBACK，
        而且每次重掃都在同一個地方炸，這顆碟永遠掃不完。
        """
        nonlocal n_bad
        if not rows:
            return
        try:
            db.executemany(sql, rows)
            return
        except Exception:
            pass
        for r in rows:
            try:
                db.execute(sql, r)
            except Exception as e:
                n_bad += 1
                db.log_error(disk_id, run_id, str(r[1])[:400], stage, str(e))

    def flush():
        _write_batch(FOLDER_SQL, folder_buf, "walk-folder")
        folder_buf.clear()
        _write_batch(FILE_SQL, file_buf, "walk-file")
        file_buf.clear()

    try:
        _safe_begin()
        # 根目錄
        folder_buf.append((disk_id, "", path_key(""), None, "", 0, now, run_id))

        while stack:
            if on_tick:
                on_tick()
            rel_dir = stack.pop()
            abs_dir = os.path.join(mount, rel_dir.replace("/", os.sep)) if rel_dir else mount
            # 節流的身分檢查：碟還在不在、是不是還是同一顆
            guard.check()

            try:
                it = os.scandir(long_path(abs_dir))
            except OSError as e:
                # 目錄打不開有兩種完全不同的原因，必須分開：
                #   權限問題 → 只是這個子樹讀不到，繼續掃其他地方
                #   碟不見了 → 後面每個目錄都會失敗，要立刻停，不能一路「繼續」
                #              到最後還顯示「完成」
                guard.check(force=True)
                n_dir_errors += 1
                db.log_error(disk_id, run_id, abs_dir, "walk", str(e),
                             db.classify_oserror(e))
                continue

            # 這個資料夾裡已經看過的名字（摺成比對鍵之後，見 pathkey.py）→ 原本的寫法
            names_here: dict[str, str] = {}
            with it:
                while True:
                    try:
                        entry = next(it)
                    except StopIteration:
                        break
                    except OSError as e:
                        guard.check(force=True)
                        n_dir_errors += 1
                        db.log_error(disk_id, run_id, abs_dir, "walk-iter",
                                     str(e), db.classify_oserror(e))
                        break

                    if on_tick:
                        on_tick()

                    name = _clean(entry.name)
                    rel = f"{rel_dir}/{name}" if rel_dir else name

                    # ★ 同一個資料夾裡兩個名字只差大小寫（或洗掉怪字元之後一樣）。
                    #
                    # NTFS 在 Linux／NAS 寫入時、或開了逐資料夾大小寫區分時，
                    # Foo.JPG 與 foo.jpg 可以是**兩個不同的檔案**。編目的唯一鍵是
                    # path_key（大小寫無關），以前第二個會直接蓋掉第一個那一列
                    # ——兩個檔案只編進去一個，另一個在任何清單上都不存在，
                    # 格式化時就一起沒了。
                    # 所以第二個不編、記下來、計入 dir_errors（這一趟沒能記錄完
                    # 所有看到的東西，原則 26），它會進爭議區讓你處理。
                    fold = _pathkey.key(name)
                    if fold in names_here and names_here[fold] != entry.name:
                        n_dir_errors += 1
                        db.log_error(
                            disk_id, run_id, rel, "name-clash",
                            f"跟「{names_here[fold]}」只差大小寫（或有無法顯示的"
                            f"字元），編目只能記其中一個；這一個沒有編進去", "其他")
                        continue
                    names_here[fold] = entry.name
                    try:
                        is_dir = entry.is_dir(follow_symlinks=follow)
                    except OSError as e:
                        # ★ 這裡一定要計入 n_dir_errors。
                        #
                        # 這跟下面 stat() 失敗那一處是**完全同一類**問題，
                        # 只是在上面一層：連「這是檔案還是資料夾」都問不出來，
                        # 所以這個項目既沒被編目，又會在下一趟對帳時因為
                        # 「這趟沒看到」被標成消失——而 dir_errors 是 0，
                        # 所以對帳照跑。原則 26 一樣適用：
                        # 這一趟沒有成功記錄完所有看到的東西，
                        # 就不能拿「沒看到」推論「不存在」。
                        guard.check(force=True)
                        n_dir_errors += 1
                        db.log_error(disk_id, run_id, rel, "is_dir", str(e),
                                     db.classify_oserror(e))
                        continue

                    if is_dir:
                        if name.lower() in skip_dirs:
                            # 整棵子樹都不會走。要記下**是哪一個**，
                            # 因為對帳時使用者需要自己去量它底下有幾個檔案
                            # （只有數量沒有名字的話那個差額永遠說不清）。
                            n_skip["dirs"] += 1
                            db.log_error(disk_id, run_id, rel, "skip-dir",
                                         "系統／排除資料夾，整棵未走訪",
                                         "刻意跳過")
                            continue
                        rp = reparse_state(entry)
                        if not follow and rp == REPARSE_YES:
                            # ★ 以前這裡是無聲的 continue。
                            #
                            # follow_links 預設 false，所以每個 junction 底下的
                            # 整棵子樹就這樣不見，而編目裡看不出發生過這件事
                            # ——這正是真機驗證清單第一項最在意的失效方式
                            # （整棵子樹靜靜消失、不報錯）。至少要留下痕跡。
                            n_skip["reparse"] += 1
                            db.log_error(disk_id, run_id, rel, "skip-reparse",
                                         "連結目錄（junction／symlink），未跟隨",
                                         "刻意跳過")
                            continue
                        if rp == REPARSE_UNKNOWN:
                            # ★★ 判不出來是不是連結 —— 不可以進去。
                            #
                            # 進去的風險是「把另一顆碟的檔案寫進這顆碟的編目」
                            # （見 reparse_state 的說明），而身分守衛擋不住，
                            # 因為掛載點沒變。
                            #
                            # 而且這要計入 dir_errors：我們**刻意沒有列舉**
                            # 這個子樹，所以上一趟編在這裡的列這一趟不會被看到，
                            # 對帳若照跑就會把它們標成消失（原則 26）。
                            guard.check(force=True)
                            n_dir_errors += 1
                            db.log_error(
                                disk_id, run_id, rel, "reparse-unknown",
                                "判不出是不是連結目錄，為了不把別顆碟的檔案"
                                "寫進這顆碟的編目，這個子樹沒有走訪", "其他")
                            continue
                        if follow:
                            key = _dir_key(entry)
                            if key is None:
                                # 拿不到目錄身分 → 迴圈保險是死的。
                                # 開掃前已經擋過（見下方 follow 的前置檢查），
                                # 走到這裡代表個別目錄讀不到身分，一樣不進去。
                                guard.check(force=True)
                                n_dir_errors += 1
                                db.log_error(
                                    disk_id, run_id, rel, "dirkey-unknown",
                                    "拿不到這個目錄的身分，跟隨連結時無法保證"
                                    "不會繞回來，這個子樹沒有走訪", "其他")
                                continue
                            if key in visited_dirs:
                                # ★ 以前這裡只 continue，不計數。
                                #
                                # 偵測到循環代表這個子樹**這一趟刻意沒有列舉**。
                                # 如果上一趟是從這條路徑編目的，那些列這一趟
                                # 不會被看到 → 對帳會把它們標成消失。
                                # 所以要計入 dir_errors 擋掉對帳（原則 26）。
                                n_dir_errors += 1
                                db.log_error(
                                    disk_id, run_id, rel, "walk-loop",
                                    "偵測到目錄循環，已跳過（這一趟不對帳）",
                                    "其他")
                                continue
                            visited_dirs.add(key)
                        n_dirs += 1
                        depth = rel.count("/") + 1
                        folder_buf.append((disk_id, rel, path_key(rel), rel_dir, name, depth,
                                           now, run_id))
                        stack.append(rel)
                    else:
                        ext = kinds.ext_of(name)
                        if ext in skip_exts:
                            # 只計數，不逐筆記錄：這一類通常是幾千筆
                            # （.tmp / .part / .crdownload），逐筆寫進
                            # scan_error 會把那張表淹掉。對帳只需要數字，
                            # 而「是哪些副檔名」設定檔裡就寫著。
                            n_skip["ext"] += 1
                            continue
                        # ★ 連結（symlink）不編成檔案——兩個平台都一樣。
                        #
                        # 以前 Windows 上檔案連結會被當成一般檔案編目：走訪記的是
                        # 連結自己的大小／時間，探測（會跟過去）寫回的是目標的，
                        # 下一次走訪又改回連結的——**每一趟都當成內容變了**，
                        # 重探一次、多一筆舊版本、多一張改名的縮圖，碟永遠回到「探測中」。
                        # 更糟的是：連結那一列帶著目標的雜湊，會跟目標湊成
                        # 「內容相同」，將來「只留一份」可能選到連結、刪掉真的那份。
                        # 指向資料夾的連結在 Windows 上也會掉到這裡（is_dir 不跟隨時
                        # 回 False），以前被當成檔案、探測一定失敗，碟永遠「不完整」。
                        # 目標如果在登記的碟上，會在它原本的位置被編目。
                        try:
                            is_link = entry.is_symlink()
                        except OSError:
                            is_link = False
                        if is_link:
                            to_dir = _link_is_dir(entry)
                            n_skip["reparse"] += 1
                            db.log_error(
                                disk_id, run_id, rel,
                                "skip-reparse" if to_dir else "skip-filelink",
                                "連結目錄（symlink），未跟隨" if to_dir else
                                "檔案連結（symlink），未跟隨——它指到的檔案如果在"
                                "登記的碟上，會在原本的位置被編目", "刻意跳過")
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError as e:
                            # ★ 這裡一定要計入 n_dir_errors。
                            # 單一檔案 stat 失敗以前只是 log 完就跳過，
                            # 走訪照樣以 dir_errors=0 收尾 → reconcile() 照跑 →
                            # 這個「其實還在碟上、只是這次讀不到」的檔案
                            # 被標成 missing。規格 §4 說不備份的碟編目是唯一的
                            # 記錄，把還在的檔案記成不見了，比漏掉還糟。
                            db.log_error(disk_id, run_id, rel, "stat", str(e),
                                         db.classify_oserror(e))
                            n_dir_errors += 1
                            continue
                        if not stat.S_ISREG(st.st_mode) and os.name != "nt":
                            # 走到這裡的有兩種東西，要分開記，否則對帳時
                            # 「其他」會變成一個看不出內容的黑洞：
                            #
                            #   連結 —— Windows 上指向目錄的 junction 會在上面
                            #          的 is_dir 分支被抓到（它有 DIRECTORY 屬性），
                            #          但 Linux 上 is_dir(follow_symlinks=False)
                            #          對符號連結回 False，所以會掉到這裡。
                            #          同一件事在兩個平台走不同分支，
                            #          計數卻必須落在同一欄，不然數字不可比。
                            #   其他 —— 裝置節點、FIFO、socket。
                            if reparse_state(entry) == REPARSE_YES:
                                n_skip["reparse"] += 1
                                db.log_error(disk_id, run_id, rel,
                                             "skip-reparse",
                                             "連結（symlink），未跟隨",
                                             "刻意跳過")
                            else:
                                # unknown 在這裡不必 fail-closed：檔案分支
                                # 不會遞迴進去，所以沒有「走到別顆碟」的風險。
                                # 它只是沒被編目，計入「其他」讓對帳看得到。
                                n_skip["other"] += 1
                            continue
                        size = int(st.st_size)
                        n_files += 1
                        n_bytes += size
                        # inode/nlink 用來認硬連結：同一份實體資料有多個路徑時
                        # 容量只能算一次，也不該被當成「重複檔案」刪掉
                        file_buf.append((
                            disk_id, rel, path_key(rel), rel_dir, name, ext,
                            size, st.st_mtime, getattr(st, "st_ctime", None),
                            int(getattr(st, "st_ino", 0) or 0),
                            # ★ st_ino 是 0 = 這個平台拿不到（Windows 的
                            #   DirEntry.stat），那 st_nlink 也是 0。以前存成
                            #   `0 or 1` = 1，讀起來像「確定不是硬連結」。
                            #   拿不到就存 NULL（不知道），見 policy.hardlink_state。
                            (int(getattr(st, "st_nlink", 0) or 0) or None)
                            if getattr(st, "st_ino", 0) else None,
                            kinds.kind_of(name), now, run_id))

                        prog.step(1, size, note=name)

                    # 走訪很輕（只有目錄資訊），批次可以比探測大，
                    # 但倍數要是看得到的設定值，不要在程式裡偷乘 5——
                    # 設定寫 200、實際每 1000 筆才存一次，
                    # 使用者調小想「更常存檔」會完全沒效果。
                    if len(file_buf) >= walk_batch or len(folder_buf) >= 5000:
                        # commit 前強制驗一次。通過才寫進去，這樣「這一批資料
                        # 確實來自這顆碟」就有保證——身分在批次頭尾都成立。
                        guard.check(force=True)
                        flush()
                        _safe_commit()
                        _safe_begin()

        guard.check(force=True)
        flush()
        if not _safe_commit():
            status = "aborted"
            end_reason = "最後一批寫入資料庫失敗"

    except DiskIdentityChanged as e:
        # 最嚴重的一種：掛載點還在，但已經是另一顆碟了。
        # 這一批還沒 commit 的資料一定要丟掉，它們可能來自錯的碟。
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        status = "identity_changed"
        identity_ok = 0
        end_reason = str(e)
        db.log_error(disk_id, run_id, mount, "identity", str(e))
    except DiskIdentityUnknown as e:
        # 不是「換碟了」，是「這一刻確認不了」。一樣停、一樣丟掉沒 commit 的，
        # 但狀態分開記，因為這個重插／重跑多半就好了，不必當成換碟處理。
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        status = "identity_unknown"
        identity_ok = 0
        end_reason = str(e)
        db.log_error(disk_id, run_id, mount, "identity", str(e))
    except DiskVanished as e:
        # 碟不見了。已經 commit 的部分是有效的（那時身分還對），保留；
        # 這一批沒 commit 的丟掉。
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        status = "offline"
        end_reason = str(e)
        db.log_error(disk_id, run_id, mount, "offline", str(e))
    except KeyboardInterrupt:
        # 中斷也要盡力把已經走訪到的部分存下來，並且**確實**確認有存進去。
        #
        # ★ 但「最後這一批」跟正常批次一樣，寫進去之前要先驗一次身分。
        #   正常批次是「驗 → 寫」，以前中斷這條路是直接寫：
        #   上一次驗過之後到按下 Ctrl+C 之間走到的檔案，沒有任何保證
        #   來自這顆碟。驗不過就整批丟掉——反正是中斷，下次會重走。
        saved = False
        verified = _last_batch_identity_ok(guard, disk_id, run_id, mount)
        if not verified:
            _safe_rollback()
            status = "interrupted"
            end_reason = "使用者按 Ctrl+C 中斷（最後一批沒通過身分確認，已丟棄）"
        else:
            try:
                flush()
                saved = _safe_commit()
            except Exception as e:
                db.log_error(disk_id, run_id, mount, "walk-interrupt", str(e))
                saved = _safe_commit()
            status = "interrupted" if saved else "aborted"
            end_reason = "使用者按 Ctrl+C 中斷"
    except Exception as e:
        # 先盡量保住已寫入的部分，不要整批丟掉——
        # 但一樣要先確認這一批真的來自這顆碟（見上面 Ctrl+C 那段）。
        if _last_batch_identity_ok(guard, disk_id, run_id, mount):
            try:
                flush()
            except Exception:
                pass
            _safe_commit()
        else:
            _safe_rollback()
        db.log_error(disk_id, run_id, mount, "walk", str(e),
                     db.classify_oserror(e) if isinstance(e, OSError) else None)
        status = "aborted"
        end_reason = f"走訪途中出錯：{type(e).__name__}: {e}"[:400]
        prog.done()
        # ★ v0.9.5：其他每一條路都會走到下面的共同收尾（記 walk_status、重算
        #   scan_state），只有這一條提早 return 卻沒有記——於是碟停在「走訪中」、
        #   walk_status 還是上一次的 done；之後「只補探測」把它翻成「已完成」，
        #   而最後一次走訪其實中止了（沒對帳：碟上已經不在的檔案還列在編目裡）。
        #   這裡不走共同收尾（rollup、可否再生的初步判定）：出錯之後少做一點
        #   資料庫的事比較安全；寫不進去的話，下次開程式 repair_stuck_walks() 會收拾。
        try:
            disks.update_disk(disk_id, walk_status=status)
            _refresh_scan_state(disk_id)
        except Exception as e2:
            try:
                db.log_error(disk_id, run_id, mount, "walk-finish", str(e2), "其他")
            except Exception:
                pass
        # 這一趟的計數是不完整的（走到一半就中斷），但記下來仍然有用：
        # 對帳式只對 status='done' 的場次印，所以不會拿它算出錯的等式。
        _end_run(run_id, status, n_files, n_bytes, str(e)[:400],
                 dir_errors=n_dir_errors, skipped=n_skip, end_reason=end_reason)
        return {"files": n_files, "dirs": n_dirs, "bytes": n_bytes,
                "status": status, "dir_errors": n_dir_errors,
                "bad_rows": n_bad, "skipped": dict(n_skip),
                "error": str(e)[:400], "end_reason": end_reason}
    finally:
        # 不管走哪條路，絕不留下開著的交易給下一趟撞
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass

    prog.done(f"資料夾 {n_dirs:,}")

    # 走訪走完了，但「走完」不等於「完整」。有目錄讀不到就是不完整。
    if status == "done" and n_dir_errors:
        status = "incomplete"
        end_reason = f"有 {n_dir_errors} 個目錄讀不到，內容不確定"

    # ★★ 寫不進資料庫的列，跟讀不到的目錄一樣要擋下 done 與對帳。
    #
    # 實測過的災難（資料庫所在的碟滿了／I/O 錯誤）：
    #   走訪回報 status=done、dir_errors=0、bad_rows=20
    #   → 對帳照跑 → **20 個還在碟上的檔案全部被標成「已消失」**
    #   → scan_state=done → 第③段把這顆碟當成已驗證收下
    #
    # 這是最糟的組合：編目宣稱檔案不見了（而它們都在），同時又聲稱
    # 自己是可信的。規格 §4 說不備份的碟編目是唯一的記錄——
    # 記錯成「不見了」會讓人以為資料真的丟了，而第②段會據此判斷
    # 「這份沒有備份／已經沒了」。
    #
    # 道理跟 dir_errors 完全一樣：**這一趟沒有成功記錄完所有看到的東西，
    # 就不能拿「沒看到」推論「不存在」。**
    if status == "done" and n_bad:
        status = "incomplete"
        end_reason = (f"有 {n_bad} 筆寫不進資料庫（磁碟滿了或 I/O 錯誤），"
                      "這一趟的編目不完整")

    gone = 0
    reconciled = 0
    # 只有真正完整的走訪才對帳。offline / identity_changed / interrupted /
    # incomplete 一律不對帳——沒走到、或沒記錄成功的檔案，都不是消失的檔案。
    if status == "done":
        gone, reconciled = reconcile(disk_id, run_id, n_dir_errors, n_bad)

    disks.update_disk(disk_id, walk_status=status)
    rollup_folders(disk_id)
    apply_provisional_replaceability(disk_id)
    _refresh_scan_state(disk_id)

    _end_run(run_id, status, n_files, n_bytes,
             note=f"bad_rows={n_bad}" if n_bad else "",
             dir_errors=n_dir_errors, reconciled=reconciled, gone=gone,
             identity_ok=identity_ok, end_reason=end_reason,
             skipped=n_skip)

    return {"files": n_files, "dirs": n_dirs, "bytes": n_bytes, "status": status,
            "dir_errors": n_dir_errors, "bad_rows": n_bad,
            "gone": gone, "reconciled": bool(reconciled),
            "identity_ok": bool(identity_ok), "end_reason": end_reason,
            "skipped": dict(n_skip),
            "identity_checks": guard.checks if guard else 0}


# ---------------------------------------------------------------- 對帳
def reconcile(disk_id: int, run_id: int, dir_errors: int,
              bad_rows: int = 0) -> tuple[int, int]:
    """把「這趟走訪沒看到」的列標記成 missing。回傳 (標記數, 有沒有對帳)。

    刻意**不刪除**，只標記：
      * 誤判時可以救回來（下次看到就自動清掉 missing_since）
      * 使用者看得到「這顆碟少了什麼」，這正是規格 §4 要的記錄

    只要這趟走訪有任何一個目錄打不開，就完全不對帳。
    打不開的目錄底下的檔案這趟必然看不到，但它們八成還在——
    把它們標成消失，等於用一個權限錯誤換掉整個子樹的編目。

    `bad_rows` 是第二道防線（呼叫端已經先擋了）：寫不進資料庫的列，
    它的 seen_run 不會更新，於是「這趟沒看到」與「這趟寫不進去」
    在對帳眼裡長得一模一樣。實測資料庫所在的碟滿掉時，
    20 個還在碟上的檔案被全部標成消失。
    """
    if dir_errors > 0 or bad_rows > 0:
        return 0, 0
    stamp = db.now_iso()

    # ★ 「這一趟刻意沒去看」的地方，不可以拿來推論「不存在」（原則 26）。
    #
    # 跳過規則是設定檔改得動的：使用者把某個資料夾名稱或副檔名加進排除清單、
    # 按「還原預設值」把刪掉的規則加回來、或者新版預設多了一條——
    # 以前那底下**還在碟上**的檔案，這一趟一個都不會被看到，
    # 對帳就把它們全部標成消失。那不是錯誤（dir_errors 是 0），所以擋不住。
    # 被標成消失的檔案不會進第③段的規劃，格式化那顆碟時就跟著沒了。
    #
    # 所以：這一趟跳過的資料夾（與連結目錄）底下的列、以及副檔名在排除
    # 清單裡的列，這一趟**不做判斷**——維持原狀，等哪一趟真的看過再說。
    skipped_prefix = {
        path_key(r["path"]) for r in db.q(
            "SELECT path FROM scan_error WHERE run_id=?"
            " AND stage IN ('skip-dir','skip-reparse')", (run_id,))
        if r["path"]}
    skip_exts = _skip_exts()

    def _not_looked_at(pk: str, ext: str | None) -> bool:
        if ext and ext in skip_exts:
            return True
        if not skipped_prefix:
            return False
        parts = (pk or "").split("/")
        for i in range(1, len(parts) + 1):
            if "/".join(parts[:i]) in skipped_prefix:
                return True
        return False

    _safe_begin()
    try:
        cand = db.q(
            "SELECT file_id, path_key, ext FROM file WHERE disk_id=?"
            " AND seen_run IS NOT ? AND missing_since IS NULL",
            (disk_id, run_id))
        gone_ids = [r["file_id"] for r in cand
                    if not _not_looked_at(r["path_key"], r["ext"])]
        gone = len(gone_ids)
        db.executemany("UPDATE file SET missing_since=? WHERE file_id=?",
                       [(stamp, fid) for fid in gone_ids])
        fcand = db.q(
            "SELECT folder_id, path_key FROM folder WHERE disk_id=?"
            " AND seen_run IS NOT ? AND missing_since IS NULL",
            (disk_id, run_id))
        db.executemany(
            "UPDATE folder SET missing_since=? WHERE folder_id=?",
            [(stamp, r["folder_id"]) for r in fcand
             if not _not_looked_at(r["path_key"], None)])
        if not _safe_commit():
            # COMMIT 自己失敗了（_safe_commit 已經幫我們 ROLLBACK）。
            # 這一趟什麼都沒寫進去，回報「沒對帳」才是實話。
            db.log_error(disk_id, run_id, "", "reconcile",
                         "對帳的交易收尾失敗，已全部丟棄", "其他")
            return 0, 0
    except Exception as e:
        # ★★ 這裡一定是 ROLLBACK，不可以是 COMMIT。
        #
        # 對帳是兩句 UPDATE（file 然後 folder）。第一句成功、第二句失敗時，
        # 舊版在 except 裡呼叫 `_safe_commit()` —— 於是：
        #   * file 表那批 missing_since **被寫進資料庫**
        #   * 函式卻回 (0, 0)，呼叫端記成「這一趟沒有對帳」
        # 編目寫了「這些檔案消失了」，而 scan_run 說沒對帳過，
        # 兩邊永遠不一致而且沒有任何地方會發現。
        #
        # 這跟 v0.8 那個 bad_rows 的 P0 是同一類錯誤（編目宣稱的事情
        # 與實際做的事情不符），只是觸發機率低——要 folder 那一句單獨失敗。
        # 機率低不是理由：規格 §4 說不備份的碟編目是唯一的記錄。
        _safe_rollback()
        db.log_error(disk_id, run_id, "", "reconcile", str(e),
                     db.classify_oserror(e) if isinstance(e, OSError) else None)
        return 0, 0
    return int(gone or 0), 1


def _refresh_scan_state(disk_id: int) -> int:
    """重算 scan_state。這是**唯一**能把碟標成 done 的地方。

    規則（P0-2、P0-3 的修正）：
      還有待探測                → probing
      最後一次走訪不乾淨        → 沿用那個狀態（offline / identity_changed /
                                 interrupted / incomplete / aborted）
      有檔案探測失敗            → incomplete
      以上都沒有                → done

    為什麼要這麼囉嗦：舊版只看「待探測是不是 0」。碟在探測途中被拔掉時，
    後面每個檔案都會讀取失敗被標成 failed，待探測歸零，於是狀態變成
    「已完成」——畫面顯示已完成、探測失敗 287,421。階段②如果信任
    scan_state=='done'，就會拿一份殘缺的編目去做決定。
    """
    # 「還沒做完」只算 pending 與 changed。
    #
    # partial 刻意不算。partial 的意思是「檔案本身讀得好好的（雜湊成功、
    # 已經編目），只是某個 metadata 探測器沒拿到結果」——例如一張壞掉的
    # JPEG 抽不出縮圖、副檔名是 .jpg 但內容不是圖片、ExifTool 對某個
    # 冷門格式沒輸出。這種檔案**永遠**都會是 partial，不管重跑幾次。
    #
    # 把 partial 算進「還沒做完」的話，任何一顆有一張壞圖的碟就永遠停在
    # 「探測中」，而第③段只吃 scan_state=='done' → 這顆碟一輩子進不了分配。
    # 三十萬張照片的碟幾乎不可能一張壞的都沒有，也就是說每顆碟都會卡住。
    #
    # 規格說的是「完整走訪 + 零**讀取**失敗」才算 done。partial 沒有讀取
    # 失敗（讀失敗會是 failed，而 failed 仍然會讓狀態變 incomplete）。
    # metadata 完整度是另一個軸，另外顯示，不混進「這顆碟能不能信任」。
    left = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND probe_state IN "
        "('pending','changed') AND missing_since IS NULL", (disk_id,), 0)
    failed = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND probe_state='failed'"
        " AND missing_since IS NULL", (disk_id,), 0)
    d = disks.get_disk(disk_id)
    walk_status = (d["walk_status"] if d is not None else None) or "never"

    # 順序很重要：「上一趟走訪出過事」要壓過「還有待探測」。
    # 不然碟在探測途中被拔掉之後，畫面只會顯示「探測中」，看起來像一切正常
    # 只是還沒跑完——但實際上這顆碟的編目連完整都談不上。
    # 待探測還有幾筆會另外顯示在「待探測」欄位，資訊不會消失。
    if walk_status in INCOMPLETE_STATES:
        state = walk_status
    elif left:
        state = "probing"
    elif walk_status != "done":
        state = "probing" if walk_status == "never" else walk_status
    elif failed:
        state = "incomplete"
    else:
        state = "done"

    fields = {"scan_state": state}
    if state == "done":
        fields["scan_completed_at"] = db.now_iso()
    disks.update_disk(disk_id, **fields)
    return int(left or 0)


def apply_provisional_replaceability(disk_id: int) -> int:
    """把「可否再生」的初步判定寫進尚未判定的列。回傳寫了幾筆。

    使用者對「健康判定要怎麼影響分配」選的是 (b)——危險的碟只是不放
    「弄丟就再也拿不到」的資料。所以系統必須分得出哪些檔案是那一種。

    第①段能誠實斷言的只有使用者自己宣告過的事：媒體池的定義是
    「大檔、**不備份**、可直插電視」，會決定不備份就是已經接受弄丟的風險。
    其餘一律留 NULL（未判定），而 policy.is_irreplaceable() 把 NULL
    當成不可再生——保守的方向。真正的逐檔判定是第②段的工作。

    只填 NULL 的列，不覆寫既有判定：第②段判過的結果不該被一次重掃抹掉。
    """
    d = disks.get_disk(disk_id)
    if d is None:
        return 0
    val, why = policy.provisional_replaceability(d)
    if val is None:
        return 0
    cur = db.execute(
        "UPDATE file SET replaceable=?, replaceable_why=?, replaceable_at=?"
        " WHERE disk_id=? AND replaceable IS NULL",
        (val, why, db.now_iso(), disk_id))
    return int(getattr(cur, "rowcount", 0) or 0)


def apply_signals(disk_id: int, only_missing: bool = True,
                  batch: int = 2000) -> dict:
    """把分類訊號萃取出來寫進 file 的熱欄位與 file_signal。回傳統計。

    使用者的要求：「同一個裝置、同一批時間、同樣的截圖資料夾……
    盡可能找尋適合分類的資訊」。

    ★ 這個函式**不開任何檔案**。
      它的輸入全部來自第①段碟在線時就存好的 `raw_json`
      （image_meta / media_meta / doc_meta）加上 file 表自己的欄位。
      所以：
        * 第①段跑完自動呼叫一次 → 當下就有訊號
        * 程式改版、多認得一種樣式之後，直接重跑就補得回來，
          **不需要重插硬碟**（`backfill_signals()` 就是這件事）
      「live 一條路、backfill 另一條路」是這個專案吃過最多虧的形狀
      （v0.7.2 的 8 個 P0/P1 裡 5 個是這樣來的），所以刻意只留一條。

    ★ 這裡產生的任何東西都**不可以**寫進 `file.replaceable`。
      `form=screenshot` 是觀察不是判定——截圖常常是收據、對話紀錄、保單，
      弄丟就再也拿不到。分類是第②段的事（原則 21／22）。

    only_missing=True 只處理還沒萃過的列（`capture_src IS NULL`）；
    改版要全部重算時傳 False。
    """
    where = "f.disk_id=? AND f.missing_since IS NULL"
    args: list = [disk_id]
    if only_missing:
        where += " AND f.capture_src IS NULL"

    n_rows = n_sig = n_dev = n_cap = 0
    src_count: dict[str, int] = {}
    last_id = 0
    while True:
        rows = db.q(
            "SELECT f.file_id, f.name, f.ext, f.kind, f.mtime,"
            "       im.raw_json AS im_raw, mm.raw_json AS mm_raw,"
            "       dm.raw_json AS dm_raw, dm.created AS dm_created,"
            "       dm.creator AS dm_creator, dm.last_modified_by AS dm_lmb,"
            "       dm.app AS dm_app, mm.width AS mw, mm.height AS mh"
            "  FROM file f"
            "  LEFT JOIN image_meta im ON im.file_id=f.file_id"
            "  LEFT JOIN media_meta mm ON mm.file_id=f.file_id"
            "  LEFT JOIN doc_meta   dm ON dm.file_id=f.file_id"
            f" WHERE {where} AND f.file_id > ?"
            " ORDER BY f.file_id LIMIT ?", (*args, last_id, batch))
        if not rows:
            break
        updates = []
        sigs = []
        for r in rows:
            last_id = r["file_id"]
            n_rows += 1
            exif = _load_json(r["im_raw"])
            mraw = _load_json(r["mm_raw"])
            vtags = {}
            if mraw:
                vtags = dict((mraw.get("format") or {}).get("tags") or {})
            doc = {"created": r["dm_created"], "creator": r["dm_creator"],
                   "last_modified_by": r["dm_lmb"], "app": r["dm_app"]}
            ex = signals.extract(
                name=r["name"] or "", ext=r["ext"] or "", kind=r["kind"] or "",
                mtime=r["mtime"], exif=exif, video_tags=vtags,
                media={"width": r["mw"], "height": r["mh"]}, doc=doc)
            updates.append((ex.capture_time, ex.capture_src or None,
                            ex.device_key or None,
                            ex.device_conf or None, r["file_id"]))
            for kind_, val, conf, src in ex.signals:
                sigs.append((r["file_id"], kind_, val, conf, src))
            if ex.device_key:
                n_dev += 1
            if ex.capture_time:
                n_cap += 1
                src_count[ex.capture_src] = src_count.get(ex.capture_src, 0) + 1

        _safe_begin()
        try:
            db.executemany(
                "UPDATE file SET capture_time=?, capture_src=?, device_key=?,"
                " device_conf=? WHERE file_id=?", updates)
            if sigs:
                db.executemany(
                    "INSERT INTO file_signal(file_id,kind,value,confidence,source)"
                    " VALUES(?,?,?,?,?)"
                    " ON CONFLICT(file_id,kind,value) DO UPDATE SET"
                    "   confidence=excluded.confidence, source=excluded.source",
                    sigs)
                n_sig += len(sigs)
            _safe_commit()
        except Exception as e:
            _safe_rollback()
            db.log_error(disk_id, None, "", "signals", str(e), "其他")
            break
        if len(rows) < batch:
            break

    return {"files": n_rows, "signals": n_sig, "with_device": n_dev,
            "with_time": n_cap, "time_sources": src_count}


def _load_json(txt):
    if not txt:
        return {}
    try:
        import json as _j
        v = _j.loads(txt)
        return v if isinstance(v, dict) else {}
    except Exception:
        # 解析不回來就當成沒有。capped_json() 保證新資料是合法的，
        # 但 v0.8.2 以前用字串切斷法存的舊資料可能是壞的。
        return {}


def backfill_signals(disk_id: int | None = None) -> dict:
    """對已經掃過的碟重新萃取分類訊號。**不需要重插硬碟。**

    用在「程式多認得一種相機／一種截圖樣式」之後。
    輸入是 raw_json，那是第①段碟在線時就存下來的。
    """
    ids = ([disk_id] if disk_id is not None
           else [d["disk_id"] for d in disks.list_disks()])
    total = {"files": 0, "signals": 0, "with_device": 0, "with_time": 0,
             "time_sources": {}}
    for i in ids:
        r = apply_signals(i, only_missing=False)
        for k in ("files", "signals", "with_device", "with_time"):
            total[k] += r[k]
        for k, v in r["time_sources"].items():
            total["time_sources"][k] = total["time_sources"].get(k, 0) + v
    return total


def rollup_folders(disk_id: int) -> None:
    """算每個資料夾的直屬大小與整棵子樹大小。全在 DB 裡做，不需要接碟。

    已標記 missing 的檔案與資料夾不列入計算——它們在碟上已經不存在了。
    """
    _safe_begin()
    try:
        db.execute(
            """UPDATE folder SET
                 file_count = COALESCE((SELECT COUNT(*) FROM file f
                    WHERE f.disk_id=folder.disk_id AND f.parent_path=folder.rel_path
                      AND f.missing_since IS NULL),0),
                 total_bytes = COALESCE((SELECT SUM(f.size_bytes) FROM file f
                    WHERE f.disk_id=folder.disk_id AND f.parent_path=folder.rel_path
                      AND f.missing_since IS NULL),0)
               WHERE disk_id=?""", (disk_id,))
        rows = db.q(
            "SELECT rel_path, parent_path, file_count, total_bytes"
            " FROM folder WHERE disk_id=? AND missing_since IS NULL"
            " ORDER BY LENGTH(rel_path) DESC", (disk_id,))
        tree_f: dict[str, int] = {}
        tree_b: dict[str, int] = {}
        for r in rows:
            rp = r["rel_path"]
            tree_f[rp] = tree_f.get(rp, 0) + (r["file_count"] or 0)
            tree_b[rp] = tree_b.get(rp, 0) + (r["total_bytes"] or 0)
            pp = r["parent_path"]
            if pp is not None:
                tree_f[pp] = tree_f.get(pp, 0) + tree_f[rp]
                tree_b[pp] = tree_b.get(pp, 0) + tree_b[rp]
        db.executemany(
            "UPDATE folder SET tree_files=?, tree_bytes=? WHERE disk_id=? AND rel_path=?",
            [(tree_f.get(r["rel_path"], 0), tree_b.get(r["rel_path"], 0),
              disk_id, r["rel_path"]) for r in rows])
        _safe_commit()
    except Exception:
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        raise


# ================================================================ 第二段：探測
def probe_disk(disk_id: int, mount: str, limit: int | None = None,
               retry_partial: bool = False, on_tick=None) -> dict:
    """對還沒探測過的檔案做重活。可中斷續作。

    `retry_partial=True` 會把上一輪留下的 partial（縮圖抽不出來、EXIF 沒輸出
    之類「檔案沒問題但 metadata 缺」的列）重新排進這一輪。裝了新工具之後
    想補跑就用它。測速（有 limit）一律不要開——翻了卻只跑 20 筆的話，
    剩下的會留在 pending 而把碟的狀態從 done 打成 probing。
    """
    cfg = load_settings()
    commit_every = int(cfg["scan"].get("commit_every", 200))
    want = cfg["probe"]
    thumbs_on = bool(cfg["thumbs"].get("enabled", True))
    video_min = int(cfg["thumbs"].get("video_min_mb", 20)) * 1024 * 1024
    probe_min = int(cfg["scan"].get("probe_min_bytes", 0))

    # ★ 上一輪留下的 partial 在「開跑前」轉回 pending，本輪新產生的不動。
    #
    # 這是 v0.4 對 'changed' 做過的同一件事，當時漏了 partial。
    # 不這樣做的話：批次查詢撈 pending+partial，一個檔案探測完變 partial，
    # 下一批又把它撈出來，再變 partial……永遠跑不完。
    # 實測 2 個檔案的碟，_probe_one 被呼叫 3001 次還在打同一個檔，
    # 進度顯示 149600%。真實情況是一張壞圖或 ExifTool 掛掉就掃整晚停不下來。
    #
    # 「開跑前轉」而不是「跑完轉」，語意上才對：
    # partial 的意思是「工具修好之後值得再試一次」，所以下一次使用者
    # 主動跑「只補探測」時重試；同一輪裡重試不會有不同結果。
    #
    # ★ 但這個翻轉必須是**可還原的**。
    #
    # 連線是 autocommit（isolation_level=None），所以翻轉立刻落地、
    # 不會被後面的 rollback 收回。而 partial 不算在 left 裡、pending 算——
    # 於是「翻轉了但沒跑完」（測速的 limit、Ctrl+C、掃到一半拔碟）
    # 會把一顆本來 done 的碟留在 pending>0 → scan_state 變 probing
    # → policy.disk_is_scan_trusted() 拒收 → 這顆碟無聲掉出第③段的規劃。
    # 那正是 v0.7.1 要消滅的後果，只是搬到了「有沒有跑完」這個條件後面。
    #
    # 所以記下被翻的 file_id，收尾時把「這一輪沒真的處理到的」還原成 partial。
    flipped: set[int] = set()
    if retry_partial:
        flipped = {r["file_id"] for r in db.q(
            "SELECT file_id FROM file WHERE disk_id=? AND probe_state='partial'"
            " AND missing_since IS NULL", (disk_id,))}
        if flipped:
            db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?"
                       " AND probe_state='partial' AND missing_since IS NULL",
                       (disk_id,))
    # 'changed' 不必記：它本來就算在 left 裡（`IN ('pending','changed')`），
    # 翻成 pending 前後 left 不變，所以沒有狀態退步的問題。
    db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?"
               " AND probe_state='changed' AND missing_since IS NULL", (disk_id,))

    total_pending = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND probe_state='pending'"
        " AND missing_since IS NULL", (disk_id,), 0)
    if limit:
        total_pending = min(total_pending, limit)

    # ★ 先確認身分才開場次（理由見 walk_disk 同一段）。探測這邊還多一件事：
    #   上面已經把 partial 翻成 pending 了——身分確認不過就要翻回去，
    #   否則一顆本來 done 的碟會因為「插錯碟」留在 pending>0 → probing
    #   → 無聲掉出第③段（就是那個翻轉要防的後果）。
    # ★ v0.9.3：**沒有東西要跑也要先確認。** 以前「沒有待探測」直接回報 done，
    #   沒看插著的是哪顆碟——選了「只補探測」之後換上別顆碟，畫面照樣說
    #   「探測完成」「這顆碟掃完了」，實際上根本沒確認過現在掛著的是它。
    try:
        guard = _make_guard(disk_id, mount)
    except BaseException:
        if flipped:
            try:
                db.executemany(
                    "UPDATE file SET probe_state='partial' WHERE file_id=?"
                    " AND probe_state='pending'", [(f,) for f in flipped])
            except Exception:
                pass
        try:
            _refresh_scan_state(disk_id)
        except Exception:
            pass
        raise

    if not total_pending:
        # 翻了卻沒東西可跑（理論上不該發生，但不要靠推論）——還原回去，
        # 否則這顆碟會留在 pending>0 而從 done 掉成 probing
        if flipped:
            db.executemany(
                "UPDATE file SET probe_state='partial' WHERE file_id=?"
                " AND probe_state='pending'", [(f,) for f in flipped])
        # 早退也要刷新狀態，否則空碟會永遠卡在 probing
        left = _refresh_scan_state(disk_id)
        return {"done": 0, "failed": 0, "partial": 0, "changed": 0,
                "status": "done", "bytes": 0, "left": left,
                "identity_ok": True, "identity_checks": guard.checks}

    run_id = _start_run(disk_id, mount, "probe")
    disks.update_disk(disk_id, scan_state="probing", last_mount=mount)
    identity_ok = 1
    end_reason = ""
    # 這一輪開始前 file_version 的最大編號：收尾時用來數
    # 「大小與時間都沒變、內容卻變了」的檔案（觸發器 trg_file_hash_changed 搬過去的）
    v_before = int(db.scalar("SELECT COALESCE(MAX(version_id), 0) FROM file_version",
                             (), 0) or 0)

    prog = ui.Progress(total=total_pending, label="探測檔案")
    n_ok = n_fail = n_partial = n_changed = 0
    seen_ids: set[int] = set()   # 這一輪已經處理過的 file_id，見下方迴圈保險
    # mtime 在這麼多秒內的檔案，收尾要再 stat 一次確認它不是正在被寫。
    # exFAT 的 mtime 只有 2 秒精度，所以窗口要比它大一些。
    settle_window = float(cfg["scan"].get("settle_seconds", 8))
    # 名字不要叫 fresh：批次迴圈裡的「還沒處理過的列」也曾經叫 fresh，
    # 兩個同名互相蓋掉，直接炸在收尾複驗的解包上。
    settle_watch: list[tuple] = []   # (file_id, rel_path, size, mtime, 記錄時間)
    # 注意：flipped 與 seen_ids 都必須在 try 之前就存在，finally 會讀它們
    n_bytes = 0
    status = "done"
    batch = 0

    try:
        _safe_begin()
        while True:
            rows = db.q(
                # 只撈 pending。partial / changed / failed 一律不在這一輪重試，
                # 否則探測不到的檔案會被同一輪反覆撈出來，永遠跑不完。
                "SELECT file_id, rel_path, name, ext, size_bytes, kind FROM file"
                " WHERE disk_id=? AND probe_state='pending'"
                "   AND missing_since IS NULL"
                " ORDER BY parent_path, name LIMIT 500", (disk_id,))
            if not rows:
                break

            # ★ 結構性保險：這一批如果全是處理過的 file_id，代表有哪條路徑
            #   沒有把狀態寫掉（這個類別的 bug 已經出現兩次：v0.4 的 changed、
            #   v0.7 的 partial）。與其再轉一圈無限迴圈，直接停下來並記錄。
            unprocessed = [r for r in rows if r["file_id"] not in seen_ids]
            if not unprocessed:
                # 這筆紀錄是使用者唯一能拿來回報的線索，一定要確實寫進去。
                # 先把手上的交易收掉再寫，否則它會跟著 finally 的 rollback
                # 一起消失（實測：測試抓不到這一列就是因為這個）。
                _safe_commit()
                db.log_error(disk_id, run_id, rows[0]["rel_path"], "probe-loop",
                             f"這一批 {len(rows)} 筆都已經處理過還是被撈出來，"
                             "為避免無限迴圈而停止。請回報這個訊息。")
                status = "incomplete"
                end_reason = "探測出現重複撈取（已擋下無限迴圈）"
                break
            rows = unprocessed

            guard.check(force=True)     # 每批開頭驗一次

            for r in rows:
                if on_tick:
                    on_tick()
                if limit and (n_ok + n_fail) >= limit:
                    raise Interrupted()
                guard.check()           # 節流檢查，每 3 秒真的去讀一次
                fid = r["file_id"]
                seen_ids.add(fid)
                rel = r["rel_path"]
                abs_path = os.path.join(mount, rel.replace("/", os.sep))
                size = r["size_bytes"] or 0
                ext = r["ext"] or ""
                kind = r["kind"] or "other"
                try:
                    outcome, missed = _probe_one(
                        disk_id, fid, abs_path, rel, ext, kind, size,
                        want, thumbs_on, video_min, probe_min)
                    if outcome == "cloud":
                        db.execute(
                            "UPDATE file SET probe_state='skipped', probe_error=?"
                            " WHERE file_id=?",
                            ("雲端佔位檔（OneDrive 等尚未下載），跳過以免觸發下載", fid))
                    elif outcome == "changed":
                        # 探測期間檔案被改了 → 這次算出來的雜湊跟記錄的
                        # 大小／時間不是同一個版本，整批丟掉。
                        #
                        # 先標成 'changed' 而不是直接標回 'pending'：
                        # 一個正在被持續寫入的檔案（下載中、日誌檔）如果標回
                        # pending，會馬上被下一批查詢再挑出來，然後再次「被改過」，
                        # 這一輪就永遠跑不完。'changed' 不在查詢條件裡，
                        # 等這一輪結束再統一轉回 pending，下次掃描才重試。
                        n_changed += 1
                        db.execute(
                            "UPDATE file SET probe_state='changed', quick_hash=NULL,"
                            " full_hash=NULL, crc32=NULL, probe_error=?"
                            " WHERE file_id=?",
                            ("探測期間這個檔案被其他程式修改，結果已作廢，下次重跑", fid))
                    elif missed:
                        # 該跑的探測器沒拿到東西（多半是外部工具掛了）。
                        # 標成 partial 而不是 done，工具修好後會自動補跑，
                        # 不必整顆碟重來。
                        n_partial += 1
                        db.execute(
                            "UPDATE file SET probe_state='partial', probe_error=?"
                            " WHERE file_id=?",
                            ("這些探測沒拿到結果：" + "、".join(missed), fid))
                    else:
                        # ★ mtime 很新的檔案登記起來，整輪結束後再複驗一次。
                        #
                        # _changed_during_probe 只抓得到「雜湊那段時間內」
                        # 落下的寫入。一個正在被下載／正在被程式寫的小檔案，
                        # 雜湊可能在兩次寫入的空檔之間跑完 —— 前後 stat 都一樣，
                        # 於是一份**半截的內容**被記成 done，欄位裡還有雜湊。
                        # 實測過：一個 4KB/2ms 持續增長的檔案被標成 done。
                        #
                        # 後果是最危險的那一種：第②段拿那個雜湊去比對，
                        # 可能判定「別處那一份是重複」而刪掉完整的那一份。
                        #
                        # 收尾複驗不需要 sleep（時間自然過去了），所以是零成本。
                        try:
                            _fs = os.stat(long_path(abs_path))
                            if time.time() - _fs.st_mtime < settle_window:
                                settle_watch.append(
                                    (fid, rel, int(_fs.st_size),
                                     float(_fs.st_mtime), time.time()))
                        except OSError:
                            pass
                        db.execute(
                            "UPDATE file SET probe_state='done', probe_error=NULL"
                            " WHERE file_id=?", (fid,))
                    n_ok += 1
                except (KeyboardInterrupt, DiskVanished, DiskIdentityChanged,
                        DiskIdentityUnknown):
                    raise
                except OSError as e:
                    # 讀取失敗可能是單一壞檔，也可能是碟已經不見了。
                    # 不驗身分就繼續的話，拔碟會變成「幾十萬個檔案探測失敗」，
                    # 而待探測歸零之後狀態還會顯示「已完成」。
                    guard.check(force=True)
                    db.execute(
                        "UPDATE file SET probe_state='failed', probe_error=?"
                        " WHERE file_id=?", (str(e)[:500], fid))
                    # 探測讀取失敗的成因分類特別重要：I/O 是碟要壞的警訊
                    # （會進健康判定的讀取失敗統計），權限只是讀不到。
                    db.log_error(disk_id, run_id, rel, "probe", str(e),
                                 db.classify_oserror(e))
                    n_fail += 1
                except Exception as e:
                    db.execute(
                        "UPDATE file SET probe_state='failed', probe_error=?"
                        " WHERE file_id=?", (str(e)[:500], fid))
                    db.log_error(disk_id, run_id, rel, "probe", str(e))
                    n_fail += 1

                n_bytes += size
                batch += 1
                prog.step(1, size, note=r["name"])
                if batch >= commit_every:
                    guard.check(force=True)   # 通過才把這一批寫進去
                    _safe_commit()
                    _safe_begin()
                    batch = 0

        guard.check(force=True)
        _safe_commit()

    except DiskIdentityChanged as e:
        if _in_tx():
            try:
                db.execute("ROLLBACK")      # 這一批可能來自錯的碟，丟掉
            except Exception:
                pass
        status = "identity_changed"
        identity_ok = 0
        end_reason = str(e)
        db.log_error(disk_id, run_id, mount, "identity", str(e))
    except DiskIdentityUnknown as e:
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        status = "identity_unknown"
        identity_ok = 0
        end_reason = str(e)
        db.log_error(disk_id, run_id, mount, "identity", str(e))
    except DiskVanished as e:
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        status = "offline"
        end_reason = str(e)
        db.log_error(disk_id, run_id, mount, "offline", str(e))
    except (KeyboardInterrupt, Interrupted):
        # ★ 最後這一批跟正常批次一樣：先驗身分再寫（見走訪那邊的說明）。
        #   雜湊與 metadata 是「讀這顆碟」得到的，驗不過就不能記在這顆碟名下。
        if _last_batch_identity_ok(guard, disk_id, run_id, mount):
            _safe_commit()
            end_reason = "使用者中斷"
        else:
            _safe_rollback()
            end_reason = "使用者中斷（最後一批沒通過身分確認，已丟棄）"
        status = "interrupted"
    except Exception as e:
        if _last_batch_identity_ok(guard, disk_id, run_id, mount):
            _safe_commit()
        else:
            _safe_rollback()
        db.log_error(disk_id, run_id, mount, "probe", str(e))
        status = "aborted"
        end_reason = str(e)[:400]
    finally:
        exif_session.shutdown()
        if _in_tx():
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass
        # 這一輪翻成 pending 但沒真的處理到的，還原成 partial。
        # 不還原的話碟會從 done 掉成 probing（見上面翻轉那段的說明）。
        leftover = flipped - seen_ids
        if leftover:
            try:
                db.executemany(
                    "UPDATE file SET probe_state='partial' WHERE file_id=?"
                    " AND probe_state='pending'",
                    [(fid,) for fid in leftover])
            except Exception:
                pass

    prog.done(f"失敗 {n_fail:,}")

    # ---- 收尾複驗：剛剛 mtime 很新的那些檔案，現在有沒有繼續在變？
    #
    # ★ 要保證「有一段時間真的過去了」。
    #   本來寫成「不用 sleep，時間自然會過去」——那只在檔案多的時候成立。
    #   一顆只有一個檔案的碟，迴圈結束到這裡只差 1 毫秒，持續寫入的程式
    #   剛好還沒寫下一筆，複驗就什麼都看不到（實測就是這樣沒抓到）。
    #   所以補一個**整輪一次**的最小間隔，不是每檔一次。
    #
    # ★ v0.9.3：**碟出事之後，不再碰掛載點。**
    #   以前碟在探測途中被拔掉（或換成別顆）之後，這裡照樣拿「掛載點＋相對路徑」
    #   去 stat——讀到的是換上來那顆碟上的同名檔案，再依它的大小把這顆碟的列
    #   標成 changed、清掉雜湊。而最後那一批剛剛 rollback 回去的列，裡面放的是
    #   **上一次完整探測的雜湊**（它的舊版本紀錄也跟著 rollback 了），
    #   清掉就等於把舊內容的最後一筆證據丟了。
    #   正常收尾時也一樣：stat 完再驗一次身分，驗不過就不拿這些結果改任何一列。
    n_unsettled = 0
    unsettled: list[int] = []
    if settle_watch and status not in DISK_FAULT_STATES:
        _newest = max(x[4] for x in settle_watch)
        _gap = SETTLE_MIN_GAP - (time.time() - _newest)
        if _gap > 0:
            time.sleep(min(_gap, SETTLE_MIN_GAP))
        for fid, rel, size0, mtime0, _rec_at in settle_watch:
            try:
                st_now = os.stat(long_path(os.path.join(
                    mount, rel.replace("/", os.sep))))
            except OSError:
                continue          # 讀不到就交給下一次走訪的對帳處理
            if int(st_now.st_size) != size0 or abs(st_now.st_mtime - mtime0) > 1e-6:
                unsettled.append(fid)
        try:
            guard.check(force=True)    # 剛剛 stat 到的，真的是這顆碟上的檔案嗎？
        except (DiskVanished, DiskIdentityChanged, DiskIdentityUnknown) as e:
            unsettled = []
            status = next(v for k, v in _FAULT_STATUS.items() if isinstance(e, k))
            identity_ok = 0 if status != "offline" else identity_ok
            end_reason = f"收尾複驗時：{e}"
            db.log_error(disk_id, run_id, mount,
                         "offline" if status == "offline" else "identity", str(e))
    for fid in unsettled:
        n_unsettled += 1
        db.execute(
            "UPDATE file SET probe_state='changed', quick_hash=NULL,"
            " full_hash=NULL, crc32=NULL, probe_error=? WHERE file_id=?",
            ("這個檔案在探測之後還在變（可能正在下載或被程式寫入），"
             "結果已作廢，下次重跑", fid))
    if n_unsettled:
        n_changed += n_unsettled
        n_ok = max(0, n_ok - n_unsettled)

    # 'changed'（探測期間檔案被改過）跟 partial 一樣，留給下一輪重試。
    # 轉回 pending 的時機統一在「開跑前」——見 probe_disk 開頭那段。
    # 舊版是在這裡轉，剛好在 while True 之外所以沒出事，但兩套時機並存
    # 遲早有人把其中一套搬錯位置；統一成一個地方比較不會再踩。

    # 掃描途中碟出事的話，走訪的「完整」保證也不再成立
    # 用 DISK_FAULT_STATES（不是 INCOMPLETE_STATES，也不是手寫白名單）：
    #   手寫白名單的問題：v0.7 新增 identity_unknown 時這裡沒跟上，
    #     「探測收尾時認不出是哪顆碟」會讓 walk_status 維持 done
    #     → 畫面顯示「已完成」、policy 放行，而 identity_ok=0 只留在 scan_run。
    #   用 INCOMPLETE_STATES 的問題：它含 interrupted，於是探測按 Ctrl+C
    #     會把已經完整跑完的走訪打成 interrupted（v0.6 修過的 bug）。
    # 正確的集合就是「碟本身出問題」這三種。
    if status in DISK_FAULT_STATES:
        disks.update_disk(disk_id, walk_status=status)

    # ★ 萃取分類訊號。
    #
    # 放在這裡而不是 _probe_one 裡面，是刻意的：
    #   * _probe_one 有好幾個提早 return（probe_min、縮圖 SKIP），
    #     塞在裡面會漏掉那些檔案，而且那是整個專案最敏感的函式之一
    #   * 這個步驟**不開任何檔案**，輸入全是剛剛存好的 raw_json，
    #     所以它跟 backfill_signals() 可以共用同一份實作（只留一條路徑）
    # 碟已經出事的話不要做——那時候的資料不完整。
    sig_stat = {}
    if status not in DISK_FAULT_STATES:
        try:
            sig_stat = apply_signals(disk_id)
        except Exception as e:
            db.log_error(disk_id, run_id, "", "signals", str(e), "其他")

    # 大小與修改時間都沒變、重算出來的雜湊卻不一樣的檔案有幾個。
    # 走訪看不出這種變化（它只看大小與時間），所以要讓使用者知道。
    try:
        n_silent = int(db.scalar(
            "SELECT COUNT(*) FROM file_version v JOIN file f ON f.file_id = v.file_id"
            " WHERE f.disk_id=? AND v.version_id > ?"
            "   AND v.size_bytes IS f.size_bytes AND v.mtime IS f.mtime"
            # 現在這一列有一個不一樣的雜湊，才是「內容換了」；探測途中作廢的
            # （觸發器 trg_file_probe_voided 搬的，現在雜湊是空的）不算
            "   AND f.quick_hash IS NOT NULL AND f.quick_hash IS NOT v.quick_hash",
            (disk_id, v_before), 0) or 0)
    except Exception:
        n_silent = 0

    left = _refresh_scan_state(disk_id)
    _end_run(run_id, status, n_ok + n_fail, n_bytes,
             f"ok={n_ok} partial={n_partial} fail={n_fail} changed={n_changed}"
             + (f" silent={n_silent}" if n_silent else ""),
             identity_ok=identity_ok, end_reason=end_reason)
    return {"done": n_ok, "failed": n_fail, "partial": n_partial,
            "changed": n_changed, "status": status, "bytes": n_bytes,
            "left": left, "identity_ok": bool(identity_ok),
            "end_reason": end_reason, "identity_checks": guard.checks,
            "signals": sig_stat, "silent_changes": n_silent}


def _probe_one(disk_id: int, fid: int, abs_path: str, rel: str, ext: str,
               kind: str, size: int, want: dict, thumbs_on: bool,
               video_min: int, probe_min: int) -> tuple[str, list[str]]:
    """回傳 (outcome, missed)。

    outcome: "ok"      正常
             "cloud"   雲端佔位檔，故意跳過
             "changed" 探測期間檔案被改了，結果作廢
    missed : 該跑卻沒拿到結果的探測器名稱。非空代表這個檔案只探測了一半，
             呼叫端會標成 partial，之後工具修好可以自動補跑。
    """
    if _is_cloud_placeholder(abs_path):
        return "cloud", []

    missed: list[str] = []

    # ---- 探測前先 stat 一次，取得這一刻的真實狀態
    #
    # 走訪與探測之間可能隔了好幾個小時，檔案早就換過了；用走訪時記的
    # size 去雜湊，seek 位置會算錯（大檔的頭中尾取樣就取到別的地方）。
    # 所以以「探測開始這一刻」為準，並把新值寫回資料庫。
    try:
        st0 = os.stat(long_path(abs_path))
    except OSError:
        raise
    size = int(st0.st_size)
    cur = db.q1("SELECT size_bytes, mtime FROM file WHERE file_id=?", (fid,))
    # ★ 大小**或**修改時間任一個不一樣，就把現在的值寫回去。
    #
    # 以前只比大小。同樣大小、內容卻換過的檔案（例如相機把 IMG_0001.JPG
    # 換成另一張剛好一樣大的，或同尺寸的 RAW）不會被寫回，於是資料庫裡
    # 還掛著舊內容的 EXIF／拍攝時間——而探測失敗時那些舊資料就一直留著。
    # 寫回之後，觸發器 trg_file_content_changed 會把舊版本搬到 file_version
    # 並清掉屬於舊內容的欄位（跟走訪同一份實作）。
    #
    # ★ 時間差要超過 2 秒才算（FAT／exFAT 的時間精度是 2 秒）。
    #   走訪用的是 DirEntry.stat()、這裡用的是 os.stat()，兩者理論上同源，
    #   但只要哪個檔案系統驅動在小數點後有一點點出入，「一樣就寫回」
    #   會變成**每次探測都寫回 → 觸發器搬走 metadata → 下次走訪又寫回**
    #   的無限來回。大小不一樣則一律寫回。
    if cur is None or size != cur["size_bytes"] or \
            abs(float(st0.st_mtime) - float(cur["mtime"] or 0)) > 2.0:
        db.execute("UPDATE file SET size_bytes=?, mtime=? WHERE file_id=?",
                   (size, st0.st_mtime, fid))

    # 1) 雜湊（一定做，去重的基礎）
    h = hashing.hash_file(abs_path, size)

    # ---- 探測後再 stat 一次
    #
    # 大檔雜湊要跑好幾分鐘，期間檔案可能被其他程式改掉或整個換掉。
    # 不驗的話資料庫會存下「舊的 size/mtime + 新的雜湊」這種不同源的組合，
    # 之後拿雜湊判斷「這兩份是不是同一個檔案」就會得到很難追的錯誤答案。
    if _changed_during_probe(abs_path, st0):
        return "changed", []

    db.execute("UPDATE file SET quick_hash=?, full_hash=?, crc32=?,"
               " hash_kind=?, hash_algo=? WHERE file_id=?",
               (h["quick"], h["full"], h["crc32"], h["kind"], h["algo"], fid))

    if size < probe_min:
        return "ok", missed

    duration = None

    # 2) ffprobe
    if want.get("ffprobe", True) and kinds.wants_ffprobe(kind, ext):
        m = p_media.probe(abs_path)
        if not m:
            missed.append("影音metadata")
        if m:
            duration = m.get("duration_sec")
            db.execute(
                """INSERT INTO media_meta(file_id,duration_sec,width,height,fps,
                        bitrate,vcodec,acodec,audio_tracks,subtitle_tracks,
                        sub_langs,audio_langs,container,tag_title,raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(file_id) DO UPDATE SET
                     duration_sec=excluded.duration_sec, width=excluded.width,
                     height=excluded.height, fps=excluded.fps,
                     bitrate=excluded.bitrate, vcodec=excluded.vcodec,
                     acodec=excluded.acodec, audio_tracks=excluded.audio_tracks,
                     subtitle_tracks=excluded.subtitle_tracks,
                     sub_langs=excluded.sub_langs, audio_langs=excluded.audio_langs,
                     container=excluded.container, tag_title=excluded.tag_title,
                     raw_json=excluded.raw_json""",
                (fid, m["duration_sec"], m["width"], m["height"], m["fps"],
                 m["bitrate"], m["vcodec"], m["acodec"], m["audio_tracks"],
                 m["subtitle_tracks"], m["sub_langs"], m["audio_langs"],
                 m["container"], m["tag_title"], m["raw_json"]))

    # 3) EXIF
    if want.get("exif", True) and kinds.wants_exif(kind, ext):
        im = p_image.probe(abs_path)
        if not im:
            missed.append("EXIF")
        elif im.get("_source") == "pillow":
            # ★ Pillow 的退路只拿得到尺寸跟少數欄位（沒有 GPS、機身序號、鏡頭）。
            #   * exiftool 裝著、這次卻沒拿到 → 這是「探測失敗」，標成 partial 重試
            #     （以前當成成功：標成 done，再也不重試）
            #   * 不管 exiftool 在不在：已經有一筆 metadata 的話（內容沒變——
            #     變了的話觸發器早就把舊的搬走了），**不可以拿退路的結果蓋掉它**。
            #     以前在沒裝 exiftool 的電腦上「重設探測狀態」，會把之前在
            #     有裝的電腦上拿到的完整 EXIF 整筆換成只有尺寸的版本。
            if tools.have("exiftool"):
                missed.append("EXIF（exiftool 這次沒回應，暫用 Pillow）")
            has_old = db.scalar("SELECT 1 FROM image_meta WHERE file_id=?",
                                (fid,), None)
            if has_old:
                im = None           # 留著舊的，不要拿差的蓋掉
        if im:
            db.execute(
                """INSERT INTO image_meta(file_id,camera_make,camera_model,lens,
                        datetime_original,gps_lat,gps_lon,width,height,software,
                        artist,has_exif,raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(file_id) DO UPDATE SET
                     camera_make=excluded.camera_make,
                     camera_model=excluded.camera_model, lens=excluded.lens,
                     datetime_original=excluded.datetime_original,
                     gps_lat=excluded.gps_lat, gps_lon=excluded.gps_lon,
                     width=excluded.width, height=excluded.height,
                     software=excluded.software, artist=excluded.artist,
                     has_exif=excluded.has_exif, raw_json=excluded.raw_json""",
                (fid, im["camera_make"], im["camera_model"], im["lens"],
                 im["datetime_original"], im["gps_lat"], im["gps_lon"],
                 im["width"], im["height"], im["software"], im["artist"],
                 im["has_exif"], im["raw_json"]))

    # 4) Office / PDF 內嵌欄位（文件本來就常常沒有作者欄位，
    #    拿不到不算「漏跑」，只有工具整個掛掉才算，那個由 probe 自己回報）
    if want.get("office", True) and kinds.wants_office(kind, ext):
        d = p_office.probe(abs_path, ext)
        if d:
            db.execute(
                """INSERT INTO doc_meta(file_id,creator,last_modified_by,title,
                        company,created,modified,app,pages,raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(file_id) DO UPDATE SET
                     creator=excluded.creator,
                     last_modified_by=excluded.last_modified_by,
                     title=excluded.title, company=excluded.company,
                     created=excluded.created, modified=excluded.modified,
                     app=excluded.app, pages=excluded.pages,
                     raw_json=excluded.raw_json""",
                (fid, d["creator"], d["last_modified_by"], d["title"],
                 d["company"], d["created"], d["modified"], d["app"],
                 d["pages"], d["raw_json"]))

    # 5) 壓縮檔目錄表（不解壓）
    if kinds.wants_archive(kind, ext):
        res = p_archive.probe(abs_path, ext, size)
        # ★ probe() 讀不到時回的是「錯誤 dict」而不是 None（它要把原因存進
        #   archive_meta.error），所以 `if not res` 幾乎永遠不成立，
        #   沒裝 7-Zip、逾時、加密、解析失敗全都被當成探測成功 →
        #   probe_state 變 done → 這個檔案再也不會被重試。
        #   規格 §7 說壓縮檔目錄表必須在①做完，漏掉要重插所有碟。
        #   真正的判準是 meta["list_ok"]。
        if not res or not (res[0] or {}).get("list_ok"):
            missed.append("壓縮檔目錄表")
            # ★ 這一次讀不到（7-Zip 沒裝／逾時／設定的大小上限調低了），
            #   但上一次讀到過完整的目錄表 → 留著上一次的，不要蓋掉。
            #   以前會把 archive_meta 改成 list_ok=0，**並刪掉所有
            #   archive_entry**——一份讀到過的目錄表因為一次失敗就沒了。
            #   能走到這裡代表內容沒變（變了的話觸發器已經先清掉舊的）。
            if res and db.scalar(
                    "SELECT list_ok FROM archive_meta WHERE file_id=?",
                    (fid,), 0):
                res = None
        elif res and (res[0] or {}).get("truncated"):
            # 這次只讀到一部分（例如設定裡的 max_entries 被調低、或被「還原預設值」
            # 改回來），而上次讀到的比這次多 → 留著上次的，不要拿少的蓋掉多的。
            n_old = db.scalar("SELECT COUNT(*) FROM archive_entry WHERE file_id=?",
                              (fid,), 0)
            if n_old > len(res[1] or []):
                res = None
        if res:
            meta, entries = res
            db.execute(
                """INSERT INTO archive_meta(file_id,format,entry_count,
                        total_uncompressed,is_encrypted,truncated,list_ok,error)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(file_id) DO UPDATE SET
                     format=excluded.format, entry_count=excluded.entry_count,
                     total_uncompressed=excluded.total_uncompressed,
                     is_encrypted=excluded.is_encrypted,
                     truncated=excluded.truncated, list_ok=excluded.list_ok,
                     error=excluded.error""",
                (fid, meta["format"], meta["entry_count"],
                 meta["total_uncompressed"], meta["is_encrypted"],
                 meta["truncated"], meta["list_ok"], meta["error"]))
            db.execute("DELETE FROM archive_entry WHERE file_id=?", (fid,))
            if entries:
                db.executemany(
                    """INSERT INTO archive_entry(file_id,entry_path,entry_name,
                            entry_ext,entry_size,entry_crc,entry_mtime,is_dir)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    [(fid, e["entry_path"], e["entry_name"], e["entry_ext"],
                      e["entry_size"], e["entry_crc"], e["entry_mtime"],
                      e["is_dir"]) for e in entries])

    # 6) 縮圖
    if thumbs_on and kinds.wants_thumb(kind, ext):
        if kind == "video" and size < video_min:
            return "ok", missed
        dst = p_thumbs.thumb_path_for(disk_id, fid)
        _keep_old_thumb(fid, dst)
        ok = (p_thumbs.image_thumb(abs_path, dst) if kind == "image"
              else p_thumbs.video_thumb(abs_path, dst, duration))
        if ok is p_thumbs.SKIP or ok == p_thumbs.SKIP:
            # 刻意跳過的不算「沒拿到」，否則這個檔案會永遠停在 partial，
            # 整顆碟也就永遠回不到 done
            return "ok", missed
        if ok:
            db.execute("UPDATE file SET thumb_path=? WHERE file_id=?",
                       (p_thumbs.rel_thumb(dst), fid))
        else:
            missed.append("縮圖")

    # metadata 與縮圖也可能跑很久（大影片的聯絡表要抽四幀），最後再驗一次
    if _changed_during_probe(abs_path, st0):
        return "changed", []

    return "ok", missed


def _keep_old_thumb(fid: int, dst: str) -> None:
    """重新產生縮圖之前，舊內容的縮圖改名留著（不要被新的蓋掉）。

    內容換過的檔案（觸發器已經把 thumb_path 清成 NULL、把舊路徑記進
    file_version），如果那張照片被另一張同名的蓋掉了，舊縮圖就是
    「原本那張長什麼樣子」唯一的紀錄。它在我們自己的 data/thumbs 裡，
    改名不碰使用者的碟。
    """
    try:
        if not os.path.exists(dst):
            return
        if db.scalar("SELECT thumb_path FROM file WHERE file_id=?", (fid,), None):
            return                      # 目前這一版自己的縮圖，照常覆蓋
        v = db.q1("SELECT version_id, thumb_path FROM file_version"
                  " WHERE file_id=? AND thumb_path IS NOT NULL"
                  " ORDER BY version_id DESC LIMIT 1", (fid,))
        if v is None or v["thumb_path"] != p_thumbs.rel_thumb(dst):
            return
        root, ext = os.path.splitext(dst)
        kept = f"{root}_v{v['version_id']}{ext}"
        if os.path.exists(kept):
            # 已經留過了（例如上一輪探測在這之後被中斷、交易回滾，
            # 資料庫還指著舊路徑）：只把紀錄指回去，**不要**再改名——
            # 那會拿現在這張去蓋掉已經留下來的舊縮圖。
            db.execute("UPDATE file_version SET thumb_path=? WHERE version_id=?",
                       (p_thumbs.rel_thumb(kept), v["version_id"]))
            return
        os.replace(dst, kept)
        db.execute("UPDATE file_version SET thumb_path=? WHERE version_id=?",
                   (p_thumbs.rel_thumb(kept), v["version_id"]))
    except Exception as e:
        db.log_error(None, None, dst, "thumb-keep", str(e), "其他")


def _note_used_space(disk_id: int, mount: str) -> None:
    try:
        disks.update_disk(disk_id, scanned_used_bytes=shutil.disk_usage(mount).used)
    except OSError:
        disks.update_disk(disk_id, scanned_used_bytes=None)     # 不知道就不要留著更早的


# ================================================================ 對外入口
def scan(disk_id: int, mount: str, do_walk: bool = True,
         do_probe: bool = True, limit: int | None = None,
         retry_partial: bool = False, on_tick=None) -> dict:
    t0 = time.time()
    result: dict = {}

    # ★ 掃描前先備份編目（規格 v3 §16）。
    #
    # 時機刻意是「開始前」：掃描是唯一會大量改動編目、又唯一可能因為
    # 拔碟／斷電而中途失敗的操作。壞掉之前那一份才有價值。
    # 備份失敗**不擋掃描**，但一定要把話說清楚——規格 §4 說編目是唯一的記錄，
    # 使用者有權知道那份記錄現在有沒有第二份。
    cfg_backup = load_settings().get("backup") or {}
    if cfg_backup.get("before_scan", True):
        ok, msg, _ = db.backup_catalog(reason="scan", skip_if_unchanged=True)
        (ui.info if ok else ui.warn)(("編目備份：" if ok else "編目備份沒成功：") + msg)

    if do_walk:
        ui.section("第 1 段：走訪目錄（快，只讀目錄資訊）")
        result["walk"] = walk_disk(disk_id, mount, on_tick=on_tick)
        st = result["walk"]["status"]
        if st == "done":
            _note_used_space(disk_id, mount)
        if cfg_backup.get("after_each_disk", True) and st == "done":
            ok2, msg2, _ = db.backup_catalog(reason="walked")
            if ok2:
                ui.info("走訪完成，編目已再備份一次。")
            else:
                ui.warn("走訪完成，但編目備份沒成功：" + msg2)
        if st in DISK_FAULT_STATES:
            # 碟已經不在、換了一顆、或認不出來——繼續探測只會製造更多錯誤
            return result
        if st != "done":
            ui.warn(f"走訪未完整結束（{state_label(st)}），已保存進度。")
            why = result["walk"].get("end_reason") or ""
            if st == "aborted" and why:
                ui.info(f"    原因：{why}")
                ui.info("    已經寫進去的部分保留；重新「完整掃描」一次就會恢復。")
            if st == "incomplete":
                ui.info("    有目錄讀不到，但其他部分是有效的，可以繼續探測。")
            else:
                return result
    if do_probe:
        ui.section("第 2 段：探測檔案（雜湊／metadata／縮圖，可隨時 Ctrl+C 中斷）")
        result["probe"] = probe_disk(disk_id, mount, limit=limit,
                                     retry_partial=retry_partial,
                                     on_tick=on_tick)
        # ★ 探測完也備份一次。
        #   以前只有「掃描前」與「走訪完」各一份——而探測才是最花時間的那一段
        #   （30 萬檔要好幾個小時的雜湊與 metadata）。探測完到下一次掃描之間
        #   編目壞掉的話，那幾個小時的結果就沒了。中斷的也備份：做到一半也是成果。
        pst = result["probe"].get("status")
        if (cfg_backup.get("after_each_disk", True) and not limit
                and pst not in DISK_FAULT_STATES and result["probe"].get("done")):
            ok3, msg3, _ = db.backup_catalog(reason="probed")
            if ok3:
                ui.info("探測結果已備份。")
            else:
                ui.warn("探測結束，但編目備份沒成功：" + msg3)
    # 爭議區跟著編目更新（有疑慮的一律丟進去）。碟出事的情況在上面就已經 return。
    if not ("probe" in result and result["probe"].get("status") in DISK_FAULT_STATES):
        result["disputes"] = refresh_disputes()
    result["elapsed"] = time.time() - t0
    return result


def refresh_disputes() -> dict:
    """重新整理爭議區。失敗不擋掃描，但要說出來。"""
    from . import disputes
    if _in_tx():
        return {"error": "交易還開著，這次先不整理爭議區"}
    try:
        st = disputes.rebuild()
    except Exception as e:
        db.log_error(None, None, "", "disputes", str(e), "其他")
        ui.warn(f"爭議區沒整理成功（編目不受影響）：{e}")
        return {"error": str(e)}
    n_new = st.get("new", 0)
    n_re = st.get("reopened", 0)
    if n_new or n_re:
        ui.info(f"爭議區：新增 {n_new:,} 組"
                + (f"，{n_re:,} 組因為成員變了退回「待處理」" if n_re else ""))
    return st
