#!/usr/bin/env python3
"""v0.9.6 反向驗證（突變）工具：每個新的保護各拆一次，確認測試會失敗，而且是「該失敗的那一項」在失敗。

**這不屬於 run_all.py**——使用者不用跑，是給改程式的人用的（整個流程約 8～9 分鐘）。

    python tests/mutants_v096.py              全部
    python tests/mutants_v096.py --list       只列出清單（編號與說明），不跑
    python tests/mutants_v096.py a.b c.d      只跑這幾個編號

做法（前幾輪踩過的坑都在這裡）：
  * 每個突變都從乾淨的原始碼複製一份新的樹（放在測試沙盒底下），只改一處；
    old 必須剛好出現一次，不然算 BAD-MUTATION（程式碼搬家之後要照「意思」重新對準，
    不能只看字串還在不在）
  * 檔案一律用 newline="" 讀寫（不動換行；.bat 的 CRLF 以前被改壞過）
  * 不寫 .pyc（PYTHONDONTWRITEBYTECODE=1）、複製時不帶 __pycache__（舊的 .pyc 會讓後一道跑到前一道拆壞的程式）
  * 跑 smoke20 + smoke18；任一支結束碼不是 0 就算「抓到」；
    **還要看是不是預期的那一項**：expect 的字串要出現在 FAIL 行或 Traceback 裡，
    否則標成 CAUGHT-OTHER（被別的東西擋住了，要人工看——可能是別的保護遮住了這一道）
  * 沒抓到（SURVIVED）= 測試有洞，補測試，不是改工具讓它「抓到」
  * 每一道跑完檢查複製出來的樹的 data／config／exports 有沒有多出東西；最後再看真正的樹有沒有被動到

結束碼：全部被預期的那一項抓到 = 0；否則 1。
"""
import json
import os
import shutil
import subprocess
import sys
import time

TESTS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(TESTS)
sys.path.insert(0, TESTS)
import _bootstrap  # noqa: E402

WORK = os.path.join(str(_bootstrap.SANDBOX), "mutation_work")
LOG = os.path.join(WORK, "mutants_v096.log")
RES = os.path.join(WORK, "mutants_v096.json")
SUITES = ("smoke20_onebutton.py", "smoke18_firstrun.py")

APP = "diskorg/app.py"
UI = "diskorg/ui.py"
DISKS = "diskorg/disks.py"
INIT = "diskorg/__init__.py"
README = "README.md"

M = []


def m(mid, file, old, new, expect, desc):
    M.append(dict(id=mid, file=file, old=old, new=new, expect=expect, desc=desc))


# ───────────────────────────── A：首頁清單
m("plugged.sys_volume", APP,
  r'''    for v in unknown:
        if disks.is_system_volume(v):
            continue
        entries.append({"kind": "new", "vol": v, "disk": None, "why": ""})''',
  r'''    for v in unknown:
        entries.append({"kind": "new", "vol": v, "disk": None, "why": ""})''',
  ["系統碟不當成新碟", "只插著系統碟"], "系統碟也當新碟列出來")
m("plugged.inactive_as_known", APP,
  r'''"kind": "known" if d["active"] else "inactive"''', r'''"kind": "known"''',
  ["列出：認得的"], "停用的碟當成認得的碟")
m("plugged.online_count", APP,
  r'''return entries, len(known) + len(unknown) + len(suspect)''',
  r'''return entries, len(entries)''', ["在線磁碟區總數照實算"], "在線總數不含系統碟")
m("plugged.no_sort", APP,
  '''    entries.sort(key=lambda e: e["vol"].mount.upper())\n''', '',
  ["依碟機代號排序"], "清單不排序")
m("plugged.suspect_as_known", APP,
  r'''"kind": "suspect", "vol": v, "disk": d, "why": why''',
  r'''"kind": "known", "vol": v, "disk": d, "why": why''',
  ["列出：認得的"], "身分對不上的碟當成認得的")
m("plugged.no_suspects", APP,
  '''    for d, v, why in suspect:
        entries.append({"kind": "suspect", "vol": v, "disk": d, "why": why})
''', '',
  ["列出：認得的"], "身分對不上的碟不列出來")
