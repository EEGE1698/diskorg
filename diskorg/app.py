"""主程式：全部都是選單，不需要記任何指令。"""
from __future__ import annotations

import os
import sys
import time

from . import APP_NAME, __version__
from . import db, disks, eject, health, policy, report, scanner, tools, ui
from .health import verdict as hverdict
from .config import (CONFIG_DIR, EXPORT_DIR, EXCLUDE_RULES_PATH,
                     KEYWORD_RULES_PATH, SETTINGS_PATH, ensure_dirs,
                     load_settings, save_settings,
                     write_default_settings_if_missing)
from .volumes import Volume, list_volumes


# ================================================================ 進入點
# 「更多功能」的選單（v0.9.5 以前叫主選單）。「接下來建議做」的編號從這裡算，選單換順序時提示會跟著換。
MAIN_MENU = [
    ("disks", "硬碟管理（登記／編輯／查看空間）"),
    ("scan", "掃描硬碟（階段① 讀檔）"),
    ("status", "編目狀態"),
    ("health", "硬碟健康檢查"),
    ("report", "報表與匯出"),
    ("disputes", "爭議區（之後再處理的，一律保留並備份）"),
    ("rules", "規則檔（排除清單／關鍵字指定）"),
    ("env", "環境檢查（外部工具）"),
    ("settings", "設定"),
]


def main() -> int:
    # 中文輸出保險：主控台重新導向時預設會用 cp950，遇到罕見字會炸掉
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    ensure_dirs()

    # 同一時間只准開一個（見 lock.py）。剛用系統管理員權限重開時，
    # 舊視窗可能還沒關，給它幾秒鐘。
    from . import lock
    from .config import DATA_DIR
    if not lock.acquire(DATA_DIR / "diskorg.lock", wait_seconds=8):
        ui.error("另一個 diskorg 視窗還開著。請先把它關掉再開這個。")
        ui.info("同時開兩個的話，兩邊的掃描會互相把對方看到的檔案標成「消失」。")
        ui.pause()
        return 1

    write_default_settings_if_missing()
    _write_default_rule_files()

    # 開 init_db 之前先看一眼編目檔：init_db 會在檔案不存在時建一份空的，
    # 那一刻之後就分不出「第一次用」和「編目不見了」。
    if not _startup_catalog_check():
        lock.release()
        return 1
    try:
        db.init_db()
    except db.SchemaTooNew as e:
        ui.error(str(e))
        ui.pause()
        lock.release()
        return 1

    # 上次如果是被強制關閉／斷電，scan_run 會停在 running、碟會停在 walking。
    # 開機時收拾掉，否則歷史紀錄是錯的，碟也會一直看起來像「掃描中」。
    problems = load_settings(reload=True).get("_problems") or []
    if problems:
        ui.warn("設定檔有問題，已自動改回安全值（config/settings.json）：")
        for msg in problems[:12]:
            ui.info("  • " + msg)
        if len(problems) > 12:
            ui.info(f"  …另外還有 {len(problems) - 12} 項")
        ui.info("")
        ui.info("這些是在啟動時就檢查出來的——不會等到掃到一半才出問題。")

    try:
        n = scanner.close_orphan_runs()
        if n:
            ui.warn(f"上次有 {n} 個掃描場次沒有正常結束（強制關閉或斷電），"
                    "已標記為中斷。")
            ui.info("    受影響的碟狀態改成「中斷」，重掃一次才會恢復「已完成」。")
        for did, st in scanner.repair_stuck_walks():
            d = disks.get_disk(did)
            ui.warn(f"「{d['nickname'] if d else did}」上次走訪沒有收好，一直顯示「走訪中」——"
                    f"已改成「{scanner.state_label(st)}」。")
            ui.info("    重新「完整掃描」一次就會恢復「已完成」。")
    except Exception as e:
        ui.warn(f"整理上次的掃描紀錄時出錯：{e}")

    try:
        _home()
    except KeyboardInterrupt:
        print()
    finally:
        db.close()
        lock.release()
    print("\n  掰掰。\n")
    return 0


def menu_more() -> None:
    """「更多功能」：v0.9.5 以前的整份主選單。首頁只留「選碟一鍵」，其他都收在這裡。"""
    while True:
        choice = ui.ask_menu("更多功能", MAIN_MENU, back_label="回首頁")
        if choice == "0":
            return
        {
            "disks": menu_disks,
            "scan": menu_scan,
            "status": menu_status,
            "health": menu_health,
            "report": menu_report,
            "disputes": menu_disputes,
            "rules": menu_rules,
            "env": menu_env,
            "settings": menu_settings,
        }[choice]()


def _startup_catalog_check() -> bool:
    """編目檔不見了、壞了、被空的蓋掉、或是新版程式建的——在建立空編目之前講清楚。

    回傳 False = 不要繼續開程式。

    ★ 以前編目檔不見（防毒隔離、chkdsk 截斷、誤刪）時，程式會默默建一份
      空的，接著每次掃描都備份一次、輪替一次舊備份——幾次之後，
      好的舊備份就被空的新備份一份一份擠掉了。
    """
    st = db.startup_check()
    state = st["state"]
    if state == "newer":
        ui.error(f"這份編目是新版程式建的（schema v{st['version']}），"
                 f"這個版本只認得到 v{db.SCHEMA_VERSION}。")
        ui.info("請改用新版程式開啟。為了不弄壞編目，這個版本不會打開它。")
        ui.pause()
        return False
    if state == "unavailable":
        ui.error("編目檔 data\\catalog.db 這一刻打不開。")
        ui.info("它不像是壞掉了，比較像是被別的程式開著（DB Browser、另一個視窗、")
        ui.info("防毒正在掃），或者放在 OneDrive 的資料夾裡、還沒下載到這台電腦。")
        ui.info("關掉其他程式、或等 OneDrive 同步完，再開一次就好。**不要刪它。**")
        ui.pause()
        return False
    if state == "corrupt" and not st.get("backups"):
        ui.error("編目檔 data\\catalog.db 不是一個能用的資料庫（可能被截斷或寫壞），"
                 "而且沒有任何備份。")
        ui.info("**請不要刪掉它**——先把整個 data 資料夾複製一份到別的碟，")
        ui.info("再用 DB Browser for SQLite 之類的工具試著開，或把它交給懂的人救。")
        ui.info("程式先關掉，避免在壞掉的檔案上繼續寫。")
        ui.pause()
        return False
    if state == "fresh":
        # 這台電腦上沒有編目、也沒有本機備份：第一次用，或者換了電腦／系統碟壞過。
        # 後者正是第二份備份存在的理由——外接碟上有的話要先問。
        return _offer_external_restore()
    if state not in ("lost", "corrupt", "empty"):
        return True

    if state == "corrupt":
        ui.title("編目檔壞了", "data\\catalog.db 在，但不是一個能用的資料庫"
                 "（可能被截斷或寫壞了）；data\\backups 裡有備份")
        ui.warn("還原的話，壞掉的那個檔案不會被刪，會移到備份資料夾永久保留。")
    elif state == "empty":
        ui.title("編目是空的", "data\\catalog.db 打得開，但一顆碟都沒有；"
                 "備份裡有東西")
        ui.warn("可能是被另一份空的編目蓋掉了（例如從別的地方複製了整個 data 資料夾）。")
        ui.info("程式裡沒有刪碟的功能，所以正常用不會變成這樣。")
        ui.info("如果你是故意重新開始的，選最後一項「保持空的」就好（備份都留著），以後不會再問。")
    else:
        ui.title("編目檔不見了", "data\\catalog.db " +
                 ("是 0 位元組" if st.get("exists") else "不存在") +
                 "，但 data\\backups 裡有備份")
        ui.warn("如果這是你第一次用這個程式，這不應該發生——那個資料夾裡有東西。")
        ui.info("常見原因：防毒把它隔離了、chkdsk 修復時截斷了、不小心刪了。")
        # 編目不見了但 -wal 還在：那裡面可能有最後幾分鐘的寫入。
        # 讓一份新的空編目接手的話，SQLite 會把它清掉——先移到備份資料夾。
        from .config import DB_PATH
        if any(os.path.exists(str(DB_PATH) + x) for x in ("-wal", "-shm")) \
                or st.get("exists"):
            try:
                moved = db.keep_aside("lost-leftover")
                if moved:
                    ui.info("原本留下來的檔案（" + "、".join(
                        os.path.basename(m) for m in moved) + "）已移到備份資料夾保存。")
            except OSError as e:
                ui.warn(f"留下來的 WAL 檔移不開（{e}），程式先關掉以免被清掉。")
                ui.pause()
                return False
    ui.info("")
    # 不管等一下選什麼，現有的備份先全部改成永久保留：
    # 從空的編目開始的話，之後的自動整理會拿「空的新備份」把它們擠走。
    pinned = 0
    for b in st["backups"]:
        if not b["keep"]:
            try:
                db.pin_backup(b["path"])
                pinned += 1
            except OSError:
                pass
    if pinned:
        ui.info(f"已先把現有的 {pinned} 份備份改成永久保留（之後都留在本機）。")
    rows = []
    for b in _all_backups():
        c = db.backup_counts(b["path"])
        if c is not None and c.get("disks") is not None:
            rows.append(b)
            if len(rows) >= 8:
                break
    labels = [_backup_label(b, db.backup_counts(b["path"])) for b in rows]
    if state == "corrupt":
        labels.append("先不還原，關掉程式（壞掉的檔案原封不動）")
    elif state == "empty":
        labels.append("保持空的（我是故意重新開始的；備份都留著）")
    else:
        labels.append("不還原，從空的編目開始（備份會留著，不會被清掉）")
    i = ui.ask_pick("要用哪一份還原？", labels, allow_back=False)
    if i < 0:
        # Ctrl+C／輸入被關掉：什麼都不做、直接關掉（不可以當成「從空的開始」）
        ui.info("好，先不處理，程式關掉。什麼都沒有動。")
        return False
    if i == len(labels) - 1:
        if state == "corrupt":
            ui.info("好，程式先關掉。壞掉的編目沒有被動。")
            return False
        if state == "empty":
            _mark_emptied_by_user()
            ui.ok("好，以後不會再問。")
            return True
        ui.warn("好，從空的編目開始。舊備份都還在 data\\backups，"
                "之後可以從「報表與匯出 → 還原編目」選一份還原。")
        return True
    ok, msg = db.restore_backup(rows[i]["path"])
    (ui.ok if ok else ui.error)(msg)
    if not ok:
        ui.info("還原失敗。為了不在錯的狀態下繼續，程式先關掉。")
        ui.pause()
        return False
    return True


def _mark_emptied_by_user() -> None:
    db.init_db()
    db.set_meta("emptied_by_user", db.now_iso())


def _header(ov: list[dict] | None = None, online: int | None = None) -> None:
    # ov／online 由首頁傳進來：同一次重繪只列舉一次磁碟區
    # （Windows 上列舉要跑 PowerShell，逾時 25 秒，不要一張畫面跑兩次）。
    if ov is None:
        ov = report.disk_overview()
    if online is None:
        online = len(list_volumes())
    files = sum(d["files"] for d in ov)
    pend = sum(d["pending"] for d in ov)
    sub = (f"已登記 {len(ov)} 顆 ｜ 目前在線 {online} 個磁碟區 ｜ "
           f"已編目 {files:,} 檔"
           + (f" ｜ 待探測 {pend:,}" if pend else ""))
    ui.title(f"{APP_NAME}  v{__version__}   [階段① 讀檔]", sub)
    steps = next_steps(ov)
    if steps:
        print()
        print("  接下來建議做（照順序；做完會自己消失）：")
        for line in steps:
            print(f"    → {line}")


def _menu_no(key: str) -> str:
    """提示裡的選單位置。這些項目都在首頁的「更多功能」裡面。"""
    return f"更多功能 → {[k for k, _l in MAIN_MENU].index(key) + 1})"


# 「環境檢查」裡要裝的東西。掃描之前就要裝好：規格說一顆碟只插一次，
# 沒裝的工具讀不到的東西，之後要重插那顆碟才補得回來。
_NEEDED_TOOLS = (("ffprobe", "ffprobe"), ("ffmpeg", "ffmpeg"), ("exiftool", "ExifTool"),
                 ("sevenzip", "7-Zip"), ("smartctl", "smartmontools"))


def missing_tools() -> list[str]:
    out = [label for key, label in _NEEDED_TOOLS if not tools.have(key)]
    if not tools.have_pillow():
        out.append("Pillow")
    if not tools.have_heif():
        out.append("pillow-heif")
    return out


def next_steps(ov: list[dict] | None = None, admin: bool | None = None,
               limit: int = 3) -> list[str]:
    """首頁上方的「接下來建議做」：照第一次使用的順序，只列還沒做完的，最多 limit 項。

    ★ v0.9.4 使用者實測：「照步驟執行…也沒給我接下來的步驟，接下來就不知道作什麼了」。
      第一次的順序本來只寫在 README 裡，程式裡看不到。現在程式自己看狀態告訴你。
    這裡只讀設定與編目，不碰任何一顆碟（首頁每次重畫都會跑）。出任何錯就不顯示，
    不可以因為提示擋住首頁。
    """
    try:
        if ov is None:
            ov = report.disk_overview()
        active = [d for d in ov if d.get("active")]
        steps: list[str] = []
        miss = missing_tools()
        if miss:
            steps.append(f"{_menu_no('env')} 環境檢查 —— 還缺 {len(miss)} 樣，掃描前要裝好："
                         + "、".join(miss))
        backup = load_settings().get("backup") or {}
        if not str(backup.get("second_copy_dir") or "").strip():
            steps.append(f"{_menu_no('settings')} 設定 → 編目備份的第二份 —— "
                         "接上一顆外接碟，按數字選它")
        if not active:
            # v0.9.6：登記、健康檢查、掃描都收進「選碟一鍵」，不再是三個選單
            steps.append("接上要整理的碟，在下面的清單打它的編號 —— "
                         "第一次會請你取個名字，然後直接開始掃")
        else:
            # 一鍵掃描前會自動讀健康；那個開關被關掉的人才需要手動檢查的提示
            auto_health = (load_settings().get("health") or {}).get(
                "auto_check_before_scan", True)
            unchecked = [d for d in active if not d.get("health")]
            if unchecked and not auto_health:
                if admin is None:
                    from . import winadmin
                    admin = winadmin.is_admin()
                steps.append(f"{_menu_no('health')} 硬碟健康檢查 —— 還有 {len(unchecked)} 顆沒檢查"
                             + ("" if admin else "（讀 SMART 要用「開始（系統管理員）」開程式）"))
            unscanned = [d for d in active if d.get("scan_state") != "done"]
            if unscanned:
                steps.append(f"還有 {len(unscanned)} 顆沒掃完 —— "
                             "把它接上，在下面的清單打它的編號就會接著掃")
        return steps[:limit]
    except Exception:
        return []


# ================================================================ 首頁：選碟一鍵
# 使用者實測（v0.9.5）：「步驟還是好多，請簡化成首頁選完硬碟一顆按鈕直接檢查是否有
# 讀取過，有就補測全部不重複檔，沒有就讓我取名直接開始，不要選一堆 Y 跟 N」。
#
# 首頁列出插著的碟，打編號就走：
#   認得的碟   → 重新走訪，再只補測「新的／有變動的／上次沒測完的」檔；
#               測過而且沒變的不重做（walk_disk 的 upsert 只在大小／時間／路徑變了才
#               把 probe_state 打回 pending，所以這就是 scan(完整掃描) 本來的行為）
#   沒見過的碟 → 只問名字（Enter = 建議名字），用安全的預設值登記，接著直接掃
# 池／碟片型式／備註、掃描模式、測速、重設探測狀態……都還在「更多功能」裡。
#
# ★ 這條路上不可以有 Y/N，也不可以有選池／選型式／選模式（smoke20 的 F 段用 AST 檢查
#   _home／_quick_* 裡沒有任何 ask_yes_no／ask_menu／ask_pick／ask_multi／ask_text）。
#   唯一的例外是「身分對不上的碟」（_quick_suspect → _resolve_one_suspect）：那一題擋的是
#   「兩顆碟的檔案混進同一個 disk_id」，只有使用者明確說「就是同一顆」才能放行。
def _plugged_in() -> tuple[list[dict], int]:
    """首頁要列出來的磁碟區，加上目前在線的磁碟區總數（給標題用）。純查詢，不寫資料庫。

    系統碟（電腦本身）不當成「新碟」列出來：打錯一個編號就會把整顆系統碟登記並開掃。
    真的要登記它，到「更多功能 → 硬碟管理」。
    """
    known, unknown, suspect = disks.match_online(write=False)
    entries: list[dict] = []
    for d, v in known:
        entries.append({"kind": "known" if d["active"] else "inactive",
                        "vol": v, "disk": d, "why": ""})
    for d, v, why in suspect:
        entries.append({"kind": "suspect", "vol": v, "disk": d, "why": why})
    for v in unknown:
        if disks.is_system_volume(v):
            continue
        entries.append({"kind": "new", "vol": v, "disk": None, "why": ""})
    entries.sort(key=lambda e: e["vol"].mount.upper())
    return entries, len(known) + len(unknown) + len(suspect)


