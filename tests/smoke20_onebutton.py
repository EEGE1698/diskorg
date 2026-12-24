"""首頁：接上 → 辨識 → 建檔並掃描，走真的程式（只有硬碟是假的）。

使用者的要求：「不要選一堆 Y 跟 N」「有讀取過就補測，沒有就讓我取名直接開始」。
  A 首頁：接著的碟、系統碟不列、純查詢、讀不到要說、輸入結束不轉圈
  B 沒見過的碟：只問名字、安全的預設值（絕不是媒體池）、Ctrl+C 取消就什麼都不做
  C 認得的碟：零提問、只補測新的／有變動的／沒測完的、清單檔自動存
  D 安全：畫面停著時換碟／拔碟不登記不掃、無法確定的不自動掃、停用的不掃
  E 健檢是選配，不自動做
  F 結構：這條路上沒有 Y/N／選池／選模式（AST）
  G ask_name／ask_number：取消回 None、上下限、全形、超長、isdecimal（放在最前面跑）
  H 已建檔的硬碟 → 更新掃描：每一種掃法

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
import zlib
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("onebutton")
from diskorg import (app, db, disks, eject, health, pages, scanner, tools, ui,  # noqa: E402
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
                          bus_type="USB" if dtype == "removable" else "",
                          extra={"disk_number": 1, "partition_style": "MBR", "disk_signature": str(zlib.crc32(serial.encode())),
                                 "disk_size": cap + 10 ** 8, "partition_offset": 1048576})


class Spin(BaseException):
    """輸入用完（Ctrl+C／輸入結束）之後，程式還在一直要輸入 = 在轉圈。

    ★ 用 BaseException：程式裡很多地方有 `except Exception`（首頁重繪就有），
      一般的例外會被它吞掉，測試自己就變成無窮迴圈——變異檢查實測過：把「輸入結束 = 離開」
      拆掉，測試是卡死 240 秒，不是失敗。"""


class YNAsked(BaseException):
    """一鍵這條路上被問了 Y/N（同上，用 BaseException 才不會被吞掉）。"""


def ctrl_c():
    raise KeyboardInterrupt


FULL = {"do_walk": True, "do_probe": True, "retry_partial": True}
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
        x = feed.pop(0)
        return x() if callable(x) else x        # 可以是函式：在回答之前先換掉插著的碟

    buf = io.StringIO()
    builtins.input = fake
    rv = None
    try:
        with redirect_stdout(buf):
            rv = fn(*a, **kw)
    except ui.Quit:
        pass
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
    ck.section("A) 首頁：接著的硬碟、三個項目")
    reset_spies()
    PLUGGED[:] = []
    _r, out, asked = run(app._home, inputs=["q"])
    ck("沒接任何碟：說接上會自動出現；三個項目、Q 離開",
       "沒有接上外接硬碟，接上之後會自動出現" in out and "1  已建檔的硬碟" in out
       and "2  新增硬碟" in out and "3  其他" in out and "Q 離開" in out, out[-400:])
    ck("  打 Q 就離開（不用再問任何事）", len(asked) == 1)
    ck("  首頁標題是程式現在的版本", f"v{app.__version__}   [階段① 讀檔]" in out)

    D_NEW = make_tree("_ob_new")
    D_OLD = make_tree("_ob_old")
    D_SUS = make_tree("_ob_sus")
    D_OFF = make_tree("_ob_off")
    v_new = vol(D_NEW, "OB-NEW1", fs="exFAT", label="新增磁碟區", cap=931 * 1024 ** 3)
    v_old = vol(D_OLD, "OB-OLD1", label="黑色4TB")
    v_sys = vol("S:\\", "OB-SYS1", dtype="fixed", cap=512 * 1024 ** 3)
    v_off = vol(D_OFF, "OB-OFF1", label="停用的")
    did_old = disks.register(v_old, "老黑", pool="main")
    run(_real_scan, did_old, D_OLD)
    did_sus = disks.register(vol(D_SUS, "OB-SUS1", label="可疑", cap=10 ** 12), "可疑碟", pool="main")
    did_off = disks.register(v_off, "停用碟", pool="main")
    disks.deactivate(did_off)
    v_sus_now = vol(D_SUS, "OB-SUS1", label="可疑", cap=4 * 10 ** 11)   # 同序號、容量差很多
    PLUGGED[:] = [v_sys, v_new, v_sus_now, v_off, v_old]

    _r, out, asked = run(app._home, inputs=["0", "0", "0", "0", "q"])
    first = out.split("請選擇")[0]
    ck("★ 四顆都列出來、都還沒辨識；系統碟不列", first.count("還沒辨識") == 4 and "512.0 GB" not in out, first)
    _r, out, asked = run(app._home, inputs=["", "0"] * 4 + ["q"])
    ck("★ 逐顆辨識，各自進對的頁：新的、無法確定、已停用、已建檔",
       "新的硬碟  新增磁碟區" in out and "跟「可疑碟」的對照" in out and "停用碟\n" in out
       and "老黑\n" in out and not SCANS, out[-1500:])
    last = out[out.rindex("接著的硬碟"):]
    ck("  回首頁後清單寫出辨識結果", all(w in last for w in ("新的硬碟", "無法確定是哪一顆", "已停用", "已建檔")), last)

    PLUGGED[:] = [v_old]
    db.execute("UPDATE disk SET scan_state='probing' WHERE disk_id=?", (did_old,))
    db.execute("UPDATE file SET probe_state='pending' WHERE disk_id=?", (did_old,))
    _r, out, asked = run(app._home, inputs=["", "q"])
    ck("  沒掃完的：說沒有完成，第一項是繼續掃描", "上次掃描沒有完成" in out and "1  繼續掃描" in out, out[-500:])
    db.execute("UPDATE file SET probe_state='done' WHERE disk_id=?", (did_old,))
    db.execute("UPDATE disk SET scan_state='done' WHERE disk_id=?", (did_old,))

    vol_calls = {"n": 0}
    lv = lambda: (vol_calls.__setitem__("n", vol_calls["n"] + 1), list(PLUGGED))[1]  # noqa: E731
    PLUGGED[:] = [v_new, v_old]
    with Patch((disks, "list_volumes", lv), (app, "list_volumes", lv)):
        _r, out, asked = run(app._home, inputs=["0", "0", "9"])
    ck("  打了不存在的編號：說只能打什麼，然後輸入結束 = 離開（不轉圈）",
       "請輸入 1～3 或 Q" in out and len(asked) == 4, str(asked))
    ck("★ 畫首頁只列舉一次磁碟區（Windows 上列舉要跑 PowerShell，最久 25 秒）",
       vol_calls["n"] == 1, str(vol_calls))
    with Patch((disks, "list_volumes", lv), (app, "list_volumes", lv)):
        vol_calls["n"] = 0
        _r, out, asked = run(app._home, inputs=["0", "0", "", "", "Ｑ"])
    ck("  沒有在倒數時按 Enter = 重新讀一次；全形的「Ｑ」也能離開", vol_calls["n"] == 3, str(vol_calls))

    # 畫面重繪是純查詢：「看一眼清單」不可以寫編目
    snap = lambda: [[tuple(r) for r in db.q(f"SELECT * FROM {t}")]  # noqa: E731
                    for t in ("disk", "disk_identity_observation")]
    before = snap()
    run(app._home, inputs=["0", "0", "", "", "q"])
    ck("★ 跳過辨識、重畫首頁：編目一個字都沒變", snap() == before)
    run(app._home, inputs=["", "0", "0", "q"])
    ck("  辨識過才留下一筆辨識紀錄", len(snap()[1]) == len(before[1]) + 1)

    def plug_fail():
        raise OSError("模擬：列舉磁碟區失敗")
    with Patch((app, "list_volumes", plug_fail)):
        _r, out, _a = run(app._home, inputs=["3", "0", "q"])
    ck("★ 列舉磁碟區失敗：說「讀不到」，不說成沒接上；首頁照樣能進其他頁",
       "讀不到目前接著的磁碟區" in out and "模擬：列舉磁碟區失敗" in out
       and "沒有接上外接硬碟" not in out and "備份與還原" in out)

    # ═════════════════════════════════════════════ B：沒見過的碟
    ck.section("B) 沒見過的碟：只問名字，登記完直接掃")
    reset_spies()
    PLUGGED[:] = [v_new]
    n0 = n_disks()
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=["", "1", "", "0"])
    d_new = db.q1("SELECT * FROM disk WHERE volume_serial='OB-NEW1'")
    ck("★ 辨識、選新增並掃描、用建議的名字：登記並且掃完", d_new is not None
       and n_disks() == n0 + 1 and d_new["scan_state"] == "done"
       and n_files(d_new["disk_id"]) == 8, str(dict(d_new) if d_new else None))
    ck("  名字是建議的那個（標籤＋容量）", d_new["nickname"].startswith("新增磁碟區-"),
       d_new["nickname"])
    ck("★ 整個過程只有選單和「名字」，沒有 Y/N、沒有選池、沒有選型式",
       not has_yn(asked) and sum("名字" in p for p in asked) == 1
       and not any(("池" in p or "碟片型式" in p or "怎麼掃" in p) for p in asked),
       str([p.strip() for p in asked]))
    ck("★ exFAT 的新碟歸「未指定」，不是媒體池（媒體池會把整顆碟標成弄丟也沒關係）",
       d_new["pool"] == "unassigned" and d_new["media_type"] == "unknown", d_new["pool"])
    ck("  隨身碟自動判斷（USB／removable = 是）", d_new["is_portable"] == 1)
    ck("  畫面講清楚歸哪一池、之後去哪改", "歸「未指定」" in out and "選這顆 → 硬碟資料" in out)
    ck("  不能從程式退出的：提醒用「安全移除硬體」，也不給安全退出那一項",
       "請用右下角的「安全移除硬體」" in out and "安全退出，接下一顆" not in out)
    ck("  掃的是完整掃描（走訪＋探測＋補測 partial）",
       SCANS and {k: SCANS[0][2][k] for k in FULL} == FULL, str(SCANS))
    snaps = [f for f in os.listdir(str(config.EXPORT_DIR)) if f.startswith("清單檔_")]
    ck("★ 掃完自動存清單檔", any("新增磁碟區" in f for f in snaps) and "清單檔：" in out, str(snaps))
    ck("  掃完帶到下一步：說完成、可以匯出或查看", "掃描完成" in out and "1  彙整匯出" in out
       and "2  查看這顆硬碟" in out)

    v_weak = vol(make_tree("_ob_weak"), "OB-WEAK", label="弱")
    v_weak.extra.pop("disk_signature")
    PLUGGED[:] = [v_weak]
    _r, out, asked = run(app._home, inputs=["", "1", "只剩卷序號", "0"])
    ck("  讀不到磁碟區 GUID 也讀不到分割表：講清楚只能靠卷序號認",
       "這次讀不到磁碟區 GUID" in out and "卷序號擋不住克隆碟" in out, out[-600:])

    # NTFS → 主池；自己打名字；可以安全退出
    D_N2 = make_tree("_ob_new2")
    v_n2 = vol(D_N2, "OB-NEW2", fs="NTFS", label="NTFS新碟")
    PLUGGED[:] = [v_n2]
    reset_spies()
    gone = []
    target = eject.Target(mount=D_N2, disk_number=1, bus="USB", letters=[D_N2[:2]])
    with Patch((ui, "ask_yes_no", boom_yn), (eject, "plan", lambda m: target),
               (eject, "eject", lambda t: (gone.append(t), (True, ""))[1])):
        _r, out, asked = run(app._home, inputs=["", "1", "  我自己取的名字  ", "1", "", "q"])
    d2 = db.q1("SELECT * FROM disk WHERE volume_serial='OB-NEW2'")
    ck("  自己打的名字照存（去掉頭尾空白）；NTFS 歸主池",
       d2 is not None and d2["nickname"] == "我自己取的名字" and d2["pool"] == "main",
       str(dict(d2) if d2 else None))
    ck("★ 掃完選「安全退出，接下一顆」：真的退出，回到首頁接下一顆",
       gone == [target] and "已安全退出，現在可以拔了" in out
       and out.rindex("接著的硬碟") > out.index("已安全退出"), out[-600:])

    # 名字重複：再問一次
    D_N3 = make_tree("_ob_new3")
    v_n3 = vol(D_N3, "OB-NEW3", fs="NTFS", label="第三顆")
    PLUGGED[:] = [v_n3]
    reset_spies()
    _r, out, asked = run(app._home, inputs=["", "1", "我自己取的名字", "不重複的名字", "0"])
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
        _r, out, asked = run(app._home, inputs=["", "1", "會失敗的名字", "", "0", "q"])
    ck("  登記失敗：說「登記沒成功」與原因、不掃、沒多出一顆碟，程式不會掛掉",
       "登記沒成功：RuntimeError: 模擬：登記失敗" in out and not SCANS and n_disks() == n1
       and out.rindex("接著的硬碟") > out.index("登記沒成功"), out[-300:])

    # Ctrl+C 在取名那一題：什麼都不做
    D_N4 = make_tree("_ob_new4")
    v_n4 = vol(D_N4, "OB-NEW4", fs="exFAT", label="取消用")
    PLUGGED[:] = [v_n4]
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(app._home, inputs=["", "1", ctrl_c, "0", "q"])
    ck("★ 在取名那一題按 Ctrl+C：沒有登記、沒有掃描（不會照建議名字偷偷開掃）",
       n_disks() == n1 and not SCANS and "已取消：沒有登記，也沒有掃描" in out
       and db.q1("SELECT 1 FROM disk WHERE volume_serial='OB-NEW4'") is None, out[-300:])
    ck("  取消之後不是離開程式：留在這顆的頁面，0 回首頁", len(asked) == 5, str(asked))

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
    GO = ["", "1", "0", "q"]            # 辨識 → 更新掃描 → 掃完回首頁 → 離開
    # 現況：8 個檔都測過。改一個、加兩個、拿掉一個。
    put(D_OLD, "d0/f0.txt", ("改過" * 50).encode("utf-8"))
    put(D_OLD, "新增/a.txt", b"new a")
    put(D_OLD, "新增/b.txt", b"new b")
    os.remove(os.path.join(D_OLD, "d1", "f1.txt"))
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=GO)
    probed = sorted(PROBED)
    ck("★ 更新掃描：沒有任何提問就開始（只有選單）",
       not has_yn(asked) and len(asked) == 4
       and not any("名字" in p for p in asked), str([p.strip() for p in asked]))
    ck("★ 只補測「新增的 2 個＋改過的 1 個」；測過沒變的 6 個不重做",
       probed == ["d0/f0.txt", "新增/a.txt", "新增/b.txt"], str(probed))
    ck("  新增的進了編目", n_files(did_old) == 8 - 1 + 2, str(n_files(did_old)))
    gone_row = db.q1("SELECT missing_since FROM file WHERE disk_id=? AND rel_path='d1/f1.txt'", (did_old,))
    ck("  拿掉的檔案：標成已消失，那一列還在（沒有刪除）", gone_row is not None and gone_row["missing_since"])
    ck("  畫面說明這次會做什麼，也提醒找不到的檔案", "只補測新增、有變動、上次沒測完的檔" in out
       and "在碟上已經找不到了" in out)
    ck("  掃完：已完成、存了清單檔", db.q1("SELECT scan_state FROM disk WHERE disk_id=?", (did_old,))
       ["scan_state"] == "done" and "清單檔：" in out)

    # 再選一次：什麼都沒變 → 一個檔都不重測
    reset_spies()
    _r, out, asked = run(app._home, inputs=GO)
    ck("★ 馬上再選一次：沒有變動 = 一個檔都不重測（不重複）", len(SCANS) == 1 and PROBED == [], str(PROBED))

    # 上次沒掃完：接著跑
    put(D_OLD, "d0/g.txt", b"after")
    db.execute("UPDATE disk SET scan_state='interrupted', walk_status='interrupted'"
               " WHERE disk_id=?", (did_old,))
    reset_spies()
    _r, out, asked = run(app._home, inputs=GO)
    ck("  上次中斷的碟：說「上次的狀態：中斷，這次會接著跑」，跑完恢復已完成",
       "上次的狀態：中斷" in out and "這次會接著跑" in out
       and disks.get_disk(did_old)["scan_state"] == "done" and PROBED == ["d0/g.txt"], str(PROBED))

    # 登記過、從來沒掃過
    D_FRESH = make_tree("_ob_fresh", n=5)
    v_fr = vol(D_FRESH, "OB-FR1", label="登記沒掃")
    did_fr = disks.register(v_fr, "登記沒掃", pool="main")
    PLUGGED[:] = [v_fr]
    reset_spies()
    _r, out, asked = run(app._home, inputs=GO)
    ck("  登記過但從來沒掃的碟：說第一次掃，直接掃完", "第一次掃這顆碟" in out
       and n_files(did_fr) == 5 and not has_yn(asked))

    # 工具沒裝：講一聲，不問
    PLUGGED[:] = [v_old]
    reset_spies()
    with Patch((tools, "have", lambda k: False), (ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=GO)
    ck("  缺工具：說哪些 metadata 會缺、裝好再掃一次會補，但不擋、不問",
       "這些工具沒找到" in out and "ffprobe" in out and "缺的會自動補測" in out
       and len(SCANS) == 1)

    # 掃描中途出錯：說出來、回首頁，不能整個程式掛掉
    def boom_scan(disk_id, mount, **kw):
        raise RuntimeError("模擬：掃描炸了")
    reset_spies()
    with Patch((scanner, "scan", boom_scan)):
        _r, out, asked = run(app._home, inputs=["", "1", "", "q"])
    ck("  掃描出錯：說「掃描出錯」與原因、停下來讓你看、回到首頁（程式不會掛掉）、沒存清單檔",
       "掃描出錯：模擬：掃描炸了" in out and "清單檔：" not in out and "掃描完成" not in out
       and out.rindex("接著的硬碟") > out.index("掃描出錯")
       and any("按 Enter 繼續" in p for p in asked), out[-300:])

    # 這趟沒有掃到「已完成」（例如被中斷）：不能說「掃完了」、不存清單檔
    def half_scan(disk_id, mount, **kw):
        SCANS.append((disk_id, mount, dict(kw)))
        db.execute("UPDATE disk SET scan_state='interrupted' WHERE disk_id=?", (disk_id,))
        return {"walk": {"files": 3, "dirs": 1, "bytes": 30, "status": "interrupted"}}
    reset_spies()
    snaps0 = set(os.listdir(str(config.EXPORT_DIR)))
    with Patch((scanner, "scan", half_scan)):
        _r, out, asked = run(app._home, inputs=GO)
    ck("★ 這趟沒有掃到「已完成」：說「還沒掃完」、不說「掃完了」、不存清單檔",
       "還沒掃完，進度已保存" in out and "這顆碟掃完了" not in out and "掃描完成" not in out
       and "清單檔：" not in out and set(os.listdir(str(config.EXPORT_DIR))) == snaps0, out[-300:])
    db.execute("UPDATE disk SET scan_state='done' WHERE disk_id=?", (did_old,))

    # ═════════════════════════════════════════════ D：安全
    ck.section("D) 安全：畫面停著時換了碟、無法確定、停用的碟")

    def swap(answer, *vols):
        """停在選單的時候，插著的碟變了，然後才打 answer。"""
        return lambda: (PLUGGED.__setitem__(slice(None), vols), answer)[1]

    def known_then(*vols):
        PLUGGED[:] = [v_old]
        reset_spies()
        return run(app._home, inputs=["", swap("1", *vols), "0", "0", "q"])

    D_SWAP = make_tree("_ob_swap")
    _r, out, asked = known_then(vol(v_old.mount, "OB-OTHER", label="別顆"))
    ck("★ 同一個位置換成別顆碟：不掃、說「剛才變了」", not SCANS and "剛才變了" in out, out[-500:])
    _r, out, asked = known_then()
    ck("  碟被拔掉：不掃、說「剛才變了」", not SCANS and "剛才變了" in out)

    # 克隆碟：分割表、卷序號、容量都一樣，只有實體碟序號不同
    def same_as_old(serial=""):
        v = vol(v_old.mount, v_old.serial, label=v_old.label, cap=v_old.capacity_bytes)
        if serial:
            v.extra["disk_serial"] = serial
        return v
    for first, then, ok in ((same_as_old("THE-REAL-ONE"), same_as_old("OTHER-PHYSICAL-DISK"), False),
                            (same_as_old("THE-REAL-ONE"), same_as_old(), True)):
        PLUGGED[:] = [first]
        reset_spies()
        _r, out, asked = run(app._home, inputs=["", swap("1", then), "0", "q"])
        ck("  這一刻讀不到實體碟序號（PowerShell 逾時）：不算換碟，照掃（不要假警報）" if ok else
           "★ 只有「實體碟序號」不同（克隆碟）：不掃、說「剛才變了」",
           bool(SCANS) == ok and ("剛才變了" in out) != ok, out[-500:])
    moved = vol(os.path.join(SB, "_ob_old_moved"), v_old.serial, label=v_old.label, cap=v_old.capacity_bytes)
    _r, out, asked = known_then(moved)
    ck("  碟機代號變了（剛才是 E:、現在是 G:）：不掃，請使用者重看", not SCANS and "剛才變了" in out)

    # 「同一顆」的判斷規則（單元）
    def mk(mount="X:\\", serial="SV1", fs="NTFS", cap=10 ** 12, ds="", table="1"):
        v2 = vol(mount, serial, fs=fs, cap=cap)
        v2.extra.update(disk_signature=table, disk_size=1000)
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
        ("分割表不同", app._same_volume(mk(), mk(table="2")), False),
    ]
    bad = [n for n, got, want in cases if got is not want]
    ck("  「同一顆」的判斷規則：碟機代號／卷序號／檔案系統／分割表不同 = 不同；"
       "容量與實體碟序號只有兩邊都讀到才拿來比", not bad, str(bad))

    # 選單「新增硬碟」裡看得到系統碟，但要特別說「是」才會動它
    PLUGGED[:] = [v_sys]
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(app._home, inputs=["2", "1", "1", "", "0", "q"])
    ck("★ 新增硬碟選到系統碟：先問，直接按 Enter 就不登記、不掃",
       "這是系統碟（電腦本身）" in out and n_disks() == n1 and not SCANS, out[-500:])

    # 按下去的那一刻列舉磁碟區失敗：說原因，不掃（不要說成「碟變了」）
    PLUGGED[:] = [v_old]
    broken = {"on": False}

    def flaky():
        if broken["on"]:
            raise OSError("模擬：列舉失敗")
        return list(PLUGGED)
    reset_spies()
    with Patch((app, "list_volumes", flaky)):
        _r, out, asked = run(app._home, inputs=["", lambda: (broken.update(on=True), "1")[1], "", "0", "q"])
    ck("  按下去的那一刻列舉失敗：說沒有成功與原因、不掃（不會說成碟變了）",
       not SCANS and "掃描沒有成功：OSError: 模擬：列舉失敗" in out and "剛才變了" not in out, out[-600:])

    # 新碟：停在頁面時換成別顆碟
    D_NEW5 = make_tree("_ob_new5")
    v_n5 = vol(D_NEW5, "OB-NEW5", fs="exFAT", label="將被換掉")
    v_n5x = vol(D_NEW5, "OB-NEW5X", fs="exFAT", label="換成的另一顆")
    PLUGGED[:] = [v_n5]
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(app._home, inputs=["", swap("1", v_n5x), "0", "q"])
    ck("★ 新碟：那個位置換成別顆碟：不問名字、不登記、不掃",
       n_disks() == n1 and not SCANS and "剛才變了" in out
       and not any("名字" in p for p in asked), str(asked))
    PLUGGED[:] = [v_n5]
    _r, out, asked = run(app._home, inputs=["", "1", swap("取名時換碟", v_n5x), "", "0", "q"])
    ck("★ 取名的時候換成別顆碟：不掃（不會把別顆的檔案記到這個名字下）", not SCANS and "剛才變了" in out, out[-500:])
    PLUGGED[:] = [vol(D_NEW5, "OB-NEW5Y", fs="exFAT", label="再換")]
    n1 = n_disks()
    _r, out, asked = run(app._home, inputs=["0", "2", "1", swap("1", v_n5x), "", "0", "q"])
    ck("★ 從「新增硬碟」走也一樣：換了碟就不登記、不掃", n_disks() == n1 and not SCANS and "剛才變了" in out, out[-500:])
    PLUGGED[:] = [vol(D_NEW5, "OB-NEW5Z", fs="exFAT", label="又換")]
    _r, out, asked = run(app._home, inputs=["0", "2", "1", "1", swap("新增頁取名時換碟", v_n5x), "", "0", "q"])
    ck("★ 從「新增硬碟」走，取名的時候換碟：不掃", "剛才變了" in out and not SCANS
       and disks.get_by_nickname("新增頁取名時換碟") is not None, out[-500:])
    # 已經登記了：不再登記一次
    n1 = n_disks()
    _r, out, asked = run(app._quick_register, v_n5, inputs=[""])
    ck("  這顆已經被登記了：不再登記一次、也不問名字", n_disks() == n1 and _r is None
       and "已經建檔了" in out and not any("名字" in p for p in asked), out)

    # 無法確定：不自動掃；直接按 Enter 什麼都不做
    PLUGGED[:] = [v_sus_now]
    reset_spies()
    _r, out, asked = run(app._home, inputs=["", "", "0", "q"])
    ck("★ 無法確定的碟：不自動掃；列出對照問是哪一種，Enter 不算回答，0 = 保持原狀",
       not SCANS and "這是哪一種？" in out
       and disks.get_disk(did_sus)["capacity_bytes"] == 10 ** 12, str([p.strip() for p in asked]))
    _r, out, asked = run(app._home, inputs=["", "1", "0", "q"])
    ck("  使用者明說「是同一顆」：更新登記，進已建檔的頁，不會自動開掃",
       not SCANS and disks.get_disk(did_sus)["capacity_bytes"] == 4 * 10 ** 11
       and ("1  繼續掃描" in out or "1  更新掃描" in out), out[-600:])
    ck("  更新之後它就是認得的碟了", [d["disk_id"] for d, _v in disks.match_online(write=False)[0]] == [did_sus])

    # 無法確定的碟：停在那一題時換成第三顆碟 → 什麼都不改
    D_S2 = make_tree("_ob_sus2")
    did_s2 = disks.register(vol(D_S2, "OB-SUS2", label="可疑二", cap=10 ** 12), "可疑二號", pool="main")
    s2_now, s2_other = (vol(D_S2, "OB-SUS2", label="可疑二", cap=c * 10 ** 11) for c in (4, 3))
    PLUGGED[:] = [s2_now]
    reset_spies()
    _r, out, asked = run(app._home, inputs=["", swap("1", s2_other), "0", "q"])
    ck("★ 停在「是不是同一顆」時換成第三顆碟：不改登記（不會把別顆碟的身分寫進去）",
       not SCANS and "剛才變了" in out and disks.get_disk(did_s2)["capacity_bytes"] == 10 ** 12, out[-500:])

    # 「僅建檔 → 現在接著的」裡的多選版（_resolve_suspects）
    PLUGGED[:] = [s2_now]
    sus_list = disks.match_online(write=False)[2]
    _r, out, asked = run(app._resolve_suspects, sus_list, inputs=["1", "0"])
    ck("  僅建檔：無法確定的多選 → 單顆那一題選 0，保持原狀",
       "保持原狀" in out
       and disks.get_disk(did_s2)["capacity_bytes"] == 10 ** 12, str([p.strip() for p in asked]))
    _r, out, asked = run(app._resolve_suspects, sus_list, inputs=["1", "1"])
    ck("  僅建檔：選「是同一顆」才更新登記", disks.get_disk(did_s2)["capacity_bytes"] == 4 * 10 ** 11
       and "已更新" in out)

    # 停用的碟
    PLUGGED[:] = [v_off]
    reset_spies()
    _r, out, asked = run(app._home, inputs=["", "0", "1", "1", "2", "", "0", "q"])
    ck("★ 停用的碟：頁面上沒有掃描，第一項去重新啟用", not SCANS and "1  硬碟資料" in out
       and "在這裡重新啟用" in out and disks.get_disk(did_off)["active"] == 0, out[-500:])

    # ═════════════════════════════════════════════ E：健康檢查
    ck.section("E) 健康檢查：選配，不自動做、不問")
    PLUGGED[:] = [v_old]
    put(D_OLD, "d0/h.txt", b"health")
    reset_spies()
    HEALTH.update(verdict="danger", reasons=["event"])
    with Patch((ui, "ask_yes_no", boom_yn)):
        _r, out, asked = run(app._home, inputs=GO)
    ck("★ 健檢是選配：掃描前不會自己跑健檢，也不問",
       not HEALTH_CALLS and len(SCANS) == 1 and not has_yn(asked), out[-400:])
    reset_spies()
    for boom, text in ((RuntimeError("模擬：讀不到"), "檢查失敗"),
                       (KeyboardInterrupt(), "已停止健檢")):
        HEALTH["raise"] = boom
        with Patch((app, "_health_precheck", lambda *a, **k: True)):
            _r, out, asked = run(app._health_check_all, inputs=[""])
        ck(f"  手動健檢遇到 {type(boom).__name__}：說「{text}」，程式不會被關掉", text in out, out[-300:])
    HEALTH["raise"] = None
    HEALTH.update(verdict="good", reasons=[])

    # ═════════════════════════════════════════════ F：結構
    ck.section("F) 結構：這條路上沒有 Y/N、沒有選池／選模式")
    read = lambda n: open(os.path.join(ROOT, "diskorg", n), encoding="utf-8").read()  # noqa: E731
    src, home_src = read("app.py"), read("home.py")
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    FORBID = {"ask_yes_no", "ask_menu", "ask_pick", "ask_multi", "ask_text", "ask_int"}
    offenders = []
    for name in ("_home", "_quick_register", "_quick_scan", "_same_volume", "_still_same", "_scan_tick",
                 "_after_scan", "_scan_then_next"):
        if name not in fns:
            offenders.append(f"{name}（不存在）")
    for label, root_node in [(n, fns[n]) for n in fns if n in
                             ("_home", "_quick_register", "_quick_scan", "_same_volume", "_still_same",
                              "_scan_tick", "_after_scan", "_scan_then_next")] + [("home.py", ast.parse(home_src))]:
        for node in ast.walk(root_node):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in FORBID):
                offenders.append(f"{label}:{node.lineno} {node.func.attr}")
    ck("★ 接上到掃完的程式裡沒有 Y/N、選池、選型式、選模式（只剩取名與選單）",
       not offenders, "; ".join(offenders))
    calls = {getattr(n.func, "attr", "") for f in ("_quick_scan", "_scan_mode", "_full_rescan", "_scan_all")
             for n in ast.walk(fns[f]) if isinstance(n, ast.Call)}
    ck("  每條掃描路徑都不會呼叫健檢", "check_disk" not in calls and "check_volume" not in calls, str(sorted(calls)))
    rep_src = read("report.py")
    ck("  HTML 報表裡「還沒做過健康檢查」寫的選單位置，就是真的位置",
       f"「{pages.WHERE['health']}」" in rep_src, pages.WHERE["health"])

    # 整支 main() 走一遍（鎖、啟動檢查、首頁、離開）
    PLUGGED[:] = []
    _r, out, asked = run(app.main, inputs=["q"])
    ck("  整支 main() 走一遍：開程式 → 首頁 → 打 Q → 說掰掰、結束碼 0",
       _r == 0 and "接著的硬碟" in out and "掰掰" in out, out[-300:])

    # ═════════════════════════════════════════════ H：分段掃描
    ck.section("H) 已建檔的硬碟 → 更新掃描：每一種掃法用對的參數")
    D_H = make_tree("_ob_oldmenu", n=6)
    v_h = vol(D_H, "OB-HOLD1", label="舊選單用")
    did_h = disks.register(v_h, "舊選單碟", pool="main")
    PLUGGED[:] = [v_h]
    modes = [
        ("更新變動", ["1"], FULL),
        ("只走訪目錄", ["3", "1", "1", ""], {"do_walk": True, "do_probe": False, "retry_partial": False}),
        ("只補探測", ["3", "1", "2", "", ""], {"do_walk": False, "do_probe": True, "retry_partial": True}),
    ]
    for label, path, kw in modes:
        reset_spies()
        _r, out, asked = run(pages.disk_scan_page, did_h, inputs=path + [""])
        ck(f"  {label}：用對的參數呼叫掃描、畫出「結果」",
           len(SCANS) == 1 and {k: SCANS[0][2][k] for k in kw} == kw and "結果" in out
           and ("走訪：" in out) == kw["do_walk"] and ("探測：" in out) == kw["do_probe"],
           f"{SCANS} {out[-400:]}")
    ck("  掃完：碟是「已完成」、6 個檔都在編目裡",
       disks.get_disk(did_h)["scan_state"] == "done" and n_files(did_h) == 6)
    reset_spies()
    n1 = n_disks()
    _r, out, asked = run(pages.disk_scan_page, did_h, inputs=["2", ""])
    ck("★ 完整重掃：先問，直接按 Enter 就不動", not SCANS and n_disks() == n1 and n_files(did_h) == 6)
    _r, out, asked = run(pages.disk_scan_page, did_h, inputs=["2", "y", "", ""])
    ck("★ 完整重掃：舊清單整份封存、重新掃一次", len(SCANS) == 1 and n_disks() == n1 + 1
       and n_files(did_h) == 6 and len(PROBED) == 6, f"{len(SCANS)} {n_disks()} {len(PROBED)}")
    with Patch((disks, "archive_catalog", lambda *a: (_ for _ in ()).throw(disks.BackupFailed("空間不夠")))):
        reset_spies()
        _r, out, asked = run(pages.disk_scan_page, did_h, inputs=["2", "y", "", ""])
    ck("★ 封存前的備份失敗：不掃、舊清單不動", not SCANS and "舊清單沒有動" in out and n_files(did_h) == 6)

ck("★ 整份測試裡：沒有任何一次「輸入結束之後還在轉圈」，也沒有任何一次一鍵被問了 Y/N",
   not EVENTS, "; ".join(EVENTS))

# 沒有漏進真正的資料夾
real_data = os.path.join(ROOT, "data")
leaks = [f for f in (os.listdir(real_data) if os.path.isdir(real_data) else [])
         if f not in (".gitkeep",)]
ck("測試沒有碰到真正的 data 資料夾", not leaks, str(leaks))

sys.exit(ck.finish())
