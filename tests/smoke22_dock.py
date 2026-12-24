"""USB 轉接器／底座回報「自己的」序號——換了硬碟要直接認成另一顆，而且不弄混。

實機上發生過：同一個轉接器輪流接好幾顆同容量的硬碟，序號一模一樣，
全部被當成同一顆。v0.10 起轉接器的序號只記錄，改看分割表。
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
from diskorg import arrive, ui  # noqa: E402
from diskorg import app, db, disks, health, identity, scanner, tools, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke22：轉接器序號相同的多顆碟")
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
disks.is_system_volume = lambda v: False      # 沙盒在系統碟上，不然每一顆都會被當成系統碟
tools.have = lambda k: True
tools.have_pillow = lambda: True
tools.have_heif = lambda: True
health.check_disk = lambda *a, **k: {"verdict": "good", "reasons": []}
health.delta = lambda disk_id: {}

MOUNT = os.path.join(str(_bootstrap.SANDBOX), "_dock_slot")     # 同一個插槽


def insert(serial, guid, files, label="", table=None):
    """把一顆碟接上：同一個位置、同一個轉接器序號，卷序號、GUID、分割表是那顆碟的。"""
    shutil.rmtree(MOUNT, ignore_errors=True)
    os.makedirs(MOUNT)
    for name in files:
        with open(os.path.join(MOUNT, name), "wb") as f:
            f.write(name.encode("utf-8") * 20)
    GUIDS[key(MOUNT)] = guid
    v = volumes.Volume(mount=MOUNT, label=label, serial=serial, filesystem="NTFS",
                       capacity_bytes=5 * 10 ** 11, free_bytes=10 ** 11,
                       drive_type="fixed", bus_type="USB",
                       extra={"disk_number": 1, "disk_serial": BRIDGE, "partition_style": "MBR",
                              "disk_signature": str(table or int(serial[-4:])),
                              "disk_size": 500107862016, "partition_offset": 1048576})
    PLUGGED[:] = [v]
    return v


def run(fn, *a, inputs=()):
    feed, asked = list(inputs), []

    def fake(prompt=""):
        asked.append(prompt)
        print(prompt, end="")
        if not feed:
            raise EOFError
        x = feed.pop(0)
        if x is KeyboardInterrupt:
            raise x
        return x() if callable(x) else x

    real, buf = builtins.input, io.StringIO()
    builtins.input = fake
    rv = None
    try:
        with redirect_stdout(buf):
            rv = fn(*a)
    except ui.Quit:
        pass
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
    """現在接著的這顆會被當成什麼。"""
    return arrive.classify(PLUGGED[0], PLUGGED)


def go(*answers):
    """首頁：Enter 辨識這一顆，接著照 answers 按。"""
    return run(app._home, inputs=["", *answers])


FILES_A, FILES_B, FILES_C = ["a1.txt", "a2.txt"], ["b1.txt"], ["c1.txt", "c2.txt", "c3.txt"]
va = insert("AAAA-0001", "{GUID-A}", FILES_A, "甲")
did_a = disks.register(va, "甲碟", pool="main")
run(scanner.scan, did_a, MOUNT)
a_row = row(did_a)

ck.section("A) 換上另一顆：直接是新碟，不會問是不是甲")
vb = insert("BBBB-0002", "{GUID-B}", FILES_B, "乙")
e = entry()
ck("★ 轉接器序號一樣、分割表不同 → 新碟", e.kind == "new", e.kind)

ck.section("B) 取名那一步取消：什麼都不動")
for back in (KeyboardInterrupt,):
    _r, out, asked = go("1", back, "0", "q")
    ck("★ Ctrl+C：沒有新登記、甲碟的登記與編目原封不動",
       "已取消" in out and len(disks.list_disks()) == 1 and row(did_a) == a_row and names(did_a) == FILES_A)

ck.section("C) 取名、登記、直接掃")
_r, out, asked = go("1", "乙碟", "0", "q")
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
       e.kind == "known" and e.disk_id == did, e.kind)
insert("BBBB-0002", "", FILES_B, "乙")          # 這一次讀不到 GUID
d, how = disks.match_volume(PLUGGED[0])
ck("★ 讀不到 GUID 時，靠分割表認出是乙", d is not None and d["disk_id"] == did_b, how)
PLUGGED[0].extra.pop("disk_signature")          # 分割表也讀不到，只剩卷序號
known, unknown, suspect = disks.match_online(write=False)
ck("★ 只剩卷序號相同：無法確定，不自動採用、也不當成新碟",
   not known and not unknown and suspect[0][0]["disk_id"] == did_b, str(suspect)[:200])

ck.section("E) 第三顆照樣能登記")
insert("CCCC-0003", "{GUID-C}", FILES_C, "丙")
_r, out, asked = go("1", "丙碟", "0", "q")
d_c = disks.get_by_nickname("丙碟")
ck("丙碟登記並掃好", d_c is not None and names(d_c["disk_id"]) == FILES_C)
ck("甲、乙不受影響", names(did_a) == FILES_A and names(did_b) == FILES_B)

ck.section("F) 其實是同一顆（格式化過）：選「就是它」才改它的登記")
n_before = len(disks.list_disks())
insert("DDDD-0004", "{GUID-D}", FILES_A, "甲", table=1)      # 甲的分割表，磁碟區換過
e = entry()
ck("★ 認得出是甲，但不會自動掃（舊清單會整份變成已消失）",
   e.kind == "uncertain" and e.candidates == [did_a] and "格式化" in e.facts[0], str(e.facts))
target = did_a
_r, out, asked = go("0", "q")
ck("★ 直接返回：甲的登記和清單都沒動", row(target) == a_row and names(target) == FILES_A)
_r, out, asked = go("1", "0", "q")
ck("★ 那一筆換成新的身分、沒有多出新登記",
   row(target)[:2] == ("DDDD-0004", "{GUID-D}") and len(disks.list_disks()) == n_before,
   str(row(target)))

ck.section("G) 整顆複製出來的碟（分割表、卷序號都相同）")
insert("BBBB-0002", "{GUID-CLONE}", FILES_B, "乙")
e = entry()
ck("★ 不自動掃", e.kind == "uncertain" and e.candidates == [did_b], e.kind)
_r, out, asked = go("2", "1", "乙的複製", "0", "q")
d_x = disks.get_by_nickname("乙的複製")
ck("★ 選「另一顆」就登記成新碟並掃描", d_x is not None and names(d_x["disk_id"]) == FILES_B, out[-300:])
for guid, did in (("{GUID-B}", did_b), ("{GUID-CLONE}", d_x["disk_id"])):
    insert("BBBB-0002", guid, FILES_B, "乙")
    e = entry()
    ck(f"★ 兩顆都登記過之後，{guid} 認得出是哪一顆（不會永遠無法確定）",
       e.kind == "known" and e.disk_id == did, e.kind)

ck.section("H) 選單停著的時候又換了一顆：不登記")
insert("EEEE-0005", "{GUID-E}", ["e1.txt"], "乙")      # 標籤、容量像乙，其他都不同
e = entry()
n_before = len(disks.list_disks())


def swap():
    insert("FFFF-0006", "{GUID-F}", ["f1.txt"], "己")
    return "1"


_r, out, asked = go("2", swap, "戊碟", "0", "q")
ck("★ 沒有登記、說剛才變了", len(disks.list_disks()) == n_before and "剛才變了" in out)

ck.section("I) 舊選單「偵測並登記」也走得到登記新碟")
got = []
_real_register = app._register_one
app._register_one = got.append
v = insert("GGGG-0007", "{GUID-G}", ["g1.txt"], "乙")
_known, _unknown, suspect = disks.match_online()
_r, out, asked = run(app._resolve_suspects, suspect, inputs=["1", "2"])
app._register_one = _real_register
ck("★ 選「另一顆碟」→ 進登記流程", got == [v], out[-200:])

sys.exit(ck.finish())