def _ymd(iso) -> str:
    s = str(iso or "")
    try:
        return f"{int(s[5:7])}/{int(s[8:10])}" if len(s) >= 10 and s[4] == "-" else ""
    except ValueError:
        return ""


def _known_action(o: dict | None, d) -> str:
    """認得的碟，打編號會做什麼（一句話）。o = disk_overview() 裡這顆的那一列。"""
    state = d["scan_state"] or "never"
    files = int(o["files"]) if o else 0
    pend = int(o["pending"]) if o else 0
    if state == "done":
        when = _ymd(d["scan_completed_at"])
        head = f"掃過了（{when}，{files:,} 檔）" if when else f"掃過了（{files:,} 檔）"
        return head + "→ 補測新增與有變動的"
    if state == "never" and not files:
        return "還沒掃過 → 開始掃描"
    if state == "probing":
        return f"探測到一半（還剩 {pend:,} 檔）→ 接著補測"
    return f"{scanner.state_label(state)} → 接著掃"


def _plug_label(e: dict, ov_by_id: dict) -> str:
    v, d, kind = e["vol"], e["disk"], e["kind"]
    if kind == "new":
        name = (v.label or "").strip() or (v.model or "").strip() or "（沒有標籤）"
        what = "新碟（第一次見）→ 取名後直接掃"
    elif kind == "known":
        name = d["nickname"]
        what = _known_action(ov_by_id.get(d["disk_id"]), d)
    elif kind == "suspect":
        name = f"{d['nickname']}？"
        what = ("⚠ 同一個序號、不同磁碟區 → 打編號選：新碟或格式化過"
                if disks.same_serial_other_volume(d, v)
                else "⚠ 身分對不上，不會自動掃（打編號看原因）")
    else:  # inactive
        name = d["nickname"]
        what = "已停用（打編號看怎麼重新啟用）"
    return (f"{ui.pad(v.mount, 4)} {ui.pad(ui.clip(ui.printable(name), 20), 20)} "
            f"{ui.pad(v.filesystem or '?', 6)} "
            f"{ui.pad(ui.fmt_size(v.capacity_bytes), 9, '>')}  {what}")


def _home() -> None:
    """首頁：插著的碟 + 打編號就開始。0 離開；直接按 Enter = 重新偵測。"""
    while True:
        try:
            entries, online = _plugged_in()
            err = ""
        except Exception as e:
            entries, online, err = [], 0, f"{type(e).__name__}: {e}"
        ov = report.disk_overview()
        _header(ov, online)
        by_id = {o["disk_id"]: o for o in ov}
        ui.section("插著的硬碟 —— 打編號就開始（認得的補測沒測過的檔，新的取名後直接掃）")
        if err:
            ui.warn(f"讀不到目前插著的磁碟區（{err}）。")
        if not entries:
            ui.info("（沒有偵測到可以掃的碟。接上硬碟之後，直接按 Enter 重新偵測。）")
        for i, e in enumerate(entries, start=1):
            print(f"    {i}) {_plug_label(e, by_id)}")
        more = len(entries) + 1
        print()
        print(f"    {more}) 更多功能（報表、爭議區、設定、手動編輯硬碟…）")
        print("    0) 離開")
        ui.info("（接上或拔掉碟之後，直接按 Enter 重新偵測）")
        n = ui.ask_number("\n  請選擇編號： ", 0, more, empty=-1)
        if n is None or n == 0:      # Ctrl+C／輸入結束 = 離開，不可以當成重新偵測
            return
        if n == -1:
            continue
        if n == more:
            menu_more()
            continue
        _quick_go(entries[n - 1])


def _same_volume(a: Volume, b: Volume) -> bool:
    """首頁清單上的磁碟區，跟這一刻讀到的是不是同一顆。

    剩餘空間每秒都在變，不能比；容量與實體碟序號要比——克隆碟與 exFAT 撞號的碟
    卷序號一模一樣，只有這兩個會不一樣。
    **讀不到（空的）不算不一樣**：實體碟序號要跑 PowerShell 才拿得到，外接碟常常逾時；
    只有兩邊都讀到、而且不同，才當成換了碟（跟 disks.identity_conflict() 同一個語意）。
    """
    if a.mount != b.mount or a.serial != b.serial:
        return False
    if (a.filesystem or "") != (b.filesystem or ""):
        return False
    ca, cb = int(a.capacity_bytes or 0), int(b.capacity_bytes or 0)
    if ca and cb and ca != cb:
        return False
    sa = str(a.extra.get("disk_serial") or "").strip()
    sb = str(b.extra.get("disk_serial") or "").strip()
    return not (sa and sb and sa != sb)


def _still_there(e: dict) -> dict | None:
    """這一刻再比對一次：首頁列出的那一顆，是不是還插在同一個位置。

    清單可能是幾分鐘前畫的，同一個碟機代號這一刻可能已經換了一顆碟。
    掃描本身會再確認身分，但「新碟」登記的是這裡拿到的磁碟區資料、
    「身分對不上」的碟被確認之後改寫的也是這裡拿到的身分——
    不先確認，就會把別顆碟登記成使用者剛打的名字，或把別顆碟的身分寫進舊登記。
    回傳最新的 {"vol", "disk", "why"}；變了就回 None。列舉磁碟區失敗會丟例外（由呼叫端說明）。
    """
    known, unknown, suspect = disks.match_online()
    if e["kind"] == "known":
        for d, v in known:
            if d["disk_id"] == e["disk"]["disk_id"] and _same_volume(v, e["vol"]):
                return {"vol": v, "disk": d, "why": ""}
        return None
    if e["kind"] == "suspect":
        for d, v, why in suspect:
            if d["disk_id"] == e["disk"]["disk_id"] and _same_volume(v, e["vol"]):
                return {"vol": v, "disk": d, "why": why}
        return None
    for v in unknown:
        if _same_volume(v, e["vol"]) and not disks.is_system_volume(v):
            return {"vol": v, "disk": None, "why": ""}
    return None


def _quick_go(e: dict) -> None:
    kind = e["kind"]
    if kind == "inactive":
        d = e["disk"]
        ui.section(f"[{d['disk_id']}] {d['nickname']}   {e['vol'].mount}")
        ui.warn("這顆碟被你停用了，所以首頁不掃它。")
        ui.info("要用它：更多功能 → 1) 硬碟管理 → 停用或重新啟用硬碟。")
        ui.pause()
        return
    try:
        cur = _still_there(e)
    except Exception as ex:
        ui.error(f"讀不到目前插著的磁碟區（{type(ex).__name__}: {ex}）。這次不掃。")
        return
    if cur is None:
        ui.warn("插著的碟剛才變了（拔掉了，或換了一顆）。請看一下新的清單再選。")
        return
    if kind == "suspect":
        _quick_suspect(cur)
    elif kind == "new":
        d = _quick_register(cur["vol"])
        if d is None:
            return
        _quick_scan(d, cur["vol"])
    else:
        _quick_scan(cur["disk"], cur["vol"])


def _quick_suspect(e: dict) -> None:
    d, v = e["disk"], e["vol"]
    ui.section(f"{v.mount} 跟「{d['nickname']}」的紀錄對不上")
    ui.warn("為了不讓兩顆碟的檔案混進同一份編目，這顆不會自動掃描。")
    choice = _resolve_one_suspect(d, v, e["why"])
    if choice == "new":
        # 選的時間可能很久：登記之前再確認一次插著的還是剛才那一顆
        try:
            cur = _still_there({"kind": "suspect", "disk": d, "vol": v})
        except Exception as ex:
            ui.error(f"讀不到目前插著的磁碟區（{type(ex).__name__}: {ex}）。這次不掃。")
            return
        if cur is None:
            ui.warn("插著的碟剛才變了（拔掉了，或換了一顆）。請看一下新的清單再選。")
            return
        new = _quick_register(cur["vol"])
        if new is not None:
            _quick_scan(new, cur["vol"])
        return
    if choice:
        ui.info("回到首頁，再打一次它的編號就會開始掃。")
    ui.pause()


def _quick_register(v: Volume):
    """新碟：只問名字，其他用安全的預設值。回傳登記好的列；取消就回 None（什麼都沒做）。"""
    ui.section(f"新碟：{v.describe()}")
    ui.info("第一次見到這顆碟。取個你認得的名字，就會直接開始掃（建議跟外殼上的標籤一樣）。")
    default = disks.suggested_nickname(v)
    while True:
        nickname = ui.ask_name("這顆碟叫什麼名字", default=default)
        if nickname is None:
            ui.info("已取消：沒有登記，也沒有掃描。")
            return None
        if disks.get_by_nickname(nickname) is None:
            break
        ui.error("這個名字已經用過了。")
        default = disks.suggested_nickname(v)
    pool = disks.quick_pool(v)
    try:
        did = disks.register(v, nickname, pool=pool,
                             is_portable=disks.guess_portable(v),
                             media_type="unknown", notes="")
    except Exception as ex:
        ui.error(f"登記沒成功：{type(ex).__name__}: {ex}")
        ui.pause()
        return None
    d = disks.get_disk(did)
    ui.ok(f"已登記 [{did}] {nickname}（{v.filesystem or '未知FS'}，"
          f"{ui.fmt_size(v.capacity_bytes)}，歸「{disks.POOLS[pool]}」）")
    ui.info("池、碟片型式、備註要改：更多功能 → 1) 硬碟管理 → 編輯硬碟資料。")
    if not (d["volume_guid"] or "") and not (d["disk_serial"] or ""):
        ui.warn("這次讀不到磁碟區 GUID，也讀不到實體碟序號。")
        ui.info("這顆碟之後只能靠卷序號認，而卷序號擋不住克隆碟；下次插上讀得到會自動補上。")
    return d


def _scan_has_news(res: dict) -> bool:
    """這趟結果裡有沒有使用者該看一眼的事（有的話掃完停一下，沒有就直接回首頁）。"""
    w, p = res.get("walk") or {}, res.get("probe") or {}
    return bool(w.get("bad_rows") or w.get("dir_errors") or w.get("gone")
                or p.get("partial") or p.get("silent_changes") or p.get("failed"))


def _quick_scan(d, v: Volume) -> None:
    """一鍵：讀健康 → 重新走訪 → 補測沒測過的檔 → 存快照。全程不問 Y/N。"""
    did = d["disk_id"]
    st = disks.disk_stats(did)
    ui.section(f"掃描 [{did}] {d['nickname']}   {v.mount}")
    if st["files"]:
        when = _ymd(d["scan_completed_at"])
        ui.info(f"上次已經編目 {st['files']:,} 檔" + (f"（{when} 掃完）" if when else "")
                + f"。這次重新走訪一遍，只補測新增、有變動、上次沒測完的檔；"
                  "測過而且沒變的不重做。")
        if (d["scan_state"] or "never") != "done":
            ui.info(f"上次的狀態：{scanner.state_label(d['scan_state'])}，這次會接著跑。")
    else:
        ui.info("第一次掃這顆碟：先走訪全部目錄，再逐檔探測（雜湊、metadata、縮圖）。")

    try:
        _auto_health_check(d, v, ask_on_danger=False)
    except KeyboardInterrupt:
        ui.info("")
        ui.warn("已跳過健康檢查，繼續掃描。")

    missing = [k for k in ("ffprobe", "exiftool", "sevenzip") if not tools.have(k)]
    if missing:
        ui.warn("這些工具沒找到，對應的 metadata 這次會缺：" + "、".join(missing))
        ui.info("（可以先掃；裝好之後再選這顆碟一次，缺的會自動補測。）")

    ui.info("")
    ui.info("掃描期間隨時可以按 Ctrl+C 中斷，進度會保存，下次選同一顆就接著跑。")
    ui.info("請不要在掃描中拔碟。")

    t0 = time.time()
    try:
        res = scanner.scan(did, v.mount, do_walk=True, do_probe=True,
                           retry_partial=True)
    except Exception as ex:
        ui.error(f"掃描出錯：{ex}")
        ui.pause()
        return
    _print_scan_result(res, time.time() - t0)

    d2 = disks.get_disk(did)
    if d2 and policy.disk_is_scan_trusted(d2)[0]:
        ui.ok("這顆碟掃完了。")
        try:
            ui.ok(f"快照：{report.export_disk_snapshot(did)}")
        except Exception as ex:
            ui.warn(f"快照沒存成（編目不受影響）：{ex}")
        if _offer_eject(v, res):
            return
        if (v.filesystem or "").upper() in ("EXFAT", "FAT32", "FAT"):
            ui.info("要拔碟的話，請用 Windows 的「安全移除硬體」。")
        else:
            ui.info("碟可以拔了。")
        if _scan_has_news(res):
            ui.pause()
    else:
        ui.warn("還沒掃完。下次在首頁選同一顆會接著跑。")
        if not _offer_eject(v, res):
            ui.pause()


def _offer_eject(v: Volume, res: dict) -> bool:
    """掃描結束後問要不要安全退出。回傳 True = 已經退出（或試過），畫面也停過了。

    只有確定是外接的碟才問（eject.plan）。碟出事（拔掉、換碟、認不出）之後不碰掛載點，
    所以連查都不查。Enter 與 Ctrl+C 都是「否」。
    """
    if any((res.get(k) or {}).get("status") in scanner.DISK_FAULT_STATES
           for k in ("walk", "probe")):
        return False
    target = eject.plan(v.mount)
    if target is None:
        return False
    others = [x for x in target.letters if x.upper() != v.mount[:2].upper()]
    if others:
        ui.info(f"同一個裝置上還有 {'、'.join(others)}，會一起退出。")
    if not ui.ask_yes_no(f"要安全退出這顆碟（{v.mount}）嗎？", default=False):
        return False
    # 回答之前可能放了很久：同一個代號這一刻還是不是剛掃的那一顆
    ui.info("退出中…")
    if not any(_same_volume(now, v) for now in list_volumes()):
        ui.warn("插著的碟剛才變了（拔掉了，或換了一顆），沒有做任何動作。")
    else:
        done, why = eject.eject(target)
        if done:
            ui.ok("已安全退出，現在可以拔了。")
        else:
            ui.warn(f"沒有退出：{why}。")
            ui.info("先別拔。關掉開著這顆碟的視窗或程式，再用右下角的「安全移除硬體」。")
    ui.pause()
    return True


# ================================================================ 硬碟管理
def menu_disks() -> None:
    while True:
        _show_disk_table()
        c = ui.ask_menu("硬碟管理", [
            ("detect", "偵測目前在線的碟並登記"),
            ("manual", "手動新增一顆碟（現在沒插也可以先登記）"),
            ("edit", "編輯硬碟資料（暱稱／池／碟型／備註）"),
            ("rebind", "重新綁定（格式化後序號變了，接回原登記）"),
            ("remove", "停用或重新啟用硬碟（沒有刪除）"),
            ("refresh", "重新讀取容量與剩餘空間"),
        ])
        if c == "0":
            return
        {"detect": _detect_and_register, "manual": _manual_add,
         "edit": _edit_disk, "rebind": _rebind, "remove": _remove_disk,
         "refresh": _refresh_capacity}[c]()


def _show_disk_table() -> None:
    ov = report.disk_overview()
    if not ov:
        ui.section("已登記硬碟")
        ui.info("（還沒登記任何硬碟。選「偵測目前在線的碟並登記」開始。）")
        return
    ui.section("已登記硬碟")
    rows = []
    # 「在線」一律走 match_online()，不要自己用卷序號配表。
    # 掃描路徑 v0.6 已經改了，這裡沒改的話兩邊會給出不同答案：
    # 清單顯示●在線、掃描選單顯示⚠身分不符，使用者無從判斷該信哪個。
    online_ids, bad_ids = _online_maps()
    for d in ov:
        did = d["disk_id"]
        mark = ("●在線" if did in online_ids
                else ("⚠身分不符" if did in bad_ids else ""))
        rows.append([
            did, d["nickname"], mark,
            d["filesystem"], d["pool"],
            ui.fmt_size(d["capacity"]), ui.fmt_size(d["free"]),
            f'{d["files"]:,}',
            scanner.state_label(d["scan_state"]),
            f'{d["pending"]:,}' if d["pending"] else "",
            f'{d.get("partial", 0):,}' if d.get("partial") else "",
            f'{d["missing"]:,}' if d.get("missing") else "",
            _VERDICT_MARK.get(d["health"], d["health"] or "未檢查"),
            "" if d["active"] else "停用",
        ])
    ui.table(["#", "暱稱", "狀態", "FS", "池", "容量", "剩餘", "已編目",
              "掃描", "待探測", "metadata缺", "已消失", "健康", ""], rows)
    _online_warn()
    if bad_ids:
        ui.warn("有碟顯示「⚠身分不符」：卷序號對上了，但 GUID 或實體碟序號不同。")
        ui.info("可能是克隆碟，也可能是原碟被格式化過——後者請用「重新綁定」。")


