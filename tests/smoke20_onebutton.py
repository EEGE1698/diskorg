"""v0.9.6：首頁「選碟一鍵」。

使用者實測 v0.9.5 後的要求：
  「步驟還是好多，請簡化成首頁選完硬碟一顆按鈕直接檢查是否有讀取過，有就補測全部不重複檔，
   沒有就讓我取名直接開始，不要選一堆 Y 跟 N」

每一段都是「做不到這件事就算沒做完」，拆掉對應的程式會失敗：
  A 首頁列出插著的碟：編號、狀態說明、系統碟不列、Enter 重新偵測、0 離開、輸入結束不轉圈
  B 沒見過的碟：只問名字（Enter = 建議名字）、安全的預設值（絕不是媒體池）、登記後直接掃、
    Ctrl+C 取消就什麼都不做
  C 認得的碟：零提問、重新走訪、只補測新的／有變動的／沒測完的（測過沒變的不重做）、
    快照自動存
  D 安全：清單過期（換碟／拔碟）不登記不掃、身分對不上的不自動掃（唯一還會問的一題）、
    停用的碟不掃
  E 健康檢查在一鍵裡自動做，危險判定只提醒不問；舊的「掃描硬碟」選單照舊會問
  F 結構：這條路上沒有 Y/N／選池／選模式（AST）、「更多功能」裡沒有少任何東西
  G ask_name／ask_number：取消回 None、上下限、全形、超長、isdecimal（放在最前面跑）
  H 更多功能裡舊的「掃描硬碟」選單：這一版抽出共用的結果畫面，以前整條路沒有任何測試

測試自己的陷阱（Spin／YNAsked）一律用 BaseException：程式裡很多 `except Exception`
會把一般例外吞掉，吞掉的話「轉圈」會變成測試卡死、而不是失敗（變異檢查實測過）。
"""
from __future__ import annotations

import ast
import builtins
import io
import os
import shutil
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("onebutton")
from diskorg import (app, db, disks, health, scanner, tools, ui,  # noqa: E402
                     volumes)

_ck = _bootstrap.Checker("=" * 70 + "\nsmoke20：首頁選碟一鍵（v0.9.6）")


def ck(name, cond, extra=""):
    """畫面很長的 extra 只在失敗時印。"""
    return _ck(name, cond, "" if cond else extra)


ck.section = _ck.section
ck.finish = _ck.finish
config.ensure_dirs()
# 假硬碟是暫存資料夾，在 Windows 上位於 C:。假的「系統碟」用另一個代號，才不會把假硬碟全當成系統碟
os.environ["SystemDrive"] = "S:"
s0 = config.load_settings()
s0["thumbs"]["enabled"] = False
config.save_settings(s0)
db.init_db()
SB = str(_bootstrap.SANDBOX)
ROOT = _bootstrap.ROOT


# ───────────────────────────────────────────────────────── 小工具
class Patch:
    def __init__(self, *triples):
        self.t, self.old = triples, []

    def __enter__(self):
        for obj, name, val in self.t:
            self.old.append((obj, name, getattr(obj, name)))
            setattr(obj, name, val)
        return self

    def __exit__(self, *a):
        for obj, name, val in reversed(self.old):
            setattr(obj, name, val)


def put(root, rel, data: bytes):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


def vol(mount, serial, fs="NTFS", label="", cap=10 ** 12, dtype="removable"):
    return volumes.Volume(mount=mount, label=label, serial=serial, filesystem=fs,
                          drive_type=dtype, capacity_bytes=cap, free_bytes=cap // 10,
                          bus_type="USB" if dtype == "removable" else "")


class Spin(BaseException):
    """輸入用完（Ctrl+C／輸入結束）之後，程式還在一直要輸入 = 在轉圈。

    ★ 用 BaseException：程式裡很多地方有 `except Exception`（首頁重繪就有），
      一般的例外會被它吞掉，測試自己就變成無窮迴圈——變異檢查實測過：把「輸入結束 = 離開」
      拆掉，測試是卡死 240 秒，不是失敗。"""


class YNAsked(BaseException):
    """一鍵這條路上被問了 Y/N（同上，用 BaseException 才不會被吞掉）。"""


EVENTS: list = []       # 轉圈、被問了不該問的 Y/N——最後有一項統一檢查它是空的
MAX_EOF = 40            # 輸入用完之後，最多容許要幾次輸入（正常的程式 1～2 次就離開了）


def run(fn, *a, inputs=(), **kw):
    """餵輸入、收畫面。回傳 (回傳值, 畫面, 問過的提示列表)。輸入用完 = EOF（Ctrl+C／結束）。"""
    feed, asked, eofs = list(inputs), [], [0]
    real = builtins.input

    def fake(prompt=""):
        asked.append(prompt)
        print(prompt, end="")
        if not feed:
            eofs[0] += 1
            if eofs[0] > MAX_EOF:
                raise Spin(f"{getattr(fn, '__name__', fn)}：輸入結束之後還在一直要輸入（轉圈）")
            raise EOFError
        return feed.pop(0)

    buf = io.StringIO()
    builtins.input = fake
    rv = None
    try:
        with redirect_stdout(buf):
            rv = fn(*a, **kw)
    except (Spin, YNAsked) as ex:
        EVENTS.append(str(ex))
        buf.write(f"\n<<{ex}>>\n")
    finally:
        builtins.input = real
    return rv, buf.getvalue(), asked


def has_yn(asked) -> bool:
    return any(("[Y/n]" in p or "[y/N]" in p or "[y/n]" in p) for p in asked)


def boom_yn(*a, **k):
    raise YNAsked("ask_yes_no 被呼叫了：一鍵這條路上不可以有 Y/N")


PLUGGED: list = []
SCANS: list = []        # scanner.scan 的呼叫紀錄
PROBED: list = []       # _probe_one 真的探測過的檔
HEALTH_CALLS: list = []
HEALTH = {"verdict": "good", "reasons": [], "raise": None}

_real_scan = scanner.scan
_real_probe = scanner._probe_one


def spy_scan(disk_id, mount, **kw):
    SCANS.append((disk_id, mount, dict(kw)))
    return _real_scan(disk_id, mount, **kw)


def spy_probe(disk_id, fid, abs_path, rel, *a, **k):
    PROBED.append(rel)
    return _real_probe(disk_id, fid, abs_path, rel, *a, **k)


def fake_health(disk_id, mount=None, quiet=False):
    HEALTH_CALLS.append(disk_id)
    if HEALTH["raise"] is not None:
        raise HEALTH["raise"]
    return {"verdict": HEALTH["verdict"], "reasons": list(HEALTH["reasons"])}


