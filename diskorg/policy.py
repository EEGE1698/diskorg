"""放置規則：哪些資料可以放哪些碟。

這個檔案存在的原因是使用者對「健康判定要怎麼影響分配」的回答：

    (b) 只是不放「弄丟就再也拿不到」的資料

也就是說**危險的碟不是不能用**，它只是不能收不可再生的資料。
可重新取得的東西（電影、電視劇、能再下載的安裝檔）照樣可以放上去——
這在容量規劃上差很多，因為你有 5～8 顆碟，把一顆整顆排除掉是很貴的決定。

規則寫在這裡而不是散在③裡面，是因為④的 BAT 會依它決定「複製完可不可以
刪掉來源」。同一條規則被兩個階段用，就不能有兩份實作。
"""
from __future__ import annotations

# ---------------------------------------------------------------- 可否再生
# file.replaceable 的三種值。**NULL（未判定）不是中間值，是「當成不可再生」。**
REPLACEABLE = 1        # 弄丟了可以再拿到（再下載、再買、別處還有）
IRREPLACEABLE = 0      # 弄丟就再也拿不到 —— 規格對「重要」的定義
UNJUDGED = None        # 還沒判定

REPLACEABLE_LABELS = {
    REPLACEABLE: "可再取得",
    IRREPLACEABLE: "不可再生",
    None: "未判定（當成不可再生）",
}


def is_irreplaceable(value) -> bool:
    """這一列該不該當成「弄丟就沒了」？

    ★ 未判定（NULL）一律回 True。

    這個預設值是整個模組最重要的一行。兩個方向的代價完全不對稱：

      把不可再生的誤當成可再生 → 唯一的一份被放到快壞的碟上，
                                 或者④複製完把來源刪掉。**資料永久消失。**
      把可再生的誤當成不可再生 → 多用了一些好碟的空間。**重新規劃就好。**

    所以在有明確判定之前，一律往「不可再生」靠。
    第②段把大部分檔案判出來之後，這個保守預設影響的就只剩零星漏網的。
    """
    return value != REPLACEABLE


# 雜湊什麼時候「可以拿來做決定」？
#
# ★ v0.9.1 改成**白名單**：只有 done 與 partial 的雜湊算數。
#
# 以前是黑名單 HASH_NOT_USABLE_STATES = ("failed", "changed")，漏了 pending：
#   走訪發現檔案的大小／時間變了 → probe_state 打回 pending，
#   但 quick_hash 欄位裡還是**上一個版本**的雜湊，一直留到探測重跑為止。
#   使用者被建議先只走訪、備份好再探測（真機驗證清單），所以「走訪完、
#   還沒探測」正是最常出現的狀態——那段期間去重會把舊內容的雜湊
#   當成現在的內容，跟 failed 那條災難路徑一模一樣：
#   **唯一讀得出來的那一份被當成重複刪掉。**
#
#   黑名單的問題是「新增一種狀態就默默變成可用」。白名單反過來：
#   新狀態預設不可用，要有人明確判斷過才加進來。
#
#   done    —— 這一次探測讀過，雜湊與現在的大小／時間同源
#   partial —— 雜湊一樣是這一次算的（雜湊是第一步），只是別的 metadata 沒拿到
HASH_USABLE_STATES = ("done", "partial")

# 已知不能用的狀態（給人看、給報表解釋用；判斷一律走上面的白名單）
#   failed  —— 這一次讀不出來（碟可能在壞），欄位裡是**上一次**的雜湊
#   changed —— 探測期間檔案被動過，雜湊與現在的內容不同源
#   pending —— 還沒探測，或走訪發現內容變了、雜湊還是舊版本的
#   skipped —— 雲端佔位檔，內容不在這顆碟上，根本沒有雜湊
HASH_NOT_USABLE_STATES = ("failed", "changed", "pending", "skipped")


def hash_usable_sql(alias: str = "") -> str:
    """SQL 版的 hash_usable_for_dedup()。報表、爭議區、第②段都要用這一個。

    以前報表自己寫了一份 `probe_state NOT IN ('failed','changed')`，
    跟 policy 各一份——這個檔案開頭就說「同一條規則不能有兩份實作」。
    """
    a = (alias + ".") if alias else ""
    states = ",".join(f"'{x}'" for x in HASH_USABLE_STATES)
    return (f"({a}probe_state IN ({states}) AND {a}quick_hash IS NOT NULL"
            f" AND {a}missing_since IS NULL)")


