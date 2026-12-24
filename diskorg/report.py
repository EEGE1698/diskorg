"""報表：HTML（給人看）+ CSV（給人改、給後面階段吃）+ 每顆碟的 JSONL 清單檔。

刻意不用任何前端框架，就是純表格。要改樣式改最上面那段 CSS 就好。
"""
from __future__ import annotations

import html
import json
import os
from datetime import datetime

from . import csvsafe, db, disks, policy
from .config import EXPORT_DIR, ensure_dirs
from .health import verdict as hverdict
from .kinds import kind_label
from .ui import fmt_duration, fmt_size

CSS = """
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{font:14px/1.55 "Segoe UI","Microsoft JhengHei",system-ui,sans-serif;
     margin:0;padding:24px;background:#fbfbfa;color:#1c1c1a}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:17px;margin:34px 0 10px;padding-bottom:6px;border-bottom:2px solid #e3e1dc}
.meta{color:#6b6a66;font-size:12px;margin-bottom:20px}
table{border-collapse:collapse;width:100%;margin:8px 0 18px;font-size:13px;
      background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.06)}
th,td{border-bottom:1px solid #eceae5;padding:6px 10px;text-align:left;
      vertical-align:top;white-space:nowrap}
th{background:#f3f1ec;font-weight:600;position:sticky;top:0}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
tr:hover td{background:#f7f6f3}
.wrap{overflow-x:auto;border-radius:6px}
.tag{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;
     background:#e8e6e0;color:#44423d}
.ok{background:#dcefdc;color:#24521f}
.warn{background:#fbe9c8;color:#6b4a06}
.bad{background:#f7d9d5;color:#7a241a}
.note{background:#fff;border-left:3px solid #c9c6bd;padding:10px 14px;margin:10px 0;
      font-size:13px;color:#4a4843}
code{background:#f0eee9;padding:1px 5px;border-radius:3px;font-size:12px}
@media (prefers-color-scheme:dark){
 body{background:#17171a;color:#e8e6e1}
 table{background:#1f1f23;box-shadow:none}
 th{background:#26262b} th,td{border-bottom-color:#303036}
 tr:hover td{background:#26262b}
 h2{border-bottom-color:#303036}
 .note{background:#1f1f23;border-left-color:#3a3a41;color:#bdbab4}
 .tag{background:#2e2e34;color:#c6c3bd}
 .ok{background:#1e3a1e;color:#a9dda3}
 .warn{background:#3d3115;color:#e8c67a}
 .bad{background:#3d1f1a;color:#e8a79c}
 code{background:#26262b}
}
"""


def _h(v) -> str:
    return html.escape("" if v is None else str(v))


def _table(headers: list[str], rows: list[list], numeric: set[int] | None = None,
           raw: set[int] | None = None) -> str:
    """`raw`：這幾欄的內容已經是跳脫過的 HTML（例如用 <br> 接起來的多行）。"""
    numeric = numeric or set()
    raw = raw or set()
    out = ['<div class="wrap"><table><thead><tr>']
    for i, hcell in enumerate(headers):
        cls = ' class="num"' if i in numeric else ""
        out.append(f"<th{cls}>{_h(hcell)}</th>")
    out.append("</tr></thead><tbody>")
    for r in rows:
        out.append("<tr>")
        for i, c in enumerate(r):
            cls = ' class="num"' if i in numeric else ""
            cell = (c if (i in raw or (isinstance(c, str) and c.startswith("<span")))
                    else _h(c))
            out.append(f"<td{cls}>{cell}</td>")
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def _tag(text: str, cls: str = "") -> str:
    return f'<span class="tag {cls}">{_h(text)}</span>'


def state_label_of(state) -> str:
    from .scanner import state_label
    return state_label(state or "never")


def _mtime_iso(v) -> str:
    """Windows 上 FILETIME=0 的檔案 st_mtime 是 -11644473600，
    datetime.fromtimestamp() 對負數會丟 OSError（Linux 不會，所以測試抓不到），
    整份 CSV 會在那一列斷掉，留下看起來正常但內容不完整的檔案。"""
    if not v:
        return ""
    try:
        return datetime.fromtimestamp(v).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        return f"?{v}"


# ================================================================ 資料查詢
def disk_overview() -> list[dict]:
    out = []
    for d in disks.list_disks(active_only=False):
        st = disks.disk_stats(d["disk_id"])
        out.append({
            "disk_id": d["disk_id"],
            "nickname": d["nickname"],
            "serial": d["volume_serial"],
            "label": d["volume_label"],
            "filesystem": d["filesystem"] or "未知",
            "pool": d["pool"],
            "capacity": d["capacity_bytes"] or 0,
            "free": d["free_bytes"] or 0,
            "used": max(0, (d["capacity_bytes"] or 0) - (d["free_bytes"] or 0)),
            "media_type": d["media_type"],
            "portable": bool(d["is_portable"]),
            "scan_state": d["scan_state"],
            "scanned_at": d["scan_completed_at"] or "",
            "files": st["files"],
            "bytes": st["bytes"],
            "pending": st["pending"],
            "partial": st.get("partial", 0),
            "failed": st["failed"],
            "missing": st.get("missing", 0),
            "errors": st["errors"],
            "active": bool(d["active"]),
            "last_mount": d["last_mount"] or "",
            "notes": d["notes"] or "",
            "health": d["health_verdict"] or "",
            "health_at": (d["health_checked_at"] or "")[:16].replace("T", " "),
        })
    return out


def kind_breakdown(disk_id: int | None = None) -> list[dict]:
    sql = ("SELECT kind, COUNT(*) c, COALESCE(SUM(size_bytes),0) b FROM file"
           " WHERE missing_since IS NULL")
    params: tuple = ()
    if disk_id is not None:
        sql += " AND disk_id=?"
        params = (disk_id,)
    sql += " GROUP BY kind ORDER BY b DESC"
    return [{"kind": r["kind"], "count": r["c"], "bytes": r["b"]} for r in db.q(sql, params)]


def top_files(limit: int = 200, disk_id: int | None = None) -> list:
    sql = ("SELECT f.*, d.nickname, m.duration_sec, m.width, m.height"
           " FROM file f JOIN disk d ON d.disk_id=f.disk_id"
           " LEFT JOIN media_meta m ON m.file_id=f.file_id"
           " WHERE f.missing_since IS NULL")
    params: list = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.size_bytes DESC LIMIT ?"
    params.append(limit)
    return db.q(sql, params)


def second_level_folders(disk_id: int | None = None, limit: int = 300) -> list:
    """第二層資料夾統計 —— 規格 §3「第二層從整齊的碟歸納」的原料。"""
    sql = ("SELECT d.nickname, f.disk_id, f.rel_path, f.name, f.depth,"
           "       f.tree_files, f.tree_bytes"
           " FROM folder f JOIN disk d ON d.disk_id=f.disk_id"
           " WHERE f.depth IN (1,2) AND f.tree_files>0"
           "   AND f.missing_since IS NULL")
    params: list = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.disk_id, f.tree_bytes DESC LIMIT ?"
    params.append(limit)
    return db.q(sql, params)


def missing_files(disk_id: int | None = None, limit: int = 500) -> list:
    """對帳時發現「碟上已經沒有」的檔案。

    規格 §4：不備份的碟，目錄是唯一的記錄。所以這些列刻意不刪，
    使用者才知道自己丟了什麼、要去哪裡重抓。
    """
    sql = ("SELECT d.nickname, f.rel_path, f.size_bytes, f.kind, f.quick_hash,"
           "       f.missing_since, f.seen_at"
           " FROM file f JOIN disk d ON d.disk_id=f.disk_id"
           " WHERE f.missing_since IS NOT NULL")
    params: list = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.size_bytes DESC LIMIT ?"
    params.append(limit)
    return db.q(sql, params)


def scan_errors(limit: int = 300) -> list:
    # 刻意跳過的不是錯誤，不該出現在錯誤清單裡（它們有自己的對帳區塊）。
    return db.q(
        "SELECT e.*, d.nickname FROM scan_error e"
        " LEFT JOIN disk d ON d.disk_id=e.disk_id"
        " WHERE e.stage NOT LIKE 'skip-%'"
        " ORDER BY e.id DESC LIMIT ?", (limit,))


