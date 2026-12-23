"""v0.9.7：USB 外接盒／底座回報「盒子自己的」序號——換碟之後要能登記成新碟，而且不弄混。

實機上發生過：第 2 顆掃完後，同一個盒子裡換了另一顆碟，序號一模一樣，
首頁只能「確認是同一顆」或放棄，沒辦法登記；答 Y 的話兩顆碟的編目會混在一起。
"""
from __future__ import annotations

import builtins
import io
import os
import shutil
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("dock")
from diskorg import app, db, disks, health, identity, scanner, tools, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke22：外接盒序號相同的多顆碟（v0.9.7）")
config.ensure_dirs()
s0 = config.load_settings()
s0["thumbs"]["enabled"] = False
config.save_settings(s0)
db.init_db()

BRIDGE = "BRIDGE000001A"
GUIDS: dict = {}
PLUGGED: list = []


def key(m):
    return os.path.normpath(str(m)).rstrip("/\\")


identity.volume_guid_for = lambda m: GUIDS.get(key(m), "")
disks.list_volumes = lambda: list(PLUGGED)
app.list_volumes = lambda: list(PLUGGED)
tools.have = lambda k: True
tools.have_pillow = lambda: True
tools.have_heif = lambda: True
health.check_disk = lambda *a, **k: {"verdict": "good", "reasons": []}
health.delta = lambda disk_id: {}

MOUNT = os.path.join(str(_bootstrap.SANDBOX), "_dock_slot")     # 同一個插槽


def insert(serial, guid, files, label=""):
    """把一顆碟放進盒子：同一個位置、同一個盒子序號，卷序號與 GUID 是那顆碟的。"""
    shutil.rmtree(MOUNT, ignore_errors=True)
    os.makedirs(MOUNT)
    for name in files:
        with open(os.path.join(MOUNT, name), "wb") as f:
            f.write(name.encode("utf-8") * 20)
    GUIDS[key(MOUNT)] = guid
    v = volumes.Volume(mount=MOUNT, label=label, serial=serial, filesystem="NTFS",
                       capacity_bytes=5 * 10 ** 11, free_bytes=10 ** 11,
                       drive_type="fixed", bus_type="USB",
                       extra={"disk_serial": BRIDGE})
    PLUGGED[:] = [v]
    return v


def run(fn, *a, inputs=()):
    feed, asked = list(inputs), []

    def fake(prompt=""):
        asked.append(prompt)
        print(prompt, end="")
        if not feed:
            raise EOFError
        return feed.pop(0)

    real, buf = builtins.input, io.StringIO()
    builtins.input = fake
    try:
        with redirect_stdout(buf):
            rv = fn(*a)
    finally:
        builtins.input = real
    return rv, buf.getvalue(), asked


def names(did):
    return sorted(r["name"] for r in db.q(
        "SELECT name FROM file WHERE disk_id=? AND missing_since IS NULL", (did,)))


def row(did):
    d = disks.get_disk(did)
    return (d["volume_serial"], d["volume_guid"], d["disk_serial"], d["nickname"])


def entry():
    return app._plugged_in()[0][0]


FILES_A, FILES_B, FILES_C = ["a1.txt", "a2.txt"], ["b1.txt"], ["c1.txt", "c2.txt", "c3.txt"]
va = insert("AAAA-0001", "{GUID-A}", FILES_A, "甲")
did_a = disks.register(va, "甲碟", pool="main")
run(scanner.scan, did_a, MOUNT)
a_row = row(did_a)

ck.section("A) 換上另一顆：不自動掃，但說得出可以登記")
vb = insert("BBBB-0002", "{GUID-B}", FILES_B, "乙")
e = entry()
ck("認不成已登記的碟（身分對不上）", e["kind"] == "suspect", e["kind"])
ck("判得出是「同一個序號、不同磁碟區」", disks.same_serial_other_volume(e["disk"], e["vol"]))
ck("首頁清單寫得出下一步", "新碟或格式化過" in app._plug_label(e, {}))