def hash_usable_for_dedup(file_row) -> bool:
    """這一列的雜湊可以拿來做「重複／可以刪」的判斷嗎？

    第②段去重與第④段刪來源都要走這個判準，不要各自寫一套。
    """
    try:
        st = file_row["probe_state"]
        h = file_row["quick_hash"]
    except (KeyError, IndexError, TypeError):
        return False
    if not h:
        return False
    if st not in HASH_USABLE_STATES:
        return False
    try:
        if file_row["missing_since"]:
            return False
    except (KeyError, IndexError, TypeError):
        pass
    return True


# ---------------------------------------------------------------- 硬連結
# 同一顆碟上兩個路徑可能是**同一份實體資料**（硬連結）。那不是兩份備份：
# 碟壞了兩個一起沒，刪掉其中一個也省不到空間。
#
# ★ Windows 上判不出來。Python 官方文件：os.DirEntry.stat() 在 Windows 上
#   st_ino / st_dev / st_nlink「always set to zero」。所以 Windows 上走訪
#   存下來的 inode 是 0（v0.9.1 起 nlink 存 NULL，以前存成 1——
#   「1」會被讀成「確定不是硬連結」，那是一個假的肯定）。
#   FAT / exFAT 本身不支援硬連結，這兩種可以確定「不是」。
HARDLINK_NO = "no"
HARDLINK_YES = "yes"
HARDLINK_UNKNOWN = "unknown"

_NO_HARDLINK_FS = ("FAT", "FAT32", "EXFAT", "FAT16", "FAT12")


def fs_can_hardlink(filesystem) -> bool | None:
    fs = str(filesystem or "").strip().upper()
    if fs in _NO_HARDLINK_FS:
        return False
    if fs in ("NTFS", "REFS", "EXT4", "EXT3", "XFS", "BTRFS", "APFS", "HFS+"):
        return True
    return None          # 不知道是什麼檔案系統 → 不知道


def hardlink_state(file_row, filesystem) -> str:
    """這個檔案是不是硬連結？三值：yes / no / unknown。unknown 不可以當 no。"""
    can = fs_can_hardlink(filesystem)
    if can is False:
        return HARDLINK_NO
    try:
        ino = file_row["inode"]
        nl = file_row["nlink"]
    except (KeyError, IndexError, TypeError):
        return HARDLINK_UNKNOWN
    if not ino:
        return HARDLINK_UNKNOWN
    if nl is None:
        return HARDLINK_UNKNOWN
    return HARDLINK_YES if int(nl) > 1 else HARDLINK_NO


# ---------------------------------------------------------------- 碟的資格
# 健康判定 → 能不能收不可再生的資料
#
# 只有 danger 是硬擋。watch 與 unknown 允許，但排序上要讓好碟先拿。
#
# 為什麼 unknown 不擋：使用者的碟全部外接，而 USB 外接盒常常不把 SMART
# 指令傳給裡面的碟。如果「讀不到 SMART」等於「不能放重要資料」，
# 很可能八顆碟裡有六顆都沒資格，不可再生的資料根本無處可去——
# 規則嚴格到無法執行，實際上就等於沒有規則。
#
# 而且 unknown 並不是沒有情報：健康檢查刻意用三個獨立來源，
# SMART 讀不到時，Windows 事件記錄與掃描讀取失敗統計還在。
# 一顆 SMART 讀不到、但事件記錄乾淨、掃描零讀取失敗的碟，
# 跟一顆有待處理磁區的碟，風險完全不是一個等級。
BLOCKS_IRREPLACEABLE = ("danger",)

# 放不可再生資料的優先序（小的先拿）。good 先用完才輪到 watch / unknown。
PREFERENCE = {"good": 0, "unknown": 1, "watch": 2, "danger": 99}


def _verdict(disk_row) -> str:
    try:
        v = disk_row["health_verdict"]
    except (KeyError, IndexError, TypeError):
        v = None
    return (v or "unknown").strip() or "unknown"