def error_causes(disk_id: int | None = None) -> list:
    """讀不到的東西，按成因分組。

    「有 37 個目錄讀不到」這個數字本身不能告訴使用者要做什麼：
    權限 → 用「開始（系統管理員）」開程式；I/O → 換線換孔，而且是碟要壞的警訊；
    路徑太長 → 長路徑處理的問題；碟沒就緒 → 重插。四種動作完全不同。
    """
    sql = ("SELECT COALESCE(cause,'未分類') AS cause, stage, COUNT(*) AS n"
           " FROM scan_error WHERE stage NOT LIKE 'skip-%'")
    args: tuple = ()
    if disk_id is not None:
        sql += " AND disk_id=?"
        args = (disk_id,)
    sql += " GROUP BY cause, stage ORDER BY n DESC"
    return db.q(sql, args)


def walk_reconciliation(disk_id: int) -> dict:
    """最後一趟走訪的對帳資料。

    要回答的問題是真機驗證清單第三項：
    `dir /s /b /a-d 2>nil | find /c /v ""` 數出來的檔數跟編目差多少，差在哪。

    ★ 誠實地分成「說得出的」與「未知的」兩部分。被整棵跳過的資料夾
      （$RECYCLE.BIN 之類）與未跟隨的連結目錄，**底下有幾個檔案我們不知道**
      ——因為刻意沒走進去。假裝對帳式完全平衡是在騙人，所以把那幾個
      資料夾的名字列出來，讓使用者自己對它們跑一次 dir 就好。
    """
    rows = db.q(
        "SELECT * FROM scan_run WHERE disk_id=? AND phase='walk'"
        "   AND finished_at IS NOT NULL"
        " ORDER BY run_id DESC LIMIT 1", (disk_id,))
    if not rows:
        return {}
    r = rows[0]
    run_id = r["run_id"]
    accounted = bool(r["skip_accounted"])

    cataloged = db.scalar(
        "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL",
        (disk_id,), 0)

    unwalked = [x["path"] for x in db.q(
        "SELECT path FROM scan_error WHERE run_id=?"
        "   AND stage IN ('skip-dir','skip-reparse') ORDER BY path", (run_id,))]

    return {
        "run_id": run_id,
        "status": r["status"],
        # v7 之前的場次沒有在數，對帳式對它們不成立。不可以印一個錯的等式。
        "accounted": accounted,
        "cataloged": int(cataloged or 0),
        "files_seen": int(r["files_seen"] or 0),
        "skipped_ext": int(r["skipped_ext"] or 0),
        "skipped_dirs": int(r["skipped_dirs"] or 0),
        "skipped_reparse": int(r["skipped_reparse"] or 0),
        "skipped_other": int(r["skipped_other"] or 0),
        "dir_errors": int(r["dir_errors"] or 0),
        "unwalked_dirs": unwalked,
        # 「說得出來的」總數。OS 數出來的應該等於這個 + 未走訪資料夾底下的檔案
        "explained": int(cataloged or 0) + int(r["skipped_ext"] or 0)
                     + int(r["skipped_other"] or 0),
    }


def archive_summary() -> list:
    return db.q(
        "SELECT d.nickname, f.rel_path, f.size_bytes, a.format, a.entry_count,"
        "       a.total_uncompressed, a.is_encrypted, a.list_ok, a.error"
        " FROM archive_meta a JOIN file f ON f.file_id=a.file_id"
        " JOIN disk d ON d.disk_id=f.disk_id"
        " WHERE f.missing_since IS NULL"
        " ORDER BY f.size_bytes DESC LIMIT 500")


def _health_html(ov: list[dict]) -> str:
    from . import health
    from .health import verdict as hv

    cls_of = {"good": "ok", "watch": "warn", "danger": "bad", "unknown": ""}
    rows = []
    reason_blocks = []
    any_checked = False

    for d in ov:
        h = health.latest(d["disk_id"])
        if h is None:
            rows.append([d["nickname"], _tag(hv.NOT_CHECKED), "-", "-", "-", "-",
                         "-", "-", "-", "-", ""])
            continue
        any_checked = True
        v = h["verdict"] or "unknown"
        rows.append([
            d["nickname"],
            _tag(hv.label(v), cls_of.get(v, "")),
            h["source"] or "-",
            f'{h["power_on_hours"]:,}' if h["power_on_hours"] is not None else "-",
            f'{h["power_cycles"]:,}' if h["power_cycles"] is not None else "-",
            _num_tag(h["reallocated"]),
            _num_tag(h["pending"], danger_at=1),
            _num_tag(h["crc_errors"]),
            f'{h["temperature_c"]}°C' if h["temperature_c"] is not None else "-",
            _num_tag(h["scan_read_errors"], danger_at=1),
            (h["checked_at"] or "")[:16].replace("T", " "),
        ])
        reasons = health.parse_reasons(h)
        if reasons and v != "good":
            items = "".join(f"<li>{_h(r)}</li>" for r in reasons)
            reason_blocks.append(
                f'<div class="note"><b>{_h(d["nickname"])}</b>'
                f' — {_h(hv.label(v))}<ul>{items}</ul></div>')

    out = [
        '<div class="note">三個來源：碟自己回報的 SMART、Windows 事件記錄、'
        '以及掃描時實際讀不出來的檔案。'
        '<b>看趨勢比看絕對值重要</b>——「重配磁區」長期不動還好，會長就要換碟。'
        '外接盒常常不傳 SMART，來源顯示 none 代表讀不到，不代表健康。</div>',
        _table(["硬碟", "判定", "來源", "通電時數", "通電次數", "重配磁區",
                "待處理磁區", "CRC 錯誤", "溫度", "掃描讀取失敗", "檢查時間"],
               rows, numeric={3, 4, 5, 6, 7, 9}),
    ]
    out.extend(reason_blocks)
    if not any_checked:
        out.append('<div class="note">還沒做過健康檢查。'
                   '「其他 → 紀錄 → 全部健檢」可以檢查（選配，不做也能掃描）'
                   '。</div>')
    return "".join(out)


def _num_tag(v, danger_at: int = 999999) -> str:
    if v is None:
        return "-"
    if v >= danger_at:
        return f'<span class="tag bad">{v:,}</span>'
    if v > 0:
        return f'<span class="tag warn">{v:,}</span>'
    return f'<span class="tag ok">0</span>'


def quick_dupe_preview(limit: int = 100) -> list:
    """快速雜湊撞在一起的群組。這只是預覽，正式去重是階段②的事。

    一定要連 hash_algo 一起 GROUP BY。那個欄位存的是「配方」
    （演算法 + 抽樣參數，見 hashing.recipe），設定檔改過之後
    同一個檔案算出來的雜湊就不一樣了；不帶配方分組的話，
    兩個用不同參數算出來、剛好字串相等的雜湊會被湊成同一組。

    ★ 而且一定要排除 probe_state 在 ('failed','changed') 的列。
    #
    那些列的雜湊是**上一次**算的，而這一次讀不出來（`failed`）或
    內容被動過（`changed`）。實測情境：一顆開始壞的碟，某個檔案這次
    I/O 讀取失敗被標成 failed，但欄位裡還留著上次的雜湊——
    去重看到雜湊相同就把它算成「另一份的重複」，於是那「另一份」
    被判定可以刪。**唯一讀得出來的那一份被刪掉，剩下讀不出來的這一份。**

    這正是「DB 編目與實際硬碟內容不一致 → 誤判資料已備份」最短的一條路。
    第②段與第④段一定要沿用同樣的排除條件。
    """
    return db.q(
        """SELECT quick_hash, hash_algo, COUNT(*) n,
                  COUNT(DISTINCT disk_id) disks,
                  MIN(hash_kind) kind,
                  MAX(size_bytes) sz,
                  SUM(size_bytes) - MAX(size_bytes) waste
           FROM file
           WHERE size_bytes > 0 AND """ + policy.hash_usable_sql() + """
           GROUP BY quick_hash, hash_algo HAVING n > 1
           ORDER BY waste DESC LIMIT ?""", (limit,))


def hash_recipe_split() -> list:
    """編目裡出現過幾種雜湊配方？超過一種就代表設定檔中途被改過。"""
    return db.q(
        """SELECT COALESCE(hash_algo,'(舊版未記錄)') algo, COUNT(*) n
           FROM file WHERE quick_hash IS NOT NULL AND missing_since IS NULL
           GROUP BY hash_algo ORDER BY n DESC""")


