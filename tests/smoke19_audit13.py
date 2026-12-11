"""v0.9.5：第 13 輪審查（使用者轉來的報告，7 條）逐條驗證。

每一段都是「修之前會發生的事」，拆掉對應的修正就會失敗：
  A 走訪途中出一般錯誤：碟要記成「掃到一半出錯停止」，不可以停在「走訪中」、
    walk_status 留著上一次的 done（之後只補探測會把它翻成「已完成」）；
    開程式時收拾以前留下來、停在「走訪中」的碟
  B aborted 是正式的狀態：有中文名字、算「編目不完整」、報表裡是紅色
  C 匯出的 CSV：以 = + - @ Tab CR 開頭的格子前面加 '（Excel 不會當成公式）；
    程式裡只准用 csvsafe 寫 CSV
  D 進度列不可以比視窗寬（折行之後 \\r 只回到最後一行，畫面會一直往下捲）
  E 選單、Y/N、數字：全形與「²」這類字不會被拒絕、也不會讓程式出錯；
    暱稱之類的文字照原樣
  F 全新的編目第一次進爭議區，不可以說「編目在上次整理之後有變動」
  G settings.json 存成 ANSI（或格式錯）時，用中文說怎麼修、說後果
"""
from __future__ import annotations

import ast
import builtins
import csv
import glob
import io
import json
import os
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("audit13")
from diskorg import (app, db, disks, disputes, kinds, report, scanner, ui,  # noqa: E402
                     volumes)

ck = _bootstrap.Checker("=" * 70 + "\nsmoke19：第 13 輪審查（v0.9.5）")
config.ensure_dirs()
s0 = config.load_settings()
s0["thumbs"]["enabled"] = False
config.save_settings(s0)
db.init_db()
SB = str(_bootstrap.SANDBOX)
ROOT = _bootstrap.ROOT


def put(root, rel, data: bytes):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


def register(root, nick, serial):
    v = volumes.Volume(mount=root, label=nick, serial=serial, filesystem="NTFS",
                       drive_type="removable", capacity_bytes=10 ** 12,
                       free_bytes=10 ** 11)
    return disks.register(v, nick, pool="main")


def capture(fn, *a, inputs=(), **kw):
    feed = list(inputs)
    real = builtins.input

    def fake(prompt=""):
        print(prompt, end="")
        if not feed:
            raise EOFError
        return feed.pop(0)

    buf = io.StringIO()
    builtins.input = fake
    try:
        with redirect_stdout(buf):
            rv = fn(*a, **kw)
    finally:
        builtins.input = real
    return rv, buf.getvalue()


def quiet(fn, *a, **kw):
    with redirect_stdout(io.StringIO()):
        return fn(*a, **kw)


# ═══════════════════════════════════════════════ A：走訪途中出一般錯誤
ck.section("A) 走訪途中出一般錯誤：碟要記成「掃到一半出錯停止」")
DA = os.path.join(SB, "_a13_walk")
shutil.rmtree(DA, ignore_errors=True)
for i in range(30):
    put(DA, f"d{i % 3}/f{i}.txt", b"x" * (i + 1))
did_a = register(DA, "十三甲", "AUD13-A")
quiet(scanner.scan, did_a, DA)
d = disks.get_disk(did_a)
ck("準備：第一次完整掃描是「已完成」", d["scan_state"] == "done" and d["walk_status"] == "done")
with open(os.path.join(DA, "d0", "f0.txt"), "ab") as f:
    f.write(b"changed")
_real_kind = kinds.kind_of
_n = {"n": 0}


def kind_boom(name):
    _n["n"] += 1
    if _n["n"] == 5:
        raise RuntimeError("模擬：走訪途中出錯")
    return _real_kind(name)


kinds.kind_of = kind_boom
try:
    res = quiet(scanner.walk_disk, did_a, DA)
finally:
    kinds.kind_of = _real_kind
d = disks.get_disk(did_a)
ck("★ 走訪丟 RuntimeError：碟記成 aborted（不是停在「走訪中」、不是上一次的 done）",
   res["status"] == "aborted" and d["scan_state"] == "aborted" and d["walk_status"] == "aborted",
   f"scan_state={d['scan_state']} walk_status={d['walk_status']}")
last = db.q1("SELECT status, end_reason FROM scan_run WHERE disk_id=? AND phase='walk'"
             " ORDER BY run_id DESC LIMIT 1", (did_a,))
