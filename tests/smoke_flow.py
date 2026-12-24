"""同一份編目從頭走到尾：前一步留下的資料，下一步要接得上。

其他測試各看一個功能；這一支只看「接起來」有沒有斷：
接上新硬碟 → 取名掃描 → 換一顆（同一個轉接器）→ 換回來補掃 → 健檢 →
關掉重開 → 複製碟 → 格式化接回 → 報表、備份還原。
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

config = _bootstrap.isolate("flow")
from diskorg import ui, app, db, disks, health, identity, report, scanner, tools, volumes  # noqa: E402
from diskorg.health import smartctl, winevent  # noqa: E402

ck = _bootstrap.Checker("smoke_flow：同一份編目連續走完整個流程")
config.ensure_dirs()
s0 = config.load_settings()
s0["thumbs"]["enabled"] = False
config.save_settings(s0)
db.init_db()

GUIDS: dict = {}
PLUGGED: list = []
SLOT = os.path.join(str(_bootstrap.SANDBOX), "_flow_slot")
SIZE = 500107862016


def key(m):
    return os.path.normpath(str(m)).rstrip("/\\")


identity.volume_guid_for = lambda m: GUIDS.get(key(m), "")
disks.list_volumes = app.list_volumes = volumes.list_volumes = lambda: list(PLUGGED)
disks.is_system_volume = lambda v: False
tools.have = lambda k: True
smartctl.read_for_disk = lambda *a, **k: None
app._health_precheck = lambda *a, **k: False
winevent._query = lambda days=180: {"ok": True, "events": EVENTS, "connections": CONN}
EVENTS: list = []
CONN: list = []


def insert(n, files, guid=None, serial=None, label=""):
    """同一個轉接器、同一個位置，放進第 n 顆硬碟（分割表簽章 = n）。"""
    shutil.rmtree(SLOT, ignore_errors=True)
    os.makedirs(SLOT)
    for name, text in files.items():
        with open(os.path.join(SLOT, name), "w", encoding="utf-8") as f:
            f.write(text)
    GUIDS[key(SLOT)] = guid or f"{{GUID-{n}}}"
    PLUGGED[:] = [volumes.Volume(
        mount=SLOT, label=label, serial=serial or f"SER-{n}", filesystem="NTFS",
        capacity_bytes=5 * 10 ** 11, free_bytes=10 ** 11, drive_type="fixed", bus_type="USB",
        extra={"disk_serial": "SAME-ADAPTER", "disk_number": 1, "partition_style": "MBR",
               "disk_signature": str(n), "disk_size": SIZE, "partition_offset": 1048576})]


def run(fn, *a, inputs=()):
    feed = list(inputs)

    def fake(prompt=""):
        print(prompt, end="")
        if not feed:
            raise EOFError
        return feed.pop(0)

    real, buf = builtins.input, io.StringIO()
    builtins.input = fake
    try:
        with redirect_stdout(buf):
            fn(*a)
    except ui.Quit:
        pass
    finally:
        builtins.input = real
    return buf.getvalue()


def names(did):
    return sorted(r["name"] for r in db.q(
        "SELECT name FROM file WHERE disk_id=? AND missing_since IS NULL", (did,)))


def did_of(nick):
    d = disks.get_by_nickname(nick)
    return d["disk_id"] if d is not None else None


A, B = {"a1.txt": "一", "a2.txt": "二"}, {"b1.txt": "三"}

ck.section("1) 接上第一顆 → 取名 → 掃描")
insert(1, A)
out = run(app._home, inputs=["", "1", "甲", "0", "q"])
a = did_of("甲")
ck("★ 辨識、新增並掃描、取名，就登記並掃完", a is not None and names(a) == sorted(A), out[-400:])
ck("  掃描狀態是完成，過程沒有跑健檢",
   disks.get_disk(a)["scan_state"] == "done" and health.latest(a) is None)

ck.section("2) 同一個轉接器換第二顆")
insert(2, B)
out = run(app._home, inputs=["", "1", "乙", "0", "q"])
b = did_of("乙")
ck("★ 直接是新碟，掃到自己名下", b not in (None, a) and names(b) == sorted(B), out[-400:])
ck("★ 甲的清單沒有被動到", names(a) == sorted(A))

ck.section("3) 換回第一顆，多了一個檔、少了一個檔")
A2 = {"a1.txt": "一", "a3.txt": "新的"}
insert(1, A2)
out = run(app._home, inputs=["", "1", "0", "q"])
ck("★ 認得是甲，補掃後清單更新", names(a) == sorted(A2) and len(disks.list_disks()) == 2, out[-400:])
ck("  不見的檔案還查得到，標成已消失", db.scalar(
    "SELECT COUNT(*) FROM file WHERE disk_id=? AND missing_since IS NOT NULL", (a,)) == 1)

ck.section("4) 健檢：錯誤是乙接著時發生的，現在接的是甲")


def layout(sig):
    return ((0).to_bytes(4, "little") + bytes(4) + sig.to_bytes(4, "little") + bytes(12)).hex()


for t, sig, size in (("2026-01-01T10:00:00.000", 2, SIZE), ("2026-01-01T12:00:00.000", 0, 0),
                     ("2026-01-02T10:00:00.000", 1, SIZE)):
    CONN.append({"Time": t, "DiskNumber": 1, "Capacity": size,
                 "PartitionTable": layout(sig) if size else ""})
EVENTS.append({"Time": "2026-01-01T11:00:00.000", "Id": 7, "Provider": "disk", "Level": "E",
               "Message": r"\Device\Harddisk1\DR1"})
run(app._health_check_all, inputs=[""])
ck("★ 甲 0 筆", health.latest(a)["win_event_errors"] == 0)
insert(2, B)
run(app._health_check_all, inputs=[""])
ck("★ 乙 1 筆、結果是有過紀錄", health.latest(b)["win_event_errors"] == 1
   and disks.get_disk(b)["health_verdict"] == "watch")
out = run(app._home, inputs=["", "1", "0", "q"])
ck("★ 掃乙的時候只有一行小字提醒，照掃不問",
   out.count("1/1 曾有壞區塊紀錄，重要檔案請另存一份") == 1 and names(b) == sorted(B), out[-500:])
out = run(app._show_health_overview)
ck("  健檢總覽用新的說法", "有過紀錄" in out and "危險" not in out, out)

ck.section("5) 關掉重開")
db.close()
db.init_db()
insert(1, A2)
known, unknown, suspect = disks.match_online()
ck("★ 還是認得，清單都在", [d["disk_id"] for d, _v in known] == [a]
   and names(a) == sorted(A2) and names(b) == sorted(B))

ck.section("6) 上鎖的硬碟")
app.list_unreadable = lambda: [volumes.Volume(mount="Z:\\", read_status="locked",
                                              win32_error=volumes.FVE_E_LOCKED_VOLUME)]
out = run(app._home, inputs=["0", "q"])
ck("★ 首頁說已上鎖、解鎖後會自動辨識，不會拿來倒數",
   "Z: 已上鎖，解鎖後會自動辨識" in out and "Z: 已接上" not in out, out[-500:])
app.list_unreadable = lambda: []

ck.section("7) 甲被格式化之後接回來")
insert(1, {"new.txt": "格式化後"}, guid="{GUID-1-NEW}", serial="SER-1-NEW")
before = names(a)
out = run(app._home, inputs=["", "0", "q"])
ck("★ 不自動掃：舊清單沒有被標成消失", names(a) == before and "格式化" in out, out[-500:])
run(app._home, inputs=["", "1", "0", "q"])
new_id, _n = disks.archive_catalog(a)
out = run(app._home, inputs=["", "1", "0", "q"])
ck("★ 確認同一顆、封存舊清單後，掃到的是新內容，舊清單還在封存裡",
   names(a) == ["new.txt"] and db.scalar(
       "SELECT COUNT(*) FROM file WHERE disk_id=?", (new_id,)) == len(A2) + 1, out[-400:])

ck.section("8) 報表、備份、還原")
doc = open(report.build_html(str(config.EXPORT_DIR / "flow.html")), encoding="utf-8").read()
ck("報表做得出來，用新的健檢說法", "甲" in doc and "有過紀錄" in doc and "未檢查" not in doc)
ok, msg, made = db.backup_catalog(reason="flow", keep=True)
snap = {d["disk_id"]: names(d["disk_id"]) for d in disks.list_disks(active_only=False)}
db.execute("UPDATE file SET missing_since='x'")
db.close()
ok2, msg2 = db.restore_backup(made[0])
db.init_db()
ck("★ 備份還原後，每一顆的清單都跟備份時一樣，而且還認得硬碟",
   ok and ok2 and snap == {d["disk_id"]: names(d["disk_id"])
                           for d in disks.list_disks(active_only=False)}
   and [d["disk_id"] for d, _v in disks.match_online()[0]] == [a], msg2)

ck.section("9) 掃描真的有接上最後一關：磁碟區 GUID 一樣，分割表是別顆的")
insert(7, {"other.txt": "別顆的"}, guid="{GUID-1-NEW}", serial="SER-1-NEW")
before = names(a)
try:
    scanner.walk_disk(a, SLOT)
    stopped = ""
except identity.DiskIdentityChanged as e:
    stopped = str(e)
ck("★ 開掃那一刻就停，清單沒有被動到", "分割表" in stopped and names(a) == before, stopped)

db.close()
sys.exit(ck.finish())