def _disputes_html() -> str:
    """爭議區：要你決定的、有疑慮的，全部一律保留並備份。"""
    from . import disputes as dz
    try:
        summ = dz.summary()
        prot = dz.protected_totals()
        small = dz.small_dupe_groups()
        built = db.get_meta("dispute_built_at", "")
    except Exception as e:
        return (f'<h2>0c. 爭議區</h2><div class="note bad">讀不到爭議區：'
                f'{_h(e)}</div>')
    out = ["<h2>0c. 爭議區（之後再處理的，一律保留並備份）</h2>"]
    out.append(
        '<div class="note">你的指示：<b>爭議區一律備份，有疑慮都丟進來。</b><br>'
        f'目前爭議區保護了 <b>{prot["files"]:,} 個檔案（{fmt_size(prot["bytes"])}）</b>'
        '——它們不會被任何階段刪掉，而且全部列為「必須備份」'
        + (f'，其中 {prot["replaceable_files"]:,} 個（{fmt_size(prot["replaceable_bytes"])}）'
           '原本被判成「可再取得」，因為在爭議區也一樣要備份'
           if prot["replaceable_files"] else "")
        + '。<br>在這裡做的決定（例如「只留一份」）<b>只是註記</b>，'
        '不會刪任何東西，也不會解除保護。'
        + (f'<br>上次整理：{_h(built[:16].replace("T", " "))}' if built else
           '<br><b>還沒整理過</b>——到「其他 → 紀錄 → 重複與風險清單 → 爭議區 → 其他 → 重新整理」。')
        + (f'<br>另有 {small:,} 組小於 {dz.MIN_BYTES // 1024}KB 的相同小檔'
           '（desktop.ini、Thumbs.db 之類）沒有列進來，它們照樣受一般規則保護。'
           if small else "")
        + '</div>')
    if not summ:
        out.append('<div class="note ok">爭議區目前是空的。</div>')
        return "".join(out)
    rows = []
    for k in summ:
        cls = ("bad" if k["kind"] in (dz.VANISHED, dz.REPLACED, dz.UNREADABLE,
                                      dz.NAME_CLASH)
               else ("warn" if k["kind"] in dz.DOUBT_KINDS else ""))
        rows.append([
            _tag(dz.KIND_LABELS.get(k["kind"], k["kind"]), cls),
            f'{k["groups"]:,}', f'{k["pending"]:,}', f'{k["decided"]:,}',
            f'{k["members"]:,}',
            fmt_size(k["waste"]) if k["waste"] else "",
            dz.KIND_HELP.get(k["kind"], "")])
    out.append(_table(["種類", "組數", "待處理", "已決定", "檔案數",
                       "只留一份可省", "說明"], rows, numeric={1, 2, 3, 4, 5}))
    # 最該先看的：有疑慮而且可能是遺失的
    urgent = db.q(
        "SELECT d.*, k.nickname FROM dispute d LEFT JOIN disk k"
        " ON k.disk_id = d.disk_id WHERE d.kind IN (?,?,?,?)"
        " AND d.status IN ('open','later') ORDER BY d.n_members DESC LIMIT 60",
        (dz.VANISHED, dz.REPLACED, dz.UNREADABLE, dz.NAME_CLASH))
    if urgent:
        out.append('<div class="note bad">下面這些最該先看：它們代表'
                   '<b>可能已經遺失、或只有一份而且讀不出來</b>的東西。</div>')
        out.append(_table(
            ["種類", "硬碟", "位置", "檔案數", "說明"],
            [[dz.KIND_LABELS.get(g["kind"], g["kind"]), g["nickname"] or "",
              g["subject"] or "", f'{g["n_members"] or 0:,}',
              g["suggest_why"] or ""] for g in urgent], numeric={3}))
    top = db.q("SELECT * FROM dispute WHERE kind=? AND status IN ('open','later')"
               " ORDER BY COALESCE(waste_bytes,0) DESC LIMIT 40",
               (dz.SAME_CONTENT,))
    if top:
        out.append('<div class="note">內容相同、最佔空間的前幾組'
                   '（完整清單在匯出的「爭議區_*.csv」，每個檔案一列）：</div>')
        out.append(_table(
            ["份數", "跨幾顆碟", "單檔", "只留一份可省", "確信度", "建議", "標記"],
            [[f'{g["n_members"]}', f'{g["n_disks"]}', fmt_size(g["bytes_each"]),
              fmt_size(g["waste_bytes"]),
              _tag("全檔", "ok") if g["confirmed"] else _tag("抽樣", "warn"),
              ("全部保留" if g["suggest_action"] == "keep_all" else "可只留一份")
              + "：" + (g["suggest_why"] or ""),
              "、".join(dz.FLAG_LABELS.get(f, f)
                       for f in (g["flags"] or "").split(",") if f)]
             for g in top], numeric={0, 1, 2, 3}))
    return "".join(out)


def _format_readiness_html(ov) -> str:
    """每一顆碟：如果現在格式化，會弄丟什麼？"""
    rows = []
    for d in ov:
        why = policy.format_blocker(d["disk_id"])
        hard = [w for w in why if w["code"] != "live_listing"]
        rows.append([
            f'[{d["disk_id"]}] {d["nickname"]}',
            _tag("不行", "bad") if hard else _tag("要先重新走訪比對", "warn"),
            "<br>".join(_h(w["text"]) + (f'（{w["n"]:,}）' if w["n"] else "")
                        for w in why)])
    if not rows:
        return ""
    return ("<h2>1b. 這顆碟現在可以格式化嗎？</h2>"
            '<div class="note">第①段不會格式化任何碟。這一節是給你（和之後的第④段）'
            '看的：<b>格式化毀掉的是碟上的一切，包括編目根本沒看到的東西</b>'
            '——被跳過的資料夾、讀不到的地方、雲端佔位檔、編目之後才新增的檔案，'
            '都不在任何清單上。所以就算每一條都清掉了，格式化前也一定要重新走訪一次、'
            '確認沒有多出任何東西。</div>'
            + _table(["硬碟", "現在", "擋下的理由"], rows, raw={2}))