ck("  走訪場次的 end_reason 說得出原因（給人看的那一欄）",
   last["status"] == "aborted" and "模擬：走訪途中出錯" in (last["end_reason"] or ""),
   str(dict(last)))
ck("  回傳值也帶著原因（scan() 會印出來）", "模擬：走訪途中出錯" in res.get("end_reason", ""))
quiet(scanner.scan, did_a, DA, do_walk=False)
d = disks.get_disk(did_a)
ck("★ 之後「只補探測」不可以把它翻成「已完成」（最後一次走訪其實中止了）",
   d["scan_state"] == "aborted", d["scan_state"])
quiet(scanner.scan, did_a, DA)
d = disks.get_disk(did_a)
ck("  重新完整掃描一次就恢復「已完成」", d["scan_state"] == "done", d["scan_state"])

# scan() 的畫面：走訪出錯停下時說原因
_n["n"] = 0
kinds.kind_of = kind_boom
try:
    _r, scan_out = capture(scanner.scan, did_a, DA)
finally:
    kinds.kind_of = _real_kind
ck("  掃描畫面說「掃到一半出錯停止」與原因、怎麼恢復",
   "掃到一半出錯停止" in scan_out and "原因：" in scan_out and "模擬：走訪途中出錯" in scan_out
   and "完整掃描" in scan_out)

# 寫不進資料庫的話：走訪的收尾也失敗了 → 下次開程式要收拾
_n["n"] = 0
kinds.kind_of = kind_boom
_real_update = disks.update_disk


def update_fails(disk_id, **kw):
    if "walk_status" in kw:
        raise OSError("模擬：資料庫寫不進去")
    return _real_update(disk_id, **kw)


disks.update_disk = update_fails
try:
    quiet(scanner.walk_disk, did_a, DA)
finally:
    kinds.kind_of = _real_kind
    disks.update_disk = _real_update
d = disks.get_disk(did_a)
ck("  （準備）收尾也寫不進去時：碟停在「走訪中」、場次已經是 aborted",
   d["scan_state"] == "walking" and db.scalar(
       "SELECT COUNT(*) FROM scan_run WHERE disk_id=? AND status='running'", (did_a,), 0) == 0)
ck("  close_orphan_runs() 看不到它（只看進行中的場次）", scanner.close_orphan_runs() == 0
   and disks.get_disk(did_a)["scan_state"] == "walking")
fixed = scanner.repair_stuck_walks()
d = disks.get_disk(did_a)
ck("★ 開程式時 repair_stuck_walks() 收拾：記成 aborted（最後一次走訪場次是 aborted）",
   fixed == [(did_a, "aborted")] and d["scan_state"] == "aborted"
   and d["walk_status"] == "aborted", str(fixed))
ck("  再跑一次：沒有東西要收拾", scanner.repair_stuck_walks() == [])

DA2 = os.path.join(SB, "_a13_walk2")
shutil.rmtree(DA2, ignore_errors=True)
put(DA2, "x.txt", b"x")
did_a2 = register(DA2, "十三乙", "AUD13-A2")
disks.update_disk(did_a2, scan_state="walking", walk_status="walking")
ck("  從來沒有走訪場次、卻停在「走訪中」的：記成「中斷」",
   scanner.repair_stuck_walks() == [(did_a2, "interrupted")]
   and disks.get_disk(did_a2)["scan_state"] == "interrupted")
run_id = scanner._start_run(did_a2, DA2, "walk")
disks.update_disk(did_a2, scan_state="walking")
ck("  有進行中的場次的不碰（那是 close_orphan_runs() 的事）",
   scanner.repair_stuck_walks() == [] and disks.get_disk(did_a2)["scan_state"] == "walking")
ck("  close_orphan_runs() 照舊收拾那一種", scanner.close_orphan_runs() == 1
   and disks.get_disk(did_a2)["scan_state"] == "interrupted")


DA3 = os.path.join(SB, "_a13_walk3")
shutil.rmtree(DA3, ignore_errors=True)
put(DA3, "y.txt", b"y")
did_a3 = register(DA3, "十三己", "AUD13-A3")
disks.update_disk(did_a3, scan_state="walking", walk_status="walking")
_r, main_out = capture(app.main, inputs=["0"])
ck("★ 開程式時真的會收拾，並且說哪一顆、改成什麼、怎麼恢復",
   "十三己" in main_out and "上次走訪沒有收好" in main_out and "「中斷」" in main_out
   and "完整掃描" in main_out and disks.get_disk(did_a3)["scan_state"] == "interrupted",
   main_out[:200])