m("plugged.write_true", APP,
  r'''    known, unknown, suspect = disks.match_online(write=False)''',
  r'''    known, unknown, suspect = disks.match_online()''',
  ["畫出首頁清單是純查詢"], "畫首頁時寫編目")
m("label.done_text", APP,
  r'''return head + "→ 補測新增與有變動的"''', r'''return head + "→ 重掃"''',
  ["認得而且掃完的"], "掃完的碟：標籤不說補測")
m("label.probing", APP,
  '''    if state == "probing":
        return f"探測到一半（還剩 {pend:,} 檔）→ 接著補測"
''', '',
  ["探測到一半的"], "探測到一半的標籤拿掉")
m("label.never", APP,
  '''    if state == "never" and not files:
        return "還沒掃過 → 開始掃描"
''', '',
  ["清單上說"], "從來沒掃的標籤拿掉")
m("label.suspect_text", APP,
  r'''what = "⚠ 身分對不上，不會自動掃（打編號看原因）"''',
  r'''what = "⚠ 身分對不上（打編號看原因）"''',
  ["身分對不上：說不會自動掃"], "身分對不上：標籤不說不會自動掃")
m("label.new_text", APP,
  r'''what = "新碟（第一次見）→ 取名後直接掃"''', r'''what = "新碟"''',
  ["新碟：說第一次見"], "新碟標籤不說明")
m("label.inactive_text", APP,
  r'''what = "已停用（打編號看怎麼重新啟用）"''', r'''what = "（打編號看怎麼重新啟用）"''',
  ["已停用：說已停用"], "停用標籤不說已停用")
m("home.eof_loops", APP,
  '''        if n is None or n == 0:      # Ctrl+C／輸入結束 = 離開，不可以當成重新偵測
            return
        if n == -1:
            continue''',
  '''        if n == 0:
            return
        if n is None or n == -1:
            continue''',
  ["首頁一直轉圈", "不轉圈"], "輸入結束當成重新偵測（無限迴圈）")
m("home.eof_crash", APP,
  '''if n is None or n == 0:      # Ctrl+C／輸入結束 = 離開，不可以當成重新偵測''',
  '''if n == 0:''', ["TypeError"], "輸入結束沒處理（掉進 TypeError）")
m("home.enter_refresh_removed", APP,
  '''        if n == -1:
            continue
        if n == more:''',
  '''        if n == more:''', ["直接按 Enter = 重新偵測"], "Enter 不重新偵測")
m("home.more_off_by_one", APP,
  r'''more = len(entries) + 1''', r'''more = len(entries) + 2''',
  ["編號 1、2 是碟，3 是"], "「更多功能」編號錯一格")
m("home.more_unreachable", APP,
  r'''ui.ask_number("\n  請選擇編號： ", 0, more, empty=-1)''',
  r'''ui.ask_number("\n  請選擇編號： ", 0, more - 1, empty=-1)''',
  ["打「更多功能」的編號"], "選不到「更多功能」")
m("home.zero_rejected", APP,
  r'''ui.ask_number("\n  請選擇編號： ", 0, more, empty=-1)''',
  r'''ui.ask_number("\n  請選擇編號： ", 1, more, empty=-1)''',
  ["打 0 就離開"], "0 不能離開")
m("home.after_more_exit", APP,
  '''        if n == more:
            menu_more()
            continue''',
  '''        if n == more:
            menu_more()
            return''', ["出來又回到首頁"], "更多功能出來後直接離開程式")
m("home.err_uncaught", APP,
  '''        except Exception as e:
            entries, online, err = [], 0, f"{type(e).__name__}: {e}"''',
  '''        except KeyError as e:
            entries, online, err = [], 0, f"{type(e).__name__}: {e}"''',
  ["模擬：列舉磁碟區失敗"], "列舉磁碟區失敗沒接住")
m("home.double_enum", APP, '''        _header(ov, online)\n''', '''        _header(ov)\n''',
  ["一次重繪只列舉一次磁碟區"], "標題又列舉一次")
m("header.ignore_online", APP,
  '''    if online is None:
        online = len(list_volumes())''',
  '''    online = len(list_volumes())''', ["一次重繪只列舉一次磁碟區"], "標題忽略傳進來的在線數")