_ONLINE_CACHE: dict = {"at": 0.0, "val": None, "err": ""}
# 磁碟區列舉在 Windows 上會跑 PowerShell（逾時 25 秒）。一次「進選單 →
# 看清單 → 選碟」會問三次，等於三個行程。插拔硬碟的頻率是「分鐘」級，
# 這裡的答案撐幾秒完全夠用。
_ONLINE_TTL = 4.0


def _online_maps(force: bool = False) -> tuple[set, dict]:
    """回傳 ({在線且身分無誤的 disk_id}, {身分不符的 disk_id: 原因})。

    純查詢（不寫資料庫），而且有幾秒的快取。讀取失敗時把錯誤記在
    `_ONLINE_CACHE["err"]`，由畫面去顯示——**不要靜靜地把每顆碟畫成離線**，
    那會讓「讀不到」跟「真的沒插」長得一樣。
    """
    now = time.time()
    if (not force and _ONLINE_CACHE["val"] is not None
            and now - _ONLINE_CACHE["at"] < _ONLINE_TTL):
        return _ONLINE_CACHE["val"]
    try:
        known, _unknown, suspect = disks.match_online(write=False)
        val = ({d["disk_id"] for d, _v in known},
               {d["disk_id"]: why for d, _v, why in suspect})
        _ONLINE_CACHE["err"] = ""
    except Exception as e:
        val = (set(), {})
        _ONLINE_CACHE["err"] = f"{type(e).__name__}: {e}"
    _ONLINE_CACHE.update(at=now, val=val)
    return val


def _online_warn() -> None:
    """列舉失敗時提醒一次，免得「讀不到」被誤讀成「沒插」。"""
    if _ONLINE_CACHE["err"]:
        ui.warn(f"讀不到目前在線的磁碟區（{_ONLINE_CACHE['err']}）——"
                "下面的「在線」欄位不可信。")


def _detect_and_register() -> None:
    known, unknown, suspect = disks.match_online()
    ui.section("目前在線的磁碟區")
    if known:
        ui.info("已登記：")
        for d, v in known:
            ui.info(f"  [{d['disk_id']}] {d['nickname']}  ←  {v.describe()}")
    if suspect:
        ui.warn("以下磁碟區的卷序號對得上，但資料不符，先不自動採用：")
        for d, v, why in suspect:
            ui.info(f"  [{d['disk_id']}] {d['nickname']}  ←  {v.describe()}")
            ui.info(f"      {why}")
        ui.info("")
        ui.info("常見原因：這是用磁碟複製工具做的克隆碟（序號會跟來源一樣），")
        ui.info("或兩顆 exFAT 碟在很接近的時間被格式化而撞號。")
        ui.info("請用「重新綁定」明確指定它是哪一顆，或當成新碟登記。")
        _resolve_suspects(suspect)
    if not unknown:
        ui.ok("沒有未登記的磁碟區。")
        ui.pause()
        return

    labels = [v.describe() + ("   ※這是系統碟" if disks.is_system_volume(v) else "")
              for v in unknown]
    picks = ui.ask_multi("要登記哪些？（未登記的磁碟區）", labels)
    for i in picks:
        v = unknown[i]
        if disks.is_system_volume(v):
            ui.warn("這是系統碟（電腦本身）。規格裡它是 45GB 週轉區，"
                    "通常不當資料碟登記。")
            if not ui.ask_yes_no("還是要登記它嗎？", default=False):
                continue
        _register_one(v)
    ui.pause()


def _register_one(v: Volume) -> None:
    ui.section(f"登記：{v.describe()}")
    nickname = ui.ask_text("這顆碟叫什麼名字（建議跟實體標籤一致）",
                           default=disks.suggested_nickname(v))
    while disks.get_by_nickname(nickname) is not None:
        ui.error("這個名字已經用過了。")
        nickname = ui.ask_text("換一個名字", default="")

    pool_keys = list(disks.POOLS.keys())
    guess = disks.guess_pool(v)
    ui.info(f"（依檔案系統 {v.filesystem} 建議：{disks.POOLS[guess]}）")
    idx = ui.ask_pick("這顆碟歸哪一池？", [disks.POOLS[k] for k in pool_keys],
                      allow_back=False)
    pool = pool_keys[idx if idx >= 0 else pool_keys.index(guess)]

    # 媒體池的定義是「不備份」，所以①會把整碟的檔案標成「可再取得」，
    # 而且重掃**不會**覆寫既有判定（那是為了保護②判過的結果）。
    # 也就是說如果這顆碟裡其實有私人照片，它們會被當成「弄丟也沒關係」，
    # 第③段就可能把它們排到健康判定危險的碟上。這一步要問清楚。
    pool = _confirm_media_pool(pool)

    portable_guess = disks.guess_portable(v)
    portable = ui.ask_yes_no(
        "是隨身碟（USB 外接、磨損敏感、要湊少數場次一次做完）嗎？",
        default=portable_guess, cancel=portable_guess)

    mt_idx = ui.ask_pick("碟片型式？（不確定就選 unknown）",
                         disks.MEDIA_TYPES, allow_back=False)
    media_type = disks.MEDIA_TYPES[mt_idx if mt_idx >= 0 else 0]
    if media_type == "SMR":
        ui.warn("SMR 碟：規格 §8 要求鏡像排最後、一次性循序寫入，時間按最差速度估。")

    notes = ui.ask_text("備註（可留空，直接 Enter）", default="", allow_empty=True)

    did = disks.register(v, nickname, pool=pool, is_portable=portable,
                         media_type=media_type, notes=notes)
    ui.ok(f"已登記 [{did}] {nickname}（{v.filesystem}，{ui.fmt_size(v.capacity_bytes)}）")
    # 重新綁定時兩個都讀不到會提醒，登記時也要（以前登記這裡不講）
    d_new = disks.get_disk(did)
    if d_new is not None and not (d_new["volume_guid"] or "") \
            and not (d_new["disk_serial"] or ""):
        ui.warn("這次讀不到磁碟區 GUID，也讀不到實體碟序號。")
        ui.info("這顆碟之後只能靠卷序號認，而卷序號擋不住克隆碟。")
        ui.info("下次插上時如果讀到了會自動補上。")


def _confirm_media_pool(pool: str) -> str:
    """歸媒體池之前問清楚。回傳最後採用的池。

    媒體池的定義是「不備份」，所以①會把整碟的檔案標成「可再取得」，
    而且重掃**不會**覆寫既有判定（那是為了保護②判過的結果）。
    也就是說如果這顆碟裡其實有私人照片，它們會被當成「弄丟也沒關係」，
    第③段就可能把它們排到健康判定危險的碟上。

    這個函式登記時與**事後改池時**都要走——舊版只在登記時問，
    從「編輯硬碟資料」改成媒體池完全不會被問，繞過整道防線。
    """
    if pool != "media":
        return pool
    ui.warn("媒體池的定義是「不備份」，所以這顆碟上的檔案會被標成「可再取得」。")
    ui.info("意思是：弄丟了你有辦法再拿到（電影、電視劇、能再下載的東西）。")
    ui.info("第③段會允許把它們放到健康判定「危險」的碟上，")
    ui.info("第④段搬家時也不會替它們另外多留一份。")
    if ui.ask_yes_no(
            "這顆碟裡確實沒有「弄丟就再也拿不到」的東西（自己拍的照片、"
            "影片、掃描的文件）嗎？", default=False):
        return pool
    ui.info("那就先不要歸媒體池。改歸「未指定」，")
    ui.info("等第②段逐檔判定完再決定——未判定的一律當成不可再生，是安全的。")
    ui.ok("已改成「未指定」。")
    return "unassigned"


def _manual_add() -> None:
    ui.section("手動新增硬碟")
    ui.info("用於現在沒插、但要納入規劃的碟。之後插上時用「重新綁定」接起來。")
    nickname = ui.ask_text("暱稱")
    if disks.get_by_nickname(nickname) is not None:
        ui.error("名字重複。")
        ui.pause()
        return
    gb = ui.ask_int("容量幾 GB？照硬碟盒子上印的數字填（不知道填 0）",
                    default=0, lo=0)
    fs_idx = ui.ask_pick("目前的檔案系統？", ["未知", "NTFS", "exFAT", "FAT32"],
                         allow_back=False)
    fs = ["", "NTFS", "exFAT", "FAT32"][max(0, fs_idx)]
    pool_keys = list(disks.POOLS.keys())
    p_idx = ui.ask_pick("歸哪一池？", [disks.POOLS[k] for k in pool_keys],
                        allow_back=False)
    pool = _confirm_media_pool(pool_keys[max(0, p_idx)])
    notes = ui.ask_text("備註", default="", allow_empty=True)
    # 盒子上印的 GB 是廠商的十進位 GB（1000³），不是 GiB（1024³）。
    # 用 1024³ 換算的話，使用者填 500 會存成 536,870,912,000 bytes，
    # 但那顆碟實際插上來 Windows 只報 500,107,862,016 bytes——差 6.8%，
    # 直接踩爆 serial_conflict() 的 1% 容差，這顆碟會被判成「容量不符」
    # 而進不了比對，等於剛登記完就掃不了。
    did = disks.register_manual(nickname, int(gb) * (1000 ** 3), fs, pool, notes)
    ui.ok(f"已新增 [{did}] {nickname}")
    if gb:
        # 清單那邊跟 Windows 一樣用 1024 進位顯示，所以填 500 會看到 465.8GB。
        # 不先講的話會以為剛才填的數字沒吃進去。
        ui.info(f"清單上會顯示 {ui.fmt_size(int(gb) * (1000 ** 3))}"
                f"——跟檔案總管一樣是用 1024 進位算的，數字對得上就沒問題。")
    ui.pause()


def _pick_disk(prompt: str = "選一顆碟", active_only: bool = True):
    rows = disks.list_disks(active_only=active_only)
    if not rows:
        ui.warn("還沒有登記任何硬碟。")
        ui.pause()
        return None
    # 同 _show_disk_table：在線判定一律走 match_online()，
    # 不要自己用卷序號配表（那會跟掃描選單給出不同答案）。
    online_ids, bad_ids = _online_maps()
    _online_warn()
    labels = []
    for d in rows:
        did = d["disk_id"]
        mark = ("●在線" if did in online_ids
                else ("⚠身分不符" if did in bad_ids else "○離線"))
        labels.append(f"[{did}] {ui.pad(d['nickname'], 20)} {mark}  "
                      f"{ui.pad(d['filesystem'] or '?', 6)} "
                      f"{ui.pad(ui.fmt_size(d['capacity_bytes']), 9, '>')}  "
                      f"{scanner.state_label(d['scan_state'])}")
    i = ui.ask_pick(prompt, labels)
    return rows[i] if i >= 0 else None


def _edit_disk() -> None:
    d = _pick_disk("要編輯哪一顆？", active_only=False)
    if d is None:
        return
    while True:
        ui.section(f"編輯 [{d['disk_id']}] {d['nickname']}")
        ui.table(["欄位", "目前值"], [
            ["暱稱", d["nickname"]],
            ["池", disks.POOLS.get(d["pool"], d["pool"])],
            ["碟片型式", d["media_type"]],
            ["隨身碟", "是" if d["is_portable"] else "否"],
            ["檔案系統", d["filesystem"] or "未知"],
            ["容量", ui.fmt_size(d["capacity_bytes"])],
            ["備註", d["notes"] or ""],
        ])
        c = ui.ask_menu("要改什麼？", [
            ("nickname", "暱稱"), ("pool", "池"), ("media", "碟片型式"),
            ("portable", "是否隨身碟"), ("notes", "備註"),
        ])
        if c == "0":
            return
        if c == "nickname":
            n = ui.ask_text("新暱稱", default=d["nickname"])
            if n != d["nickname"] and disks.get_by_nickname(n) is not None:
                ui.error("名字重複。")
            else:
                disks.update_disk(d["disk_id"], nickname=n)
        elif c == "pool":
            keys = list(disks.POOLS.keys())
            i = ui.ask_pick("歸哪一池？", [disks.POOLS[k] for k in keys])
            if i >= 0:
                newpool = _confirm_media_pool(keys[i])
                # 改成媒體池之後，**既有的編目不會自動變成可再取得**
                # （走訪只填 NULL 的列），所以要講清楚要重掃才會生效；
                # 反過來從媒體池改走，已經標成可再取得的列也不會自動收回。
                st = disks.disk_stats(d["disk_id"])
                old_pool = d["pool"]
                if st["files"] and newpool != old_pool:
                    rep = db.scalar(
                        "SELECT COUNT(*) FROM file WHERE disk_id=? AND"
                        " replaceable=1", (d["disk_id"],), 0)
                    if newpool == "media":
                        ui.info(f"這顆碟已經有 {st['files']:,} 筆編目。改成媒體池"
                                "之後，**既有的列不會自動變成「可再取得」**")
                        ui.info("（走訪只填未判定的列）。要讓它生效請重新走訪一次。")
                    elif old_pool == "media" and rep:
                        ui.warn(f"這顆碟有 {rep:,} 筆已經被標成「可再取得」，"
                                "改池**不會**自動收回。")
                        if ui.ask_yes_no(
                                "要把它們改回「未判定」（＝當成不可再生，安全的那邊）嗎？",
                                default=True, cancel=True):
                            db.execute(
                                "UPDATE file SET replaceable=NULL,"
                                " replaceable_why=NULL, replaceable_at=NULL"
                                " WHERE disk_id=? AND replaceable=1",
                                (d["disk_id"],))
                            ui.ok(f"已把 {rep:,} 筆改回未判定。")
                disks.update_disk(d["disk_id"], pool=newpool)
                d = disks.get_disk(d["disk_id"])
        elif c == "media":
            i = ui.ask_pick("碟片型式？", disks.MEDIA_TYPES)
            if i >= 0:
                disks.update_disk(d["disk_id"], media_type=disks.MEDIA_TYPES[i])
        elif c == "portable":
            v = ui.ask_yes_no("是隨身碟嗎？", default=bool(d["is_portable"]),
                              cancel=bool(d["is_portable"]))
            disks.update_disk(d["disk_id"], is_portable=1 if v else 0)
        elif c == "notes":
            n = ui.ask_text("備註", default=d["notes"] or "", allow_empty=True)
            disks.update_disk(d["disk_id"], notes=n)
        d = disks.get_disk(d["disk_id"])
        ui.ok("已更新。")


def _resolve_suspects(suspect) -> None:
    """讓使用者決定序號撞號的碟要怎麼處理。"""
    labels = [f"[{d['disk_id']}] {d['nickname']}  ←  {v.mount}  {why}"
              for d, v, why in suspect]
    picks = ui.ask_multi("要處理哪些？（處理 = 確認它就是這顆碟，更新登記資料）",
                         labels)
    for i in picks:
        d, v, why = suspect[i]
        if _resolve_one_suspect(d, v, why) == "new":
            _register_one(v)


def _resolve_one_suspect(d, v: Volume, why: str):
    """問一次：這顆身分對不上的碟，是不是登記的那一顆？

    回傳 True = 確認是同一顆（登記已更新）；"new" = 使用者說是另一顆碟（由呼叫端登記）；
    False = 保持原狀。

    這是唯一允許改寫登記身分的地方之一，而且一定要使用者明確說 Y——
    擋的是「兩顆碟的檔案混進同一個 disk_id」，事後無從分辨。
    """
    ui.section(f"[{d['disk_id']}] {d['nickname']}")
    ui.info(why)
    if disks.same_serial_other_volume(d, v):
        ui.info(f"它回報的實體序號跟「{d['nickname']}」一樣，但卷序號與磁碟區 GUID 都不同。")
        ui.info("USB 外接盒／底座常常回報盒子自己的序號（換哪顆碟都一樣）；格式化過也會這樣。")
        ui.info("（其實是別顆登記過的碟的話，選 0，再到 更多功能 → 1) 硬碟管理 → 重新綁定。）")
        c = ui.ask_menu("這是哪一種？", [
            ("new", "另一顆碟（盒子裡換了碟）→ 登記成新碟"),
            ("same", f"就是「{d['nickname']}」，只是格式化過 → 更新它的登記"),
        ], back_label="先不要")
        if c == "new":
            return "new"
        same = c == "same"
    else:
        same = ui.ask_yes_no("確認這就是同一顆碟，用現在讀到的資料更新登記？",
                             default=False)
    if same:
        # 要用 rebind() 不是 touch_seen()。touch_seen 只更新容量／標籤，
        # 不動 volume_guid——所以「確認過」的碟下一次還是會被
        # identity_conflict() 擋成「身分不符」，使用者會覺得按了沒用。
        if disks.rebind(d["disk_id"], v):
            ui.ok("已更新（含磁碟區 GUID 與實體碟序號）。")
        else:
            ui.warn("已更新，但這次讀不到磁碟區 GUID 也讀不到實體碟序號。")
            ui.info("這顆碟之後只能靠卷序號認，而卷序號擋不住克隆碟。")
            ui.info("下次插上時如果讀到了會自動補回來。")
        st = disks.disk_stats(d["disk_id"])
        if st["files"]:
            ui.warn(f"這顆碟還有 {st['files']:,} 筆舊編目。")
            ui.info("如果它被格式化過，舊編目已經不對應實體內容，")
            ui.info("建議到「重新綁定」那裡封存（整份搬走、不刪，登記會保留）。")
        return True
    ui.info("保持原狀。這顆碟不會被當成已登記，掃描選單裡會顯示離線。")
    return False