# ═══════════════════════════════════════════════ B：aborted 是正式的狀態
ck.section("B) aborted：有中文名字、算「編目不完整」、報表裡是紅色")
DB_ = os.path.join(SB, "_a13_abort")
shutil.rmtree(DB_, ignore_errors=True)
for i in range(10):
    put(DB_, f"f{i}.txt", b"y" * (i + 1))
did_b = register(DB_, "十三丙", "AUD13-B")
_real_commit = scanner._safe_commit
scanner._safe_commit = lambda: False          # 最後一批寫不進去
try:
    rb = quiet(scanner.walk_disk, did_b, DB_)
finally:
    scanner._safe_commit = _real_commit
d = disks.get_disk(did_b)
ck("準備：最後一批寫不進去 → aborted", rb["status"] == "aborted" and d["scan_state"] == "aborted")
ck("★ 畫面上的名字是中文（不是 aborted）",
   scanner.state_label("aborted") == "掃到一半出錯停止")
ck("★ 算「編目不完整」", "aborted" in scanner.INCOMPLETE_STATES)


def state_literals(pkg_dir):
    """寫進 scan_state／walk_status 的字面值：update_disk(...=) 的關鍵字參數、
    scanner 裡 status／state／ws 這三個變數的指定、SQL 字串裡的 scan_state='…'。"""
    import re as _re
    out = {}
    for dp, dn, fn in os.walk(pkg_dir):
        dn[:] = [x for x in dn if x != "__pycache__"]
        for f in fn:
            if not f.endswith(".py"):
                continue
            pth = os.path.join(dp, f)
            with open(pth, encoding="utf-8") as fh:
                src = fh.read()
            rel = os.path.relpath(pth, pkg_dir)
            for node in ast.walk(ast.parse(src)):
                vals = []
                if isinstance(node, ast.keyword) and node.arg in ("walk_status", "scan_state"):
                    vals = [node.value]
                elif f == "scanner.py" and isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id in ("status", "state", "ws")
                        for t in node.targets):
                    vals = [node.value]
                for v in list(vals):
                    if isinstance(v, ast.IfExp):
                        vals += [v.body, v.orelse]
                for v in vals:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        out.setdefault(v.value, []).append(f"{rel}:{node.lineno}")
            for m in _re.finditer(r"scan_state\s*=\s*'(\w+)'", src):
                out.setdefault(m.group(1), []).append(f"{rel}:SQL")
    return out


_lits = state_literals(os.path.join(ROOT, "diskorg"))
_unnamed = {k: v for k, v in _lits.items() if k not in scanner.STATES}
ck("★ 程式裡寫進「掃描狀態」的每一個值都在狀態表裡（以後新增的狀態也會被抓到）",
   not _unnamed and {"aborted", "done", "interrupted", "walking"} <= set(_lits),
   str(_unnamed) if _unnamed else str(sorted(_lits)))
_r, status_out = capture(app.menu_status, inputs=["0"]) if hasattr(app, "menu_status") else (None, "")
ck("  「編目狀態」畫面把它列在「編目不完整的碟」底下",
   "編目不完整的碟" in status_out and "十三丙" in status_out
   and "掃到一半出錯停止" in status_out)
html_path = report.build_html(os.path.join(SB, "_a13_report.html"))
html = open(html_path, encoding="utf-8").read()
ck("  HTML 報表：在「編目不完整」那一塊、而且標成紅色（bad）",
   "編目不完整" in html and "十三丙 — 掃到一半出錯停止" in html
   and '<span class="tag bad">掃到一半出錯停止</span>' in html)
pend_before = disks.disk_stats(did_b)["pending"]
quiet(scanner.scan, did_b, DB_, do_walk=False)
ck("  走訪出錯停下的碟，探測完也還是不完整（走訪的問題壓過探測的結果）",
   disks.get_disk(did_b)["scan_state"] == "aborted", str(pend_before))
ok_t, why_t = __import__("diskorg.policy", fromlist=["x"]).disk_is_scan_trusted(
    disks.get_disk(did_b))
ck("  第③段不收這顆（訊息是中文）", not ok_t and "掃到一半出錯停止" in why_t, why_t)