# ───────────────────────────── B：新碟
m("register.cancel_to_default", APP,
  '''        if nickname is None:
            ui.info("已取消：沒有登記，也沒有掃描。")
            return None''',
  '''        if nickname is None:
            nickname = default''',
  ["在取名那一題按 Ctrl+C"], "取名時 Ctrl+C 照建議名字登記")
m("askname.eof_default", UI,
  '''        if raw is None:
            return None
        raw = raw.strip()''',
  '''        if raw is None:
            return default or None
        raw = raw.strip()''',
  ["Ctrl+C／輸入結束 = None", "在取名那一題按 Ctrl+C"], "ask_name 輸入結束回預設名")
m("askname.no_strip", UI,
  '''        raw = raw.strip()
        if raw:
            return raw
        if default:
            return default''',
  '''        if raw.strip():
            return raw
        if default:
            return default''', ["去掉頭尾空白"], "ask_name 不去頭尾空白")
m("askname.blank_ok", UI,
  '''        if default:
            return default
        error("不能空白。")''',
  '''        if default:
            return default
        return ""''',
  ["說不能空白、再問"], "ask_name 沒預設時空白也收")
m("register.pool_guess", APP, r'''pool = disks.quick_pool(v)''', r'''pool = disks.guess_pool(v)''',
  ["exFAT 的新碟歸「未指定」"], "新碟池照 guess_pool（exFAT → 媒體池）")
m("quickpool.media", DISKS,
  r'''    return "main" if (vol.filesystem or "").upper() == "NTFS" else "unassigned"''',
  r'''    return guess_pool(vol)''', ["一鍵登記的池只會是"], "quick_pool 回 guess_pool")
m("register.dup_nickname", APP,
  '''        if disks.get_by_nickname(nickname) is None:
            break
        ui.error("這個名字已經用過了。")
        default = disks.suggested_nickname(v)''',
  '''        break''', ["名字重複：說已經用過"], "不檢查名字重複")
m("register.portable", APP, r'''is_portable=disks.guess_portable(v),''', r'''is_portable=False,''',
  ["隨身碟自動判斷"], "新碟一律不當隨身碟")
m("go.new_no_scan", APP,
  '''        _quick_scan(d, cur["vol"])
    else:''', '''        pass
    else:''', ["打 1、再按一下 Enter"], "登記完不掃")
m("register.fail_uncaught", APP,
  '''    except Exception as ex:
        ui.error(f"登記沒成功：{type(ex).__name__}: {ex}")''',
  '''    except KeyError as ex:
        ui.error(f"登記沒成功：{type(ex).__name__}: {ex}")''',
  ["模擬：登記失敗"], "登記失敗沒接住")
m("register.guid_warn_removed", APP,
  r'''if not (d["volume_guid"] or "") and not (d["disk_serial"] or ""):''', r'''if False:''',
  ["讀不到磁碟區 GUID"], "讀不到 GUID 不提醒")
m("still.new_sysvol", APP,
  r'''if _same_volume(v, e["vol"]) and not disks.is_system_volume(v):''',
  r'''if _same_volume(v, e["vol"]):''', ["清單上的「新碟」若這一刻其實是系統碟"],
  "重新比對時放行系統碟")

# ───────────────────────────── C：認得的碟
m("scan.do_walk_false", APP, r'''scanner.scan(did, v.mount, do_walk=True,''',
  r'''scanner.scan(did, v.mount, do_walk=False,''',
  ["掃的是完整掃描", "只補測「新增的 2 個"], "不重新走訪")
m("scan.do_probe_false", APP, r'''do_probe=True,
                           retry_partial=True)''', r'''do_probe=False,
                           retry_partial=True)''',
  ["掃的是完整掃描"], "不探測")
m("scan.retry_partial_false", APP,
  '''retry_partial=True)
    except Exception as ex:
        ui.error(f"掃描出錯：{ex}")''',
  '''retry_partial=False)
    except Exception as ex:
        ui.error(f"掃描出錯：{ex}")''', ["掃的是完整掃描"], "不補測 partial")
m("scan.no_snapshot", APP, r'''ui.ok(f"快照：{report.export_disk_snapshot(did)}")''',
  r'''ui.ok("快照：略")''', ["掃完自動存快照"], "掃完不存快照")