ck.section("B) 選「先不要」／Ctrl+C：什麼都不動")
for inputs in (["0"], []):
    _r, out, asked = run(app._quick_go, e, inputs=inputs)
    ck(f"★ {inputs or 'Ctrl+C'}：沒有新登記、甲碟的登記與編目原封不動",
       len(disks.list_disks()) == 1 and row(did_a) == a_row and names(did_a) == FILES_A)

ck.section("C) 選「另一顆碟」：取名、登記、直接掃")
_r, out, asked = run(app._quick_go, entry(), inputs=["1", "乙碟", ""])
d_b = disks.get_by_nickname("乙碟")
ck("★ 乙碟登記好了", d_b is not None and len(disks.list_disks()) == 2, out[-300:])
did_b = d_b["disk_id"]
ck("★ 乙的檔案在乙名下", names(did_b) == FILES_B, str(names(did_b)))
ck("★ 甲的登記與編目原封不動", row(did_a) == a_row and names(did_a) == FILES_A)

ck.section("D) 來回換碟：各自認得")
for serial, guid, files, did, label in (("AAAA-0001", "{GUID-A}", FILES_A, did_a, "甲"),
                                        ("BBBB-0002", "{GUID-B}", FILES_B, did_b, "乙")):
    insert(serial, guid, files, label)
    e = entry()
    ck(f"★ {label}碟放回去 → 認得、是{label}不是另一顆",
       e["kind"] == "known" and e["disk"]["disk_id"] == did, e["kind"])
insert("BBBB-0002", "", FILES_B, "乙")          # 這一次讀不到 GUID
d, how = disks.match_volume(PLUGGED[0])
ck("★ 讀不到 GUID 時，用卷序號在同序號的幾筆裡挑對的那一筆", d["disk_id"] == did_b, how)

ck.section("E) 第三顆照樣能登記")
insert("CCCC-0003", "{GUID-C}", FILES_C, "丙")
_r, out, asked = run(app._quick_go, entry(), inputs=["1", "丙碟", ""])
d_c = disks.get_by_nickname("丙碟")
ck("丙碟登記並掃好", d_c is not None and names(d_c["disk_id"]) == FILES_C)
ck("甲、乙不受影響", names(did_a) == FILES_A and names(did_b) == FILES_B)

ck.section("F) 其實是同一顆（格式化過）：選「就是它」才改它的登記")
n_before = len(disks.list_disks())
insert("DDDD-0004", "{GUID-D}", FILES_A, "甲")
e = entry()
target = e["disk"]["disk_id"]
_r, out, asked = run(app._quick_go, e, inputs=["2", ""])
ck("★ 那一筆換成新的身分、沒有多出新登記",
   row(target)[:2] == ("DDDD-0004", "{GUID-D}") and len(disks.list_disks()) == n_before,
   str(row(target)))

ck.section("G) 克隆碟（卷序號相同）不走這條：照舊只問是不是同一顆")
vclone = insert("BBBB-0002", "{GUID-CLONE}", FILES_B, "乙")
e = entry()
ck("★ 不提供「登記成新碟」", e["kind"] == "suspect"
   and not disks.same_serial_other_volume(e["disk"], e["vol"]))

ck.section("H) 選單停著的時候又換了一顆：不登記")
insert("EEEE-0005", "{GUID-E}", ["e1.txt"], "戊")
e = entry()
n_before = len(disks.list_disks())
_real_menu = app.ui.ask_menu


def swap_then_new(*a, **k):
    insert("FFFF-0006", "{GUID-F}", ["f1.txt"], "己")
    return "new"


app.ui.ask_menu = swap_then_new
_r, out, asked = run(app._quick_go, e, inputs=["戊碟", ""])
app.ui.ask_menu = _real_menu
ck("★ 沒有登記、說剛才變了", len(disks.list_disks()) == n_before and "剛才變了" in out)

ck.section("I) 舊選單「偵測並登記」也走得到登記新碟")
got = []
_real_register = app._register_one
app._register_one = got.append
v = insert("GGGG-0007", "{GUID-G}", ["g1.txt"], "庚")
_known, _unknown, suspect = disks.match_online()
_r, out, asked = run(app._resolve_suspects, suspect, inputs=["1", "1"])
app._register_one = _real_register
ck("★ 選「另一顆碟」→ 進登記流程", got == [v], out[-200:])

sys.exit(ck.finish())