# ═══════════════════════════════════════════════ C：CSV
ck.section("C) 匯出的 CSV：Excel 不會把任何一格當成公式")
DC = os.path.join(SB, "_a13_csv")
shutil.rmtree(DC, ignore_errors=True)
risky_names = ["-1.jpg", "+1 筆記.txt", "@2x.png", '=HYPERLINK("example.invalid","點我").txt']
for n in risky_names:
    put(DC, n, b"z" * 10)
put(DC, "正常.txt", b"ok")
put(DC, "-資料夾/裡面.txt", b"in")
same = os.urandom(6000)
put(DC, "=dup_a.bin", same)
put(DC, "=dup_b.bin", same)
did_c = register(DC, "十三丁", "AUD13-C")
quiet(scanner.scan, did_c, DC)
fid = db.scalar("SELECT file_id FROM file WHERE disk_id=? AND name='正常.txt'", (did_c,), None)
db.execute("INSERT OR REPLACE INTO doc_meta(file_id, creator, last_modified_by) VALUES(?,?,?)",
           (fid, "=1+1", "@SUM(A1)"))
quiet(disputes.rebuild)
g = db.q1("SELECT dispute_id FROM dispute WHERE kind='same_content'", ())
if g is not None:
    disputes.decide(g["dispute_id"], "later", note="=cmd|' /C calc'!A0")