def _rebind() -> None:
    _known, unknown, _suspect = disks.match_online()
    if not unknown:
        ui.info("目前在線的磁碟區都已經有登記了，不需要重新綁定。")
        ui.pause()
        return
    i = ui.ask_pick("哪一個磁碟區要接回既有登記？",
                    [v.describe() for v in unknown])
    if i < 0:
        return
    v = unknown[i]
    cands = disks.rebind_candidates(v)
    if not cands:
        ui.warn("找不到容量相近又離線的登記碟。可能要用「偵測並登記」當新碟。")
        ui.pause()
        return
    labels = [f"[{d['disk_id']}] {d['nickname']}  "
              f"{ui.fmt_size(d['capacity_bytes'])}  舊FS={d['filesystem'] or '?'}  "
              f"已編目 {disks.disk_stats(d['disk_id'])['files']:,} 檔"
              for d in cands]
    j = ui.ask_pick("要接回哪一顆的登記資料？", labels)
    if j < 0:
        return
    d = cands[j]
    ui.warn(f"這會把 [{d['disk_id']}] {d['nickname']} 的卷序號改成 {v.serial}。")
    if d["filesystem"] and v.filesystem and d["filesystem"] != v.filesystem:
        ui.warn(f"檔案系統從 {d['filesystem']} 變成 {v.filesystem}"
                "（表示這顆碟被重新格式化過，舊編目已經不對應實體內容）。")
    # ★ 實體碟序號對不上 = 很可能是**另一顆**實體硬碟。
    #
    # 格式化會改卷序號與 GUID，但**不會**改實體碟序號。候選清單只比容量，
    # 兩顆同容量的碟（買一對同款很常見）一定都會列出來——選錯的話，
    # 下一次掃描會把另一顆碟的檔案寫進這一筆登記，原本那顆的整份編目
    # 被標成消失。唯一合理的例外是把碟換了外接盒（有些盒子回報的是自己的序號）。
    old_ds = str(d["disk_serial"] or "").strip()
    new_ds = str(v.extra.get("disk_serial") or "").strip()
    if old_ds and new_ds and old_ds != new_ds:
        ui.warn(f"實體碟序號不一樣：登記的是 {old_ds}，這顆是 {new_ds}。")
        ui.warn("格式化不會改實體碟序號——這很可能是**另一顆碟**。")
        ui.info("只有一種情況是正常的：你把這顆碟換到另一個外接盒裡。")
        if not ui.ask_yes_no("你確定是同一顆碟、只是換了外接盒嗎？", default=False):
            ui.info("好，不綁定。如果它是另一顆碟，請用「偵測並登記」當新碟登記。")
            ui.pause()
            return
    if not ui.ask_yes_no("確定？", default=False):
        return
    if disks.rebind(d["disk_id"], v):
        ui.ok("已重新綁定（含磁碟區 GUID 與實體碟序號）。")
    else:
        ui.warn("已重新綁定，但這次讀不到磁碟區 GUID 也讀不到實體碟序號。")
        ui.info("這顆碟之後只能靠卷序號認，擋不住克隆碟。下次插上時會自動補回來。")
    st = disks.disk_stats(d["disk_id"])
    if st["files"]:
        ui.info(f"這顆碟還掛著 {st['files']:,} 筆舊的檔案清單。")
        ui.info("格式化過的話，那份清單已經不對應碟上的內容了。")
        ui.info("封存 = 把舊清單整份搬到一筆「封存」的登記底下，一筆都不刪；")
        ui.info("那些檔案會標成「已消失」，爭議區會列出「別處也找不到」的。")
    if st["files"] and ui.ask_yes_no(
            f"要把舊的檔案清單（{st['files']:,} 筆）封存起來嗎？"
            "（格式化過的話建議封存；登記本身與新序號都保留）", default=False):
        try:
            new_id, n = disks.archive_catalog(d["disk_id"])
        except disks.BackupFailed as e:
            ui.error(str(e))
            ui.info("舊清單沒有動。先解決備份的問題（通常是空間不夠）再封存。")
            ui.pause()
            return
        ui.ok(f"已把 {n:,} 筆舊清單封存到 [{new_id}]（已停用的登記），"
              "這顆碟的狀態回到「未掃描」。")
        scanner.refresh_disputes()
    ui.pause()


def _remove_disk() -> None:
    """停用／重新啟用。**沒有刪除。**

    使用者的原則：所有動作都是移動和複製，沒有刪除鍵。
    以前這裡有「完全刪除（連編目資料一起清掉，不可復原）」——
    那是整套系統唯一一個會把紀錄永久清掉的按鈕，已經拿掉。
    停用的碟整份編目都留著，只是不列入規劃；隨時可以重新啟用。
    """
    d = _pick_disk("要停用／重新啟用哪一顆？", active_only=False)
    if d is None:
        return
    st = disks.disk_stats(d["disk_id"])
    ui.info(f"[{d['disk_id']}] {d['nickname']}：已編目 {st['files']:,} 個檔案。")
    opts = []
    if d["active"]:
        opts.append(("deact", "停用（編目整份保留，只是不再列入規劃；隨時可以重新啟用）"))
    else:
        opts.append(("react", "重新啟用"))
    c = ui.ask_menu("要做什麼？", opts)
    if c == "deact":
        disks.deactivate(d["disk_id"])
        ui.ok("已停用。編目一筆都沒有動。")
    elif c == "react":
        disks.reactivate(d["disk_id"])
        ui.ok("已重新啟用。")
    else:
        return
    ui.pause()


def _refresh_capacity() -> None:
    known, _unknown, _suspect = disks.match_online()
    for d, v in known:
        disks.touch_seen(d["disk_id"], v)
    ui.ok(f"已更新 {len(known)} 顆在線碟的容量資訊。")
    ui.pause()


# ================================================================ 掃描
def menu_scan() -> None:
    while True:
        rows = disks.list_disks()
        if not rows:
            ui.warn("還沒登記任何硬碟，請先到「硬碟管理」登記。")
            ui.pause()
            return

        # ★ 這裡一定要走 match_online()，不可以自己用 volume_serial 配。
        #   舊版是 {v.serial: v} 直接查表，等於整條掃描路徑繞過了
        #   GUID／實體碟序號比對與容量標籤衝突檢查——克隆碟或 exFAT 撞號
        #   會被當成「就是這顆」直接開掃，檔案寫進錯的 disk_id。
        known, _unknown, suspect = disks.match_online()
        by_id = {d["disk_id"]: v for d, v in known}
        bad = {d["disk_id"]: why for d, _v, why in suspect}

        labels, targets = [], []
        for d in rows:
            v = by_id.get(d["disk_id"])
            st = disks.disk_stats(d["disk_id"])
            state = (f"待探測 {st['pending']:,}" if d["scan_state"] == "probing"
                     else scanner.state_label(d["scan_state"]))
            mark = "●" if v else ("⚠身分不符" if d["disk_id"] in bad else "○離線")
            labels.append(f"{mark} [{d['disk_id']}] {ui.pad(d['nickname'], 20)} "
                          f"{ui.pad(d['filesystem'] or '?', 6)} {state}")
            targets.append((d, v))

        i = ui.ask_pick("要掃哪一顆碟？（● = 現在插著）", labels)
        if i < 0:
            return
        d, v = targets[i]
        if v is None:
            why = bad.get(d["disk_id"])
            if why:
                ui.error(f"{d['nickname']} 的身分對不上，不能掃：{why}")
                ui.info("要嘛這是另一顆碟（請用「偵測並登記」當新碟登記），"
                        "要嘛原碟被格式化過（請用「重新綁定」）。")
            else:
                ui.error(f"{d['nickname']} 現在沒插上。請接上後回到這個選單。")
            ui.pause()
            continue
        _scan_one(d, v)


def _scan_one(d, v: Volume) -> None:
    st = disks.disk_stats(d["disk_id"])
    ui.section(f"掃描 [{d['disk_id']}] {d['nickname']}   {v.mount}")
    ui.table(["項目", "值"], [
        ["磁碟區", v.describe()],
        ["掃描狀態", scanner.state_label(d["scan_state"])],
        ["已編目", f"{st['files']:,} 檔  {ui.fmt_size(st['bytes'])}"],
        ["待探測", f"{st['pending']:,}"],
        # metadata 缺的要看得到：使用者才知道選「只補探測」會重跑幾個檔
        ["metadata 缺", f"{st['partial']:,}"],
        ["探測失敗", f"{st['failed']:,}"],
    ])

    try:
        if not _auto_health_check(d, v):
            ui.pause()
            return
    except KeyboardInterrupt:
        # tools.run 的 except Exception 攔不到 KeyboardInterrupt（它是 BaseException），
        # 不接住的話這裡按 Ctrl+C 會一路傳到 main 把整個程式關掉，
        # 跟畫面上寫的「隨時可以中斷」直接矛盾。
        ui.info("")
        ui.warn("已跳過健康檢查，繼續掃描設定。")

    missing = [k for k in ("ffprobe", "exiftool", "sevenzip") if not tools.have(k)]
    if missing:
        ui.warn("這些工具沒找到，對應的 metadata 會缺：" + "、".join(missing))
        ui.info("（可以先掃，之後裝好再選「只補探測」重跑；不必重新走訪。）")

    c = ui.ask_menu("怎麼掃？", [
        ("full", "完整掃描（走訪 + 探測）← 一般選這個"),
        ("walk", "只走訪目錄（快，先知道有多少檔案）"),
        ("probe", "只補探測（已走訪過的檔案繼續做重活）"),
        ("test", "測速：只探測 20 個檔案，看要跑多久"),
        ("reprobe", "重設探測狀態（裝了新工具想重跑、或想確認內容沒被偷換）"),
    ])
    if c == "0":
        return

    if c == "reprobe":
        # 已標記消失的列不要重設——那些檔案碟上已經沒有了，
        # 重設只會讓補探測去讀不存在的路徑，然後把它們全部灌成 failed，
        # 碟的狀態就再也回不到 done。
        n = db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=?"
                      " AND missing_since IS NULL", (d["disk_id"],), 0)
        if ui.ask_yes_no(f"把 {n:,} 個檔案全部標回待探測？（不用重新走訪目錄）",
                         default=False):
            db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?"
                       " AND missing_since IS NULL",
                       (d["disk_id"],))
            disks.update_disk(d["disk_id"], scan_state="probing")
            ui.ok("已重設。回到這個選單選「只補探測」開始跑。")
            ui.info("重算出來的雜湊跟上次不一樣的檔案（大小與修改時間都沒變、")
            ui.info("內容卻換了），舊的紀錄會先存起來、不會被蓋掉，結果畫面會告訴你有幾個。")
        ui.pause()
        return

    if c == "test":
        _speed_test(d, v)
        return

    ui.info("")
    ui.info("掃描期間隨時可以按 Ctrl+C 中斷，進度會保存，下次接著跑。")
    ui.info("請不要在掃描中拔碟。")
    if not ui.ask_yes_no("開始？", default=True):
        return

    t0 = time.time()
    try:
        res = scanner.scan(d["disk_id"], v.mount,
                           do_walk=(c in ("full", "walk")),
                           do_probe=(c in ("full", "probe")),
                           # 「只補探測」與「完整掃描」要把上次 metadata 缺的
                           # 檔案一起重試（裝了新工具就補得回來）。
                           # 測速那條路不開——見 probe_disk 的說明。
                           retry_partial=(c in ("full", "probe")))
    except Exception as e:
        ui.error(f"掃描出錯：{e}")
        ui.pause()
        return

    _print_scan_result(res, time.time() - t0)

    d2 = disks.get_disk(d["disk_id"])
    # 用 policy.disk_is_scan_trusted() 而不是自己比 == "done"。
    # policy.py 開頭就寫了「同一條規則被兩個階段用，就不能有兩份實作」，
    # 而這裡正是第二份。以後改判準（例如要求 partial 也清掉）只改一個地方。
    if d2 and policy.disk_is_scan_trusted(d2)[0]:
        ui.ok("這顆碟掃完了。")
        if ui.ask_yes_no("要立刻輸出這顆碟的快照檔嗎？（規格要求每顆掃完就存）",
                         default=True):
            p = report.export_disk_snapshot(d["disk_id"])
            ui.ok(f"快照：{p}")
    else:
        ui.warn("還沒掃完。下次插上再選同一顆會接著跑。")
    if not _offer_eject(v, res):
        ui.pause()


def _print_scan_result(res: dict, elapsed: float) -> None:
    """掃描結果畫面。「掃描硬碟」選單與首頁一鍵共用，兩邊說的話一樣。"""
    ui.section("結果")
    if "walk" in res:
        w = res["walk"]
        ui.info(f"走訪：{w['files']:,} 個檔案，{w['dirs']:,} 個資料夾，"
                f"{ui.fmt_size(w['bytes'])}（{w['status']}）")
        if w.get("bad_rows"):
            ui.warn(f"有 {w['bad_rows']:,} 個檔案寫不進資料庫（檔名有問題），"
                    "已記錄在掃描錯誤裡。")
        if w.get("dir_errors"):
            ui.warn(f"有 {w['dir_errors']:,} 個目錄打不開（權限或 I/O）。")
            ui.info("    因此這趟不做對帳 —— 打不開的目錄底下的檔案這次看不到，")
            ui.info("    但它們八成還在，不能當成已刪除。錯誤明細在報表最後一節。")
        elif w.get("reconciled"):
            if w.get("gone"):
                ui.warn(f"對帳發現 {w['gone']:,} 個檔案在碟上已經找不到了。")
                ui.info("    這些列不會被刪除，報表裡有專門一節列出來。")
                ui.info("    如果不是你自己刪的，那就是資料真的不見了。")
            else:
                ui.ok("對帳通過：資料庫裡的每一個檔案都還在碟上。")
    if "probe" in res:
        p = res["probe"]
        ui.info(f"探測：完成 {p['done']:,}，失敗 {p['failed']:,}，"
                f"還剩 {p.get('left', 0):,}（{p['status']}）")
        if p.get("partial"):
            ui.warn(f"其中 {p['partial']:,} 個檔案只探測了一半"
                    "（多半是外部工具沒裝或掛掉）。")
            ui.info("    這些檔案標成 partial，工具修好後再掃一次（首頁選這顆碟，"
                    "或「只補探測」）會自動重跑，")
            ui.info("    不需要重新走訪目錄。")
        if p.get("silent_changes"):
            ui.warn(f"有 {p['silent_changes']:,} 個檔案大小與修改時間都沒變，"
                    "內容卻跟上次不一樣。")
            ui.info("    舊內容的雜湊與 metadata 已經存進舊版本紀錄（沒有被蓋掉）；")
            ui.info("    照片／影片／錄音在別處也找不到舊內容的，爭議區會列出來。")
    ui.info(f"耗時 {ui.fmt_duration(elapsed)}")


def _auto_health_check(d, v: Volume, ask_on_danger: bool = True) -> bool:
    """掃描前順手讀一次 SMART。碟反正已經插著，這幾秒不用多插拔一次。

    回傳 False 代表使用者看到危險判定後選擇不掃。
    `ask_on_danger=False`（首頁一鍵用）：危險判定只提醒、不問，照掃——
    掃描只讀不寫，不會讓碟更糟；這題以前的預設答案本來就是 Y。
    """
    cfg = load_settings().get("health", {})
    if not cfg.get("auto_check_before_scan", True):
        return True

    ui.info("")
    ui.info("先讀一下這顆碟的健康狀況（最多約一分鐘，可按 Ctrl+C 跳過）…")
    try:
        snap = health.check_disk(d["disk_id"], v.mount, quiet=True)
    except KeyboardInterrupt:
        raise
    except (NameError, AttributeError, TypeError, ImportError) as e:
        # ★ 這幾種是**程式自己的 bug**，不是「這顆碟讀不到 SMART」。
        #   混在一起用 warn 印掉的代價很實際：v0.6 有一行漏 import，
        #   整個健康檢查功能死了兩個版本都沒人發現——因為畫面上只寫
        #   「健康檢查跳過」，看起來就像外接盒不傳 SMART 的正常情況。
        #   健康判定是 (b) 那套保護的唯一輸入，壞掉一定要吵。
        ui.error(f"健康檢查的程式本身出錯了（不是硬碟的問題）："
                 f"{type(e).__name__}: {e}")
        ui.error("這是 bug，請回報。健康判定會是「讀不到」，"
                 "而「危險的碟不放不可再生資料」那套保護不會生效。")
        ui.pause()
        return True
    except Exception as e:
        ui.warn(f"健康檢查跳過（{e}）")
        return True

    v_ = snap["verdict"]
    ui.info(f"  → 判定：{hverdict.label(v_)}")
    for r in snap["reasons"][:4]:
        ui.info(f"     • {r}")

    dl = health.delta(d["disk_id"])
    important = {k: t for k, t in dl.items()
                 if k in hverdict.CRITICAL_GROWTH and t[2] > 0}
    if important:
        ui.warn("跟上次檢查相比，這些數字變壞了：")
        for k, (a, b, c) in important.items():
            ui.info(f"     {hverdict.zh(k)}：{a} → {b}（+{c}）")

    if v_ == "danger" and cfg.get("warn_before_scan_on_danger", True):
        ui.info("")
        ui.warn("這顆碟判定為危險。掃描本身只讀不寫，不會讓它更糟，")
        ui.warn("但要提醒你：不要把「不可再生」的資料規劃到這顆碟上。")
        if ask_on_danger and not ui.ask_yes_no(
                "還是要繼續掃描嗎？（建議繼續，先把目錄建起來）", default=True):
            return False
    return True


