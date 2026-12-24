"""選單：每一層最多三項、0 返回、Q 離開；舊功能一個都沒少（照 docs/選單對照.md 真的按一遍）。"""
from __future__ import annotations

import ast
import builtins
import io
import os
import re
import shutil
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("menu")
from diskorg import app, db, disks, eject, home, identity, nav, pages, scanner, tools, ui, volumes  # noqa: E402

ck = _bootstrap.Checker("smoke24_menu：三層選單與舊功能對照")
config.ensure_dirs()
settings = config.load_settings()
settings["thumbs"]["enabled"] = False
config.save_settings(settings)
db.init_db()
ROOT = _bootstrap.ROOT
MOUNT = os.path.join(str(_bootstrap.SANDBOX), "_menu_disk")
os.makedirs(MOUNT)
for i in range(3):
    with open(os.path.join(MOUNT, f"f{i}.txt"), "w", encoding="utf-8") as f:
        f.write(f"內容{i}" * 2000)
shutil.copy(os.path.join(MOUNT, "f0.txt"), os.path.join(MOUNT, "f0 複本.txt"))
SIZE = 500107862016
V = volumes.Volume(mount=MOUNT, label="測試", serial="MENU-1", filesystem="NTFS", drive_type="fixed",
                   capacity_bytes=5 * 10 ** 11, free_bytes=10 ** 11, bus_type="USB",
                   extra={"disk_number": 1, "partition_style": "MBR", "disk_signature": "77",
                          "disk_size": SIZE, "partition_offset": 1048576})
NEW = volumes.Volume(**{**V.__dict__, "serial": "MENU-2", "label": "新的",
                        "extra": {**V.extra, "disk_signature": "78"}})
PLUGGED = [V]
identity.volume_guid_for = lambda m: ""
disks.list_volumes = app.list_volumes = volumes.list_volumes = lambda: list(PLUGGED)
disks.is_system_volume = lambda v: False
tools.have = lambda k: True
eject.plan = lambda m: None
home._is_console = lambda: False
OPENED = []
app._open_editor = lambda p: OPENED.append(str(p))
app.report.open_in_explorer = lambda p: OPENED.append(str(p))
DID = disks.register(V, "測試碟", pool="main")

SCREENS: dict = {}          # 標題 → 項目，走過的每一層
CURRENT: list = []          # 現在畫面上的項目文字
_choose, _pick = nav.choose, nav.pick


def spy_choose(title, items, status=(), home=False, read=None):
    CURRENT[:] = [i.label for i in items]
    SCREENS[title] = list(CURRENT)
    return _choose(title, items, status, home, read)


def spy_pick(title, labels, read=None):
    CURRENT[:] = list(labels)
    return _pick(title, labels, read)


nav.choose, nav.pick = spy_choose, spy_pick
HOME = ["已建檔的硬碟", "新增硬碟", "其他"]


class Lost(BaseException):
    """照著對照表走不下去（BaseException 才不會被當成動作失敗吞掉）。"""


def press(path, answers=(), stub=None):
    """從首頁照 path 的文字一層一層按，到底之後用 answers 回答，再一路 0 回到首頁按 Q。"""
    CURRENT[:] = HOME
    todo, left, buf, hits, prompts = list(path), list(answers), io.StringIO(), [], []
    skip = [len([v for v in PLUGGED])]
    zeros = [0]

    def answer(prompt=""):
        prompts.append(prompt)
        print(prompt, end="")
        if skip[0]:                         # 首頁先問要不要辨識接著的硬碟
            skip[0] -= 1
            return "0"
        if todo:
            want = todo.pop(0)
            for n, label in enumerate(CURRENT, 1):
                if label == want or (want == "選硬碟" and "測試碟" in label):
                    return str(n)
            raise Lost(f"找不到「{want}」，畫面上是 {CURRENT}")
        if left:
            return left.pop(0)
        zeros[0] += 1
        if zeros[0] > 40:
            raise Lost("按了 40 次 0 還沒回到首頁")
        return "q" if zeros[0] > len(path) + 6 else "0"

    saved, real = {}, builtins.input
    for name in stub or ():
        saved[name] = getattr(app, name)
        setattr(app, name, lambda *a, _n=name, **k: hits.append((_n, *[x for x in a if isinstance(x, str)])))
    builtins.input = answer
    try:
        with redirect_stdout(buf):
            app._home()
    except (ui.Quit, Lost) as e:
        if isinstance(e, Lost):
            buf.write(f"\n<<{e}>>")
            hits.append(("迷路", str(e)))
    finally:
        builtins.input = real
        for name, fn in saved.items():
            setattr(app, name, fn)
    return hits, buf.getvalue(), prompts