def can_hold_irreplaceable(disk_row) -> tuple[bool, str]:
    """這顆碟可以收「弄丟就再也拿不到」的資料嗎？回傳 (可不可以, 理由)。"""
    v = _verdict(disk_row)
    if v in BLOCKS_IRREPLACEABLE:
        return False, "健檢結果是「建議備份」，依設定不放不可再生的資料"
    if v == "watch":
        return True, "健檢結果是「有過紀錄」：可以放，但排序上讓正常的碟先拿"
    if v == "unknown":
        return True, ("SMART 讀不到（外接盒不傳很常見）：可以放，"
                      "但建議換線／換孔再檢查一次")
    return True, ""


def placement_preference(disk_row) -> int:
    """放不可再生資料時的優先序，數字小的先拿。"""
    return PREFERENCE.get(_verdict(disk_row), 50)


def disk_is_scan_trusted(disk_row) -> tuple[bool, str]:
    """這顆碟的編目可以拿來做分配決定嗎？

    ③只能吃 scan_state == 'done' 的碟。其他每一種狀態都代表
    「這顆碟的內容我們沒有確認過」，拿沒確認的編目去算配置，
    等於把一個猜測當成事實往下傳三個階段。
    """
    try:
        st = disk_row["scan_state"]
    except (KeyError, IndexError, TypeError):
        st = None
    if st == "done":
        return True, ""
    from .scanner import state_label
    return False, f"掃描狀態是「{state_label(st or 'never')}」，不是「已完成」"


# ---------------------------------------------------------------- 初步判定
# 第①段能誠實斷言的只有一件事：使用者自己宣告過的。
#
# 池的定義本身就是一次宣告：
#   media 池 = 「大檔、**不備份**、可直插電視」
#              —— 會決定不備份，就是已經接受弄丟的風險，也就是可再取得
#   main  池 = 「含**所有要備份的**」
#              —— 想留住，但「想留住」不等於「拿不回來」，所以不能推成不可再生
#
# 所以這裡只把 media 池標成可再取得，其餘一律留 NULL（未判定 → 當成不可再生）。
# 真正的逐檔判定是第②段的事：EXIF 有相機型號的是自己拍的、Office 有作者
# 欄位的是自己寫的、規則檔命中的、VLM 看縮圖判斷的。
#
# 刻意**不**在這裡用「有沒有 EXIF」之類的訊號去猜「可再取得」——
# 猜錯的方向會讓資料永久消失，而①手上的證據不足以承擔那個風險。
def provisional_replaceability(disk_row) -> tuple[int | None, str]:
    """依目前已知的資訊，給這顆碟上的檔案一個初步判定。

    回傳 (值, 理由)。值是 REPLACEABLE 或 None（未判定）。
    """
    try:
        pool = (disk_row["pool"] or "").strip()
    except (KeyError, IndexError, TypeError):
        pool = ""
    if pool == "media":
        return REPLACEABLE, "在媒體池（你已經決定這一池不備份）"
    # ★ backup 池刻意**不**推成可再取得。
    #
    # 原本這裡寫 `if pool == "backup": return REPLACEABLE`，理由是「鏡像來源
    # 在別處」。那個推論太大膽：備份碟上的東西是不是「弄丟就再也拿不到」，
    # 取決於來源還在不在——而這正是這整套系統要解決的問題，不能當前提。
    # 如果來源碟已經壞了、或使用者搬完就把來源刪了，備份碟上那一份就是
    # 唯一的一份；標成可再取得會讓③把它排到危險碟、④複製完刪掉來源。
    # 而且上面那段註解本來就寫著「只把 media 池標成可再取得，其餘一律留
    # NULL」——程式跟註解不一致，往危險的方向不一致。
    return UNJUDGED, "尚未逐檔判定（第②段的工作），先當成不可再生"


# ---------------------------------------------------------------- 風險盤點
def risk_summary() -> list[dict]:
    """現在有沒有「不可再生的資料」躺在「危險的碟」上？

    這一題不必等第③段就能回答，而且是目前整個編目最該先看的數字：
    如果有，那不是規劃問題，是現在就該搬的東西。
    """
    from . import db, disks
    out = []
    for d in disks.list_disks(active_only=False):
        ok, why = can_hold_irreplaceable(d)
        if ok:
            continue
        # 未判定（NULL）也算進來 —— 見 is_irreplaceable 的說明
        row = db.q1(
            "SELECT COUNT(*) c, COALESCE(SUM(size_bytes),0) b FROM file"
            " WHERE disk_id=? AND missing_since IS NULL"
            "   AND (replaceable IS NULL OR replaceable<>1)", (d["disk_id"],))
        n = row["c"] if row else 0
        if not n:
            continue
        judged = db.scalar(
            "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL"
            "   AND replaceable=0", (d["disk_id"],), 0)
        out.append({
            "disk_id": d["disk_id"],
            "nickname": d["nickname"],
            "verdict": _verdict(d),
            "why": why,
            "files": n,
            "bytes": row["b"] if row else 0,
            "judged_irreplaceable": judged,
            "unjudged": n - judged,
            "scan_state": d["scan_state"],
        })
    out.sort(key=lambda r: -r["bytes"])
    return out