def _speed_test(d, v: Volume) -> None:
    # 用 disk_stats() 而不是自己寫查詢——舊版這裡的 SQL 少了
    # `missing_since IS NULL`，會把已經消失的列算進「待探測」，
    # 於是對一顆其實沒東西可探的碟開跑；反過來 0 pending + N partial 的碟
    # 會被拒絕並印出錯的指示，而那顆碟選「只補探測」其實有 N 個檔要跑。
    # 推估整顆碟的時間也是用這個數字，錯了整個估算都錯。
    st = disks.disk_stats(d["disk_id"])
    pending = st["pending"] + st["partial"]
    if not pending:
        if st["files"]:
            ui.warn("沒有待探測的檔案——這顆碟的探測已經做完了。")
        else:
            ui.warn("這顆碟還沒有編目。請先做「只走訪目錄」。")
        ui.pause()
        return
    if st["partial"] and not st["pending"]:
        ui.info(f"待探測 0，但有 {st['partial']:,} 個檔案的 metadata 是缺的"
                "（壞圖、假副檔名、工具沒裝）。")
        ui.info("測速會重試它們——這些檔案通常比一般檔案慢，估出來會偏保守。")
    n = min(20, pending)
    ui.info(f"對 {n} 個檔案做完整探測，量出真實速度再決定要不要整顆跑。")
    if not ui.ask_yes_no("開始？", default=True):
        return
    t0 = time.time()
    # retry_partial=True 才撈得到那些 partial；而 limit 路徑的翻轉會在
    # probe_disk 收尾時把沒跑到的還原成 partial，不會把碟打成 probing。
    res = scanner.probe_disk(d["disk_id"], v.mount, limit=n,
                             retry_partial=bool(st["partial"]))
    el = time.time() - t0
    done = max(1, res["done"] + res["failed"])
    per = el / done
    ui.section("測速結果")
    ui.table(["項目", "值"], [
        ["樣本", f"{done} 個檔案"],
        ["總耗時", ui.fmt_duration(el)],
        ["平均每檔", f"{per:.2f} 秒"],
        ["資料量", ui.fmt_size(res["bytes"])],
        ["推估整顆碟", ui.fmt_duration(per * pending) + f"（剩 {pending:,} 檔）"],
    ])
    if per > 1.5:
        ui.warn("每檔超過 1.5 秒偏慢。可以到「設定」把縮圖關掉，或縮小縮圖尺寸。")
    ui.pause()


# ================================================================ 狀態
def menu_status() -> None:
    ov = report.disk_overview()
    ui.section("編目總覽")
    if not ov:
        ui.info("（尚無資料）")
        ui.pause()
        return
    rows = [[d["nickname"], d["filesystem"], ui.fmt_size(d["capacity"]),
             ui.fmt_size(d["used"]), ui.fmt_size(d["free"]),
             f'{d["files"]:,}', ui.fmt_size(d["bytes"]),
             f'{d["pending"]:,}', f'{d.get("partial", 0):,}',
             f'{d["failed"]:,}', f'{d["missing"]:,}', f'{d["errors"]:,}',
             scanner.state_label(d["scan_state"])] for d in ov]
    ui.table(["暱稱", "FS", "容量", "已用", "剩餘", "已編目檔數", "編目大小",
              "待探測", "metadata缺", "失敗", "已消失", "錯誤", "狀態"], rows)

    ui.section("檔案類型分佈（全部碟）")
    from .kinds import kind_label
    kb = report.kind_breakdown()
    total = sum(k["bytes"] for k in kb) or 1
    ui.table(["類型", "檔案數", "大小", "佔比"],
             [[kind_label(k["kind"]), f'{k["count"]:,}', ui.fmt_size(k["bytes"]),
               f'{100.0 * k["bytes"] / total:.1f}%'] for k in kb])

    ui.section("檔案系統盤點（規格 §14 待決事項 #1）")
    fs_rows = db.q("SELECT COALESCE(NULLIF(filesystem,''),'未知') fs, COUNT(*) n,"
                   " COALESCE(SUM(capacity_bytes),0) cap"
                   " FROM disk WHERE active=1 GROUP BY fs")
    ui.table(["檔案系統", "顆數", "總容量", "含意"],
             [[r["fs"], r["n"], ui.fmt_size(r["cap"]),
               {"NTFS": "可直接當主池，不用清空重格",
                "exFAT": "要進主池就得先清空重格",
                "FAT32": "必須重格（單檔 4GB 上限）"}.get(r["fs"], "先接上偵測")]
              for r in fs_rows])

    bad = [d for d in ov if d["scan_state"] in scanner.INCOMPLETE_STATES]
    if bad:
        ui.section("編目不完整的碟")
        ui.warn("以下這幾顆碟的編目不能當成「已經確認過內容」：")
        for d in bad:
            ui.info(f"  {d['nickname']}：{scanner.state_label(d['scan_state'])}"
                    f"（已編目 {d['files']:,} 檔）")
        ui.info("")
        ui.info("只有「完整走訪 + 零讀取失敗」才算已完成。重掃一次就會恢復。")

    errs = report.scan_errors(10)
    if errs:
        ui.section("最近的掃描錯誤（最多 10 筆）")
        ui.table(["硬碟", "階段", "路徑", "訊息"],
                 [[e["nickname"] or "", e["stage"], (e["path"] or "")[-60:],
                   (e["message"] or "")[:60]] for e in errs])
    ui.pause()


# ================================================================ 健康檢查
_VERDICT_MARK = {"good": "良好", "watch": "注意", "danger": "危險",
                 "unknown": "讀不到", None: "未檢查", "": "未檢查"}


def menu_health() -> None:
    while True:
        _show_health_overview()
        c = ui.ask_menu("硬碟健康檢查", [
            ("all", "檢查目前在線的所有碟"),
            ("one", "檢查單一顆碟"),
            ("hist", "查看某顆碟的歷史紀錄與變化"),
            ("events", "Windows 事件記錄裡的磁碟錯誤"),
            ("readerr", "掃描時讀不出來的檔案清單"),
            ("risk", "風險盤點：不可再生的資料有沒有放在危險的碟上"),
            ("why", "這些數字是什麼意思"),
        ])
        if c == "0":
            return
        {"all": _health_check_all, "one": _health_check_one,
         "hist": _health_history, "events": _health_events,
         "readerr": _health_read_errors, "risk": _health_risk,
         "why": _health_explain}[c]()


def _health_risk() -> None:
    """依使用者的設定（危險的碟不放不可再生的資料）盤點現況。

    這一題不必等第③段就能回答，而且如果答案是「有」，
    那不是規劃問題，是現在就該搬的東西。
    """
    from . import policy
    ui.section("風險盤點")
    ui.info("你的設定：健康判定為「危險」的碟不是不能用，")
    ui.info("          只是不放「弄丟就再也拿不到」的資料。")
    ui.info("")

    risks = policy.risk_summary()
    if not risks:
        ui.ok("沒有發現「不可再生的資料放在危險碟上」的情況。")
    else:
        nf = sum(r["files"] for r in risks)
        nb = sum(r["bytes"] for r in risks)
        ui.error(f"有 {nf:,} 個檔案（{ui.fmt_size(nb)}）在危險的碟上，"
                 "而且沒有被判定為「可再取得」。")
        ui.table(["硬碟", "健康", "不可再生", "大小", "已判定", "未判定"],
                 [[f'[{r["disk_id"]}] {r["nickname"]}',
                   hverdict.LABELS.get(r["verdict"], r["verdict"]),
                   f'{r["files"]:,}', ui.fmt_size(r["bytes"]),
                   f'{r["judged_irreplaceable"]:,}', f'{r["unjudged"]:,}']
                  for r in risks])
        ui.info("")
        ui.info("「未判定」也算進來：逐檔判定是第②段的工作，判出來之前一律")
        ui.info("當成不可再生。這個方向錯了只是多佔好碟的空間，反過來錯了資料就沒了。")

    ui.info("")
    cap = policy.capacity_for_irreplaceable()
    ui.section("不可再生的資料還放得下多少")
    ui.table(["優先序", "硬碟", "健康", "能放?", "剩餘", "說明"],
             [[str(r["preference"]), f'[{r["disk_id"]}] {r["nickname"]}',
               hverdict.LABELS.get(r["verdict"], r["verdict"]),
               "可以" if r["can_hold"] else "不行",
               ui.fmt_size(r["free"]), r["why"]] for r in cap["disks"]])
    ui.info(f"可用餘裕合計：{ui.fmt_size(cap['free_for_irreplaceable'])}")
    ui.info(f"被擋住的碟容量：{ui.fmt_size(cap['capacity_blocked'])}"
            "（仍然可以放可再取得的東西）")
    ui.info("")
    ui.info("※ SMART 讀不到不算擋。你的碟全部外接，USB 盒常常不傳 SMART——")
    ui.info("  「讀不到就不能放重要資料」會讓大半的碟沒資格，規則嚴格到")
    ui.info("  無法執行就等於沒有規則。而且健康判定還有另外兩個來源。")
    ui.pause()


def _health_precheck(interactive: bool = True) -> bool:
    """確認 smartctl 在不在、權限夠不夠。回傳能不能讀到 SMART。"""
    av = health.available()
    if not av["smartctl"]:
        ui.warn("找不到 smartctl，讀不到 SMART 數值。")
        ui.info("安裝指令（PowerShell）："
                "winget install -e --id smartmontools.smartmontools")
        ui.info("沒有它還是能用另外兩個來源判斷："
                "Windows 事件記錄 + 掃描時的讀取失敗。")
        return False
    if not av["smartctl_admin"]:
        ui.warn("目前不是系統管理員權限，Windows 上讀不到 SMART。")
        if interactive and ui.ask_yes_no(
                "要用系統管理員權限重開這個程式嗎？（會跳 UAC 視窗）", default=True):
            if health.smartctl.relaunch_elevated():
                # ★ 這個視窗要自己關掉，不能只「建議」使用者關。
                #   兩個視窗同時開著會互相把對方的掃描標成中斷、
                #   把對方看到的檔案標成消失（見 lock.py）。新視窗會等幾秒拿鎖。
                ui.ok("已送出。新視窗開好之後就在那邊繼續，這個視窗現在關閉。")
                db.close()
                from . import lock
                lock.release()
                raise SystemExit(0)
            else:
                ui.error("重開失敗。請關掉這個視窗，改雙擊資料夾裡的「開始（系統管理員）」。")
        return False
    return True


def _show_health_overview() -> None:
    rows = disks.list_disks(active_only=False)
    if not rows:
        ui.section("硬碟健康")
        ui.info("（還沒登記任何硬碟）")
        return
    ui.section("硬碟健康總覽")
    # 同 _show_disk_table / _pick_disk：在線判定走 match_online()，
    # 不要自己用卷序號配表（三個地方要給同一個答案）。
    online_ids, bad_ids = _online_maps()
    _online_warn()
    table_rows = []
    for d in rows:
        h = health.latest(d["disk_id"])
        mark = _VERDICT_MARK.get(d["health_verdict"], d["health_verdict"] or "未檢查")
        did_ = d["disk_id"]
        table_rows.append([
            did_, d["nickname"],
            ("●在線" if did_ in online_ids
             else ("⚠身分不符" if did_ in bad_ids else "")),
            mark,
            f'{h["power_on_hours"]:,}h' if h and h["power_on_hours"] else "-",
            f'{h["power_cycles"]:,}' if h and h["power_cycles"] else "-",
            h["reallocated"] if h and h["reallocated"] is not None else "-",
            h["pending"] if h and h["pending"] is not None else "-",
            h["crc_errors"] if h and h["crc_errors"] is not None else "-",
            f'{h["temperature_c"]}°C' if h and h["temperature_c"] else "-",
            (d["health_checked_at"] or "")[:16].replace("T", " "),
        ])
    ui.table(["#", "暱稱", "在線", "判定", "通電時數", "通電次數",
              "重配磁區", "待處理", "CRC", "溫度", "上次檢查"], table_rows)


def _health_check_all() -> None:
    known, _unknown, _suspect = disks.match_online()
    if not known:
        ui.warn("目前沒有已登記的碟在線上。")
        ui.pause()
        return
    _health_precheck()
    health.winevent.clear_cache()
    for d, v in known:
        ui.section(f"檢查 [{d['disk_id']}] {d['nickname']}")
        try:
            snap = health.check_disk(d["disk_id"], v.mount)
            _print_health(d, snap)
        except (NameError, AttributeError, TypeError, ImportError) as e:
            ui.error(f"健康檢查的程式本身出錯了（不是硬碟的問題）："
                     f"{type(e).__name__}: {e}　← 這是 bug，請回報")
        except Exception as e:
            ui.error(f"檢查失敗：{e}")
    ui.pause()


def _health_check_one() -> None:
    d = _pick_disk("要檢查哪一顆？", active_only=False)
    if d is None:
        return
    mount = disks.online_mount(d["disk_id"])
    if mount is None:
        ui.warn(f"{d['nickname']} 現在沒插上。SMART 讀不到，"
                "只能看歷史紀錄與過去的事件。")
        if not ui.ask_yes_no("還是要跑一次嗎？", default=False):
            return
    _health_precheck()
    health.winevent.clear_cache()
    try:
        snap = health.check_disk(d["disk_id"], mount)
        _print_health(d, snap)
    except (NameError, AttributeError, TypeError, ImportError) as e:
        ui.error(f"健康檢查的程式本身出錯了（不是硬碟的問題）："
                 f"{type(e).__name__}: {e}　← 這是 bug，請回報")
    except Exception as e:
        ui.error(f"檢查失敗：{e}")
    ui.pause()


def _print_health(d, snap: dict, compact: bool = False) -> None:
    v = snap["verdict"]
    ui.info("")
    print(f"  ┌─ {d['nickname']} ── 判定：{hverdict.label(v)} ─")
    for r in snap["reasons"]:
        print(f"  │  • {r}")
    print("  └" + "─" * 40)

    if snap.get("source") == "smartctl":
        rows = []
        for key, unit in (("power_on_hours", " 小時"), ("power_cycles", " 次"),
                          ("load_cycles", " 次"), ("start_stops", " 次"),
                          ("temperature_c", "°C"), ("reallocated", ""),
                          ("pending", ""), ("uncorrectable", ""),
                          ("crc_errors", " 次"), ("ssd_life_pct", "%")):
            val = snap.get(key)
            if val is None:
                continue
            rows.append([hverdict.zh(key),
                         f"{val:,}{unit}" if isinstance(val, int) else f"{val}{unit}"])
        if rows:
            ui.table(["項目", "數值"], rows)
        ui.info(f"型號 {snap.get('model') or '?'}   "
                f"韌體 {snap.get('firmware') or '?'}   "
                f"序號 {snap.get('serial') or '?'}")
    else:
        ui.info("（這顆碟讀不到 SMART，上面的判斷只根據事件記錄與掃描結果）")

    d_delta = health.delta(d["disk_id"])
    if d_delta:
        ui.section("跟上次比的變化")
        ui.table(["項目", "上次", "這次", "變化"],
                 [[hverdict.zh(k), f"{a:,}", f"{b:,}",
                   f"{'+' if c > 0 else ''}{c:,}"]
                  for k, (a, b, c) in d_delta.items()])

    if not compact:
        ui.section("建議")
        for line in hverdict.advice(v, snap):
            ui.info("• " + line)


def _health_history() -> None:
    d = _pick_disk("看哪一顆的歷史？", active_only=False)
    if d is None:
        return
    rows = health.history(d["disk_id"], 30)
    if not rows:
        ui.warn("這顆碟還沒有健康紀錄。")
        ui.pause()
        return
    ui.section(f"[{d['disk_id']}] {d['nickname']} 的健康紀錄（新到舊）")
    ui.table(["時間", "判定", "來源", "通電時數", "通電次數", "重配", "待處理",
              "CRC", "溫度", "事件", "讀取失敗"],
             [[(r["checked_at"] or "")[:16].replace("T", " "),
               hverdict.label(r["verdict"]), r["source"],
               r["power_on_hours"] if r["power_on_hours"] is not None else "-",
               r["power_cycles"] if r["power_cycles"] is not None else "-",
               r["reallocated"] if r["reallocated"] is not None else "-",
               r["pending"] if r["pending"] is not None else "-",
               r["crc_errors"] if r["crc_errors"] is not None else "-",
               r["temperature_c"] if r["temperature_c"] is not None else "-",
               r["win_event_errors"] if r["win_event_errors"] is not None else "-",
               r["scan_read_errors"] if r["scan_read_errors"] is not None else "-",
               ] for r in rows])
    ui.section("最近一次的判定理由")
    for r in health.parse_reasons(rows[0]):
        ui.info("• " + r)
    ui.pause()