outs = quiet(report.export_csvs)
RISKY = ("=", "+", "-", "@", "\t", "\r")
bad_cells, prefixed = [], set()
for p in outs:
    with open(p, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    for r in rows[1:]:
        for c in r:
            if c[:1] in RISKY:
                bad_cells.append((os.path.basename(p), c))
            if c.startswith("'"):
                prefixed.add(c)
ck("★ 每一份匯出的 CSV 都沒有以 = + - @ Tab CR 開頭的格子",
   not bad_cells and len(outs) >= 3, str(bad_cells[:4]))
ck("  檔名、資料夾名：前面加 '（-1.jpg → '-1.jpg）",
   all("'" + n in prefixed for n in risky_names) and "'-資料夾/裡面.txt" in prefixed,
   str(sorted(prefixed)[:6]))
ck("  文件作者／最後修改者（來自檔案內容）也一樣", "'=1+1" in prefixed and "'@SUM(A1)" in prefixed)
ck("  爭議區 CSV 的備註也一樣", g is not None and "'=cmd|' /C calc'!A0" in prefixed)
listing = [p for p in outs if "檔案清單" in os.path.basename(p)][0]
with open(listing, encoding="utf-8-sig", newline="") as f:
    rows = list(csv.reader(f))
hdr = rows[0]
row_ok = [r for r in rows[1:] if r[hdr.index("檔名")] == "正常.txt"][0]
ck("  其他格子原樣（數字、一般檔名不動）",
   row_ok[hdr.index("大小(bytes)")] == "2" and row_ok[hdr.index("相對路徑")] == "正常.txt")
from diskorg import csvsafe  # noqa: E402
ck("  csvsafe.cell：只動以危險字元開頭的文字",
   csvsafe.cell("-x") == "'-x" and csvsafe.cell("\tx") == "'\tx" and csvsafe.cell("x-") == "x-"
   and csvsafe.cell(-5) == -5 and csvsafe.cell(None) is None and csvsafe.cell("") == "")

direct = []
for dp, dn, fn in os.walk(os.path.join(ROOT, "diskorg")):
    dn[:] = [x for x in dn if x != "__pycache__"]
    for f in fn:
        if not f.endswith(".py") or f == "csvsafe.py":
            continue
        pth = os.path.join(dp, f)
        with open(pth, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("writer", "DictWriter") \
                    and isinstance(node.value, ast.Name) and node.value.id == "csv":
                direct.append(f"{f}:{node.lineno}")
ck("★ 程式裡沒有直接用 csv.writer（以後新增的匯出也會經過 csvsafe）", not direct, str(direct))

# ═══════════════════════════════════════════════ D：進度列
ck.section("D) 進度列不可以比視窗寬")


def render_lines(cols, notes, label="探測檔案"):
    old = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = str(cols)
    buf = io.StringIO()
    real = sys.stdout
    sys.stdout = buf
    try:
        p = ui.Progress(total=300000, label=label)
        p.n, p.bytes = 12345, 123456789012
        for nt in notes:
            p.render(nt)
    finally:
        sys.stdout = real
        if old is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = old
    return buf.getvalue().split("\r")[1:]


long_zh = "中" * 40 + ".jpg"
segs = render_lines(120, [long_zh, "a" * 40, "短.jpg"])
ck("★ 120 格的視窗：40 個中文字的檔名，整行還是在 119 格以內",
   all(ui.cwidth(x) <= 119 for x in segs), str([ui.cwidth(x) for x in segs]))
ck("  長的那一次之後，短的那一次補空白也不會超過 119 格",
   ui.cwidth(segs[-1]) <= 119 and "短.jpg" in segs[-1])
segs60 = render_lines(60, [long_zh, "b" * 80])
ck("  視窗縮到 60 格：也在 59 格以內", all(ui.cwidth(x) <= 59 for x in segs60),
   str([ui.cwidth(x) for x in segs60]))
# 同一條進度列，畫到一半視窗被縮小：補空白也要跟著縮（以前補到上一次最長的長度）
_old_cols = os.environ.get("COLUMNS")
_buf = io.StringIO()
_real_out = sys.stdout
sys.stdout = _buf
try:
    os.environ["COLUMNS"] = "120"
    _pg = ui.Progress(total=1000, label="探測檔案")
    _pg.n = 10
    _pg.render(long_zh)
    os.environ["COLUMNS"] = "60"
    _pg.render("短")
finally:
    sys.stdout = _real_out
    if _old_cols is None:
        os.environ.pop("COLUMNS", None)
    else:
        os.environ["COLUMNS"] = _old_cols
_segs_shrink = _buf.getvalue().split("\r")[1:]
ck("  畫到一半視窗縮小：之後每一次（含補的空白）都在新的寬度以內",
   ui.cwidth(_segs_shrink[-1]) <= 59, str([ui.cwidth(x) for x in _segs_shrink]))
segs_ctl = render_lines(120, ["壞\n名字\t.jpg"])
ck("  檔名裡的換行、Tab 不會把一行拆成兩行", "\n" not in segs_ctl[0] and "\t" not in segs_ctl[0])
ck("  寬度不確定的字（…、①）當兩格算，寧可少放", ui.cwidth("…①") == 4 and ui.cwidth("ab") == 2)
ck("  clip：裁過的尾巴是 ...、不超過寬度",
   ui.clip("中" * 10, 9) == "中中中..." and ui.clip("abc", 9) == "abc")

# ═══════════════════════════════════════════════ E：全形與奇怪的數字
ck.section("E) 選單、Y/N、數字：全形不會被拒絕、「²」不會讓程式出錯")
opts = [("a", "甲"), ("b", "乙")]
r1, o1 = capture(ui.ask_menu, "選", opts, inputs=["０"])
ck("★ 全形「０」＝返回（以前說「沒有這個編號」）", r1 == "0" and "沒有這個編號" not in o1)
r2, _o = capture(ui.ask_menu, "選", opts, inputs=["２"])
ck("  全形「２」＝第 2 項", r2 == "b")
try:
    r3, o3 = capture(ui.ask_menu, "選", opts, inputs=["²", "0"])
    crashed = False
except ValueError:
    r3, o3, crashed = None, "", True
ck("★ 「²」不會讓程式出錯（以前 isdigit() 通過、int() 丟例外）", not crashed)
try:
    capture(ui.ask_menu, "選", opts, inputs=["\U00010A40", "0"])   # 佉盧文數字一
    crashed_k = False
except ValueError:
    crashed_k = True
ck("  全形轉換也轉不掉的「數字」（isdigit() 是真、int() 不收）也不會出錯", not crashed_k)
try:
    capture(ui.ask_pick, "挑", ["x", "y"], inputs=["²", "0"])
    capture(ui.ask_multi, "多選", ["x", "y", "z"], inputs=["²", "0"])
    crashed2 = False
except ValueError:
    crashed2 = True
ck("  ask_pick、ask_multi 也一樣", not crashed2)
r4, _o = capture(ui.ask_multi, "多選", ["x", "y", "z"], inputs=["１－２，３"])
ck("  多選打全形「１－２，３」＝第 1～3 項", r4 == [0, 1, 2], str(r4))
ry, oy = capture(ui.ask_yes_no, "好嗎", default=None, inputs=["Ｙ"])
rn, on = capture(ui.ask_yes_no, "好嗎", default=None, inputs=["ｎ"])
ck("★ 全形「Ｙ」＝是、「ｎ」＝否（以前「請回答 Y 或 N」）",
   ry is True and rn is False and "請回答" not in oy + on)
ri, _o = capture(ui.ask_int, "數字", default=5, inputs=["１２"])
ck("  數字欄打全形「１２」＝12", ri == 12)
rt, _o = capture(ui.ask_text, "暱稱", inputs=["ＡＢＣ１號"])
ck("  暱稱照原樣存（全形不轉成半形）", rt == "ＡＢＣ１號", rt)

# ═══════════════════════════════════════════════ F：爭議區第一次
ck.section("F) 全新的編目第一次進爭議區")
config2 = _bootstrap.isolate("audit13_fresh")
db.close()
config2.ensure_dirs()
db.init_db()
ck("★ 一顆碟都沒掃過：不用整理（以前說「上次整理之後有變動」）",
   disputes.rebuild_reason() == "" and not disputes.needs_rebuild())
_r, dz_out = capture(app.menu_disputes, inputs=["0"])
ck("  爭議區畫面不說「有變動」、也不問要不要整理",
   "變動" not in dz_out and "整理一次嗎" not in dz_out, dz_out[:80])
DF = os.path.join(SB, "_a13_fresh")
shutil.rmtree(DF, ignore_errors=True)
put(DF, "a.txt", b"a")
did_f = register(DF, "十三戊", "AUD13-F")
quiet(scanner.walk_disk, did_f, DF)
ck("  有掃描結束過、還沒整理過：要整理，而且說的是「還沒整理過」",
   disputes.rebuild_reason() == "never")
_r, dz_out2 = capture(app.menu_disputes, inputs=["n", "0"])
ck("  畫面說「爭議區還沒整理過」", "爭議區還沒整理過" in dz_out2 and "上次整理" not in dz_out2)
quiet(disputes.rebuild)
ck("  整理過之後：不用整理", disputes.rebuild_reason() == "")
quiet(scanner.walk_disk, did_f, DF)
ck("  之後又有掃描結束：要整理（「有變動」）", disputes.rebuild_reason() == "changed")

# ═══════════════════════════════════════════════ G：settings.json 讀不懂
ck.section("G) settings.json 讀不懂：用中文說怎麼修、說後果")
sp = config2.SETTINGS_PATH
cfg_good = {"backup": {"second_copy_dir": "E:\\diskorg_編目備份", "second_copy_id": "x"}}
sp.write_bytes(json.dumps(cfg_good, ensure_ascii=False, indent=2).encode("cp950"))
err = io.StringIO()
with redirect_stderr(err):
    st = config2.load_settings(reload=True)
probs = " ".join(st["_problems"])
ck("★ 存成 ANSI（cp950）：說「不是 UTF-8」、怎麼另存、後果（第二份這次不會放）",
   "不是 UTF-8" in probs and "另存新檔" in probs and "UTF-8" in probs
   and "第二份這次不會放" in probs and "codec" not in probs, probs[:120])
ck("  原檔沒有被改", sp.read_bytes() == json.dumps(cfg_good, ensure_ascii=False,
                                                   indent=2).encode("cp950"))
ck("  不再另外往 stderr 印一行英文原文（以前開程式時會重複出現）", err.getvalue() == "")
sp.write_text('{\n  "thumbs": {"enabled": false,}\n}\n', encoding="utf-8")
st2 = config2.load_settings(reload=True)
probs2 = " ".join(st2["_problems"])
ck("  格式錯（多一個逗號）：說第幾行、常見原因", "第 2 行" in probs2 and "逗號" in probs2
   and "Expecting" not in probs2, probs2[:120])
sp.write_text(json.dumps({"thumbs": {"enabled": False}}), encoding="utf-8")
st3 = config2.load_settings(reload=True)
ck("  正常的設定檔：沒有這些訊息", not any("讀不懂" in x for x in st3["_problems"]))
ex = config2.EXCLUDE_RULES_PATH
ex.write_bytes("排除：暫存\n".encode("cp950"))
config2.KEYWORD_RULES_PATH.write_text("# ok\n", encoding="utf-8")
_r, rules_out = capture(app.menu_rules, inputs=["3", "", "0"])
ck("  規則檔存成 ANSI：「顯示目前內容」也說不是 UTF-8、怎麼另存（不是 Python 原文）",
   "不是 UTF-8" in rules_out and "另存新檔" in rules_out and "codec" not in rules_out,
   rules_out[-160:])

ck.finish()