def capacity_for_irreplaceable() -> dict:
    """可以收不可再生資料的碟，總共還有多少空間。

    第③段的第一個算式。這裡先算出來，是因為它會直接告訴使用者
    「(b) 這個選擇在你的硬碟組合上到底夠不夠用」。
    """
    from . import disks
    total = usable = 0
    blocked_capacity = 0
    rows = []
    for d in disks.list_disks(active_only=True):
        cap = d["capacity_bytes"] or 0
        free = d["free_bytes"] or 0
        total += cap
        ok, why = can_hold_irreplaceable(d)
        if ok:
            usable += free
        else:
            blocked_capacity += cap
        rows.append({
            "disk_id": d["disk_id"], "nickname": d["nickname"],
            "verdict": _verdict(d), "can_hold": ok, "why": why,
            "capacity": cap, "free": free,
            "preference": placement_preference(d),
        })
    rows.sort(key=lambda r: (r["preference"], -r["free"]))
    return {"disks": rows, "total_capacity": total,
            "free_for_irreplaceable": usable,
            "capacity_blocked": blocked_capacity}


# ================================================================ 刪除與格式化的閘門
#
# 第①段**沒有任何一條路徑會刪檔案或格式化**，這兩個函式也不做任何事——
# 它們只回答「現在做這件事會不會弄丟東西」，而且答案一律是理由清單：
# 空清單只代表「這一層沒有擋」，不代表可以做。
#
# 為什麼現在就寫：規則必須在第④段的 BAT 產生之前就定好、而且有測試盯著。
# 「第④段自己再寫一份判斷」正是這個專案一再出事的形狀
# （同一條規則兩份實作，其中一份沒跟上）。第④段只准呼叫這裡。
#
# 使用者對爭議區的指示是「一律備份，有疑慮都丟進來」，所以：
#   * 只要還在爭議區（狀態不是「已不成立」），**不管做了什麼決定**都擋。
#     決定只是給之後看的註記，不會解除保護。
#   * 爭議區的檔案**一律列為必須備份**，即使它被判成可再取得。

def _row_get(row, key, default=None):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def dispute_groups_of(file_id: int) -> list:
    """這個檔案目前在哪些爭議群組裡（不含「已不成立」的）。"""
    from . import db
    try:
        return db.q(
            "SELECT d.dispute_id, d.kind, d.status FROM dispute_member m"
            " JOIN dispute d ON d.dispute_id = m.dispute_id"
            " WHERE m.file_id = ? AND d.status <> 'gone'", (file_id,))
    except Exception:
        # 表不存在（很舊的資料庫）或查不到 → 不知道，就當成在裡面
        return [{"dispute_id": None, "kind": "unknown", "status": "unknown"}]


def must_backup(file_row) -> tuple[bool, str]:
    """這個檔案是不是一定要有備份？回傳 (是否, 理由)。第③段用。"""
    if is_irreplaceable(_row_get(file_row, "replaceable")):
        return True, REPLACEABLE_LABELS.get(_row_get(file_row, "replaceable"),
                                             "未判定（當成不可再生）")
    fid = _row_get(file_row, "file_id")
    if fid is not None and dispute_groups_of(int(fid)):
        return True, "在爭議區（你的指示：爭議區一律備份）"
    return False, ""