def _health_events() -> None:
    if not health.winevent.available():
        ui.warn("只有 Windows 有事件記錄。")
        ui.pause()
        return
    d = _pick_disk("看哪一顆碟的事件？", active_only=False)
    if d is None:
        return
    rows = health.winevent.recent_for_disk(d["disk_id"], 40)
    if not rows:
        ui.ok("這顆碟在事件記錄裡沒有磁碟錯誤。")
        ui.info("（要先做過一次健康檢查才會抓事件。）")
        ui.pause()
        return
    ui.section(f"[{d['disk_id']}] {d['nickname']} 的磁碟事件")
    ui.table(["時間", "ID", "意義", "來源", "等級"],
             [[(r["time_created"] or "").replace("T", " ")[:16], r["event_id"],
               health.winevent.describe(r["event_id"]), r["provider"], r["level"]]
              for r in rows])
    ui.pause()


def _health_read_errors() -> None:
    d = _pick_disk("看哪一顆碟？", active_only=False)
    if d is None:
        return
    n = health.scan_read_errors(d["disk_id"])
    ui.section(f"[{d['disk_id']}] {d['nickname']} 掃描時的讀取失敗")
    if not n:
        ui.ok("掃描過程中每個檔案都讀得出來。")
        ui.info("（這是實測結果，比 SMART 預測更直接。）")
        ui.pause()
        return
    ui.error(f"有 {n} 個檔案讀不出來 —— 這是已經發生的資料損失。")
    rows = db.q(
        "SELECT path, stage, message, at FROM scan_error WHERE disk_id=?"
        " ORDER BY id DESC LIMIT 40", (d["disk_id"],))
    ui.table(["路徑", "階段", "訊息"],
             [[(r["path"] or "")[-70:], r["stage"], (r["message"] or "")[:60]]
              for r in rows])
    ui.info("")
    ui.info("這些檔案的內容可能已經拿不回來了。先確認它們是不是「不可再生」的。")
    ui.pause()


def _health_explain() -> None:
    ui.section("這些數字是什麼意思")
    ui.table(["項目", "意義", "怎麼看"], [
        ["重新配置磁區", "壞掉的磁區已經被備用磁區換掉",
         "0 最好。有幾個但長期不變還能用；會長就要換碟"],
        ["待處理磁區", "現在讀不出來、還沒被換掉的磁區",
         "只要不是 0 就該警戒，這是最危險的一個數字"],
        ["無法修正磁區", "連重試都救不回來的磁區", "不是 0 就準備換碟"],
        ["UDMA CRC 錯誤", "傳輸過程的資料校驗失敗",
         "通常是線材或外接盒的問題，不一定是碟壞。先換線"],
        ["通電時數", "累積開機時間", "參考用。三五年份很正常"],
        ["通電次數", "開關機次數",
         "規格 §9：磨損來自通電次數與磁頭起降，不是讀取量"],
        ["磁頭起降", "磁頭停放次數", "一般標稱 30～60 萬次"],
        ["溫度", "目前溫度", "55°C 以上要注意散熱，長時間搬資料尤其"],
    ])
    ui.section("三個資料來源，為什麼都要")
    ui.info("• SMART        碟自己回報。最詳細，但外接盒常常不傳。")
    ui.info("• 事件記錄     作業系統實際跟碟溝通時遇到的錯誤。SMART 讀不到時的救命稻草。")
    ui.info("• 掃描讀取失敗 我們自己讀過每個檔案。這不是預測，是已經發生的事實。")
    ui.info("")
    ui.info("讀不到 SMART 不等於健康。程式會誠實顯示「讀不到」，不會報平安。")
    ui.pause()


# ================================================================ 爭議區
def menu_disputes() -> None:
    """爭議區：要你決定、但現在不想決定的，以及有疑慮的。

    ★ 這裡的每一個選項都只寫 dispute 表。沒有任何一個會動到檔案。
    """
    from . import disputes as dz
    changed = False
    try:
        while True:
            why = dz.rebuild_reason()
            if why:
                ui.warn("爭議區還沒整理過，而編目裡已經有掃描結束了。" if why == "never"
                        else "編目在上次整理爭議區之後有變動（有掃描結束過）。")
                if ui.ask_yes_no("現在整理一次嗎？（只讀編目，不碰硬碟）",
                                 default=True):
                    _dz_rebuild()
            _dz_summary()
            c = ui.ask_menu("爭議區", [
                ("pending", "看待處理的（要你決定的 + 有疑慮的）"),
                ("kind", "依種類看（包含已決定的、不用決定的）"),
                ("rebuild", "重新整理（從編目重新找一次，不碰硬碟）"),
                ("export", "匯出成 CSV（每個檔案一列）"),
                ("help", "爭議區是什麼？「一律備份」是什麼意思？"),
            ])
            if c == "0":
                return
            if c == "pending":
                changed |= _dz_browse(None, dz.PENDING_STATUSES)
            elif c == "kind":
                summ = dz.summary()
                if not summ:
                    ui.info("爭議區是空的。")
                    ui.pause()
                    continue
                labels = [f"{dz.KIND_LABELS.get(k['kind'], k['kind'])}："
                          f"{k['groups']:,} 組（待處理 {k['pending']:,}）"
                          for k in summ]
                i = ui.ask_pick("哪一種？", labels)
                if i >= 0:
                    changed |= _dz_browse(summ[i]["kind"], None)
            elif c == "rebuild":
                _dz_rebuild()
                ui.pause()
            elif c == "export":
                from datetime import datetime as _dt
                ensure_dirs()
                p = str(EXPORT_DIR / f"爭議區_{_dt.now():%Y%m%d_%H%M%S}.csv")
                try:
                    dz.export_csv(p)
                    ui.ok(f"已匯出：{p}")
                except Exception as e:
                    ui.error(f"匯出失敗：{e}")
                ui.pause()
            elif c == "help":
                _dz_help()
    finally:
        # 你在這裡做的決定也是資料。離開時有改過就備份一次。
        if changed:
            ok, msg, _ = db.backup_catalog(reason="disputes")
            (ui.info if ok else ui.warn)(
                ("爭議區的決定已跟著編目備份：" if ok else "備份沒成功：") + msg)


def _dz_rebuild() -> None:
    ui.info("整理中（只讀編目）…")
    st = scanner.refresh_disputes()
    if st.get("error"):
        ui.error(st["error"])
        return
    ui.ok("整理完成。"
          + (f"新增 {st.get('new', 0):,} 組；" if st.get("new") else "")
          + (f"{st.get('reopened', 0):,} 組成員變了退回待處理；" if st.get("reopened") else "")
          + (f"{st.get('gone', 0):,} 組已不成立（決定保留著）" if st.get("gone") else ""))


def _dz_summary() -> None:
    from . import disputes as dz
    ui.section("爭議區")
    summ = dz.summary()
    if not summ:
        ui.info("目前是空的（或還沒整理過——選「重新整理」）。")
        return
    ui.table(["種類", "組數", "待處理", "已決定", "檔案數"],
             [[dz.KIND_LABELS.get(k["kind"], k["kind"]), f"{k['groups']:,}",
               f"{k['pending']:,}", f"{k['decided']:,}", f"{k['members']:,}"]
              for k in summ])
    prot = dz.protected_totals()
    ui.info("")
    ui.info(f"一律保留並備份的檔案：{prot['files']:,} 個，{ui.fmt_size(prot['bytes'])}")
    if prot["replaceable_files"]:
        ui.info(f"  其中 {prot['replaceable_files']:,} 個原本判成「可再取得」，"
                "因為在爭議區也一樣要備份")


def _dz_browse(kind, statuses) -> bool:
    from . import disputes as dz
    changed = False
    page = 0
    per = 15
    while True:
        total = dz.count_groups(kind, statuses)
        if not total:
            ui.info("沒有符合的。")
            ui.pause()
            return changed
        rows = dz.list_groups(kind, statuses, limit=per, offset=page * per)
        labels = []
        for g in rows:
            nick = ""
            if g["disk_id"]:
                d = disks.get_disk(g["disk_id"])
                nick = f"[{d['nickname']}] " if d else ""
            size = (f"  可省 {ui.fmt_size(g['waste_bytes'])}"
                    if g["waste_bytes"] else "")
            labels.append(
                f"{dz.KIND_LABELS.get(g['kind'], g['kind'])}｜"
                f"{dz.STATUS_LABELS.get(g['status'], g['status'])}｜"
                f"{nick}{(g['subject'] or '')[:48]}  "
                f"({g['n_members'] or 0:,} 個){size}")
        more = (page + 1) * per < total
        if more:
            labels.append("下一頁 →")
        if page:
            labels.append("← 上一頁")
        i = ui.ask_pick(f"第 {page + 1} 頁（共 {total:,} 組）", labels)
        if i < 0:
            return changed
        if i >= len(rows):
            label = labels[i]
            page += 1 if label.startswith("下一頁") else -1
            continue
        changed |= _dz_group(rows[i]["dispute_id"])


def _dz_group(dispute_id: int) -> bool:
    from . import disputes as dz
    changed = False
    while True:
        g = db.q1("SELECT * FROM dispute WHERE dispute_id=?", (dispute_id,))
        if g is None:
            return changed
        ui.section(f"{dz.KIND_LABELS.get(g['kind'], g['kind'])}：{g['subject'] or ''}")
        ui.info(dz.KIND_HELP.get(g["kind"], ""))
        ui.info(f"狀態：{dz.STATUS_LABELS.get(g['status'], g['status'])}"
                + (f"（上一次的決定是「{dz.STATUS_LABELS.get(g['prev_status'], g['prev_status'])}」，"
                   "後來成員變了）" if g["prev_status"] else ""))
        if g["suggest_why"]:
            ui.info(f"說明／建議：{g['suggest_why']}")
        flags = [dz.FLAG_LABELS.get(f, f) for f in (g["flags"] or "").split(",") if f]
        if flags:
            ui.warn("、".join(flags))
        ms = dz.members(dispute_id)
        if ms:
            show = ms[:25]
            ui.table(["", "碟", "路徑", "大小", "雜湊", "狀態"],
                     [["★" if m["file_id"] == g["suggested_file_id"] else
                       ("✓" if m["file_id"] == g["decided_file_id"] else ""),
                       m["nickname"], (m["rel_path"] or "")[-60:],
                       ui.fmt_size(m["size_bytes"]),
                       m["hash_kind"] or "", "已消失" if m["missing_since"]
                       else (m["probe_state"] or "")] for m in show])
            if len(ms) > len(show):
                ui.info(f"…另外 {len(ms) - len(show):,} 個，完整清單請用「匯出成 CSV」。")
            if g["suggested_file_id"]:
                ui.info(f"★ = 如果只留一份，建議留這份（{g['best_why'] or ''}）")
        if g["note"]:
            ui.info(f"備註：{g['note']}")
        if g["status"] == "gone":
            ui.info("這一組已經不成立了（例如另一份被刪了），只留著紀錄。")
            ui.pause()
            return changed

        allowed = dz.ALLOWED_DECISIONS.get(g["kind"], ())
        opts = []
        if "keep_all" in allowed:
            opts.append(("keep_all", "全部保留"))
        if "keep_one" in allowed:
            opts.append(("keep_one", "只留一份（只是註記：全部照樣備份，不會刪任何東西）"))
        if "noted" in allowed:
            opts.append(("noted", "看過了（照樣保護，不會從爭議區拿掉）"))
        opts.append(("later", "稍後再說"))
        if g["status"] != "open" and g["status"] != "auto":
            opts.append(("open", "改回待處理"))
        opts.append(("note", "寫一句備註"))
        c = ui.ask_menu("要怎麼處理這一組？", opts)
        if c == "0":
            return changed
        try:
            if c == "note":
                t = ui.ask_text("備註", default=g["note"] or "", allow_empty=True)
                db.execute("UPDATE dispute SET note=? WHERE dispute_id=?",
                           (t, dispute_id))
                changed = True
                continue
            fid = None
            if c == "keep_one":
                pick = ms[:25]
                if g["suggested_file_id"] and all(
                        m["file_id"] != g["suggested_file_id"] for m in pick):
                    pick = [m for m in ms if m["file_id"] == g["suggested_file_id"]] + pick
                j = ui.ask_pick("留哪一份？（★ 是建議的）",
                                [("★ " if m["file_id"] == g["suggested_file_id"] else "")
                                 + f"[{m['nickname']}] {m['rel_path']}" for m in pick])
                if j < 0:
                    continue
                fid = pick[j]["file_id"]
            dz.decide(dispute_id, c, fid)
            changed = True
            ui.ok("已記下。這只是註記：檔案沒有被動，保護也沒有解除。")
        except dz.DecisionError as e:
            ui.error(str(e))


def _dz_help() -> None:
    from . import disputes as dz
    ui.section("爭議區是什麼")
    ui.info("你說過：「創建一個爭議區，後面再來處理」「一律備份，有疑慮都丟進來」。")
    ui.info("所以這裡放兩類東西：")
    ui.info("  • 要你決定的：內容相同的檔案、壓縮檔裡外各一份")
    ui.info("  • 有疑慮的：讀不出來、不見了、被換掉、讀不到的資料夾、被跳過的資料夾……")
    ui.info("檔名相同但內容不同的也列著，但不用決定——每一份都會留下。")
    ui.info("")
    ui.section("「一律備份」在程式裡是什麼意思")
    ui.info("第①段不會複製、搬移或刪除任何檔案，所以「備份」落實成三件事：")
    ui.info("  1. 爭議區裡的每個檔案都列為「必須備份」——第③段規劃備份空間時一定算進去，")
    ui.info("     就算它被判成可再取得也一樣。其他碟上相同的那份不算它的備份，")
    ui.info("     在你處理掉那一組之前，每一份都要有自己的備份。")
    ui.info("  2. 任何階段都不准刪它們——不管你在這裡做了什麼決定。")
    ui.info("     「只留一份」只是一句註記，保護不會因此解除。")
    ui.info("  3. 爭議區本身（包括你的決定）是編目的一部分，跟著編目一起備份；")
    ui.info("     你在這裡改過東西，離開時會自動再備份一次。")
    ui.info("")
    ui.info("爭議區怎麼更新：每次掃描結束會自動重新整理。重新整理只讀編目，不碰硬碟。")
    ui.info("成員變了（多一份、少一份）的組會退回「待處理」，原本的決定記著；")
    ui.info("整組不成立了會標成「已不成立」，不會把你的決定丟掉。")
    ui.pause()


# ================================================================ 報表
def menu_report() -> None:
    while True:
        c = ui.ask_menu("報表與匯出", [
            ("html", "產生 HTML 總覽報表（用瀏覽器看）"),
            ("csv", "匯出 CSV（硬碟清單／檔案清單／資料夾清單／壓縮檔內容）"),
            ("snap", "匯出單顆碟的快照檔（JSONL）"),
            ("backup", "備份編目資料庫（建議每次掃完做）"),
            ("restore", "還原編目（從備份挑一份；現在這份會先移到備份資料夾）"),
            ("resig", "重新萃取分類線索（程式更新後用，不必重插硬碟）"),
            ("open", "開啟 exports 資料夾"),
        ])
        if c == "0":
            return
        if c == "html":
            try:
                p = report.build_html()
                ui.ok(f"已產生：{p}")
                if ui.ask_yes_no("現在開啟嗎？", default=True):
                    report.open_in_explorer(p)
            except Exception as e:
                ui.error(f"產生報表失敗：{e}")
            ui.pause()
        elif c == "csv":
            d = None
            if ui.ask_yes_no("只匯出某一顆碟嗎？（N = 全部）", default=False):
                d = _pick_disk("哪一顆？")
                if d is None:
                    ui.info("已取消。")
                    continue
            try:
                files = report.export_csvs(d["disk_id"] if d is not None else None)
                ui.ok("已匯出：")
                for f in files:
                    ui.info("  " + f)
            except Exception as e:
                ui.error(f"匯出失敗：{e}")
            ui.pause()
        elif c == "snap":
            d = _pick_disk("哪一顆碟？")
            if d is not None:
                try:
                    p = report.export_disk_snapshot(d["disk_id"])
                    ui.ok(f"已匯出：{p}")
                except Exception as e:
                    ui.error(f"匯出失敗：{e}")
                ui.pause()
        elif c == "backup":
            _do_backup()
        elif c == "restore":
            _do_restore()
        elif c == "resig":
            _do_resignal()
        elif c == "open":
            report.open_in_explorer(str(EXPORT_DIR))
            ui.info(f"資料夾：{EXPORT_DIR}")
            ui.pause()