# 舊功能 → 到底之後該執行的函式（和參數）。左邊要跟對照表一字不差
WANT = {
    "硬碟管理 → 偵測目前在線的碟並登記": ("_detect_and_register",),
    "硬碟管理 → 手動新增一顆碟": ("_manual_add",),
    "硬碟管理 → 編輯硬碟資料 → 暱稱": ("_edit_name",),
    "硬碟管理 → 編輯硬碟資料 → 池": ("_edit_pool",),
    "硬碟管理 → 編輯硬碟資料 → 碟片型式": ("_edit_media",),
    "硬碟管理 → 編輯硬碟資料 → 是否隨身碟": ("_edit_portable",),
    "硬碟管理 → 編輯硬碟資料 → 備註": ("_edit_notes",),
    "硬碟管理 → 重新綁定": ("_rebind",),
    "硬碟管理 → 停用或重新啟用硬碟": ("_toggle_disk",),
    "硬碟管理 → 重新讀取容量與剩餘空間": ("_refresh_capacity",),
    "掃描硬碟 → 完整掃描": ("_scan_then_next",),
    "掃描硬碟 → 只走訪目錄": ("_scan_mode", "walk"),
    "掃描硬碟 → 只補探測": ("_scan_mode", "probe"),
    "掃描硬碟 → 測速": ("_speed_test",),
    "掃描硬碟 → 重設探測狀態": ("_reprobe",),
    "編目狀態": ("menu_status",),
    "硬碟健康檢查 → 檢查目前在線的所有碟": ("_health_check_all",),
    "硬碟健康檢查 → 檢查單一顆碟": ("_health_check_one",),
    "硬碟健康檢查 → 查看歷史紀錄與變化": ("_health_history",),
    "硬碟健康檢查 → Windows 事件記錄裡的磁碟錯誤": ("_health_events",),
    "硬碟健康檢查 → 掃描時讀不出來的檔案清單": ("_health_read_errors",),
    "硬碟健康檢查 → 風險盤點": ("_health_risk",),
    "硬碟健康檢查 → 這些數字是什麼意思": ("_health_explain",),
    "報表與匯出 → HTML 總覽報表": ("_export_html",),
    "報表與匯出 → CSV": ("_export_csv",),
    "報表與匯出 → 單顆碟的快照檔": ("_export_list",),
    "報表與匯出 → 備份編目資料庫": ("_do_backup",),
    "報表與匯出 → 還原編目": ("_do_restore",),
    "報表與匯出 → 重新萃取分類線索": ("_do_resignal",),
    "報表與匯出 → 開啟 exports 資料夾": ("_open_exports",),
    "爭議區 → 看待處理的": ("_dz_browse",),
    "爭議區 → 依種類看": ("_dz_browse",),
    "爭議區 → 重新整理": ("_dz_rebuild",),
    "爭議區 → 匯出成 CSV": ("_dz_export",),
    "爭議區 → 說明": ("_dz_help",),
    "規則檔 → 排除清單": ("_open_editor",),
    "規則檔 → 關鍵字指定規則": ("_open_editor",),
    "規則檔 → 顯示目前內容": ("_show_rules",),
    "環境檢查": ("menu_env",),
    "設定 → 第二份備份位置": ("_choose_second_copy",),
    "設定 → 縮圖開關": ("_set_thumb",),
    "設定 → 縮圖尺寸": ("_set_thumb_size",),
    "設定 → 各項探測開關": ("_set_probes",),
    "設定 → 每幾筆存檔": ("_set_commit",),
    "設定 → settings.json": ("_open_editor",),
    "設定 → 還原全部預設值": ("_reset_settings",),
}

ck.section("A) 照對照表按：每個舊功能都到得了對的地方")
doc = open(os.path.join(ROOT, "docs", "選單對照.md"), encoding="utf-8").read()
TABLE = {}
for line in doc.split("## ")[0].splitlines():
    m = re.match(r"\| (.+?) \| (.+?) \|$", line)
    if m and "→" in m.group(2):
        TABLE[m.group(1)] = m.group(2).split(" → ")
ck("★ 對照表列出的舊功能一個都沒少", set(TABLE) == set(WANT), str(set(TABLE) ^ set(WANT)))
with redirect_stdout(io.StringIO()):
    scanner.scan(DID, MOUNT)
    app._dz_rebuild()