m("scan.always_pause", APP,
  '''        if _scan_has_news(res):
            ui.pause()''', '''        ui.pause()''', ["沒有要注意的事"], "掃完一律停下來")
m("scan.never_pause", APP,
  '''        if _scan_has_news(res):
            ui.pause()''', '''        if False:
            ui.pause()''', ["有檔案不見了 = 有要注意的事"], "有要注意的事也不停")
m("news.drop_gone", APP, r''' or w.get("gone")''', '', ["有檔案不見了 = 有要注意的事", "六種各自"],
  "找不到的檔案不算要注意")
m("news.drop_bad_rows", APP, r'''bool(w.get("bad_rows") or w.get("dir_errors")''',
  r'''bool(w.get("dir_errors")''', ["六種各自"], "寫不進資料庫的檔案不算要注意")
m("news.drop_dir_errors", APP, r'''w.get("dir_errors") or w.get("gone")''', r'''w.get("gone")''',
  ["六種各自"], "打不開的目錄不算要注意")
m("news.drop_partial", APP, r'''or p.get("partial") or p.get("silent_changes")''',
  r'''or p.get("silent_changes")''', ["六種各自"], "探測一半不算要注意")
m("news.drop_silent", APP, r'''or p.get("silent_changes") or p.get("failed"))''',
  r'''or p.get("failed"))''', ["六種各自"], "內容偷偷變了不算要注意")
m("news.drop_failed", APP, r''' or p.get("failed"))''', r''')''', ["六種各自"],
  "探測失敗不算要注意")
m("news.always_true", APP, r'''    return bool(w.get("bad_rows")''', r'''    return True or bool(w.get("bad_rows")''',
  ["六種各自", "沒有要注意的事"], "一律要注意")
m("health.removed", APP,
  '''    try:
        _auto_health_check(d, v, ask_on_danger=False)
    except KeyboardInterrupt:''', '''    try:
        pass
    except KeyboardInterrupt:''', ["掃描前自動讀健康", "一鍵呼叫健康檢查時明確傳"],
  "一鍵不讀健康")
m("health.ask_true", APP, r'''_auto_health_check(d, v, ask_on_danger=False)''',
  r'''_auto_health_check(d, v, ask_on_danger=True)''',
  ["一鍵呼叫健康檢查時明確傳", "ask_yes_no 被呼叫了"], "一鍵的危險判定會問")
m("health.ignore_flag", APP, r'''if ask_on_danger and not ui.ask_yes_no(''', r'''if not ui.ask_yes_no(''',
  ["ask_yes_no 被呼叫了"], "危險判定一律問（忽略 ask_on_danger）")
m("health.never_ask", APP, r'''if ask_on_danger and not ui.ask_yes_no(''', r'''if False and not ui.ask_yes_no(''',
  ["舊的「掃描硬碟」選單沒變"], "舊選單的危險判定也不問了")
m("scan.state_msg_removed", APP, r'''if (d["scan_state"] or "never") != "done":''', r'''if False:''',
  ["上次中斷的碟"], "不說上次的狀態")
m("scan.missing_tools_removed", APP, '''    if missing:
        ui.warn("這些工具沒找到，對應的 metadata 這次會缺：''', '''    if False:
        ui.warn("這些工具沒找到，對應的 metadata 這次會缺：''', ["缺工具"], "缺工具不提醒")
m("scan.err_uncaught", APP, '''    except Exception as ex:
        ui.error(f"掃描出錯：{ex}")''', '''    except KeyError as ex:
        ui.error(f"掃描出錯：{ex}")''', ["模擬：掃描炸了"], "掃描出錯沒接住")
m("scan.trusted_always", APP,
  '''    if d2 and policy.disk_is_scan_trusted(d2)[0]:
        ui.ok("這顆碟掃完了。")
        try:
            ui.ok(f"快照：{report.export_disk_snapshot(did)}")''',
  '''    if True:
        ui.ok("這顆碟掃完了。")
        try:
            ui.ok(f"快照：{report.export_disk_snapshot(did)}")''',
  ["這趟沒有掃到「已完成」"], "沒掃完也說掃完了")
m("scan.eject_advice_gone", APP, r'''if (v.filesystem or "").upper() in ("EXFAT", "FAT32", "FAT"):''',
  r'''if False:''', ["exFAT：掃完提醒用"], "exFAT 不提醒安全移除")