# ================================================================ HTML 報表
def build_html(path: str | None = None) -> str:
    ensure_dirs()
    if path is None:
        path = str(EXPORT_DIR / "報表_編目總覽.html")

    ov = disk_overview()
    total_files = sum(d["files"] for d in ov)
    total_bytes = sum(d["bytes"] for d in ov)
    pending = sum(d["pending"] for d in ov)

    parts: list[str] = []
    parts.append("<h1>多硬碟整理系統 — 階段① 編目總覽</h1>")
    parts.append(f'<div class="meta">產生時間 {datetime.now():%Y-%m-%d %H:%M} ｜ '
                 f'已登記硬碟 {len(ov)} 顆 ｜ 已編目 {total_files:,} 個檔案 ｜ '
                 f'{fmt_size(total_bytes)}'
                 + (f' ｜ <b>還有 {pending:,} 個檔案待探測</b>' if pending else '')
                 + '</div>')

    # --- 風險盤點：放在最前面，因為這是唯一「現在就該動手」的一節
    #
    # 其他每一節都是「規劃的原料」，這一節是「已經發生的問題」。
    # 不必等第③段寫好就能回答：我現在有沒有不可再生的資料躺在快壞的碟上？
    risks = policy.risk_summary()
    if risks:
        nf = sum(r["files"] for r in risks)
        nb = sum(r["bytes"] for r in risks)
        parts.append("<h2>0. ⚠ 建議先處理：不可再生的資料在「建議備份」的碟上</h2>")
        parts.append(
            '<div class="note bad">這一節跟其他節不一樣——其他節是規劃用的原料，'
            f'這一節是<b>已經發生的風險</b>。目前有 <b>{nf:,} 個檔案'
            f'（{fmt_size(nb)}）</b>放在健檢結果是「建議備份」的碟上，'
            '而它們沒有被判定為「可再取得」。<br><br>'
            '依你的設定（「建議備份」的碟不放弄丟就再也拿不到的資料），這些建議先另存一份。'
            '「未判定」也算在內，因為逐檔判定是第②段的工作，'
            '在判出來之前一律當成不可再生——這個方向錯了只是多佔好碟的空間，'
            '反過來錯了資料就沒了。</div>')
        parts.append(_table(
            ["硬碟", "健康", "不可再生（含未判定）", "大小",
             "其中已判定", "其中未判定", "掃描狀態"],
            [[f'[{r["disk_id"]}] {r["nickname"]}',
              _tag(hverdict.LABELS.get(r["verdict"], r["verdict"]), "bad"),
              f'{r["files"]:,}', fmt_size(r["bytes"]),
              f'{r["judged_irreplaceable"]:,}', f'{r["unjudged"]:,}',
              state_label_of(r["scan_state"])] for r in risks],
            numeric={2, 3, 4, 5}))

    # --- 可以收不可再生資料的容量還有多少
    cap = policy.capacity_for_irreplaceable()
    if cap["disks"]:
        parts.append("<h2>0b. 不可再生的資料還放得下多少</h2>")
        parts.append(
            '<div class="note">依「建議備份的碟只是不放不可再生的資料」這個設定算出來的。'
            f'目前可用餘裕 <b>{fmt_size(cap["free_for_irreplaceable"])}</b>；'
            f'被擋住的碟容量共 {fmt_size(cap["capacity_blocked"])}（仍可放可再取得的東西）。'
            '<br>「優先序」是第③段配置時的取用順序：正常的碟先用完，'
            '才輪到讀不到 SMART 與「注意」的碟。'
            '<br><b>SMART 讀不到不算擋。</b>你的碟全部外接，USB 外接盒常常不傳 '
            'SMART——如果「讀不到」等於「不能放重要資料」，八顆碟可能有六顆沒資格，'
            '規則嚴格到無法執行就等於沒有規則。而且健康判定刻意用三個來源，'
            'SMART 讀不到時事件記錄與掃描讀取失敗統計還在。</div>')
        parts.append(_table(
            ["優先序", "硬碟", "健康", "能放不可再生嗎", "剩餘", "容量", "說明"],
            [[str(r["preference"]), f'[{r["disk_id"]}] {r["nickname"]}',
              hverdict.LABELS.get(r["verdict"], r["verdict"]),
              _tag("可以", "ok") if r["can_hold"] else _tag("不行", "bad"),
              fmt_size(r["free"]), fmt_size(r["capacity"]), r["why"]]
             for r in cap["disks"]], numeric={0, 4, 5}))

    # --- 爭議區
    parts.append(_disputes_html())

    # --- 硬碟總覽
    parts.append("<h2>1. 硬碟總覽</h2>")
    parts.append('<div class="note">檔案系統欄位就是規格 §14 待決事項 #1 的答案：'
                 'exFAT 的碟若要進主池必須清空重格，NTFS 的碟不用動。</div>')
    # 狀態顏色不要手寫白名單：v0.7 新增 identity_unknown 時這裡漏了，
    # 最該紅的狀態之一顯示成黃色。改成從 INCOMPLETE_STATES 推導，
    # 以後加狀態不用回來改這裡。（順便把 import 移出迴圈。）
    from .scanner import INCOMPLETE_STATES, state_label
    _cls = {s: "bad" for s in INCOMPLETE_STATES}
    _cls.update({"done": "ok", "never": "warn", "walking": "warn",
                 "probing": "warn"})
    rows = []
    for d in ov:
        state = (state_label(d["scan_state"]), _cls.get(d["scan_state"], "warn"))
        fs = d["filesystem"]
        fs_cls = "ok" if fs.upper() == "NTFS" else ("warn" if fs.upper() == "EXFAT" else "bad")
        rows.append([
            d["disk_id"], d["nickname"],
            _tag(fs, fs_cls),
            disks.POOLS.get(d["pool"], d["pool"]),
            fmt_size(d["capacity"]), fmt_size(d["used"]), fmt_size(d["free"]),
            f'{d["files"]:,}', fmt_size(d["bytes"]),
            _tag(*state),
            f'{d["pending"]:,}' if d["pending"] else "-",
            f'{d["partial"]:,}' if d.get("partial") else "-",
            f'{d["failed"]:,}' if d["failed"] else "-",
            f'{d["missing"]:,}' if d["missing"] else "-",
            d["media_type"], "是" if d["portable"] else "",
            d["serial"], d["last_mount"], d["notes"],
        ])
    parts.append(_table(
        ["#", "暱稱", "檔案系統", "池", "容量", "已用", "剩餘", "檔案數",
         "編目大小", "掃描", "待探測", "metadata缺", "失敗", "已消失",
         "碟型", "隨身", "卷序號", "上次掛載", "備註"],
        rows, numeric={0, 4, 5, 6, 7, 8, 10, 11, 12, 13}))

    # --- 不完整的掃描：這是階段②絕對不能忽略的前提
    from .scanner import INCOMPLETE_STATES, state_label
    bad = [d for d in ov if d["scan_state"] in INCOMPLETE_STATES]
    if bad:
        parts.append('<div class="note" style="border-left-color:#c0392b">'
                     '<b>⚠ 這幾顆碟的編目不完整，不能當成「已經確認過內容」：</b><ul>'
                     + "".join(
                         f'<li>{_h(d["nickname"])} — {_h(state_label(d["scan_state"]))}'
                         f'（已編目 {d["files"]:,} 檔）</li>' for d in bad)
                     + '</ul>只有「完整走訪 + 零讀取失敗」才會顯示「已完成」。'
                       '掃到一半碟被拔掉、掛載點換成另一顆碟、有目錄讀不到、'
                       '或程式被強制關閉，都會停在這裡——重掃一次才會恢復。</div>')

    # --- 這顆碟現在可以格式化嗎
    parts.append(_format_readiness_html(ov))

    # --- 對帳：這次沒看到的檔案
    gone = missing_files()
    if gone:
        parts.append("<h2>2. 這些檔案在碟上已經找不到了</h2>")
        parts.append('<div class="note">重掃時對帳發現的。這些列刻意保留不刪 —— '
                     '規格 §4：不備份的碟，目錄是唯一的記錄，'
                     '所以要知道丟了什麼、要去哪裡重抓。'
                     '如果是你自己刪掉或搬走的，忽略即可；'
                     '如果不是，那就是資料真的不見了。'
                     '<br>（走訪時只要有任何一個目錄打不開，程式就完全不做對帳，'
                     '所以這裡不會因為權限問題誤報。）</div>')
        rows = [[g["nickname"], fmt_size(g["size_bytes"]),
                 kind_label(g["kind"] or "other"),
                 (g["missing_since"] or "")[:16].replace("T", " "),
                 g["rel_path"], (g["quick_hash"] or "")[:16]]
                for g in gone[:300]]
        parts.append(_table(["硬碟", "大小", "類型", "發現消失的時間", "原路徑", "雜湊"],
                            rows, numeric={1}))

    # --- 硬碟健康
    parts.append("<h2>3. 硬碟健康</h2>")
    parts.append(_health_html(ov))

    # --- 類型分佈
    parts.append("<h2>4. 檔案類型分佈</h2>")
    kb = kind_breakdown()
    rows = [[kind_label(k["kind"]), f'{k["count"]:,}', fmt_size(k["bytes"]),
             f'{100.0 * k["bytes"] / total_bytes:.1f}%' if total_bytes else "-"]
            for k in kb]
    parts.append(_table(["類型", "檔案數", "大小", "佔比"], rows, numeric={1, 2, 3}))

    # --- 每顆碟的類型分佈
    parts.append("<h2>5. 每顆碟的類型分佈</h2>")
    for d in ov:
        if not d["files"]:
            continue
        kb = kind_breakdown(d["disk_id"])
        parts.append(f'<h3 style="font-size:14px;margin:16px 0 4px">'
                     f'{_h(d["nickname"])} <span class="tag">{_h(d["filesystem"])}</span></h3>')
        rows = [[kind_label(k["kind"]), f'{k["count"]:,}', fmt_size(k["bytes"])]
                for k in kb]
        parts.append(_table(["類型", "檔案數", "大小"], rows, numeric={1, 2}))

    # --- 第二層資料夾
    parts.append("<h2>6. 第一／第二層資料夾（歸納分類邏輯用）</h2>")
    parts.append('<div class="note">規格 §3：第二層要從整齊的碟歸納。'
                 '這張表就是原料——先看哪幾顆碟的分法一致，再決定要學誰。</div>')
    rows = [[r["nickname"], r["depth"], r["rel_path"],
             f'{r["tree_files"]:,}', fmt_size(r["tree_bytes"])]
            for r in second_level_folders()]
    parts.append(_table(["硬碟", "層", "路徑", "檔案數（含子樹）", "大小（含子樹）"],
                        rows, numeric={1, 3, 4}))

    # --- 大檔
    parts.append("<h2>7. 最大的 200 個檔案</h2>")
    parts.append('<div class="note">規格 §3：灰色地帶只有大檔需要人工看。'
                 '這張表是之後人工審核的候選名單起點。</div>')
    rows = []
    for f in top_files(200):
        res = f"{f['width']}x{f['height']}" if f["width"] else ""
        rows.append([f["nickname"], fmt_size(f["size_bytes"]),
                     kind_label(f["kind"] or "other"),
                     fmt_duration(f["duration_sec"]) if f["duration_sec"] else "",
                     res, f["rel_path"]])
    parts.append(_table(["硬碟", "大小", "類型", "時長", "解析度", "路徑"],
                        rows, numeric={1}))

    # --- 重複預覽
    parts.append("<h2>8. 重複檔案預覽（快速雜湊初篩）</h2>")
    parts.append('<div class="note">這只是初篩，正式去重（含壓縮檔內容比對）是階段②。'
                 '「可省空間」是同一組裡除了留一份以外的總和。'
                 '程式不會刪任何一份；要自己處理任何一份之前，'
                 '<b>一定要先用全檔雜湊複驗</b> —— 這裡用的是頭／中／尾抽樣雜湊，'
                 '兩個不同的大型映像檔（補零的 ISO、VM 磁碟）很容易同大小又同頭中尾。</div>')
    dupes = quick_dupe_preview(100)
    rows = [[f'{r["n"]}', f'{r["disks"]}', fmt_size(r["sz"]),
             fmt_size(r["waste"]),
             ('<span class="tag ok">全檔</span>' if r["kind"] == "full"
              else '<span class="tag warn">抽樣</span>'),
             r["quick_hash"][:16]] for r in dupes]
    parts.append(_table(["份數", "跨幾顆碟", "單檔大小", "可省空間",
                         "確信度", "雜湊"], rows, numeric={0, 1, 2, 3}))

    split = hash_recipe_split()
    if len(split) > 1:
        parts.append(
            '<div class="note bad">⚠ 這份編目裡有 %d 種雜湊參數：%s。'
            '代表設定檔的 <code>hash</code> 區段在兩次掃描之間被改過。'
            '參數不同算出來的雜湊不能互相比對，上面的重複只在各自的參數內成立，'
            '跨參數的重複「抓不到」。要完整去重，請把設定改回同一組再重掃，'
            '或等階段②用全檔雜湊複驗。</div>'
            % (len(split),
               "、".join(f'{_h(r["algo"])}（{r["n"]:,} 筆）' for r in split)))

    # --- 壓縮檔
    arcs = archive_summary()
    if arcs:
        parts.append("<h2>9. 壓縮檔目錄表</h2>")
        rows = []
        for a in arcs[:200]:
            state = (_tag("已讀", "ok") if a["list_ok"] else _tag("讀不到", "bad"))
            if a["is_encrypted"]:
                state += " " + _tag("加密", "warn")
            rows.append([a["nickname"], fmt_size(a["size_bytes"]), a["format"],
                         f'{a["entry_count"]:,}' if a["entry_count"] else "-",
                         fmt_size(a["total_uncompressed"]) if a["total_uncompressed"] else "-",
                         state, a["rel_path"], a["error"] or ""])
        parts.append(_table(
            ["硬碟", "壓縮檔大小", "格式", "內含檔數", "解壓後大小", "狀態", "路徑", "錯誤"],
            rows, numeric={1, 3, 4}))

    # --- 分類訊號（使用者要的「同裝置／同批時間／截圖資料夾」）
    sig_sum = signal_summary()
    if sig_sum:
        from . import signals as _sig
        parts.append("<h2>9b. 分類線索：同一裝置／同一批時間／同一類資料夾</h2>")
        parts.append(
            '<div class="note"><b>這一區是「觀察」，不是「分類決定」。</b><br>'
            '看到 <code>screenshot</code> <b>不代表可以刪</b> —— 截圖常常是收據、'
            '對話紀錄、驗證碼、保單，弄丟就再也拿不到。<br>'
            '這些線索是第②段分類的原料，真正要怎麼分、放到哪裡，'
            '由你在第②段確認。可信度分三級：'
            '<b>確定</b>（機身序號、EXIF 拍攝時間）、'
            '<b>可能</b>（廠牌機型、影片容器時間）、'
            '<b>推測</b>（<b>檔名樣式——規格說檔名可能是亂碼，只能當提示</b>）。'
            '</div>')
        parts.append(_table(
            ["線索種類", "有幾種值", "蓋到幾個檔案", "最高可信度"],
            [[_sig.KIND_LABELS.get(r["kind"], r["kind"]), f'{r["values_n"]:,}',
              f'{r["files_n"]:,}',
              _sig.CONF_LABELS.get(r["best_conf"], str(r["best_conf"]))]
             for r in sig_sum], numeric={1, 2}))

        # 拍攝時間的來源 —— mtime 佔比高就代表時間分群不可信
        mix = capture_source_mix()
        if mix:
            parts.append("<h3>拍攝時間是從哪裡來的</h3>")
            tot = sum(r["n"] for r in mix) or 1
            rows = []
            for r in mix:
                lbl = _sig.SRC_LABELS.get(r["src"], r["src"])
                cls = "bad" if r["src"] == _sig.SRC_MTIME else ""
                rows.append([_tag(lbl, cls) if cls else lbl,
                             f'{r["n"]:,}', f'{r["n"] / tot * 100:.1f}%'])
            parts.append(_table(["來源", "筆數", "佔比"], rows, numeric={1, 2}))
            parts.append(
                '<div class="note"><b>檔案修改時間（mtime）不能拿來分「同一批」。</b>'
                '複製、解壓縮、從雲端下載、用檔案總管搬移——每一個都會把它改成'
                '「現在」。一顆整理過的碟上，幾萬張不同年份的照片可能有'
                '<b>完全相同</b>的 mtime。所以下面的「同一批時間」'
                '<b>只採用 EXIF／影片容器／文件</b>的時間。</div>')

        devs = device_groups(40)
        if devs:
            parts.append("<h3>同一個裝置</h3>")
            rows = []
            for r in devs:
                key = r["device_key"] or ""
                conf = r["device_conf"] or 0
                shown = key.split(":", 1)[-1].replace("|", " ")
                rows.append([
                    shown or "（不明）",
                    _tag(_sig.CONF_LABELS.get(conf, "?"),
                         "ok" if conf == 1 else "warn"),
                    "機身序號" if key.startswith("serial:") else "廠牌機型",
                    f'{r["n"]:,}', fmt_size(r["bytes"] or 0),
                    _mtime_iso(r["t0"])[:10], _mtime_iso(r["t1"])[:10],
                    r["disks"]])
            parts.append(_table(
                ["裝置", "可信度", "依據", "檔案數", "大小", "最早", "最晚", "跨幾顆碟"],
                rows, numeric={3, 4, 7}))
            parts.append(
                '<div class="note">「廠牌機型」只能證明是<b>同型號</b>，不是同一台'
                '——同款手機有幾百萬支。只有「機身序號」才是同一台。</div>')

        batches = time_batches(gap_hours=6.0, min_files=5, limit=25)
        if batches:
            parts.append("<h3>同一批時間（同裝置、間隔 6 小時內）</h3>")
            rows = []
            for b in batches:
                dev = (b["device_key"] or "").split(":", 1)[-1].replace("|", " ")
                rows.append([
                    _mtime_iso(b["t0"])[:16].replace("T", " "),
                    _mtime_iso(b["t1"])[:16].replace("T", " "),
                    dev or "（不明裝置）", f'{b["n"]:,}',
                    fmt_size(b["bytes"]), " / ".join(b["folders"][:3]) or "（根目錄）"])
            parts.append(_table(
                ["開始", "結束", "裝置", "檔案數", "大小", "主要資料夾"],
                rows, numeric={3, 4}))

        shots = signal_folders("screenshot", "form", 0.6, 5, 40)
        if shots:
            parts.append("<h3>看起來整個都是截圖的資料夾</h3>")
            parts.append(_table(
                ["硬碟", "資料夾", "截圖數", "資料夾總檔數", "比例", "大小"],
                [[r["nickname"], r["parent_path"] or "（根目錄）",
                  f'{r["hit"]:,}', f'{r["total"]:,}',
                  f'{r["hit"] / max(1, r["total"]) * 100:.0f}%',
                  fmt_size(r["bytes"] or 0)] for r in shots],
                numeric={2, 3, 4}))
            parts.append(
                '<div class="note"><b>判準是比例不是檔名</b>：一個資料夾裡 60% 以上'
                '的檔案「沒有相機資訊，而且尺寸剛好是常見螢幕解析度」就算。'
                '所以資料夾叫「新增資料夾 (3)」也認得出來。<br>'
                '再說一次：<b>截圖不等於可以刪</b>。</div>')

        for k in (_sig.KIND_FORM, _sig.KIND_APP, _sig.KIND_PERSON,
                  _sig.KIND_PLACE, _sig.KIND_SERIES, _sig.KIND_ALBUM):
            vals = top_signal_values(k, 15)
            if not vals:
                continue
            parts.append(f"<h3>{_h(_sig.KIND_LABELS.get(k, k))}</h3>")
            parts.append(_table(
                ["值", "可信度", "檔案數", "大小"],
                [[v["value"], _sig.CONF_LABELS.get(v["confidence"], "?"),
                  f'{v["n"]:,}', fmt_size(v["bytes"] or 0)] for v in vals],
                numeric={2, 3}))

    # --- 檔數對帳（真機驗證清單第三項的答案）
    parts.append("<h2>10. 檔數對帳：編目跟硬碟差多少、差在哪</h2>")
    parts.append(
        "<p>在每一顆碟的根目錄執行下面這行，把數字跟「OS 應該有」那一欄比："
        "<br><code>dir /s /b /a-d 2&gt;nul | find /c /v &quot;&quot;</code>"
        "<br>（<b>不要</b>用 <code>dir /s | find &quot;個檔案&quot;</code>，"
        "那印的是每一層的小計。）</p>")
    recon_rows = []
    notes: list[str] = []
    for d in ov:
        rc = walk_reconciliation(d["disk_id"])
        if not rc:
            continue
        if not rc["accounted"]:
            recon_rows.append([
                d["nickname"], _tag("這一趟沒有記錄跳過筆數", "bad"),
                f"{rc['cataloged']:,}", "—", "—", "—",
                "v0.8.1 之前掃的，重掃一次才有對帳資料"])
            continue
        unk = len(rc["unwalked_dirs"])
        recon_rows.append([
            d["nickname"],
            state_label_of(rc["status"]),
            f"{rc['cataloged']:,}",
            f"{rc['skipped_ext']:,}",
            f"{rc['skipped_other']:,}",
            f"{rc['explained']:,}",
            (f"還要加上 {unk} 個未走訪資料夾底下的檔案（數量未知）"
             if unk else "沒有未走訪的資料夾，這一欄應該完全相等"),
        ])
        if rc["unwalked_dirs"]:
            notes.append(
                f"<p><b>{_h(d['nickname'])}</b> 有 {unk} 個資料夾整棵沒有走訪，"
                "它們底下的檔案數不在上表裡——要對帳請對這幾個各跑一次 "
                "<code>dir /s /b /a-d</code>：<br>"
                + "<br>".join(f"<code>{_h(p)}</code>"
                              for p in rc["unwalked_dirs"][:40])
                + ("<br>…" if unk > 40 else "") + "</p>")
    if recon_rows:
        parts.append(_table(
            ["硬碟", "走訪狀態", "已編目", "跳過：副檔名", "跳過：其他",
             "說得出來的合計", "備註"],
            recon_rows, numeric={2, 3, 4, 5}))
    parts.extend(notes)
    parts.append(
        "<p>差額超過 10%，或整層資料夾不見了，就是走訪漏了東西——先停下來，"
        "不要拿這份編目去做第③段的分配。</p>")

    # --- 讀不到的東西，按成因分組（要換線還是要提權？）
    causes = error_causes()
    if causes:
        parts.append("<h2>11. 讀不到的東西：成因分類</h2>")
        parts.append(
            "<p>「有 N 個讀不到」這個數字不能告訴你要做什麼，成因才能："
            "<b>權限</b>→改用資料夾裡的「開始（系統管理員）」開程式；"
            "<b>IO</b>→換線、換孔、換外接盒，<b>而且這是碟要壞的警訊</b>；"
            "<b>路徑太長</b>→長路徑處理的問題；"
            "<b>碟沒就緒</b>→重插；<b>被鎖定</b>→關掉正在用它的程式。</p>")
        parts.append(_table(
            ["成因", "階段", "筆數"],
            [[c["cause"], c["stage"], f"{c['n']:,}"] for c in causes],
            numeric={2}))

    # --- 錯誤
    errs = scan_errors(300)
    if errs:
        parts.append("<h2>12. 掃描錯誤明細</h2>")
        rows = [[e["nickname"] or "", e["stage"], e["path"],
                 e["cause"] or "", e["message"], e["at"]]
                for e in errs]
        parts.append(_table(["硬碟", "階段", "路徑", "成因", "訊息", "時間"], rows))

    doc = (
        '<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>編目總覽</title><style>{CSS}</style></head><body>"
        + "".join(parts) +
        "</body></html>"
    )
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(doc)
    return path