def _do_backup() -> None:
    """備份編目資料庫（規格 v3 §16）。

    為什麼這件事值得一個選單項：規格 §4 說「沒有備份 → 目錄是唯一的記錄」，
    而那份記錄就是 data/catalog.db 一個檔案。它掛掉，媒體池那幾顆
    不備份的碟上曾經有什麼就再也查不到。
    """
    ui.section("備份編目資料庫")
    existing = db.list_backups()
    if existing:
        ui.info(f"目前有 {len(existing)} 份備份，最新的是：")
        for b in existing[:3]:
            ui.info(f"  {b['name']}   {b['size'] / 1024 / 1024:.1f} MB")
    else:
        ui.warn("目前一份備份都沒有。")

    where, why, configured = db.second_copy_target()
    if not why:
        ui.info(f"第二份會放到：{where}")
    elif why == "none":
        ui.warn("還沒有指定第二份的位置 —— 備份會**只放在系統碟上**，")
        ui.warn("系統碟掛掉就跟編目一起沒了，等於沒有備份。")
        if ui.ask_yes_no("現在選一顆外接碟放第二份嗎？", default=True, cancel=False):
            _choose_second_copy(test_backup=False)
    else:
        ui.warn(f"第二份的位置：{configured}   ★ {_SECOND_STATUS[why]}")
        if ui.ask_yes_no("現在重選一次嗎？", default=True, cancel=False):
            _choose_second_copy(test_backup=False)

    ok, msg, made = db.backup_catalog(reason="manual")
    if ok:
        ui.ok(msg)
        for p in made:
            ui.info("  " + p)
    else:
        ui.error(msg)
        ui.info("備份沒成功的話，請先手動把 data\\catalog.db 複製到別的碟上。")
    ui.pause()


SECOND_COPY_FOLDER = "diskorg_編目備份"

_SECOND_STATUS = {
    "missing": "現在找不到這個資料夾（外接碟沒接上，或碟機代號換了）",
    "unbound": "這是舊版設定的位置，這一版開始要確認「是不是你選的那顆碟」，要重選一次",
    "mismatch": "那裡現在不是你選的位置（多半是碟機代號換給了別顆碟）",
}


def _volume_of(path: str, vols: list[Volume]) -> Volume | None:
    """這個路徑在哪一個磁碟區上（掛載點最長的那個）。"""
    try:
        p = os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return None
    best, best_len = None, -1
    for v in vols:
        m = os.path.normcase(os.path.abspath(str(v.mount)))
        m_sep = m if m.endswith(os.sep) else m + os.sep
        if (p == m or p.startswith(m_sep)) and len(m) > best_len:
            best, best_len = v, len(m)
    return best


def _is_network_path(path: str) -> bool:
    """`\\\\伺服器\\分享` 這種網路路徑（`\\\\?\\C:\\…` 這種本機長路徑寫法不算）。"""
    p = str(path).replace("/", "\\")
    if p.upper().startswith("\\\\?\\UNC\\"):
        return True
    return p.startswith("\\\\") and not p.startswith(("\\\\?\\", "\\\\.\\"))


# 「確認不了」的理由（v0.9.3）：這幾種不是「不能」，是「這一刻讀不到」，
# 畫面上要教使用者等一下再試，而不是叫他換一顆碟。
_UNSURE_MARK = "確認不了"


def _second_copy_problem(path: str, vols: list[Volume]) -> str:
    """這個位置能不能當第二份？能的話回 ""，不能的話回理由。

    「第二份」的意思是**另一顆實體碟**：跟本機的備份在同一個磁碟區、
    或者只是同一顆硬碟的另一個分割區（例如 C: 與 D:），那顆硬碟壞了
    兩份一起沒了，等於沒有第二份。

    ★ v0.9.3：**確認不了就不行。** 以前讀不到磁碟資訊（list_volumes 失敗、
      或 PowerShell 沒回應所以沒有實體碟編號）時，判不出來就當成「可以」——
      同一顆硬碟的另一個分割區就這樣過關。判不出來＝不知道，不是「不同」。
      網路位置例外：它在另一台機器上（同一台機器的分享，st_dev 那關會擋下）。
    """
    from .config import DATA_DIR
    try:
        if os.stat(str(path)).st_dev == os.stat(str(DATA_DIR)).st_dev:
            return "跟本機的備份在同一個磁碟區上"
    except OSError:
        return "讀不到這個位置"
    v = _volume_of(path, vols)
    if _is_network_path(path) or (v is not None and v.drive_type == "network"):
        return ""
    if v is None:
        return f"讀不到它在哪一顆硬碟上，{_UNSURE_MARK}是不是另一顆實體硬碟"
    if disks.is_system_volume(v):
        return "在系統碟上"
    if v.drive_type == "ramdisk":
        return "是 RAM 碟（關機就沒了）"
    here = _volume_of(str(DATA_DIR), vols)
    if _is_network_path(str(DATA_DIR)) or (here is not None and here.drive_type == "network"):
        return ""                   # 程式放在網路位置上：本機的碟都是另一顆實體碟
    if here is None:
        return f"讀不到本機的備份在哪一顆硬碟上，{_UNSURE_MARK}是不是另一顆實體硬碟"
    dn_here = (here.extra or {}).get("disk_number")
    dn_there = (v.extra or {}).get("disk_number")
    if dn_here is None or dn_there is None:
        return f"讀不到實體硬碟的編號，{_UNSURE_MARK}是不是另一顆實體硬碟"
    if str(dn_here) == str(dn_there):
        return "跟本機的備份在同一顆實體硬碟上（只是不同的分割區）"
    return ""


def _second_copy_scan(vols: list[Volume]) -> tuple[list[tuple[Volume, str]],
                                                   list[tuple[Volume, str]]]:
    """把在線的碟分成「可以放第二份」與「不能放（附理由）」兩堆。

    不能放的那一堆不列「跟本機同一個磁碟區」與「系統碟」——那是大家都知道的；
    要列的是使用者會以為應該看得到、卻不在清單上的（確認不了、同一顆實體硬碟）。
    """
    ok: list[tuple[Volume, str]] = []
    refused: list[tuple[Volume, str]] = []
    for v in vols:
        why = _second_copy_problem(v.mount, vols)
        if why:
            if why not in ("跟本機的備份在同一個磁碟區上", "在系統碟上"):
                refused.append((v, why))
            continue
        d, _how = disks.match_volume(v)
        name = (f"[{d['disk_id']}] {d['nickname']}" if d is not None
                else f"{v.label or '沒有標籤'}（沒登記的碟）")
        ok.append((v, name))
    return ok, refused


def _second_copy_candidates() -> list[tuple[Volume, str]]:
    """可以放第二份的碟：在線、不是系統碟、**確認過**跟 data 資料夾不在同一顆實體硬碟。"""
    try:
        vols = list_volumes()
    except Exception:
        vols = []
    return _second_copy_scan(vols)[0]


def _explain_second_copy_problem(where: str, why_not: str) -> None:
    ui.error(f"{where} 不能當第二份：{why_not}。")
    if _UNSURE_MARK in why_not:
        ui.info("這多半是 Windows 這一刻沒回應（讀硬碟資訊的 PowerShell 逾時），不是那顆碟有問題。")
        ui.info("等一下再選一次就好；一直這樣的話，把這段畫面原文交給幫你看程式的人。")
    else:
        ui.info("那顆硬碟壞了，兩份會一起沒了，等於沒有第二份。請選另一顆碟。")


def _save_second_copy(where: str, vols: list[Volume] | None = None) -> bool:
    """把第二份的位置綁定（寫識別檔）並記進設定。where="" = 只放本機。

    ★ v0.9.3：所有設定第二份的路（按數字選、自己打路徑、換電腦從外接碟還原後的
      「以後也放那裡嗎」）都經過這裡，「一定要是另一顆實體碟」就在這裡把關。
      以前只有前兩條路檢查——從外接碟還原那條，會把跟 data 同一顆碟上的
      資料夾直接綁成第二份。
    """
    sid = ""
    if where:
        if vols is None:
            try:
                vols = list_volumes()
            except Exception:
                vols = []
        why_not = _second_copy_problem(where, vols)
        if why_not:
            _explain_second_copy_problem(where, why_not)
            ui.pause()
            return False
        try:
            sid = db.bind_second_copy(where)
        except OSError as e:
            ui.error(f"在 {where} 寫不進識別檔：{e}")
            ui.pause()
            return False
    s = load_settings()
    s.setdefault("backup", {})["second_copy_dir"] = where
    s["backup"]["second_copy_id"] = sid
    try:
        save_settings(s)
        load_settings(reload=True)
    except Exception as e:
        ui.error(f"設定存不起來：{e}")
        ui.pause()
        return False
    return True


def _choose_second_copy(test_backup: bool = True) -> None:
    """選「編目備份的第二份」放哪。按數字選碟，不用打路徑。

    以前要自己在 settings.json 打 `E:\\備份`——JSON 裡單一個反斜線就是
    格式錯誤，整份設定讀不懂。而且這個設定現在更要緊：本機舊的備份
    只有在第二份的位置有一模一樣的一份之後才會移開（沒有刪除），
    沒設的話備份會一直留在系統碟上。
    """
    _w, why, cur = db.second_copy_target()
    ui.section("編目備份的第二份")
    ui.info("本機的備份只在系統碟上，系統碟掛掉就跟編目一起沒了。")
    ui.info("第二份放在另一顆碟上：每次備份都會複製一份過去，並且打開來驗過。")
    ui.info("本機舊的備份，要等那顆碟上有一模一樣（逐位元組比對）的一份，才會從本機移開。")
    ui.info("沒有任何一份會被刪掉；那顆碟上的檔案，程式也永遠不會動。")
    ui.info("現在的設定：" + (cur or "（沒有，只放本機）")
            + (f"   ★ {_SECOND_STATUS[why]}" if why in _SECOND_STATUS else ""))
    try:
        _vols = list_volumes()
    except Exception:
        _vols = []
    cands, refused = _second_copy_scan(_vols)
    if refused:
        ui.info("")
        ui.info("這些碟不能選：")
        for v, why in refused:
            ui.info(f"  {v.mount}  {v.label or ''}：{why}")
        if any(_UNSURE_MARK in why for _v, why in refused):
            ui.info("  （「確認不了」多半是 Windows 這一刻沒回應，等一下回到這裡再選一次就好。）")
    if not cands and not refused:
        ui.warn("現在沒看到系統碟以外的碟。先把要放備份的外接碟接上再來選。")
    labels = [f"{v.mount}  {name}   剩 {ui.fmt_size(v.free_bytes)}"
              for v, name in cands]
    labels.append("自己輸入資料夾路徑（例如網路磁碟；資料夾要先建好）")
    labels.append("不要第二份，只放本機（不建議）")
    i = ui.ask_pick(f"放在哪一顆碟？（會在那顆碟上建一個「{SECOND_COPY_FOLDER}」資料夾）",
                    labels)
    if i < 0:
        return
    if i == len(labels) - 1:
        if not ui.ask_yes_no("確定只放本機嗎？系統碟掛掉，編目就沒了。",
                             default=False, cancel=False):
            return
        where = ""
    elif i == len(labels) - 2:
        where = ui.ask_text("資料夾路徑").strip()
        if not where:
            return
        if not os.path.isdir(where):
            ui.error("找不到這個資料夾。請先自己建好再來選——")
            ui.info("程式不會在不確定是哪顆碟的地方建資料夾。")
            ui.pause()
            return
        # 自己打的路徑也要過同一關（以前可以打 C:\ 繞過上面的清單）——
        # 這一關在 _save_second_copy 裡，每一條設定第二份的路都經過它
    else:
        v, _name = cands[i]
        where = os.path.join(v.mount, SECOND_COPY_FOLDER)
        try:
            os.makedirs(where, exist_ok=True)
        except OSError as e:
            ui.error(f"在 {v.mount} 建不了資料夾：{e}")
            ui.pause()
            return
    if not _save_second_copy(where, _vols):
        return
    if not where:
        ui.warn("已改成只放本機。")
        return
    ui.ok(f"已記住：{where}")
    ui.info(f"那個資料夾裡多了一個「{db.SECOND_COPY_MARKER}」——程式靠它確認")
    ui.info("「這裡就是你選的位置」，請不要刪它。")
    ui.info("Windows 的碟機代號會變。之後這顆碟如果換了代號，或那個代號換成了別顆碟，")
    ui.info("備份時會說清楚、這次只放本機（不會放到別顆碟上），回到這裡重選一次就好。")
    if test_backup:
        ui.info("")
        ui.info("現在做一次備份，確認第二份真的放得進去……")
        ok, msg, made = db.backup_catalog(reason="manual")
        if ok and len(made) > 1:
            ui.ok(msg)
        elif ok:
            ui.warn(msg)
        else:
            ui.error(msg)
        ui.pause()


def _external_backup_dirs() -> list[str]:
    """可能放著編目備份的外接資料夾：設定裡的第二份，加上每顆在線碟的
    `diskorg_編目備份`（換了電腦、設定是新的時候，只能靠這個找到）。"""
    out: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        try:
            if not p or not os.path.isdir(p):
                return
            k = os.path.normcase(os.path.realpath(p))
        except OSError:
            return
        if k not in seen:
            seen.add(k)
            out.append(p)

    _add(str((load_settings().get("backup") or {}).get("second_copy_dir") or "").strip())
    try:
        vols = list_volumes()
    except Exception:
        vols = []
    for v in vols:
        _add(os.path.join(v.mount, SECOND_COPY_FOLDER))
    return out


def _all_backups() -> list[dict]:
    """本機與外接碟上的編目備份，新到舊。同名的只列本機那份。

    ★ 舊備份會「搬」到外接碟——如果還原只看本機，搬過去的那些在選單裡
      就再也看不到；系統碟壞了換電腦的時候，本機一份都沒有。
      外接碟上的檔案只會被讀（還原是先複製一份過來），永遠不會被動。
    """
    rows = [dict(b, where="") for b in db.list_backups()]
    seen = {b["name"] for b in rows}
    for d in _external_backup_dirs():
        for b in db.list_backups(folder=d):
            if b["name"] not in seen:
                seen.add(b["name"])
                rows.append(dict(b, where=d))
    rows.sort(key=lambda r: (r["stamp"], r["name"]), reverse=True)
    return rows


def _backup_label(b: dict, c: dict | None) -> str:
    c = c or {}
    ver = c.get("version")
    return (f"{b['name']}   碟 {c.get('disks', '?')} 顆 / 檔案 {c.get('files', 0):,} 筆"
            + ("   （永久保留）" if b.get("keep") else "")
            + (f"   ［在 {b['where']}］" if b.get("where") else "")
            + (f"   ★ 舊版本（v{ver}），還原後會自動升級"
               if ver is not None and ver != db.SCHEMA_VERSION else ""))


def _offer_external_restore() -> bool:
    """這台電腦上沒有編目、也沒有本機備份，而接著的碟上有 diskorg 的編目備份
    → 換了電腦或系統碟壞過。先問要不要從那裡還原。回傳 False = 不要繼續開程式。"""
    try:
        ext = [b for b in _all_backups() if b.get("where")]
    except Exception:
        return True
    rows = []
    for b in ext:
        c = db.backup_counts(b["path"])
        if c is not None and c.get("disks"):
            rows.append((b, c))
            if len(rows) >= 8:
                break
    if not rows:
        return True                     # 真的是第一次用
    ui.title("接著的碟上有編目備份",
             "這台電腦上還沒有編目，但外接碟上找到 diskorg 的編目備份")
    ui.info("如果你是換了電腦、或系統碟壞過，可以從那裡還原——掃過的碟不用重掃。")
    ui.info("外接碟上的備份只會被讀（先複製一份過來再用），不會被動。")
    labels = [_backup_label(b, c) for b, c in rows]
    labels.append("不還原，從空的編目開始（外接碟上的備份不會被動）")
    i = ui.ask_pick("要用哪一份還原？", labels, allow_back=False)
    if i < 0:
        ui.info("好，先不處理，程式關掉。什麼都沒有動。")
        return False
    if i == len(labels) - 1:
        return True
    b, _c = rows[i]
    ok, msg = db.restore_backup(b["path"])
    (ui.ok if ok else ui.error)(msg)
    if not ok:
        ui.info("還原失敗。為了不在錯的狀態下繼續，程式先關掉。")
        ui.pause()
        return False
    where = b["where"]
    if db.second_copy_target()[1] in ("none", "unbound", "missing"):
        # ★ v0.9.3：先確認那裡是另一顆實體碟，才問要不要綁（以前直接問、直接綁——
        #   備份如果是從這台電腦自己的另一個分割區找到的，第二份就綁在同一顆碟上）
        try:
            _vols = list_volumes()
        except Exception:
            _vols = []
        why_not = _second_copy_problem(where, _vols)
        if why_not:
            ui.info(f"（{where}：{why_not}，所以這次先不把它設成以後的第二份；"
                    "之後到「設定 → 編目備份的第二份」再選。）")
        elif ui.ask_yes_no(f"以後編目備份的第二份也放在 {where} 嗎？",
                           default=True, cancel=False):
            # 那個資料夾裡如果已經有識別檔（它本來就是這份編目的第二份），沿用它
            if _save_second_copy(where, _vols):
                ui.ok(f"已記住：{where}")
    return True