m("scan.eject_advice_always", APP, r'''if (v.filesystem or "").upper() in ("EXFAT", "FAT32", "FAT"):''',
  r'''if True:''', ["NTFS：掃完說"], "NTFS 也叫人安全移除")

# ───────────────────────────── D：安全
m("go.skip_still_there", APP, '''        cur = _still_there(e)\n''',
  '''        cur = {"vol": e["vol"], "disk": e["disk"], "why": e["why"]}\n''',
  ["清單畫好之後那個位置換成別顆碟：不掃"], "不重新比對")
m("go.cur_none_continue", APP,
  '''    if cur is None:
        ui.warn("插著的碟剛才變了（拔掉了，或換了一顆）。請看一下新的清單再選。")
        return''',
  '''    if cur is None:
        ui.warn("插著的碟剛才變了（拔掉了，或換了一顆）。請看一下新的清單再選。")
        cur = {"vol": e["vol"], "disk": e["disk"], "why": e["why"]}''',
  ["清單畫好之後那個位置換成別顆碟：不掃"], "說碟變了卻照掃")
m("go.enum_err_swallowed", APP,
  '''    except Exception as ex:
        ui.error(f"讀不到目前插著的磁碟區（{type(ex).__name__}: {ex}）。這次不掃。")
        return''',
  '''    except Exception as ex:
        cur = None''', ["按下去的那一刻列舉磁碟區失敗"], "列舉失敗說成碟變了")
m("go.inactive_removed", APP,
  '''    if kind == "inactive":
        d = e["disk"]
        ui.section(f"[{d['disk_id']}] {d['nickname']}   {e['vol'].mount}")
        ui.warn("這顆碟被你停用了，所以首頁不掃它。")
        ui.info("要用它：更多功能 → 1) 硬碟管理 → 停用或重新啟用硬碟。")
        ui.pause()
        return
''', '', ["停用的碟：不掃、說怎麼重新啟用"], "停用的碟沒擋")
m("same.no_capacity", APP,
  '''    ca, cb = int(a.capacity_bytes or 0), int(b.capacity_bytes or 0)
    if ca and cb and ca != cb:
        return False
''', '', ["清單畫好之後換成第三顆碟", "「同一顆」的判斷規則"], "不比容量")
m("same.no_diskserial", APP, r'''return not (sa and sb and sa != sb)''', r'''return True''',
  ["只有「實體碟序號」不同"], "不比實體碟序號")
m("same.unreadable_is_diff", APP, r'''return not (sa and sb and sa != sb)''', r'''return sa == sb''',
  ["讀不到實體碟序號（PowerShell 逾時）"], "讀不到實體碟序號算不同（假警報）")
m("same.cap_unreadable_is_diff", APP, r'''if ca and cb and ca != cb:''', r'''if ca != cb:''',
  ["「同一顆」的判斷規則"], "讀不到容量算不同（假警報）")
m("same.no_mount", APP, r'''if a.mount != b.mount or a.serial != b.serial:''', r'''if a.serial != b.serial:''',
  ["碟機代號變了", "「同一顆」的判斷規則"], "不比碟機代號")
m("same.no_serial", APP, r'''if a.mount != b.mount or a.serial != b.serial:''', r'''if a.mount != b.mount:''',
  ["清單畫好之後那個位置換成別顆碟", "「同一顆」的判斷規則"], "不比卷序號")
m("same.no_fs", APP,
  '''    if (a.filesystem or "") != (b.filesystem or ""):
        return False
''', '', ["「同一顆」的判斷規則"], "不比檔案系統")
m("still.no_suspect_branch", APP,
  '''    if e["kind"] == "suspect":
        for d, v, why in suspect:
            if d["disk_id"] == e["disk"]["disk_id"] and _same_volume(v, e["vol"]):
                return {"vol": v, "disk": d, "why": why}
        return None
''', '', ["身分對不上的碟：不自動掃"], "重新比對不認身分對不上的碟")
m("still.known_no_same", APP,
  '''            if d["disk_id"] == e["disk"]["disk_id"] and _same_volume(v, e["vol"]):
                return {"vol": v, "disk": d, "why": ""}''',
  '''            if d["disk_id"] == e["disk"]["disk_id"]:
                return {"vol": v, "disk": d, "why": ""}''',
  ["碟機代號變了", "只有「實體碟序號」不同"], "認得的碟只比 disk_id，不比磁碟區")