# ================================================================ CSV
def _export_stamp() -> str:
    """匯出檔名用的時間戳：到秒，而且整批共用同一個後綴。

    ★ 以前只到分鐘：同一分鐘內「全部匯出」之後再「只匯出一顆碟」，
      第二次會把第一次的硬碟清單、資料夾清單、已消失清單**原地蓋掉**
      （只有檔案清單的檔名帶碟號）。匯出檔是給人留存的紀錄，不可以默默被換掉。
    """
    base = datetime.now().strftime("%Y%m%d_%H%M%S")
    stamp, i = base, 2
    while any(n.endswith(f"_{stamp}.csv") or n.endswith(f"_{stamp}.jsonl")
              for n in _export_names()):
        stamp = f"{base}-{i}"
        i += 1
    return stamp


def _export_names() -> list[str]:
    try:
        return os.listdir(str(EXPORT_DIR))
    except OSError:
        return []


def export_csvs(disk_id: int | None = None) -> list[str]:
    ensure_dirs()
    stamp = _export_stamp()
    out: list[str] = []

    # 1) 硬碟清單
    p = EXPORT_DIR / f"硬碟清單_{stamp}.csv"
    _write_csv(p, ["disk_id", "暱稱", "卷序號", "標籤", "檔案系統", "池", "容量",
                   "已用", "剩餘", "碟型", "隨身", "掃描狀態", "檔案數", "編目大小",
                   "待探測", "metadata缺", "探測失敗", "已消失", "健康", "備註"],
               [[d["disk_id"], d["nickname"], d["serial"], d["label"],
                 d["filesystem"], d["pool"], d["capacity"], d["used"], d["free"],
                 d["media_type"], int(d["portable"]), d["scan_state"], d["files"],
                 d["bytes"], d["pending"], d.get("partial", 0), d["failed"],
                 d["missing"], d["health"], d["notes"]] for d in disk_overview()])
    out.append(str(p))

    # 2) 完整檔案清單（規格 §4：不備份的碟，目錄是唯一的記錄）
    sql = ("SELECT d.nickname, f.disk_id, f.rel_path, f.name, f.ext, f.size_bytes,"
           " f.kind, f.quick_hash, f.full_hash, f.crc32,"
           " f.hash_kind, f.hash_algo, f.probe_state,"
           " f.replaceable, f.replaceable_why, f.mtime,"
           " m.duration_sec, m.width, m.height, m.vcodec, m.subtitle_tracks,"
           " i.camera_make, i.camera_model, i.datetime_original, i.has_exif,"
           " o.creator, o.last_modified_by, f.thumb_path"
           " FROM file f JOIN disk d ON d.disk_id=f.disk_id"
           " LEFT JOIN media_meta m ON m.file_id=f.file_id"
           " LEFT JOIN image_meta i ON i.file_id=f.file_id"
           " LEFT JOIN doc_meta  o ON o.file_id=f.file_id"
           " WHERE f.missing_since IS NULL")
    params: list = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.disk_id, f.rel_path"

    name = f"檔案清單_{'碟%d_' % disk_id if disk_id else ''}{stamp}.csv"
    p = EXPORT_DIR / name
    headers = ["硬碟", "disk_id", "相對路徑", "檔名", "副檔名", "大小(bytes)", "類型",
               "快速雜湊", "全檔雜湊", "CRC32", "雜湊種類", "雜湊配方",
               "探測狀態", "可否再生", "判定依據", "修改時間",
               "時長(秒)", "寬", "高", "視訊編碼", "字幕軌數",
               "相機廠牌", "相機型號", "拍攝時間", "有EXIF",
               "文件作者", "最後修改者", "縮圖"]
    with open(p, "x", newline="", encoding="utf-8-sig") as fp:
        w = csvsafe.writer(fp)      # Excel 打開時不當成公式（見 csvsafe.py）
        w.writerow(headers)
        cur = db.connect().execute(sql, tuple(params))
        while True:
            batch = cur.fetchmany(5000)
            if not batch:
                break
            for r in batch:
                w.writerow([
                    r["nickname"], r["disk_id"], r["rel_path"], r["name"], r["ext"],
                    r["size_bytes"], r["kind"], r["quick_hash"], r["full_hash"],
                    r["crc32"], r["hash_kind"], r["hash_algo"],
                    r["probe_state"],
                    policy.REPLACEABLE_LABELS.get(r["replaceable"],
                                                  str(r["replaceable"])),
                    r["replaceable_why"], _mtime_iso(r["mtime"]),
                    r["duration_sec"], r["width"], r["height"], r["vcodec"],
                    r["subtitle_tracks"], r["camera_make"], r["camera_model"],
                    r["datetime_original"], r["has_exif"], r["creator"],
                    r["last_modified_by"], r["thumb_path"],
                ])
    out.append(str(p))

    # 3) 資料夾清單
    sql = ("SELECT d.nickname, f.disk_id, f.rel_path, f.depth, f.file_count,"
           " f.total_bytes, f.tree_files, f.tree_bytes"
           " FROM folder f JOIN disk d ON d.disk_id=f.disk_id"
           " WHERE f.missing_since IS NULL")
    params = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.disk_id, f.rel_path"
    p = EXPORT_DIR / f"資料夾清單_{stamp}.csv"
    _write_csv(p, ["硬碟", "disk_id", "路徑", "層", "直屬檔數", "直屬大小",
                   "含子樹檔數", "含子樹大小"],
               [[r["nickname"], r["disk_id"], r["rel_path"], r["depth"],
                 r["file_count"], r["total_bytes"], r["tree_files"], r["tree_bytes"]]
                for r in db.q(sql, params)])
    out.append(str(p))

    # 4) 壓縮檔內容
    rows = db.q(
        "SELECT d.nickname, f.rel_path, a.entry_path, a.entry_size, a.entry_crc,"
        "       a.is_dir FROM archive_entry a"
        " JOIN file f ON f.file_id=a.file_id"
        " JOIN disk d ON d.disk_id=f.disk_id"
        " WHERE a.is_dir=0 AND f.missing_since IS NULL"
        " ORDER BY f.file_id, a.entry_path LIMIT 500000")
    if rows:
        p = EXPORT_DIR / f"壓縮檔內容_{stamp}.csv"
        _write_csv(p, ["硬碟", "壓縮檔路徑", "內部路徑", "大小", "CRC32"],
                   [[r["nickname"], r["rel_path"], r["entry_path"],
                     r["entry_size"], r["entry_crc"]] for r in rows])
        out.append(str(p))

    # 5) 已消失的檔案 —— 規格 §4 的重點
    #
    # 主清單刻意只收現存的檔案（給階段②當「碟上有什麼」用），
    # 所以消失的列在機器可讀的輸出裡完全看不到，只有 HTML 有。
    # 但不備份的碟「編目是唯一的記錄」，真正要查的往往正是
    # 「我丟了什麼、它多大、雜湊是多少」——這份才是那個答案。
    sql = ("SELECT d.nickname, f.disk_id, f.rel_path, f.name, f.ext,"
           " f.size_bytes, f.kind, f.quick_hash, f.full_hash, f.crc32,"
           " f.hash_kind, f.hash_algo, f.mtime, f.seen_at, f.missing_since"
           " FROM file f JOIN disk d ON d.disk_id=f.disk_id"
           " WHERE f.missing_since IS NOT NULL")
    params = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.disk_id, f.size_bytes DESC"
    gone = db.q(sql, params)
    if gone:
        p = EXPORT_DIR / f"已消失檔案_{stamp}.csv"
        _write_csv(p, ["硬碟", "disk_id", "相對路徑", "檔名", "副檔名",
                       "大小(bytes)", "類型", "快速雜湊", "全檔雜湊", "CRC32",
                       "雜湊種類", "雜湊配方", "修改時間", "最後看到", "判定消失於"],
                   [[r["nickname"], r["disk_id"], r["rel_path"], r["name"],
                     r["ext"], r["size_bytes"], r["kind"], r["quick_hash"],
                     r["full_hash"], r["crc32"], r["hash_kind"], r["hash_algo"],
                     _mtime_iso(r["mtime"]), r["seen_at"], r["missing_since"]]
                    for r in gone])
        out.append(str(p))

    # 8) 分類訊號 —— 使用者要的「打包儲存」，讓第②段與人工都拿得到
    from . import signals as _sig
    sql = ("SELECT d.nickname, f.disk_id, f.rel_path, f.name, f.ext, f.kind,"
           "       f.size_bytes, f.capture_time, f.capture_src,"
           "       f.device_key, f.device_conf"
           "  FROM file f JOIN disk d ON d.disk_id=f.disk_id"
           " WHERE f.missing_since IS NULL"
           "   AND (f.capture_src IS NOT NULL OR f.device_key IS NOT NULL)")
    params = []
    if disk_id is not None:
        sql += " AND f.disk_id=?"
        params.append(disk_id)
    sql += " ORDER BY f.device_key, f.capture_time"
    rows = db.q(sql, params)
    if rows:
        p = EXPORT_DIR / f"分類線索_{stamp}.csv"
        _write_csv(p, ["硬碟", "disk_id", "相對路徑", "檔名", "副檔名", "類型",
                       "大小(bytes)", "拍攝時間", "時間來源", "時間可信嗎",
                       "裝置鍵", "裝置可信度", "裝置依據"],
                   [[r["nickname"], r["disk_id"], r["rel_path"], r["name"],
                     r["ext"], r["kind"], r["size_bytes"],
                     _mtime_iso(r["capture_time"]),
                     _sig.SRC_LABELS.get(r["capture_src"], r["capture_src"] or ""),
                     # ★ 這一欄是給人看的警告：mtime 複製一次就沒了
                     "否（複製就會變）" if r["capture_src"] == _sig.SRC_MTIME
                     else ("否（只是檔名）" if r["capture_src"] == _sig.SRC_NAME
                           else "是"),
                     r["device_key"] or "",
                     _sig.CONF_LABELS.get(r["device_conf"], ""),
                     "機身序號" if (r["device_key"] or "").startswith("serial:")
                     else ("廠牌機型" if r["device_key"] else "")]
                    for r in rows])
        out.append(str(p))

    sigs = db.q(
        "SELECT d.nickname, f.disk_id, f.rel_path, s.kind, s.value,"
        "       s.confidence, s.source"
        "  FROM file_signal s JOIN file f ON f.file_id=s.file_id"
        "  JOIN disk d ON d.disk_id=f.disk_id"
        " WHERE f.missing_since IS NULL"
        + (" AND f.disk_id=?" if disk_id is not None else "")
        + " ORDER BY s.kind, s.value, f.disk_id",
        ([disk_id] if disk_id is not None else []))
    if sigs:
        p = EXPORT_DIR / f"分類線索_明細_{stamp}.csv"
        _write_csv(p, ["硬碟", "disk_id", "相對路徑", "線索種類", "值",
                       "可信度", "來源"],
                   [[r["nickname"], r["disk_id"], r["rel_path"],
                     _sig.KIND_LABELS.get(r["kind"], r["kind"]), r["value"],
                     _sig.CONF_LABELS.get(r["confidence"], r["confidence"]),
                     _sig.SRC_LABELS.get(r["source"], r["source"] or "")]
                    for r in sigs])
        out.append(str(p))

    # 爭議區：每個成員一列（全部，不分碟——同一組常常跨好幾顆碟）
    try:
        from . import disputes as _dz
        if db.scalar("SELECT COUNT(*) FROM dispute", (), 0):
            p = EXPORT_DIR / f"爭議區_{stamp}.csv"
            _dz.export_csv(str(p))
            out.append(str(p))
    except Exception as e:
        db.log_error(None, None, "", "export", f"爭議區匯出失敗：{e}", "其他")

    return out