def deletion_blocker(file_row, disk_row=None) -> list[str]:
    """刪掉這個檔案會不會弄丟東西？回傳擋下的理由；空清單 = 這一層沒有擋。

    ★ 空清單**不是**「可以刪」。第④段另外還要確認：這個檔案在別處有一份
      **驗證過**（全檔比對、而且是剛剛重新讀過）的複本。那一關這裡做不到，
      因為要讀實體碟。
    """
    why: list[str] = []
    if is_irreplaceable(_row_get(file_row, "replaceable")):
        why.append("不可再生或還沒判定（未判定一律當成不可再生）")
    fid = _row_get(file_row, "file_id")
    if fid is not None:
        groups = dispute_groups_of(int(fid))
        if groups:
            kinds = sorted({str(_row_get(g, "kind", "")) for g in groups})
            why.append("在爭議區（" + "、".join(kinds) + "）——爭議區一律保留並備份，"
                       "做了決定也一樣")
    if not hash_usable_for_dedup(file_row):
        why.append("雜湊不能用（還沒探測、讀取失敗、內容變過或已消失），"
                   "不能證明別處那份跟它一樣")
    elif _row_get(file_row, "hash_kind") != "full":
        why.append("只有頭中尾抽樣雜湊，還不能證明內容相同（要先全檔比對）")
    if disk_row is not None:
        ok, reason = disk_is_scan_trusted(disk_row)
        if not ok:
            why.append("這顆碟的編目還沒完整確認：" + reason)
    return why


def format_blocker(disk_id: int) -> list[dict]:
    """把這顆碟格式化會不會弄丟東西？回傳擋下的理由（code, text, n）。

    格式化毀掉的是**碟上的一切**，包括編目根本沒看到的東西。
    所以這裡擋的不只是「編目裡還有重要的檔案」，更重要的是
    「編目沒看到的部分」——那些東西在任何清單上都不會出現。
    """
    from . import db, disks
    out: list[dict] = []
    d = disks.get_disk(disk_id)
    if d is None:
        return [{"code": "no_disk", "text": "沒有這顆碟", "n": 0}]

    def add(code, text, n=0):
        out.append({"code": code, "text": text, "n": int(n or 0)})

    ok, reason = disk_is_scan_trusted(d)
    if not ok:
        add("untrusted", "編目還沒完整確認：" + reason)

    last = db.q1("SELECT * FROM scan_run WHERE disk_id=? AND phase='walk'"
                 " ORDER BY run_id DESC LIMIT 1", (disk_id,))
    if last is None:
        add("never_walked", "從來沒有完整走訪過")
    else:
        if int(last["dir_errors"] or 0):
            add("unseen", "上一次走訪有資料夾或檔案讀不到，底下有什麼不知道",
                last["dir_errors"])
        n_skip = sum(int(last[k] or 0) for k in
                     ("skipped_dirs", "skipped_ext", "skipped_reparse",
                      "skipped_other"))
        if n_skip:
            add("skipped", "上一次走訪有東西被跳過沒有編目"
                           "（系統資料夾、排除的副檔名、連結目錄）", n_skip)
        if not int(last["skip_accounted"] or 0):
            add("not_counted", "上一次走訪是舊版本，沒有記錄跳過了什麼")

    n_cloud = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                        " AND probe_state='skipped' AND missing_since IS NULL",
                        (disk_id,), 0)
    if n_cloud:
        add("cloud", "有雲端佔位檔：內容不在這顆碟上，格式化會把連結弄斷", n_cloud)

    try:
        n_disp = db.scalar(
            "SELECT COUNT(DISTINCT m.file_id) FROM dispute_member m"
            " JOIN dispute x ON x.dispute_id = m.dispute_id"
            " JOIN file f ON f.file_id = m.file_id"
            " WHERE f.disk_id=? AND x.status <> 'gone'"
            "   AND f.missing_since IS NULL", (disk_id,), 0)
        n_disp_groups = db.scalar(
            "SELECT COUNT(*) FROM dispute WHERE disk_id=? AND status <> 'gone'",
            (disk_id,), 0)
    except Exception:
        n_disp, n_disp_groups = 1, 1
    if n_disp or n_disp_groups:
        add("dispute", "有檔案在爭議區（一律保留並備份）", n_disp or n_disp_groups)

    n_keep = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL"
        " AND (replaceable IS NULL OR replaceable <> 1)", (disk_id,), 0)
    if n_keep:
        add("irreplaceable", "有不可再生或還沒判定的檔案——第④段確認每一筆都有"
                             "驗證過的複本之前不能格式化", n_keep)

    # 這一條永遠成立，所以放最後：編目是某個時間點的快照。
    add("live_listing", "格式化前一定要重新走訪一次並比對："
                        "編目之後新增的檔案不在任何清單上")
    return out