BASE = (
    (disks, "list_volumes", lambda: list(PLUGGED)),
    (app, "list_volumes", lambda: list(PLUGGED)),
    (tools, "have", lambda k: True),
    (tools, "have_pillow", lambda: True),
    (tools, "have_heif", lambda: True),
    (scanner, "scan", spy_scan),
    (scanner, "_probe_one", spy_probe),
    (health, "check_disk", fake_health),
    (health, "delta", lambda disk_id: {}),
)


def reset_spies():
    SCANS.clear()
    PROBED.clear()
    HEALTH_CALLS.clear()
    HEALTH.update(verdict="good", reasons=[])
    HEALTH["raise"] = None


def make_tree(tag, n=8):
    root = os.path.join(SB, tag)
    shutil.rmtree(root, ignore_errors=True)
    for i in range(n):
        put(root, f"d{i % 2}/f{i}.txt", (f"內容{i}" * (i + 3)).encode("utf-8"))
    return root


def n_disks():
    return db.scalar("SELECT COUNT(*) FROM disk", (), 0)


def n_files(did):
    return db.scalar("SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NULL",
                     (did,), 0)


# ═════════════════════════════════════════════ G：兩個小輸入函式（放最前面）
# 這兩個函式壞了，後面每一段都會跟著壞（首頁、取名都靠它們）；先驗它們，
# 出問題時最先看到的就是這一段，不是後面某一段的連鎖失敗。
ck.section("G) ask_name／ask_number")
_r, _o, _a = run(ui.ask_name, "名字", "預設名", inputs=[""])
ck("ask_name：Enter = 預設", _r == "預設名")
_r, _o, _a = run(ui.ask_name, "名字", "預設名", inputs=["  小明  "])
ck("  打了字：去掉頭尾空白", _r == "小明")
_r, _o, _a = run(ui.ask_name, "名字", "預設名", inputs=[])
ck("★ Ctrl+C／輸入結束 = None（取消），不是預設名（ask_text 是回預設）", _r is None)
_r, out, _a = run(ui.ask_name, "名字", "", inputs=["", "有字了"])
ck("  沒有預設又打空白：說不能空白、再問", _r == "有字了" and "不能空白" in out)
_r, out, _a = run(ui.ask_number, "x ", 0, 3, inputs=["5", "-1", "abc", "²"])
ck("ask_number：超出範圍、負數、文字都被拒絕且不出錯；「²」跟其他選單一樣轉成 2 收下",
   _r == 2 and out.count("沒有這個編號") == 3, out)
_r, out, _a = run(ui.ask_number, "x ", 0, 3, inputs=["９" * 5000, "1"])
ck("  超長的數字：被拒絕，不會出錯（Python 3.11 起 int() 對超過 4300 位的字串會丟例外）",
   _r == 1 and "沒有這個編號" in out)
_r, out, _a = run(ui.ask_number, "x ", 0, 3, inputs=["", "1"])
ck("  沒給 empty：空白不接受", _r == 1 and "請輸入編號" in out)
_r, _o, _a = run(ui.ask_number, "x ", 0, 3, empty=-1, inputs=[""])
ck("  給了 empty：Enter 回傳 empty", _r == -1)
_r, _o, _a = run(ui.ask_number, "x ", 0, 3, inputs=[])
ck("  輸入結束 = None（呼叫端要當成離開）", _r is None)
_r, _o, _a = run(ui.ask_number, "x ", 0, 3, inputs=["３"])
ck("  全形數字照常認得", _r == 3)
_r, out, _a = run(ui.ask_number, "x ", 2, 5, inputs=["1", "6", "3"])
ck("  上下限都檢查：lo=2、hi=5 時，打 1 與打 6 都被拒絕，打 3 收下",
   _r == 3 and out.count("沒有這個編號") == 2, out)
_r, out, _a = run(ui.ask_number, "x ", 0, 3, inputs=["➀", "1"])
ck("  「➀」（isdigit() 為真、NFKC 不會改它、int() 卻會丟例外）：被拒絕，不會出錯——判斷要用 isdecimal()",
   _r == 1 and "沒有這個編號" in out, out)