m("still.suspect_no_same", APP,
  '''            if d["disk_id"] == e["disk"]["disk_id"] and _same_volume(v, e["vol"]):
                return {"vol": v, "disk": d, "why": why}''',
  '''            if d["disk_id"] == e["disk"]["disk_id"]:
                return {"vol": v, "disk": d, "why": why}''',
  ["清單畫好之後換成第三顆碟"], "身分對不上的碟只比 disk_id")
m("suspect.autoscan", APP,
  '''        ui.info("回到首頁，再打一次它的編號就會開始掃。")
''', '''        ui.info("回到首頁，再打一次它的編號就會開始掃。")
        _quick_scan(d, v)
''', ["使用者明說「就是同一顆」"], "確認身分後直接開掃")
m("suspect.default_true", APP,
  '''    if ui.ask_yes_no("確認這就是同一顆碟，用現在讀到的資料更新登記？",
                     default=False):''',
  '''    if ui.ask_yes_no("確認這就是同一顆碟，用現在讀到的資料更新登記？",
                     default=True):''', ["直接按 Enter = 否", "預設 N"], "確認身分的預設答案是 Y")

m("more.swap", APP,
  '''            "disks": menu_disks,
            "scan": menu_scan,''',
  '''            "disks": menu_scan,
            "scan": menu_disks,''',
  ["「更多功能」每個編號都接到"], "更多功能：兩個項目接反了")
m("more.missing_key", APP, '''            "rules": menu_rules,\n''', '',
  ["「更多功能」每個編號都接到", "KeyError"], "更多功能：少接一個項目")
m("main.no_bye", APP, '''    print("\\n  掰掰。\\n")\n''', '',
  ["整支 main() 走一遍"], "main() 不說掰掰")
m("oldscan.no_result", APP,
  '''    _print_scan_result(res, time.time() - t0)

    d2 = disks.get_disk(d["disk_id"])''',
  '''    d2 = disks.get_disk(d["disk_id"])''',
  ["舊選單「完整掃描」"], "舊選單：不畫結果")
m("oldscan.retry_partial", APP,
  '''retry_partial=(c in ("full", "probe")))''', '''retry_partial=False)''',
  ["舊選單「完整掃描」", "舊選單「只補探測」"], "舊選單：完整掃描不補測 partial")
m("oldscan.do_walk", APP,
  '''do_walk=(c in ("full", "walk")),''', '''do_walk=True,''',
  ["舊選單「只補探測」"], "舊選單：只補探測也走訪")
m("oldscan.do_probe", APP,
  '''do_probe=(c in ("full", "probe")),''', '''do_probe=True,''',
  ["舊選單「只走訪目錄」"], "舊選單：只走訪也探測")
m("resolve.wrapper_no_call", APP,
  '''        d, v, why = suspect[i]
        _resolve_one_suspect(d, v, why)''',
  '''        d, v, why = suspect[i]''',
  ["舊的「偵測並登記」"], "舊的多選版：選了不處理")
m("health.default_false", APP,
  '''def _auto_health_check(d, v: Volume, ask_on_danger: bool = True) -> bool:''',
  '''def _auto_health_check(d, v: Volume, ask_on_danger: bool = False) -> bool:''',
  ["舊的「掃描硬碟」選單沒變"], "舊選單的危險判定預設不問")
m("report.note_old_wording", "diskorg/report.py",
  r''''「更多功能 → 4) 硬碟健康檢查」跑一次，或直接在首頁打碟的編號開始掃描''''',
  r''''主選單的「硬碟健康檢查」跑一次，或直接開始掃描''''',
  ["HTML 報表裡「還沒做過健康檢查」"], "報表叫人去「主選單」做健康檢查")
m("setup.pause_text", "scripts/setup_env.py", r'''pause("按 Enter 進入程式……")''',
  r'''pause("按 Enter 進入程式主選單……")''', ["按 Enter（=Y）：建 .venv"],
  "準備好之後還說「進入程式主選單」")