def _write_csv(path, headers: list[str], rows: list[list]) -> None:
    # "x" 模式：檔案已經存在就失敗，不會蓋掉（_export_stamp 已經避開了）
    with open(path, "x", newline="", encoding="utf-8-sig") as fp:
        w = csvsafe.writer(fp)      # Excel 打開時不當成公式（見 csvsafe.py）
        w.writerow(headers)
        w.writerows(rows)


# ================================================================ 每碟清單檔
def export_disk_snapshot(disk_id: int) -> str:
    """規格 §12：每顆掃完寫入暫存檔，標記硬碟與各自內容。

    這份 JSON 是「這顆碟掃完當下的完整內容」，就算 DB 壞了也能重建。
    """
    ensure_dirs()
    d = disks.get_disk(disk_id)
    if d is None:
        raise ValueError(f"沒有 disk_id={disk_id}")

    safe = "".join(ch for ch in d["nickname"] if ch not in '\\/:*?"<>|')
    stamp = _export_stamp()
    path = EXPORT_DIR / f"清單檔_{safe}_{stamp}.jsonl"

    st = disks.disk_stats(disk_id)
    header = {
        "_type": "disk_snapshot_header",
        "generated_at": db.now_iso(),
        "disk": {k: d[k] for k in d.keys()},
        "stats": st,
    }
    sql = ("SELECT f.*, m.duration_sec, m.width vw, m.height vh, m.vcodec,"
           " m.subtitle_tracks, i.camera_make, i.camera_model, i.datetime_original,"
           " i.has_exif, o.creator, o.last_modified_by,"
           " a.format afmt, a.entry_count"
           " FROM file f"
           " LEFT JOIN media_meta m ON m.file_id=f.file_id"
           " LEFT JOIN image_meta i ON i.file_id=f.file_id"
           " LEFT JOIN doc_meta  o ON o.file_id=f.file_id"
           " LEFT JOIN archive_meta a ON a.file_id=f.file_id"
           " WHERE f.disk_id=? ORDER BY f.rel_path")
    # 注意這裡**沒有** missing_since IS NULL：清單檔的用途是「DB 壞了也能重建」，
    # 而規格 §4 說不備份的碟編目是唯一的記錄——消失的列正是最需要留下來的。
    # 每列自己帶 missing_since，讀的人分得出來。

    with open(path, "x", encoding="utf-8") as fp:
        fp.write(json.dumps(header, ensure_ascii=False, default=str) + "\n")
        conn = db.connect()

        cur = conn.execute(
            "SELECT rel_path, name, depth, parent_path, file_count, total_bytes,"
            " tree_files, tree_bytes, missing_since FROM folder"
            " WHERE disk_id=? ORDER BY rel_path", (disk_id,))
        for r in cur:
            rec = {k: r[k] for k in r.keys() if r[k] is not None}
            rec["_type"] = "folder"
            fp.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

        cur = conn.execute(sql, (disk_id,))
        while True:
            batch = cur.fetchmany(2000)
            if not batch:
                break
            for r in batch:
                rec = {k: r[k] for k in r.keys() if r[k] is not None}
                rec.pop("disk_id", None)
                fp.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

        # 壓縮檔目錄表：§7 的比對原料，DB 壞掉沒有它就得重插所有碟重讀一次
        cur = conn.execute(
            "SELECT a.file_id, f.rel_path archive_path, a.entry_path, a.entry_name,"
            " a.entry_ext, a.entry_size, a.entry_crc, a.entry_mtime, a.is_dir"
            " FROM archive_entry a JOIN file f ON f.file_id=a.file_id"
            " WHERE f.disk_id=? ORDER BY a.file_id, a.entry_path", (disk_id,))
        while True:
            batch = cur.fetchmany(2000)
            if not batch:
                break
            for r in batch:
                rec = {k: r[k] for k in r.keys() if r[k] is not None}
                rec["_type"] = "archive_entry"
                fp.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    return str(path)