with Patch(*BASE):
    # ═════════════════════════════════════════════ A：首頁
    ck.section("A) 首頁：列出插著的碟，打編號就走")
    reset_spies()
    PLUGGED[:] = []
    _r, out, asked = run(app._home, inputs=["0"])
    ck("沒插任何碟：說沒偵測到、教你接上後按 Enter；「更多功能」是 1、離開是 0",
       "沒有偵測到可以掃的碟" in out and "直接按 Enter 重新偵測" in out
       and "1) 更多功能" in out and "0) 離開" in out, out[-400:])
    ck("  打 0 就離開（不用再問任何事）", len([p for p in asked if "請選擇編號" in p]) == 1)
    ck("  首頁標題是程式現在的版本", f"v{app.__version__}   [階段① 讀檔]" in out)

    D_NEW = make_tree("_ob_new")
    D_OLD = make_tree("_ob_old")
    D_SUS = make_tree("_ob_sus")
    D_OFF = make_tree("_ob_off")
    v_new = vol(D_NEW, "OB-NEW1", fs="exFAT", label="新增磁碟區", cap=931 * 1024 ** 3)
    v_old = vol(D_OLD, "OB-OLD1", label="黑色4TB")
    v_sys = vol("S:\\", "OB-SYS1", dtype="fixed", cap=512 * 1024 ** 3)
    v_sus = vol(D_SUS, "OB-SUS1", label="可疑")
    v_off = vol(D_OFF, "OB-OFF1", label="停用的")
    did_old = disks.register(v_old, "老黑", pool="main")
    run(_real_scan, did_old, D_OLD)
    did_sus = disks.register(vol(D_SUS, "OB-SUS1", label="可疑", cap=10 ** 12), "可疑碟", pool="main")
    did_off = disks.register(v_off, "停用碟", pool="main")
    disks.deactivate(did_off)
    v_sus_now = vol(D_SUS, "OB-SUS1", label="可疑", cap=4 * 10 ** 11)   # 同序號、容量差很多
    PLUGGED[:] = [v_sys, v_new, v_sus_now, v_off, v_old]

    entries, online = app._plugged_in()
    kinds = [(e["kind"], e["vol"].mount) for e in entries]
    ck("★ 列出：認得的／新的／身分對不上的／已停用的；系統碟不當成新碟列出來",
       sorted(k for k, _m in kinds) == ["inactive", "known", "new", "suspect"]
       and all(m != "S:\\" for _k, m in kinds), str(kinds))
    ck("  在線磁碟區總數照實算（含系統碟，給標題用）", online == 5, str(online))
    ck("  依碟機代號排序", [e["vol"].mount.upper() for e in entries]
       == sorted(e["vol"].mount.upper() for e in entries))

    ov_by_id = {o["disk_id"]: o for o in app.report.disk_overview()}
    labels = {e["kind"]: app._plug_label(e, ov_by_id) for e in entries}
    ck("  認得而且掃完的：說掃過了、幾檔、這次會補測新增與有變動的",
       "掃過了" in labels["known"] and "8 檔" in labels["known"]
       and "補測新增與有變動的" in labels["known"], labels["known"])
    ck("  新碟：說第一次見、取名後直接掃", "新碟（第一次見）→ 取名後直接掃" in labels["new"]
       and "新增磁碟區" in labels["new"], labels["new"])
    ck("  身分對不上：說不會自動掃", "身分對不上" in labels["suspect"]
       and "不會自動掃" in labels["suspect"], labels["suspect"])
    ck("  已停用：說已停用", "已停用" in labels["inactive"], labels["inactive"])
    db.execute("UPDATE disk SET scan_state='never' WHERE disk_id=?", (did_old,))
    db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_old,))
    db.execute("UPDATE disk SET scan_state='probing' WHERE disk_id=?", (did_old,))
    ov2 = {o["disk_id"]: o for o in app.report.disk_overview()}
    k = next(e for e in app._plugged_in()[0] if e["kind"] == "known")
    ck("  探測到一半的：說還剩幾檔、接著補測", "探測到一半（還剩 8 檔）→ 接著補測"
       in app._plug_label(k, ov2), app._plug_label(k, ov2))
    db.execute("UPDATE disk SET scan_state='interrupted' WHERE disk_id=?", (did_old,))
    ov2 = {o["disk_id"]: o for o in app.report.disk_overview()}
    k = next(e for e in app._plugged_in()[0] if e["kind"] == "known")
    ck("  中斷的：說中斷、接著掃", "中斷 → 接著掃" in app._plug_label(k, ov2),
       app._plug_label(k, ov2))
    db.execute("UPDATE disk SET scan_state='never' WHERE disk_id=?", (did_old,))
    # 還原成「掃完」的樣子給後面用
    db.execute("UPDATE file SET probe_state='done' WHERE disk_id=?", (did_old,))
    db.execute("UPDATE disk SET scan_state='done' WHERE disk_id=?", (did_old,))

    # 首頁畫面與導覽
    calls = {"n": 0}
    real_plugged = app._plugged_in

    def counting_plugged():
        calls["n"] += 1
        if calls["n"] > 30:
            raise Spin("首頁一直轉圈（輸入結束沒有離開）")
        return real_plugged()

    vol_calls = {"n": 0}
    lv = lambda: (vol_calls.__setitem__("n", vol_calls["n"] + 1), list(PLUGGED))[1]  # noqa: E731
    PLUGGED[:] = [v_new, v_old]
    with Patch((app, "_plugged_in", counting_plugged), (disks, "list_volumes", lv),
               (app, "list_volumes", lv)):
        _r, out, asked = run(app._home, inputs=["9"])
    ck("★ 兩顆插著：編號 1、2 是碟，3 是「更多功能」，0 離開",
       "    1) " in out and "    2) " in out and "    3) 更多功能" in out and "    0) 離開" in out)
    ck("  打了不存在的編號：說沒有這個編號，然後輸入結束 = 離開（不轉圈）",
       "沒有這個編號" in out and calls["n"] == 1, str(calls))
    ck("★ 一次重繪只列舉一次磁碟區（Windows 上列舉要跑 PowerShell，最久 25 秒）",
       vol_calls["n"] == 1, str(vol_calls))

    calls["n"] = 0
    with Patch((app, "_plugged_in", counting_plugged)):
        _r, out, asked = run(app._home, inputs=["", "", "０"])
    ck("  直接按 Enter = 重新偵測（偵測了三次才離開）；全形的「０」也能離開", calls["n"] == 3, str(calls))

    went = []
    with Patch((app, "menu_more", lambda: went.append("more"))):
        _r, out, asked = run(app._home, inputs=["3", "0"])
    ck("  打「更多功能」的編號：進更多功能，出來又回到首頁（首頁問了兩次編號，第二次打 0 才離開）",
       went == ["more"] and sum("請選擇編號" in p for p in asked) == 2, str(asked))

    # 畫面重繪是純查詢：不寫編目（每次 Enter 都重畫；寫的話 8 顆碟就是 8 筆 UPDATE，
    # 還會在「看一眼清單」的時候補寫身分欄位）
    touched = []
    rows_before = [dict(r) for r in db.q("SELECT * FROM disk ORDER BY disk_id")]
    with Patch((disks, "touch_seen", lambda *a, **k: touched.append("touch_seen")),
               (disks, "_backfill_identity", lambda *a, **k: touched.append("backfill"))):
        app._plugged_in()
    rows_after = [dict(r) for r in db.q("SELECT * FROM disk ORDER BY disk_id")]
    ck("★ 畫出首頁清單是純查詢：不更新「最後看到」、不補寫身分欄位、編目一個字都沒變",
       not touched and rows_before == rows_after, str(touched))

    # 重繪失敗：說出來，不要假裝沒插
    def plug_fail():
        raise OSError("模擬：列舉磁碟區失敗")
    with Patch((app, "_plugged_in", plug_fail)):
        _r, out, _a = run(app._home, inputs=["0"])
    ck("  列舉磁碟區失敗：說「讀不到」，首頁照樣能進「更多功能」或離開",
       "讀不到目前插著的磁碟區" in out and "模擬：列舉磁碟區失敗" in out and "1) 更多功能" in out)

    # ═════════════════════════════════════════════ B：沒見過的碟
    ck.section("B) 沒見過的碟：只問名字，登記完直接掃")
    reset_spies()
    PLUGGED[:] = [v_new]
    n0 = n_disks()
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=["1", ""])
    d_new = db.q1("SELECT * FROM disk WHERE volume_serial='OB-NEW1'")
    ck("★ 打 1、再按一下 Enter（用建議的名字）：登記並且掃完", d_new is not None
       and n_disks() == n0 + 1 and d_new["scan_state"] == "done"
       and n_files(d_new["disk_id"]) == 8, str(dict(d_new) if d_new else None))
    ck("  名字是建議的那個（標籤＋容量）", d_new["nickname"].startswith("新增磁碟區-"),
       d_new["nickname"])
    ck("★ 整個過程只問了「編號」和「名字」兩種問題，沒有 Y/N、沒有選池、沒有選型式",
       not has_yn(asked) and sum("名字" in p for p in asked) == 1
       and not any(("池" in p or "碟片型式" in p or "怎麼掃" in p) for p in asked),
       str([p.strip() for p in asked]))
    ck("★ exFAT 的新碟歸「未指定」，不是媒體池（媒體池會把整顆碟標成弄丟也沒關係）",
       d_new["pool"] == "unassigned" and d_new["media_type"] == "unknown", d_new["pool"])
    ck("  隨身碟自動判斷（USB／removable = 是）", d_new["is_portable"] == 1)
    ck("  畫面講清楚歸哪一池、之後去哪改", "歸「未指定」" in out and "硬碟管理 → 編輯硬碟資料" in out)
    ck("  exFAT：掃完提醒用「安全移除硬體」（直接拔會弄壞檔案系統）", "安全移除硬體" in out)
    ck("  讀不到磁碟區 GUID 也讀不到實體碟序號：講清楚只能靠卷序號認",
       "這次讀不到磁碟區 GUID" in out and "卷序號擋不住克隆碟" in out)
    ck("  掃的是完整掃描（走訪＋探測＋補測 partial）",
       SCANS and SCANS[0][2] == {"do_walk": True, "do_probe": True, "retry_partial": True},
       str(SCANS))
    snaps = [f for f in os.listdir(str(config.EXPORT_DIR)) if f.startswith("快照_")]
    ck("★ 掃完自動存快照（以前要多回答一題 Y/N）", any("新增磁碟區" in f for f in snaps) and "快照：" in out,
       str(snaps))
    ck("  沒有要注意的事：掃完直接回首頁（沒有「按 Enter 繼續」）",
       not any("按 Enter 繼續" in p for p in asked), str(asked))

    # NTFS → 主池；自己打名字
    D_N2 = make_tree("_ob_new2")
    v_n2 = vol(D_N2, "OB-NEW2", fs="NTFS", label="NTFS新碟")
    PLUGGED[:] = [v_n2]
    reset_spies()
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=["1", "  我自己取的名字  "])
    d2 = db.q1("SELECT * FROM disk WHERE volume_serial='OB-NEW2'")
    ck("  自己打的名字照存（去掉頭尾空白）；NTFS 歸主池",
       d2 is not None and d2["nickname"] == "我自己取的名字" and d2["pool"] == "main",
       str(dict(d2) if d2 else None))
    ck("  NTFS：掃完說「碟可以拔了」（不用提安全移除硬體）",
       "碟可以拔了。" in out and "安全移除硬體" not in out)

    # 名字重複：再問一次
    D_N3 = make_tree("_ob_new3")
    v_n3 = vol(D_N3, "OB-NEW3", fs="NTFS", label="第三顆")
    PLUGGED[:] = [v_n3]
    reset_spies()
    _r, out, asked = run(app._home, inputs=["1", "我自己取的名字", "不重複的名字"])
    d3 = db.q1("SELECT * FROM disk WHERE volume_serial='OB-NEW3'")
    ck("  名字重複：說已經用過、再問一次；沒有登記兩次",
       "這個名字已經用過了" in out and d3 is not None and d3["nickname"] == "不重複的名字"
       and db.scalar("SELECT COUNT(*) FROM disk WHERE volume_serial='OB-NEW3'", (), 0) == 1)

    # 登記失敗：說出來、不掃、程式不會掛掉
    D_N6 = make_tree("_ob_new6")
    v_n6 = vol(D_N6, "OB-NEW6", fs="NTFS", label="登記會失敗")
    PLUGGED[:] = [v_n6]
    reset_spies()
    n1 = n_disks()

    def reg_fail(*a, **k):
        raise RuntimeError("模擬：登記失敗")
    with Patch((disks, "register", reg_fail)):
        _r, out, asked = run(app._home, inputs=["1", "會失敗的名字", ""])
    ck("  登記失敗：說「登記沒成功」與原因、不掃、沒多出一顆碟，程式不會掛掉",
       "登記沒成功：RuntimeError: 模擬：登記失敗" in out and not SCANS and n_disks() == n1,
       out[-300:])

    # Ctrl+C（輸入結束）在取名那一題：什麼都不做
    D_N4 = make_tree("_ob_new4")
    v_n4 = vol(D_N4, "OB-NEW4", fs="exFAT", label="取消用")
    PLUGGED[:] = [v_n4]
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(app._home, inputs=["1"])
    ck("★ 在取名那一題按 Ctrl+C：沒有登記、沒有掃描（不會照建議名字偷偷開掃）",
       n_disks() == n1 and not SCANS and "已取消：沒有登記，也沒有掃描" in out
       and db.q1("SELECT 1 FROM disk WHERE volume_serial='OB-NEW4'") is None, out[-300:])
    ck("  取消之後不是離開程式：回到首頁（首頁問了兩次編號）",
       sum("請選擇編號" in p for p in asked) == 2, str(asked))

    # 系統碟不會被當新碟
    PLUGGED[:] = [v_sys]
    e_sys, _o = app._plugged_in()
    ck("★ 只插著系統碟：清單是空的（打錯編號不會把整顆系統碟登記並開掃）", e_sys == [])

    # 預設池：任何檔案系統都不會是媒體池
    pools = {fs: disks.quick_pool(vol("X:\\", "S", fs=fs)) for fs in
             ("exFAT", "EXFAT", "exfat", "NTFS", "ntfs", "FAT32", "ReFS", "", "未知")}
    ck("★ 一鍵登記的池只會是主池或未指定、絕不是媒體池（不管檔案系統是什麼、大小寫）",
       all(p in ("main", "unassigned") for p in pools.values())
       and pools["NTFS"] == pools["ntfs"] == "main" and pools["exFAT"] == "unassigned",
       str(pools))
    ck("  （對照：登記選單的建議對 exFAT 是媒體池——所以一鍵不能照那個走）",
       disks.guess_pool(vol("X:\\", "S", fs="exFAT")) == "media")

    # ═════════════════════════════════════════════ C：認得的碟
    ck.section("C) 認得的碟：零提問，只補測沒測過的")
    reset_spies()
    PLUGGED[:] = [v_old]
    # 現況：8 個檔都測過。改一個、加兩個、拿掉一個。
    put(D_OLD, "d0/f0.txt", ("改過" * 50).encode("utf-8"))
    put(D_OLD, "新增/a.txt", b"new a")
    put(D_OLD, "新增/b.txt", b"new b")
    os.remove(os.path.join(D_OLD, "d1", "f1.txt"))
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=["1"])
    probed = sorted(PROBED)
    ck("★ 打 1：沒有任何提問就開始（只有首頁的編號題）",
       not has_yn(asked) and sum("請選擇編號" in p for p in asked) == 2
       and not any("名字" in p for p in asked), str([p.strip() for p in asked]))
    ck("★ 只補測「新增的 2 個＋改過的 1 個」；測過沒變的 6 個不重做",
       probed == ["d0/f0.txt", "新增/a.txt", "新增/b.txt"], str(probed))
    ck("  新增的進了編目", n_files(did_old) == 8 - 1 + 2, str(n_files(did_old)))
    gone = db.q1("SELECT missing_since FROM file WHERE disk_id=? AND rel_path='d1/f1.txt'", (did_old,))
    ck("  拿掉的檔案：標成已消失，那一列還在（沒有刪除）", gone is not None and gone["missing_since"])
    ck("  畫面說明這次會做什麼，也提醒找不到的檔案", "只補測新增、有變動、上次沒測完的檔" in out
       and "在碟上已經找不到了" in out)
    ck("  掃完：已完成、存了快照", db.q1("SELECT scan_state FROM disk WHERE disk_id=?", (did_old,))
       ["scan_state"] == "done" and "快照：" in out)
    ck("  有檔案不見了 = 有要注意的事：掃完停下來讓你看（按 Enter 繼續）",
       any("按 Enter 繼續" in p for p in asked))

    # 再選一次：什麼都沒變 → 一個檔都不重測
    reset_spies()
    _r, out, asked = run(app._home, inputs=["1"])
    ck("★ 馬上再選一次：沒有變動 = 一個檔都不重測（不重複）", PROBED == [], str(PROBED))
    ck("  而且沒有要注意的事，所以直接回首頁、不用按 Enter",
       not any("按 Enter 繼續" in p for p in asked), str(asked))

    # 上次沒掃完：接著跑
    put(D_OLD, "d0/g.txt", b"after")
    db.execute("UPDATE disk SET scan_state='interrupted', walk_status='interrupted'"
               " WHERE disk_id=?", (did_old,))
    reset_spies()
    _r, out, asked = run(app._home, inputs=["1"])
    ck("  上次中斷的碟：說「上次的狀態：中斷，這次會接著跑」，跑完恢復已完成",
       "上次的狀態：中斷" in out and "這次會接著跑" in out
       and disks.get_disk(did_old)["scan_state"] == "done" and PROBED == ["d0/g.txt"], str(PROBED))

    # 登記過、從來沒掃過
    D_FRESH = make_tree("_ob_fresh", n=5)
    v_fr = vol(D_FRESH, "OB-FR1", label="登記沒掃")
    did_fr = disks.register(v_fr, "登記沒掃", pool="main")
    PLUGGED[:] = [v_fr]
    ov_fr = {o["disk_id"]: o for o in app.report.disk_overview()}
    e_fr = next(e for e in app._plugged_in()[0] if e["kind"] == "known")
    ck("  登記過但從來沒掃的碟：清單上說「還沒掃過 → 開始掃描」",
       "還沒掃過 → 開始掃描" in app._plug_label(e_fr, ov_fr), app._plug_label(e_fr, ov_fr))
    reset_spies()
    _r, out, asked = run(app._home, inputs=["1"])
    ck("  登記過但從來沒掃的碟：說第一次掃，直接掃完", "第一次掃這顆碟" in out
       and n_files(did_fr) == 5 and not has_yn(asked))

    # 工具沒裝：講一聲，不問
    PLUGGED[:] = [v_old]
    reset_spies()
    with Patch((tools, "have", lambda k: False), (ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=["1"])
    ck("  缺工具：說哪些 metadata 會缺、裝好再選一次會補，但不擋、不問",
       "這些工具沒找到" in out and "ffprobe" in out and "缺的會自動補測" in out
       and len(SCANS) == 1)

    # 掃描中途出錯：說出來、回首頁，不能整個程式掛掉
    def boom_scan(disk_id, mount, **kw):
        raise RuntimeError("模擬：掃描炸了")
    PLUGGED[:] = [v_old]
    reset_spies()
    with Patch((scanner, "scan", boom_scan)):
        _r, out, asked = run(app._home, inputs=["1", ""])
    ck("  掃描出錯：說「掃描出錯」與原因、停下來讓你看、回到首頁（程式不會掛掉）、沒存快照",
       "掃描出錯：模擬：掃描炸了" in out and "快照：" not in out
       and sum("請選擇編號" in p for p in asked) == 2
       and any("按 Enter 繼續" in p for p in asked), out[-300:])

    # 這趟沒有掃到「已完成」（例如被中斷）：不能說「掃完了」、不存快照
    def half_scan(disk_id, mount, **kw):
        SCANS.append((disk_id, mount, dict(kw)))
        db.execute("UPDATE disk SET scan_state='interrupted' WHERE disk_id=?", (disk_id,))
        return {"walk": {"files": 3, "dirs": 1, "bytes": 30, "status": "interrupted"}}
    reset_spies()
    snaps0 = set(os.listdir(str(config.EXPORT_DIR)))
    with Patch((scanner, "scan", half_scan)):
        _r, out, asked = run(app._home, inputs=["1", ""])
    ck("★ 這趟沒有掃到「已完成」：說「還沒掃完」、不說「掃完了」、不存快照、停下來讓你看",
       "還沒掃完" in out and "這顆碟掃完了" not in out and "快照：" not in out
       and set(os.listdir(str(config.EXPORT_DIR))) == snaps0
       and any("按 Enter 繼續" in p for p in asked), out[-300:])
    db.execute("UPDATE disk SET scan_state='done' WHERE disk_id=?", (did_old,))

    # 「要注意的事」六種各自都會讓掃完停下來
    wrong = []
    for key in ("bad_rows", "dir_errors", "gone"):
        if not app._scan_has_news({"walk": {key: 2}}):
            wrong.append(f"walk.{key} 應該要停")
    for key in ("partial", "silent_changes", "failed"):
        if not app._scan_has_news({"probe": {key: 2}}):
            wrong.append(f"probe.{key} 應該要停")
    zero = {"walk": {"bad_rows": 0, "dir_errors": 0, "gone": 0, "reconciled": True},
            "probe": {"partial": 0, "silent_changes": 0, "failed": 0, "done": 5}}
    if app._scan_has_news(zero) or app._scan_has_news({}):
        wrong.append("全部是 0／沒有結果，卻說要停")
    ck("  「要注意的事」六種各自都會讓掃完停下來；全部是 0 就不停", not wrong, str(wrong))

    # ═════════════════════════════════════════════ D：安全
    ck.section("D) 安全：清單過期、身分對不上、停用的碟")
    # 認得的碟：清單畫好之後，同一個位置換成別顆碟
    PLUGGED[:] = [v_old]
    e_old = next(e for e in app._plugged_in()[0] if e["kind"] == "known")
    D_SWAP = make_tree("_ob_swap")
    PLUGGED[:] = [vol(v_old.mount, "OB-OTHER", label="別顆")]
    reset_spies()
    _r, out, asked = run(app._quick_go, e_old)
    ck("★ 清單畫好之後那個位置換成別顆碟：不掃、說「剛才變了」", not SCANS and "剛才變了" in out, out)
    PLUGGED[:] = []
    reset_spies()
    _r, out, asked = run(app._quick_go, e_old)
    ck("  清單畫好之後碟被拔掉：不掃、說「剛才變了」", not SCANS and "剛才變了" in out)

    # 克隆碟：卷序號、容量、檔案系統都一樣，只有實體碟序號不同
    PLUGGED[:] = [v_old]
    e_c = next(e for e in app._plugged_in()[0] if e["kind"] == "known")
    v_clone = vol(v_old.mount, v_old.serial, label=v_old.label, cap=v_old.capacity_bytes)
    v_clone.extra["disk_serial"] = "OTHER-PHYSICAL-DISK"
    v_listed = vol(v_old.mount, v_old.serial, label=v_old.label, cap=v_old.capacity_bytes)
    v_listed.extra["disk_serial"] = "THE-REAL-ONE"
    e_c["vol"] = v_listed
    PLUGGED[:] = [v_clone]
    reset_spies()
    _r, out, asked = run(app._quick_go, e_c)
    ck("★ 清單上的碟跟這一刻的碟只有「實體碟序號」不同（克隆碟）：不掃、說「剛才變了」",
       not SCANS and "剛才變了" in out, out)
    # 讀不到實體碟序號（PowerShell 逾時）不算換碟
    PLUGGED[:] = [vol(v_old.mount, v_old.serial, label=v_old.label, cap=v_old.capacity_bytes)]
    reset_spies()
    _r, out, asked = run(app._quick_go, e_c)
    ck("  這一刻讀不到實體碟序號（PowerShell 逾時）：不算換碟，照掃（不要假警報）",
       len(SCANS) == 1 and "剛才變了" not in out, out)
    # 同一顆換了碟機代號：保守起見請使用者重看清單（不會掃錯，只是多按一下 Enter）
    PLUGGED[:] = [v_old]
    e_m = next(e for e in app._plugged_in()[0] if e["kind"] == "known")
    PLUGGED[:] = [vol(os.path.join(SB, "_ob_old_moved"), v_old.serial, label=v_old.label,
                      cap=v_old.capacity_bytes)]
    reset_spies()
    _r, out, asked = run(app._quick_go, e_m)
    ck("  碟機代號變了（清單上寫 E:、現在是 G:）：請使用者重看清單，不掃", not SCANS and "剛才變了" in out)

    # 「同一顆」的判斷規則（單元）
    def mk(mount="X:\\", serial="SV1", fs="NTFS", cap=10 ** 12, ds=""):
        v2 = vol(mount, serial, fs=fs, cap=cap)
        if ds:
            v2.extra["disk_serial"] = ds
        return v2

    fb = mk()
    fb.free_bytes = 1
    cases = [
        ("完全一樣", app._same_volume(mk(), mk()), True),
        ("剩餘空間不同（每秒都在變）不算不同", app._same_volume(mk(), fb), True),
        ("碟機代號不同", app._same_volume(mk("X:\\"), mk("Y:\\")), False),
        ("卷序號不同", app._same_volume(mk(), mk(serial="SV2")), False),
        ("檔案系統不同", app._same_volume(mk(), mk(fs="exFAT")), False),
        ("容量兩邊都讀到、而且不同", app._same_volume(mk(), mk(cap=5 * 10 ** 11)), False),
        ("容量其中一邊讀不到（0）不算不同", app._same_volume(mk(), mk(cap=0)), True),
        ("容量兩邊都讀不到", app._same_volume(mk(cap=0), mk(cap=0)), True),
        ("實體碟序號兩邊都讀到、而且不同", app._same_volume(mk(ds="A"), mk(ds="B")), False),
        ("實體碟序號其中一邊讀不到不算不同", app._same_volume(mk(ds="A"), mk()), True),
        ("實體碟序號相同", app._same_volume(mk(ds="A"), mk(ds="A")), True),
    ]
    bad = [n for n, got, want in cases if got is not want]
    ck("  「同一顆」的判斷規則：碟機代號／卷序號／檔案系統不同 = 不同；"
       "容量與實體碟序號只有兩邊都讀到才拿來比", not bad, str(bad))
    PLUGGED[:] = [v_sys]
    ck("  清單上的「新碟」若這一刻其實是系統碟：不放行（打錯編號也不會把系統碟登記並開掃）",
       app._still_there({"kind": "new", "vol": v_sys, "disk": None, "why": ""}) is None)

    # 重新比對時列舉磁碟區失敗：說讀不到，不掃（不要說成「碟變了」）
    PLUGGED[:] = [v_old]
    e_old2 = next(e for e in app._plugged_in()[0] if e["kind"] == "known")

    def enum_fail():
        raise OSError("模擬：列舉失敗")
    reset_spies()
    with Patch((disks, "list_volumes", enum_fail)):
        _r, out, asked = run(app._quick_go, e_old2)
    ck("  按下去的那一刻列舉磁碟區失敗：說「讀不到」、不掃（不會說成碟變了）",
       not SCANS and "讀不到目前插著的磁碟區" in out and "模擬：列舉失敗" in out, out)

    # 新碟：清單畫好之後換成別顆碟
    D_NEW5 = make_tree("_ob_new5")
    v_n5 = vol(D_NEW5, "OB-NEW5", fs="exFAT", label="將被換掉")
    PLUGGED[:] = [v_n5]
    e_new5 = next(e for e in app._plugged_in()[0] if e["kind"] == "new")
    PLUGGED[:] = [vol(D_NEW5, "OB-NEW5X", fs="exFAT", label="換成的另一顆")]
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(app._quick_go, e_new5, inputs=["亂取的名字"])
    ck("★ 新碟：清單畫好之後那個位置換成別顆碟：不問名字、不登記、不掃（不會把別顆碟登記成這個名字）",
       n_disks() == n1 and not SCANS and "剛才變了" in out and not asked, str(asked))
    # 新碟：清單畫好之後有人把它登記了
    PLUGGED[:] = [v_n5]
    e_new5 = next(e for e in app._plugged_in()[0] if e["kind"] == "new")
    disks.register(v_n5, "搶先登記", pool="main")
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(app._quick_go, e_new5, inputs=["不該問"])
    ck("  新碟：清單畫好之後它已經被登記了：不再登記一次", n_disks() == n1 and not SCANS and not asked)

    # 身分對不上：不自動掃；唯一會問的一題預設是 N
    PLUGGED[:] = [v_sus_now]
    e_sus = next(e for e in app._plugged_in()[0] if e["kind"] == "suspect")
    reset_spies()
    ser0 = disks.get_disk(did_sus)["volume_serial"]
    _r, out, asked = run(app._quick_go, e_sus, inputs=[""])
    ck("★ 身分對不上的碟：不自動掃；問「是不是同一顆」，直接按 Enter = 否（保持原狀）",
       not SCANS and sum("[y/N]" in p for p in asked) == 1 and "保持原狀" in out
       and disks.get_disk(did_sus)["capacity_bytes"] == 10 ** 12, str([p.strip() for p in asked]))
    reset_spies()
    _r, out, asked = run(app._quick_go, e_sus, inputs=["y", ""])
    ck("  使用者明說「就是同一顆」：更新登記，但還是不會自動開掃（要再打一次編號）",
       not SCANS and disks.get_disk(did_sus)["capacity_bytes"] == 4 * 10 ** 11
       and "再打一次它的編號" in out, str(SCANS))
    e_after = [e["kind"] for e in app._plugged_in()[0]]
    ck("  更新之後它就是認得的碟了", e_after == ["known"], str(e_after))

    # 身分對不上的碟：清單畫好之後換成第三顆碟 → 連那一題都不問、什麼都不改
    db.execute("UPDATE disk SET capacity_bytes=? WHERE disk_id=?", (10 ** 12, did_sus))
    PLUGGED[:] = [v_sus_now]
    e_sus2 = next(e for e in app._plugged_in()[0] if e["kind"] == "suspect")
    PLUGGED[:] = [vol(D_SUS, "OB-SUS1", label="可疑", cap=3 * 10 ** 11)]
    reset_spies()
    _r, out, asked = run(app._quick_go, e_sus2, inputs=["y"])
    ck("★ 身分對不上的碟：清單畫好之後換成第三顆碟——不問「是不是同一顆」、不改登記（不會把別顆碟的身分寫進去）",
       not SCANS and not asked and "剛才變了" in out
       and disks.get_disk(did_sus)["capacity_bytes"] == 10 ** 12, str(asked))

    # 舊的「偵測並登記」裡的多選版（_resolve_suspects）：這一版把單顆的那一題抽出來兩邊共用
    PLUGGED[:] = [v_sus_now]
    sus_list = disks.match_online(write=False)[2]
    _r, out, asked = run(app._resolve_suspects, sus_list, inputs=["1", ""])
    ck("  舊的「偵測並登記」：身分對不上的多選 → 單顆那一題直接按 Enter = 否，保持原狀",
       "保持原狀" in out and sum("[y/N]" in p for p in asked) == 1
       and disks.get_disk(did_sus)["capacity_bytes"] == 10 ** 12, str([p.strip() for p in asked]))
    _r, out, asked = run(app._resolve_suspects, sus_list, inputs=["1", "y"])
    ck("  舊的「偵測並登記」：答 y 才更新登記", disks.get_disk(did_sus)["capacity_bytes"] == 4 * 10 ** 11
       and "已更新" in out)
    db.execute("UPDATE disk SET capacity_bytes=? WHERE disk_id=?", (10 ** 12, did_sus))

    # 停用的碟
    PLUGGED[:] = [v_off]
    e_off = next(e for e in app._plugged_in()[0] if e["kind"] == "inactive")
    reset_spies()
    _r, out, asked = run(app._quick_go, e_off, inputs=[""])
    ck("★ 停用的碟：不掃、說怎麼重新啟用", not SCANS and "停用或重新啟用硬碟" in out
       and disks.get_disk(did_off)["active"] == 0)

    # ═════════════════════════════════════════════ E：健康檢查
    ck.section("E) 健康檢查：一鍵裡自動做，危險只提醒不問")
    PLUGGED[:] = [v_old]
    put(D_OLD, "d0/h.txt", b"health")
    reset_spies()
    HEALTH.update(verdict="danger", reasons=["重新配置磁區 120", "待處理磁區 8"])
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=["1"])
    ck("★ 掃描前自動讀健康；判定危險：提醒一次、不問、照掃（沒有「還是要繼續嗎？」）",
       HEALTH_CALLS == [did_old] and "判定：" in out and "判定為危險" in out
       and "不要把「不可再生」的資料規劃到這顆碟上" in out and len(SCANS) == 1
       and not has_yn(asked), out[-600:])
    reset_spies()
    HEALTH["raise"] = RuntimeError("模擬：讀不到")
    put(D_OLD, "d0/h2.txt", b"health2")
    _r, out, asked = run(app._home, inputs=["1"])
    ck("  健康檢查出一般錯誤：說跳過，照掃", "健康檢查跳過" in out and len(SCANS) == 1)
    reset_spies()
    HEALTH["raise"] = KeyboardInterrupt()
    put(D_OLD, "d0/h3.txt", b"health3")
    _r, out, asked = run(app._home, inputs=["1"])
    ck("  健康檢查按 Ctrl+C：只跳過健康檢查，掃描照跑、程式不會被關掉",
       "已跳過健康檢查，繼續掃描" in out and len(SCANS) == 1)
    HEALTH["raise"] = None
    HEALTH.update(verdict="danger", reasons=["x"])
    d_ = disks.get_disk(did_old)
    v_ = PLUGGED[0]
    _r, out, asked = run(app._auto_health_check, d_, v_, inputs=["n"])
    ck("★ 舊的「掃描硬碟」選單沒變：危險時還是會問，答 N 就不掃（回傳 False）",
       _r is False and sum("[Y/n]" in p for p in asked) == 1)
    HEALTH.update(verdict="good", reasons=[])

    # ═════════════════════════════════════════════ F：結構
    ck.section("F) 結構：這條路上沒有 Y/N、沒有選池／選模式；更多功能沒少東西")
    src = open(os.path.join(ROOT, "diskorg", "app.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    # v0.9.7：掃完的「要安全退出嗎」在 _offer_eject 裡，是使用者要求的唯一例外（smoke21 守著）
    FORBID = {"ask_yes_no", "ask_menu", "ask_pick", "ask_multi", "ask_text", "ask_int"}
    ONE_BUTTON = ("_home", "_plugged_in", "_plug_label", "_known_action", "_still_there",
                  "_quick_go", "_quick_suspect", "_quick_register", "_quick_scan",
                  "_scan_has_news", "_same_volume", "_ymd")
    offenders = []
    for name in ONE_BUTTON:
        fn = fns.get(name)
        if fn is None:
            offenders.append(f"{name}（不存在）")
            continue
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in FORBID):
                offenders.append(f"{name}:{node.lineno} {node.func.attr}")
    ck("★ 首頁一鍵的程式裡沒有 Y/N、選池、選型式、選模式（只剩取名與打編號）",
       not offenders, "; ".join(offenders))
    qs = fns["_quick_scan"]
    health_kw = [kw for n in ast.walk(qs) if isinstance(n, ast.Call)
                 and getattr(n.func, "id", "") == "_auto_health_check"
                 for kw in n.keywords if kw.arg == "ask_on_danger"]
    ck("  一鍵呼叫健康檢查時明確傳 ask_on_danger=False",
       len(health_kw) == 1 and isinstance(health_kw[0].value, ast.Constant)
       and health_kw[0].value.value is False)
    ck("  只有「身分對不上」那一題還會問（在 _resolve_one_suspect 裡，預設 N）",
       any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "ask_yes_no"
           for n in ast.walk(fns["_resolve_one_suspect"]))
       and "default=False" in ast.get_source_segment(src, fns["_resolve_one_suspect"]))
    ck("  main() 進的是首頁；整份舊主選單搬進「更多功能」",
       "_home()" in ast.get_source_segment(src, fns["main"])
       and "更多功能" in ast.get_source_segment(src, fns["menu_more"])
       and "回首頁" in ast.get_source_segment(src, fns["menu_more"]))
    ck("  「更多功能」九個項目一個都沒少（進階的掃描模式、測速、重設探測、編輯硬碟都還在）",
       [k for k, _l in app.MAIN_MENU] == ["disks", "scan", "status", "health", "report",
                                          "disputes", "rules", "env", "settings"])
    for label in ("只走訪目錄", "只補探測", "測速：只探測 20 個檔案", "重設探測狀態",
                  "偵測目前在線的碟並登記", "編輯硬碟資料"):
        ck(f"  進階功能還在：「{label}」", label in src)
    ck("  提示裡的選單位置寫成「更多功能 → N)」", app._menu_no("env") == "更多功能 → 8)"
       and app._menu_no("settings") == "更多功能 → 9)")

    # 報表裡叫人去哪裡做健康檢查的那句話，要跟真的選單位置一樣
    rep_src = open(os.path.join(ROOT, "diskorg", "report.py"), encoding="utf-8").read()
    ck("  HTML 報表裡「還沒做過健康檢查」那句話寫的選單位置，就是真的位置（更多功能 → 4)）",
       f"「{app._menu_no('health')} 硬碟健康檢查」" in rep_src
       and "主選單的「硬碟健康檢查」" not in rep_src, app._menu_no("health"))

    # 「更多功能」真的把每個編號接到原本那個選單函式（搬家之後最容易手滑的地方）
    fn_names = {"disks": "menu_disks", "scan": "menu_scan", "status": "menu_status",
                "health": "menu_health", "report": "menu_report", "disputes": "menu_disputes",
                "rules": "menu_rules", "env": "menu_env", "settings": "menu_settings"}
    wrong = []
    for i, (k, _l) in enumerate(app.MAIN_MENU, start=1):
        hit = []
        patches = [(app, fn, (lambda n=fn: hit.append(n))) for fn in fn_names.values()]
        with Patch(*patches):
            run(app.menu_more, inputs=[str(i), "0"])
        if hit != [fn_names[k]]:
            wrong.append(f"{i}) {k} → {hit}")
    ck("  「更多功能」每個編號都接到原本那個選單（1～9），做完回到「更多功能」、打 0 回首頁",
       not wrong, "; ".join(wrong))

    # 整支 main() 走一遍（鎖、啟動檢查、首頁、離開）
    _r, out, asked = run(app.main, inputs=["0"])
    ck("  整支 main() 走一遍：開程式 → 首頁（插著的硬碟清單）→ 打 0 → 說掰掰、結束碼 0",
       _r == 0 and "插著的硬碟" in out and "掰掰" in out, out[-300:])

    # ═════════════════════════════════════════════ H：舊的「掃描硬碟」選單
    ck.section("H) 更多功能裡舊的「掃描硬碟」選單：這一版把「結果畫面」抽出來兩邊共用，確認舊選單沒壞")
    D_H = make_tree("_ob_oldmenu", n=6)
    v_h = vol(D_H, "OB-HOLD1", label="舊選單用")
    did_h = disks.register(v_h, "舊選單碟", pool="main")
    PLUGGED[:] = [v_h]
    idx_h = str([r["disk_id"] for r in disks.list_disks()].index(did_h) + 1)
    # 選單裡的順序：1 完整掃描／2 只走訪／3 只補探測
    old_modes = {
        "1": ("完整掃描", {"do_walk": True, "do_probe": True, "retry_partial": True}),
        "2": ("只走訪目錄", {"do_walk": True, "do_probe": False, "retry_partial": False}),
        "3": ("只補探測", {"do_walk": False, "do_probe": True, "retry_partial": True}),
    }
    for key, (label, kw) in old_modes.items():
        reset_spies()
        _r, out, asked = run(app.menu_scan, inputs=[idx_h, key, "", "", "", "", "0"])
        walked = "走訪：" in out
        probed_line = "探測：" in out
        ck(f"  舊選單「{label}」：用對的參數呼叫掃描、畫出「結果」"
           + ("、掃完問快照" if key == "1" else ""),
           len(SCANS) == 1 and SCANS[0][2] == kw and "結果" in out
           and walked == kw["do_walk"] and probed_line == kw["do_probe"]
           and (key != "1" or ("這顆碟掃完了" in out and "快照：" in out
                               and any("要立刻輸出這顆碟的快照檔嗎" in p for p in asked))),
           f"{SCANS} {out[-400:]}")
    ck("  舊選單走完整掃描之後：碟是「已完成」、6 個檔都在編目裡",
       disks.get_disk(did_h)["scan_state"] == "done" and n_files(did_h) == 6)

ck("★ 整份測試裡：沒有任何一次「輸入結束之後還在轉圈」，也沒有任何一次一鍵被問了 Y/N",
   not EVENTS, "; ".join(EVENTS))

# 沒有漏進真正的資料夾
real_data = os.path.join(ROOT, "data")
leaks = [f for f in (os.listdir(real_data) if os.path.isdir(real_data) else [])
         if f not in (".gitkeep",)]
ck("測試沒有碰到真正的 data 資料夾", not leaks, str(leaks))

sys.exit(ck.finish())