# ───────────────────────────── ask_number
m("number.len_limit", UI,
  r'''if raw.isdecimal() and len(raw) <= 6 and lo <= int(raw) <= hi:''',
  r'''if raw.isdecimal() and lo <= int(raw) <= hi:''', ["超長的數字", "Exceeds the limit"],
  "拿掉數字長度上限")
m("number.no_upper", UI,
  r'''if raw.isdecimal() and len(raw) <= 6 and lo <= int(raw) <= hi:''',
  r'''if raw.isdecimal() and len(raw) <= 6 and lo <= int(raw):''', ["上下限都檢查", "超出範圍"], "不檢查上限")
m("number.no_lower", UI,
  r'''if raw.isdecimal() and len(raw) <= 6 and lo <= int(raw) <= hi:''',
  r'''if raw.isdecimal() and len(raw) <= 6 and int(raw) <= hi:''', ["上下限都檢查"],
  "不檢查下限")
m("number.eof_empty", UI,
  '''        raw = _input_line(prompt)
        if raw is None:
            return None
        raw = _norm(raw)''',
  '''        raw = _input_line(prompt)
        if raw is None:
            return empty
        raw = _norm(raw)''', ["首頁一直轉圈", "不轉圈"], "ask_number 輸入結束回 empty")
m("number.no_norm", UI,
  '''        raw = _norm(raw)
        if not raw:
            if empty is not None:''',
  '''        raw = raw.strip()
        if not raw:
            if empty is not None:''', ["「²」"], "ask_number 不轉全形（NFKC）")
m("number.empty_always", UI,
  '''        if not raw:
            if empty is not None:
                return empty
            error("請輸入編號。")
            continue''',
  '''        if not raw:
            return empty''', ["沒給 empty：空白不接受"], "ask_number 沒給 empty 也收空白")
m("number.isdigit", UI, r'''if raw.isdecimal() and len(raw) <= 6''', r'''if raw.isdigit() and len(raw) <= 6''',
  ["➀"], "isdecimal 換回 isdigit（「➀」這種字會讓 int() 出錯）")

# ───────────────────────────── 導覽與提示
m("main.menu_more", APP,
  '''    try:
        _home()
    except KeyboardInterrupt:''', '''    try:
        menu_more()
    except KeyboardInterrupt:''', ["main() 進的是首頁"], "啟動後直接進更多功能")
m("more.back_label", APP, r'''choice = ui.ask_menu("更多功能", MAIN_MENU, back_label="回首頁")''',
  r'''choice = ui.ask_menu("更多功能", MAIN_MENU, back_label="離開")''',
  ["main() 進的是首頁；整份舊主選單"], "更多功能的 0 寫成離開")
m("menu_no.old_format", APP, r'''return f"更多功能 → {[k for k, _l in MAIN_MENU].index(key) + 1})"''',
  r'''return f"主選單 {[k for k, _l in MAIN_MENU].index(key) + 1})"''',
  ["提示裡的選單位置寫成", "第一次：環境檢查"], "提示寫回「主選單 N」")
m("steps.auto_health_cond", APP, r'''if unchecked and not auto_health:''', r'''if unchecked:''',
  ["只剩「還有 1 顆沒掃完」"], "自動讀健康開著也叫人去手動檢查")
m("steps.noactive_text", APP, r'''"接上要整理的碟，在下面的清單打它的編號 —— "''',
  r'''"到「硬碟管理」登記要整理的碟 —— "''', ["第一次：環境檢查"], "第一次的提示不是新流程")
m("steps.unscanned_text", APP, r'''"把它接上，在下面的清單打它的編號就會接著掃"''',
  r'''"到「掃描硬碟」選它"''', ["只剩「還有 1 顆沒掃完」"], "沒掃完的提示不是新流程")
m("version.bump", INIT, r'''__version__ = "0.9.6"''', r'''__version__ = "0.9.7"''',
  ["README 裡的畫面跟程式現在的版本一樣"], "版本號改了，README 沒跟上")
m("readme.menu_line", README, r'''8) 環境檢查（外部工具）''', r'''8) 環境檢查''',
  ["README 裡的「更多功能」就是程式現在的選單"], "README 的選單跟程式不一致")