wrong = []
for old, want in WANT.items():
    hits, out, _p = press(TABLE.get(old, ["?"]), ["1"] if old == "爭議區 → 依種類看" else [], stub=[want[0]])
    if not any(h[:len(want)] == want for h in hits):
        wrong.append(f"{old} → {hits}")
ck(f"★ {len(WANT)} 個舊功能照表按下去，都執行到原本那個功能", not wrong, "；".join(wrong)[:600])

ck.section("B) 每一層")
bad = {t: i for t, i in SCREENS.items() if not 1 <= len(i) <= 3}
ck(f"★ 走過的 {len(SCREENS)} 層，每層最多三項", len(SCREENS) >= 20 and not bad, str(bad))
wrong = []
for name in ("disks_page", "add_page", "other_page"):
    for word in ("q", "Ｑ", "ㄆ"):
        real = builtins.input
        builtins.input = lambda p="", w=word: w
        try:
            with redirect_stdout(io.StringIO()):
                getattr(pages, name)()
            wrong.append(f"{name} {word}")
        except ui.Quit:
            pass
        finally:
            builtins.input = real
ck("★ 子頁面按 Q（全形、注音鍵也算）就離開程式", not wrong, str(wrong))
for ask, arg in ((ui.ask_menu, [("a", "甲")]), (ui.ask_pick, ["甲"]), (ui.ask_multi, ["甲"])):
    real, got = builtins.input, None
    builtins.input = lambda p="": "Q"
    try:
        with redirect_stdout(io.StringIO()):
            ask("問題", arg)
    except ui.Quit:
        got = "quit"
    finally:
        builtins.input = real
    ck(f"  清單挑選的畫面按 Q 也一樣（{ask.__name__}）", got == "quit")
long = []
for f in os.listdir(os.path.join(ROOT, "diskorg")):
    if f.endswith(".py"):
        for n in ast.walk(ast.parse(open(os.path.join(ROOT, "diskorg", f), encoding="utf-8").read())):
            if (isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "ask_menu"
                    and len(n.args) > 1 and isinstance(n.args[1], ast.List) and len(n.args[1].elts) > 3):
                long.append(f"{f}:{n.lineno}")
ck("  其他用編號選的選單也不超過三項", not long, str(long))
known = {" → ".join(p) for p in TABLE.values()}
missing = [w for w in pages.WHERE.values()
           if not any(k.replace("選硬碟", "選這顆").startswith(w) for k in known)]
ck("★ 畫面上會提到的位置（WHERE）都真的在選單裡", not missing, str(missing))
spots = []
for folder in ("diskorg", "scripts"):
    for base, _dirs, files in os.walk(os.path.join(ROOT, folder)):
        for f in files:
            if f.endswith(".py"):
                for n in ast.walk(ast.parse(open(os.path.join(base, f), encoding="utf-8").read())):
                    if isinstance(n, ast.Constant) and isinstance(n.value, str):
                        spots += [(f, x) for x in re.findall(r"「([^「」\n]+ → [^「」\n]+)」", n.value)]
known |= {"已建檔的硬碟 → 選硬碟 → 更新掃描 → 完整重掃"}
labels = {part for k in known for part in k.split(" → ")}
spots = [x for x in spots if labels & set(x[1].split(" → "))]       # 句子裡的箭頭不是選單位置
lost = [x for x in spots if not any(x[1].replace("選這顆", "選硬碟") in k for k in known)]
ck(f"★ 程式裡每一句提到的選單位置（{len(spots)} 處）都真的存在", len(spots) >= 8 and not lost, str(lost))
words = [f"{f}：{w}" for f in ("app.py", "pages.py", "home.py", "report.py", "disks.py", "scanner.py", "db.py")
         for n in ast.walk(ast.parse(open(os.path.join(ROOT, "diskorg", f), encoding="utf-8").read()))
         if isinstance(n, ast.Constant) and isinstance(n.value, str) and "\n" not in n.value
         for w in ("更多功能", "主選單", "快照檔", "打它的編號") if w in n.value]
ck("  畫面文字沒有舊選單的說法", not words, str(words))

ck.section("C) 真的執行（不換成假的）")


def data(*path):
    return ["已建檔的硬碟", "選硬碟", *path]


def d():
    return disks.get_disk(DID)


def ran(path, answers=()):
    hits, out, prompts = press(path, answers)
    ok = "沒有成功：" not in out and "Traceback" not in out and not hits
    return ok, out + (str(hits) if hits else "")