def _do_restore() -> None:
    """從備份還原編目。現在這份不會被刪，會移到備份資料夾（永久保留）。
    本機與外接碟上的備份都列（舊的會被搬到外接碟）。"""
    ui.section("還原編目")
    rows = []
    for b in _all_backups():
        c = db.backup_counts(b["path"])
        if c is None:
            continue
        rows.append((b, c))
        if len(rows) >= 20:
            break
    if not rows:
        ui.warn("沒有打得開的備份。")
        ui.pause()
        return
    labels = [_backup_label(b, c) for b, c in rows]
    i = ui.ask_pick("要還原哪一份？", labels)
    if i < 0:
        return
    b, c = rows[i]
    ui.warn("現在的編目會先移到備份資料夾（永久保留，不會刪），再換成這一份。")
    ui.info("這一份之後的掃描結果、爭議區的決定，都會回到這一份當時的樣子。")
    if not ui.ask_yes_no("確定要還原嗎？", default=False):
        return
    ok, msg = db.restore_backup(b["path"])
    (ui.ok if ok else ui.error)(msg)
    try:
        db.init_db()
    except db.SchemaTooNew as e:
        ui.error(str(e))
    ui.pause()


def _do_resignal() -> None:
    """重新萃取分類線索。

    ★ 這件事**不需要重插硬碟**：輸入是第①段碟在線時就存好的 raw_json。
      所以程式更新、多認得一種相機或一種截圖樣式之後，直接重跑就補得回來。
    """
    from . import signals as _sig
    ui.section("重新萃取分類線索")
    ui.info("這會用已經存下來的 metadata 重算「同一裝置／同一批時間／")
    ui.info("截圖」這些線索。**不需要把硬碟插回去。**")
    ui.info("")
    ui.warn("再說一次：這些線索是「觀察」不是「分類決定」。")
    ui.warn("看到「截圖」不代表可以刪——截圖常常是收據、對話紀錄、保單。")
    ui.info("")
    d = None
    if ui.ask_yes_no("只算某一顆碟嗎？（N = 全部）", default=False):
        d = _pick_disk("哪一顆？")
        if d is None:
            ui.info("已取消。")
            return
    try:
        r = scanner.backfill_signals(d["disk_id"] if d is not None else None)
    except Exception as e:
        ui.error(f"萃取失敗：{e}")
        ui.pause()
        return
    ui.ok(f"處理了 {r['files']:,} 個檔案，產生 {r['signals']:,} 條線索。")
    ui.info(f"  認得出裝置的：{r['with_device']:,}")
    ui.info(f"  有時間的：    {r['with_time']:,}")
    for src, n in sorted(r["time_sources"].items(), key=lambda x: -x[1]):
        lbl = _sig.SRC_LABELS.get(src, src)
        line = f"    {lbl}：{n:,}"
        (ui.warn if src == _sig.SRC_MTIME else ui.info)(line)
    if r["time_sources"].get(_sig.SRC_MTIME):
        ui.warn("  檔案修改時間只是備援——複製、解壓、下載都會把它改成「現在」，")
        ui.warn("  所以「同一批時間」的分群不會採用它。")
    ui.info("")
    ui.info("結果在報表的「分類線索」那一區，或匯出 CSV 看明細。")
    ui.pause()


# ================================================================ 規則檔
def menu_rules() -> None:
    while True:
        ui.section("規則檔")
        ui.info(f"排除清單： {EXCLUDE_RULES_PATH}")
        ui.info(f"關鍵字指定：{KEYWORD_RULES_PATH}")
        ui.info("")
        ui.info("這兩個檔案在階段①用不到，但規格要求「按下分配前定好」，")
        ui.info("可以趁掃描的空檔慢慢寫。改完不需要重掃硬碟。")
        c = ui.ask_menu("要做什麼？", [
            ("ex", "用記事本開啟排除清單"),
            ("kw", "用記事本開啟關鍵字指定規則"),
            ("show", "在這裡顯示目前內容"),
        ])
        if c == "0":
            return
        if c == "ex":
            _open_editor(EXCLUDE_RULES_PATH)
        elif c == "kw":
            _open_editor(KEYWORD_RULES_PATH)
        else:
            from .config import explain_text_file_error
            for p in (EXCLUDE_RULES_PATH, KEYWORD_RULES_PATH):
                ui.section(str(p.name))
                try:
                    print(p.read_text(encoding="utf-8-sig"))
                except Exception as e:
                    why, hint = explain_text_file_error(e, f"config\\{p.name}")
                    ui.error(f"讀不懂：{why}")
                    if hint:
                        ui.info(hint)
            ui.pause()


def _open_editor(path) -> None:
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
            ui.info("已用預設程式開啟。改完存檔即可。")
        else:
            ui.info(f"請編輯：{path}")
    except Exception as e:
        ui.error(f"開不起來：{e}")
    ui.pause()


# ================================================================ 環境
def menu_env() -> None:
    tools.clear_cache()
    ui.section("外部工具檢查")
    rows = tools.status_report()
    ui.table(["工具", "狀態", "用途", "位置／版本"],
             [[r["label"], "OK" if r["found"] else "缺", r["purpose"],
               (r["version"] or r["path"])[:60]] for r in rows])

    missing = [r for r in rows if not r["found"]]
    if missing:
        ui.section("缺少的工具 — 安裝指令（在 PowerShell 執行）")
        for r in missing:
            print(f"    {r['label']:<22} {r['install']}")
        ui.info("")
        ui.info("裝完把這個程式關掉重開，或回到這個畫面重新檢查。")
        ui.info("如果裝好了還是抓不到，可以在 config/settings.json 的 "
                "\"tools\" 直接填 exe 的絕對路徑。")
    else:
        ui.ok("全部工具都就緒。")

    ui.section("Python")
    ui.info(f"版本 {sys.version.split()[0]}   {sys.executable}")

    pkgs = [r for r in missing if r["key"] in ("pillow", "pillow_heif")]
    if pkgs and _offer_package_install(pkgs):
        return
    if missing and ui.ask_yes_no("要現在重新檢查一次嗎？", default=False):
        tools.clear_cache()
        menu_env()
        return
    ui.pause()


def _in_program_venv() -> bool:
    """現在是不是用程式資料夾裡的 .venv 在跑（開始.bat 建的那個）。"""
    from .config import ROOT
    try:
        here = os.path.normcase(os.path.realpath(sys.prefix))
        ours = os.path.normcase(os.path.realpath(str(ROOT / ".venv")))
    except OSError:
        return False
    return here == ours and sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def _load_setup_env():
    """scripts/setup_env.py（第一次準備環境用的那支）。找不到回 None。"""
    import importlib.util
    from .config import ROOT
    path = ROOT / "scripts" / "setup_env.py"
    try:
        spec = importlib.util.spec_from_file_location("diskorg_setup_env", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _offer_package_install(rows: list[dict]) -> bool:
    """缺 Pillow／pillow-heif：問要不要現在裝進 .venv。有裝（不管成不成功）回 True。

    ★ v0.9.4：第一次準備環境時沒網路的話，套件會沒裝好；以前要自己開 PowerShell
      打一長串 pip 指令，現在在這裡按 Y 就好。只裝進程式自己的 .venv，
      不碰這台電腦的其他 Python。
    """
    ui.section("缺少的 Python 套件")
    for r in rows:
        ui.info(f"{r['label']}：{r['purpose']}")
    if not _in_program_venv():
        ui.info("")
        ui.info("這次不是從「開始」開的程式（沒有用程式資料夾裡的 .venv），")
        ui.info("所以不在這裡裝。雙擊「開始」開程式，再回到這個畫面就可以裝。")
        return False
    se = _load_setup_env()
    if se is None:
        ui.warn("找不到 scripts\\setup_env.py，沒辦法在這裡裝。")
        return False
    from .config import ROOT
    # tools.status_report() 的 key 是 pillow／pillow_heif，requirements.txt 裡是 pillow／pillow-heif
    keys = {r["key"].replace("_", "-") for r in rows}
    try:
        want = [(spec, name) for spec, name in se.read_requirements(str(ROOT))
                if name in keys]
    except OSError:
        want = []
    if not want:
        ui.warn("requirements.txt 裡找不到這些套件，沒辦法在這裡裝。")
        return False
    if not ui.ask_yes_no("要現在從網路下載，裝進這個資料夾的 .venv 嗎？（大約 1 分鐘）",
                         default=True):
        return False
    from .config import LOG_DIR
    log = se.Log(str(ROOT), log_dir=str(LOG_DIR))
    ui.info("（下面的英文是安裝程式自己的訊息，不用看）")
    tails: dict = {}
    failed = se.install_packages(sys.executable, want, log, tails)
    if failed:
        ui.error("還是沒裝好：" + "、".join(n for _s, n in failed) + "。")
        for line in se.failure_hint(tails):
            ui.info(line)
        ui.info(f"安裝紀錄：{log.shown(str(ROOT))}（找不出原因的話把它傳給我）")
    else:
        ui.ok("裝好了。請關掉程式、再雙擊一次「開始」，新裝的套件才會用上。")
    ui.pause()
    return True


# ================================================================ 設定
def menu_settings() -> None:
    while True:
        s = load_settings(reload=True)
        ui.section("設定")
        ui.table(["項目", "目前值", "說明"], [
            ["縮圖", "開" if s["thumbs"]["enabled"] else "關", "關掉可大幅加快掃描"],
            ["縮圖尺寸", s["thumbs"]["max_edge"], "長邊像素"],
            ["影片抽幀數", s["thumbs"]["video_frames"], "拼成聯絡表給 VLM 看"],
            ["影片縮圖門檻", f'{s["thumbs"]["video_min_mb"]}MB', "小於此不抽縮圖"],
            ["ffprobe", "開" if s["probe"]["ffprobe"] else "關", "影片時長解析度"],
            ["EXIF", "開" if s["probe"]["exif"] else "關", "相機資訊"],
            ["Office 作者", "開" if s["probe"]["office"] else "關", ""],
            ["壓縮檔目錄表", "開" if s["archive"]["enabled"] else "關",
             "規格已確認要做，建議別關"],
            ["全檔雜湊門檻", f'{s["hash"]["full_hash_below_mb"]}MB', "小於此直接算全檔"],
            ["每幾筆存檔", s["scan"]["commit_every"], "越小越耐斷"],
            ["編目備份第二份",
             str((s.get("backup") or {}).get("second_copy_dir") or "") or "（沒有）",
             {"": "可以用", "none": "放另一顆碟；沒有的話系統碟掛掉編目就沒了",
              "missing": "★ 現在找不到（沒接上或代號換了）",
              "unbound": "★ 舊版設定，要重選一次",
              "mismatch": "★ 那裡不是你選的位置，要重選"}.get(
                  db.second_copy_target()[1], "")],
        ])
        c = ui.ask_menu("要改什麼？", [
            ("backup2", "編目備份的第二份放哪（選一顆外接碟）"),
            ("thumb", "縮圖開關"),
            ("thumbsize", "縮圖尺寸"),
            ("probes", "各項探測開關"),
            ("commit", "每幾筆存檔一次"),
            ("file", "直接用記事本編輯 settings.json"),
            ("reset", "還原全部預設值"),
        ])
        if c == "0":
            return
        if c == "backup2":
            _choose_second_copy()
            continue
        if c == "thumb":
            s["thumbs"]["enabled"] = ui.ask_yes_no(
                "要抽縮圖嗎？（階段②本地 VLM 要用；關掉掃描快很多）",
                default=s["thumbs"]["enabled"], cancel=s["thumbs"]["enabled"])
            save_settings(s)
        elif c == "thumbsize":
            v = ui.ask_int("縮圖長邊像素", default=s["thumbs"]["max_edge"],
                           lo=64, hi=2048)
            s["thumbs"]["max_edge"] = v
            save_settings(s)
        elif c == "probes":
            for key, label in (("ffprobe", "ffprobe 影音 metadata"),
                               ("exif", "EXIF 相機資訊"),
                               ("office", "Office/PDF 作者欄位")):
                # Ctrl+C = 不改（cancel=目前的值）。以前 Ctrl+C 回傳 default，
                # 現在 ask_yes_no 的 Ctrl+C 預設是「否」，不傳 cancel 的話
                # 按 Ctrl+C 會把探測關掉——下一顆碟的 metadata 就整批沒了。
                s["probe"][key] = ui.ask_yes_no(f"啟用 {label}？",
                                                default=s["probe"][key],
                                                cancel=s["probe"][key])
            s["archive"]["enabled"] = ui.ask_yes_no(
                "啟用壓縮檔目錄表讀取？（規格 §7 已確認要做）",
                default=s["archive"]["enabled"],
                cancel=s["archive"]["enabled"])
            save_settings(s)
        elif c == "commit":
            v = ui.ask_int("每幾筆寫一次資料庫", default=s["scan"]["commit_every"],
                           lo=10, hi=5000)
            s["scan"]["commit_every"] = v
            save_settings(s)
        elif c == "file":
            _open_editor(SETTINGS_PATH)
        elif c == "reset":
            if ui.ask_yes_no("還原成預設值？", default=False):
                import copy as _copy
                import shutil as _sh
                from datetime import datetime as _dt
                from .config import DEFAULTS
                # 淺拷貝會共用巢狀 dict，之後改設定會污染模組層級的 DEFAULTS
                fresh = _copy.deepcopy(DEFAULTS)
                # ★ 這兩區**不還原**，照原樣保留：
                #   hash   —— 改了抽樣參數，之後算的雜湊就跟編目裡的全部對不上
                #   backup —— 第二份備份的位置、保留份數是「你的環境」不是偏好；
                #             清掉的話備份會默默只剩系統碟那一份
                for keep_sec in ("hash", "backup"):
                    if isinstance(s.get(keep_sec), dict):
                        fresh[keep_sec] = _copy.deepcopy(s[keep_sec])
                old_tools = {k: v for k, v in (s.get("tools") or {}).items() if v}
                if old_tools and ui.ask_yes_no(
                        "你填過的外部工具路徑要保留嗎？", default=True, cancel=True):
                    fresh["tools"].update(old_tools)
                # 還原前的設定另存一份**有時間的**（.bak 只有一代，
                # 下一次存設定就會被蓋掉）
                try:
                    if SETTINGS_PATH.exists():
                        _sh.copy2(SETTINGS_PATH, SETTINGS_PATH.with_name(
                            f"settings.還原前_{_dt.now():%Y%m%d_%H%M%S}.json"))
                except OSError:
                    pass
                save_settings(fresh)
                ui.ok("已還原（雜湊參數與備份設定照原樣保留）。")
                ui.info("原本的設定另存成 config\\settings.還原前_<時間>.json。")
        ui.ok("已儲存。")


# ================================================================ 規則檔範本
_EXCLUDE_TEMPLATE = """\
# 排除清單 —— 規格 §4
#
# 這裡列的檔案「仍然編目、仍然去重、仍然分配位置」，只是鏡像備份時跳過。
# 這是硬覆寫，壓過所有自動判定。
#
# 一行一條規則。# 開頭是註解，空行忽略。
# 支援三種寫法：
#   text:某某字串        → 路徑或檔名包含這串字（不分大小寫）
#   glob:*.iso           → 用萬用字元比對檔名
#   re:^S\\d{2}E\\d{2}     → 正規表示式（進階，會的人再用）
#
# 建議優先用資料夾名而非檔名，因為規格說檔名可能是亂碼。
#
# 範例（請改成你自己的）：
# text:sample
# glob:*.iso
"""

_KEYWORD_TEMPLATE = """\
# 關鍵字指定規則 —— 規格 §5
#
# 某系列有固定關鍵字，直接指定落點，跳過自動分配。
# 目標是 440～560GB 級距的 exFAT 媒體池碟。
#
# 格式：  關鍵字 => 群組名稱
# 例：    ABCD   => 系列A
#
# 待確認事項（規格 §14），先寫在這裡當備忘：
#   1. 比對對象是檔名／資料夾名／路徑任一段？（建議資料夾名）
#   2. 級距內所有碟都滿了要停下報錯還是自動外溢？（建議報錯）
#   3. 實際關鍵字內容
#
# 這個檔案在階段①用不到，等分類階段再填。
"""


def _write_default_rule_files() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not EXCLUDE_RULES_PATH.exists():
        EXCLUDE_RULES_PATH.write_text(_EXCLUDE_TEMPLATE, encoding="utf-8")
    if not KEYWORD_RULES_PATH.exists():
        KEYWORD_RULES_PATH.write_text(_KEYWORD_TEMPLATE, encoding="utf-8")