m("readme.home_text", README, r'''更多功能（報表、爭議區、設定、手動編輯硬碟…）''', r'''更多功能''',
  ["README 的首頁畫面"], "README 的首頁畫面跟程式不一致")


# ───────────────────────────── 執行
def listing(root):
    out = {}
    for sub in ("data", "config", "exports"):
        p = os.path.join(root, sub)
        out[sub] = sorted(os.listdir(p)) if os.path.isdir(p) else None
    return out


def run_suite(tree, name):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run([sys.executable, os.path.join(tree, "tests", name)], cwd=tree,
                           capture_output=True, text=True, timeout=240, env=env,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        return 124, "TIMEOUT\n" + str(e.stdout or "")[-500:]


def main():
    args = sys.argv[1:]
    if "--list" in args:
        for mu in M:
            print(f"{mu['id']:28s} {mu['file']:18s} {mu['desc']}")
        print(f"共 {len(M)} 個")
        return 0
    only = set(args)
    unknown = only - {mu["id"] for mu in M}
    if unknown:
        print("沒有這些編號：", ", ".join(sorted(unknown)))
        return 2
    os.makedirs(WORK, exist_ok=True)
    base_list = listing(SRC)
    results = []
    open(LOG, "w", encoding="utf-8").close()
    t_all = time.time()
    for i, mu in enumerate(M, 1):
        if only and mu["id"] not in only:
            continue
        tree = os.path.join(WORK, "tree")
        shutil.rmtree(tree, ignore_errors=True)
        shutil.copytree(SRC, tree, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        p = os.path.join(tree, *mu["file"].split("/"))
        with open(p, encoding="utf-8", newline="") as f:
            src = f.read()
        n = src.count(mu["old"])
        rec = dict(id=mu["id"], desc=mu["desc"], file=mu["file"])
        if n != 1:
            rec.update(status="BAD-MUTATION", detail=f"old 出現 {n} 次")
        else:
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(src.replace(mu["old"], mu["new"]))
            codes, fails, tbs, crashed = {}, [], [], False
            t0 = time.time()
            for name in SUITES:
                code, out = run_suite(tree, name)
                codes[name] = code
                fails += [ln.strip() for ln in out.splitlines() if ln.startswith("  FAIL")]
                if "Traceback" in out or out.startswith("TIMEOUT"):
                    crashed = True
                    tbs.append(out[out.find("Traceback"):] if "Traceback" in out else out)
            hay = "\n".join(fails) + "\n" + "\n".join(tbs)
            caught = any(c != 0 for c in codes.values())
            intended = any(e in hay for e in mu["expect"])
            after = listing(tree)
            leak = {k: v for k, v in after.items() if v != base_list[k]}
            status = ("SURVIVED" if not caught else
                      "CAUGHT" if intended else "CAUGHT-OTHER")
            rec.update(status=status, codes=codes, crashed=crashed, n_fail=len(fails),
                       fails=[x[:150] for x in fails[:6]], leak=leak,
                       secs=round(time.time() - t0, 1),
                       tb=(tbs[0].strip().splitlines()[-1][:200] if tbs else ""))
        results.append(rec)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[{i:3d}/{len(M)}] {rec['status']:13s} {mu['id']}", flush=True)
    shutil.rmtree(os.path.join(WORK, "tree"), ignore_errors=True)
    with open(RES, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    tot = len(results)
    by = {}
    for r in results:
        by.setdefault(r["status"], []).append(r["id"])
    print("=" * 70)
    for k, v in by.items():
        print(f"{k}: {len(v)}")
    for k in ("SURVIVED", "CAUGHT-OTHER", "BAD-MUTATION"):
        for i_ in by.get(k, []):
            print(f"  {k}: {i_}")
    leaks = [r["id"] for r in results if r.get("leak")]
    print(f"漏到真資料夾的：{leaks or '無'}")
    same = listing(SRC) == base_list
    print(f"共 {tot} 個突變，{round(time.time() - t_all)} 秒；真正的 data／config／exports 前後："
          f"{'一樣' if same else '不一樣！'}")
    ok = (not [r for r in results if r["status"] != "CAUGHT"]) and not leaks and same
    print("全部被預期的那一項抓到。" if ok else "有沒被預期的那一項抓到的——看上面。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