edit = data("硬碟資料", "名稱與備註")
for label, path, answers, check in (
    ("名稱", edit + ["名稱"], ["改過的測試碟"], lambda: d()["nickname"] == "改過的測試碟"),
    ("備註", edit + ["備註"], ["放在抽屜"], lambda: d()["notes"] == "放在抽屜"),
    ("歸哪一池", edit + ["分類與型式", "歸哪一池"], ["2"], lambda: d()["pool"] != "main"),
    ("碟片型式", edit + ["分類與型式", "碟片型式"], ["1"], lambda: d()["media_type"] == disks.MEDIA_TYPES[0]),
    ("是不是隨身碟", edit + ["分類與型式", "是不是隨身碟"], ["y"], lambda: d()["is_portable"] == 1),
    ("停用", data("硬碟資料", "停用"), ["y", ""], lambda: d()["active"] == 0),
    ("重新啟用", data("硬碟資料", "重新啟用"), [""], lambda: d()["active"] == 1),
):
    if label == "名稱":
        ok, out = ran(path, answers)
        press(edit + ["名稱"], ["測試碟"])      # 改回來，後面靠名字找這一顆
        with redirect_stdout(io.StringIO()):
            pass
        ck("  名稱：改得動，也改得回來", ok and "已更新" in out and d()["nickname"] == "測試碟", out[-300:])
        continue
    ok, out = ran(path, answers)
    ck(f"  {label}：真的有改", ok and check(), out[-300:])

exports = lambda: set(os.listdir(str(config.EXPORT_DIR)))  # noqa: E731
for label, path, answers, start in (
    ("單顆清單檔", data("彙整匯出", "單顆清單檔"), [""], "清單檔_"),
    ("單顆 CSV", data("彙整匯出", "CSV"), [""], ""),
    ("全部 HTML", ["已建檔的硬碟", "全部硬碟", "彙整匯出", "HTML 總覽報表"], ["n", ""], ""),
    ("全部 CSV", ["已建檔的硬碟", "全部硬碟", "彙整匯出", "CSV"], [""], ""),
    ("爭議區 CSV", ["其他", "紀錄", "重複與風險清單", "爭議區", "其他", "匯出成 CSV"], [""], "爭議區_"),
):
    for f in exports():
        shutil.move(os.path.join(str(config.EXPORT_DIR), f),
                    os.path.join(str(_bootstrap.SANDBOX), f"moved_{len(SCREENS)}_{f}"))
    ok, out = ran(path, answers)
    ck(f"  {label}：檔案真的產生", ok and any(f.startswith(start) for f in exports()), out[-300:])
OPENED.clear()
ran(["已建檔的硬碟", "全部硬碟", "彙整匯出", "開啟匯出資料夾"], [""])
ran(["其他", "設定", "進階", "設定檔", "用記事本編輯"])
ck("  開資料夾、開設定檔的路徑對", OPENED == [str(config.EXPORT_DIR), str(config.SETTINGS_PATH)], str(OPENED))

adv = ["其他", "設定", "進階"]
get = lambda: config.load_settings(reload=True)  # noqa: E731
ok, out = ran(adv + ["掃描讀取的內容", "縮圖尺寸"], ["300"])
ck("  縮圖尺寸：有存", ok and get()["thumbs"]["max_edge"] == 300)
ok, out = ran(adv + ["掃描讀取的內容", "縮圖開關"], ["y"])
ck("  縮圖開關：有存", ok and get()["thumbs"]["enabled"] is True)
ok, out = ran(adv + ["掃描讀取的內容", "各項探測開關"], ["n", "", "", ""])
ck("  探測開關：只改有答的那一項", ok and get()["probe"]["ffprobe"] is False and get()["probe"]["exif"] is True)
ok, out = ran(adv + ["存檔與線索", "每幾筆存檔一次"], ["123"])
ck("  每幾筆存檔：有存", ok and get()["scan"]["commit_every"] == 123)
ok, out = ran(adv + ["設定檔", "還原預設值"], ["y"])
ck("  還原預設值：有還原，原本的另存一份", ok and get()["scan"]["commit_every"] == 200 and any(
    f.startswith("settings.還原前_") for f in os.listdir(str(config.CONFIG_DIR))), out[-300:])