def open_in_explorer(path: str) -> None:
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
    except Exception:
        pass


# ================================================================ 分類訊號
#
# 使用者的要求：「同一個裝置、同一批時間、同樣的截圖資料夾……
# 盡可能找尋適合分類的資訊」。
#
# ★ 這一區全部是**觀察**，不是分類決定。看到 screenshot 不代表可以刪
#   ——截圖常常是收據、對話紀錄、保單。真正的分類是第②段的事。

def device_groups(limit: int = 200) -> list:
    """同一個裝置拍了哪些。序號（確定）與機型（可能）分開顯示。"""
    return db.q(
        "SELECT f.device_key, f.device_conf, COUNT(*) AS n,"
        "       SUM(f.size_bytes) AS bytes,"
        "       MIN(f.capture_time) AS t0, MAX(f.capture_time) AS t1,"
        "       COUNT(DISTINCT f.disk_id) AS disks"
        "  FROM file f"
        " WHERE f.device_key IS NOT NULL AND f.missing_since IS NULL"
        " GROUP BY f.device_key, f.device_conf"
        " ORDER BY n DESC LIMIT ?", (limit,))


def time_batches(disk_id: int | None = None, gap_hours: float = 6.0,
                 min_files: int = 5, limit: int = 300) -> list:
    """「同一批時間」：同一台裝置上，間隔小於 gap_hours 的連續檔案算一批。

    ★ 只用 capture_src 可信的列（EXIF／影片容器／文件），**不用 mtime**。
      mtime 複製一次就沒了——一顆整理過的碟上幾萬張不同年份的照片
      可能有完全相同的 mtime，拿它分批會把「同一天被複製的」
      誤認成「同一天拍的」。
    """
    where = ("f.capture_time IS NOT NULL"
             " AND f.capture_src IN ('exif','video','doc')"
             " AND f.missing_since IS NULL")
    args: list = []
    if disk_id is not None:
        where += " AND f.disk_id=?"
        args.append(disk_id)
    rows = db.q(
        "SELECT f.file_id, f.disk_id, f.device_key, f.capture_time,"
        "       f.size_bytes, f.parent_path"
        f"  FROM file f WHERE {where}"
        " ORDER BY COALESCE(f.device_key,''), f.capture_time", args)

    gap = gap_hours * 3600.0
    out: list[dict] = []
    cur: dict | None = None
    for r in rows:
        dev = r["device_key"] or ""
        t = float(r["capture_time"])
        if (cur is None or cur["device_key"] != dev
                or t - cur["t1"] > gap):
            if cur and cur["n"] >= min_files:
                out.append(cur)
            cur = {"device_key": dev, "t0": t, "t1": t, "n": 0, "bytes": 0,
                   "folders": set(), "disks": set()}
        cur["t1"] = t
        cur["n"] += 1
        cur["bytes"] += int(r["size_bytes"] or 0)
        cur["folders"].add(r["parent_path"] or "")
        cur["disks"].add(r["disk_id"])
    if cur and cur["n"] >= min_files:
        out.append(cur)
    for b in out:
        b["folders"] = sorted(b["folders"])[:5]
        b["disks"] = sorted(b["disks"])
    out.sort(key=lambda b: b["n"], reverse=True)
    return out[:limit]