for label, path, answers, text in (
    ("編目總覽", ["已建檔的硬碟", "全部硬碟", "編目總覽"], [""], "檔案類型分佈"),
    ("健檢總覽與數字說明", ["其他", "紀錄", "健康與錯誤紀錄", "健檢總覽與數字說明"], ["", ""], "這些數字是什麼意思"),
    ("讀不出來的檔案", ["其他", "紀錄", "健康與錯誤紀錄", "讀不出來的檔案"], ["1", ""], ""),
    ("單顆讀不出來的檔案", data("硬碟資料", "健檢", "讀不出來的檔案"), [""], ""),
    ("健檢歷史", data("硬碟資料", "健檢", "歷史紀錄"), [""], ""),
    ("風險盤點", ["其他", "紀錄", "重複與風險清單", "風險盤點"], [""], "不可再生的資料還放得下多少"),
    ("爭議區說明", ["其他", "紀錄", "重複與風險清單", "爭議區", "其他", "說明"], [""], "一律備份"),
    ("爭議區重新整理", ["其他", "紀錄", "重複與風險清單", "爭議區", "其他", "重新整理"], [""], ""),
    ("規則內容", ["其他", "設定", "整理規則", "顯示目前內容"], [""], "排除清單"),
    ("立即備份", ["其他", "備份與還原", "立即備份"], ["", ""], "備份"),
    ("重新萃取線索", adv + ["存檔與線索", "重新萃取分類線索"], ["", ""], ""),
    ("測速", data("更新掃描", "其他掃描方式", "測速"), [""], "沒有待探測的檔案"),
):
    ok, out = ran(path, answers)
    ck(f"  {label}：跑得完、有內容", ok and text in out, out[-400:])

n0 = db.scalar("SELECT COUNT(*) FROM dispute WHERE status='open'", (), 0)
ok, out = ran(["其他", "紀錄", "重複與風險清單", "爭議區", "看待處理的"], ["1", "1"])
ck("★ 爭議區：決定記得下來，離開時備份一次", ok and n0 >= 1 and "已記下" in out
   and db.scalar("SELECT COUNT(*) FROM dispute WHERE status='keep_all'", (), 0) == 1
   and out.count("爭議區的決定已") == 1, out[-500:])
ok, out = ran(["其他", "紀錄", "重複與風險清單", "爭議區", "依種類看"], ["1", "1", "3", "3", "先留著"])
ck("★ 只寫一句備註：也算改過，離開時備份", ok and out.count("爭議區的決定已") == 1 and db.scalar(
    "SELECT COUNT(*) FROM dispute WHERE note='先留著'", (), 0) == 1, out[-500:])
ok, out = ran(["其他", "紀錄", "重複與風險清單", "爭議區", "依種類看"], ["1", "1", "3", "2"])
ck("  其他裡可以改回待處理", ok and db.scalar(
    "SELECT COUNT(*) FROM dispute WHERE status='open'", (), 0) == n0, out[-500:])

ck.section("D) 掃描與新增")
ok, out = ran(data("更新掃描", "其他掃描方式", "重新讀取內容"), ["y", ""])
ck("  重新讀取內容：全部標回待探測", ok and disks.disk_stats(DID)["pending"] == 4, out[-300:])
ok, out = ran(data("更新掃描", "其他掃描方式", "分段掃描", "只補探測"), ["", "n", "0"])
ck("  只補探測：補完就是已完成，接到掃完那一頁", ok and d()["scan_state"] == "done" and "掃描完成" in out, out[-500:])
ok, out = ran(["已建檔的硬碟", "全部硬碟", "更新掃描"], ["y", ""])
ck("  全部硬碟 → 更新掃描：列出結果", ok and "這次的結果" in out and "已完成" in out, out[-500:])
PLUGGED[:] = []
ok, out = ran(data("更新掃描"), [""])
ck("★ 沒接上的不能掃，說清楚", ok and "現在沒接上" in out, out[-300:])
ok, out = ran(["已建檔的硬碟", "全部硬碟", "更新掃描"], [""])
ck("  一顆都沒接上：說清楚", ok and "沒有接上已建檔的硬碟" in out)
PLUGGED[:] = [NEW]
ok, out = ran(["新增硬碟", "新增並掃描"], ["1", "第二顆", "0"])
second = disks.get_by_nickname("第二顆")
ck("★ 新增並掃描：取名就建檔、掃完", ok and second is not None and second["scan_state"] == "done"
   and disks.disk_stats(second["disk_id"])["files"] == 4, out[-500:])
PLUGGED[:] = []
ok, out = ran(["新增硬碟", "僅建檔，稍後掃描", "現在沒接上的"], ["先記著", "1", "1", "1", "1", "1", "", "", "", ""])
ck("  僅建檔（沒接上的）", ok and disks.get_by_nickname("先記著") is not None, out[-500:])
ok, out = ran(["新增硬碟", "接回原有建檔"], [""])
ck("  接回原有建檔：沒有可接的就說明", ok and "不需要接回" in out, out[-300:])

db.close()
ck.finish()