def signal_folders(value: str = "screenshot", kind: str = "form",
                   min_ratio: float = 0.6, min_files: int = 5,
                   limit: int = 200) -> list:
    """「整個資料夾都是同一種東西」——例如截圖資料夾。

    判準是**比例**不是檔名：一個資料夾裡 60% 以上的檔案帶同一個訊號，
    這個資料夾就算那一類。所以資料夾叫 `新增資料夾 (3)` 也認得出來。
    """
    return db.q(
        "SELECT f.disk_id, d.nickname, f.parent_path,"
        "       COUNT(*) AS total,"
        "       SUM(CASE WHEN s.file_id IS NOT NULL THEN 1 ELSE 0 END) AS hit,"
        "       SUM(f.size_bytes) AS bytes"
        "  FROM file f"
        "  JOIN disk d ON d.disk_id=f.disk_id"
        "  LEFT JOIN file_signal s"
        "    ON s.file_id=f.file_id AND s.kind=? AND s.value=?"
        " WHERE f.missing_since IS NULL"
        " GROUP BY f.disk_id, f.parent_path"
        " HAVING total >= ? AND CAST(hit AS REAL)/total >= ?"
        " ORDER BY hit DESC LIMIT ?",
        (kind, value, min_files, min_ratio, limit))


def signal_summary() -> list:
    """每一種訊號各有多少不同的值、蓋到多少檔案。"""
    return db.q(
        "SELECT kind, COUNT(DISTINCT value) AS values_n, COUNT(*) AS files_n,"
        "       MIN(confidence) AS best_conf"
        "  FROM file_signal GROUP BY kind ORDER BY files_n DESC")


def top_signal_values(kind: str, limit: int = 30) -> list:
    return db.q(
        "SELECT s.value, s.confidence, COUNT(*) AS n, SUM(f.size_bytes) AS bytes"
        "  FROM file_signal s JOIN file f ON f.file_id=s.file_id"
        " WHERE s.kind=? AND f.missing_since IS NULL"
        " GROUP BY s.value, s.confidence ORDER BY n DESC LIMIT ?",
        (kind, limit))


def capture_source_mix() -> list:
    """拍攝時間是從哪來的。mtime 佔比高 = 這批資料的時間分群不可信。"""
    return db.q(
        "SELECT COALESCE(capture_src,'（沒有）') AS src, COUNT(*) AS n"
        "  FROM file WHERE missing_since IS NULL"
        " GROUP BY capture_src ORDER BY n DESC")
