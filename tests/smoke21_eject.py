"""v0.9.7：掃描結束後的「安全退出，接下一顆」。

真的退出硬體這裡測不到（eject.eject 換成假的）；測的是什麼時候有這一項、什麼時候不可以有、
選了之後做什麼。
"""
from __future__ import annotations

import builtins
import io
import os
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("eject")
from diskorg import app, db, disks, eject, home, plugwatch, ui, volumes  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke21：掃完詢問安全退出（v0.9.7）")

V = volumes.Volume(mount="E:\\", serial="AAAA-0001", filesystem="exFAT",
                   capacity_bytes=10 ** 12, drive_type="fixed")
OK = {"walk": {"status": "done"}, "probe": {"status": "done"}}
PLANNED, EJECTED = [], []
STATE = {"target": None, "result": (True, ""), "plugged": [V]}


def fake_plan(mount):
    PLANNED.append(mount)
    return STATE["target"]


def fake_eject(t):
    EJECTED.append(t)
    return STATE["result"]


eject.plan, eject.eject = fake_plan, fake_eject
config.ensure_dirs()
db.init_db()
DID = disks.register(V, "測試碟", pool="main")
app.list_volumes = lambda: STATE["plugged"]


def run(fn, *a, inputs=()):
    PLANNED.clear()
    EJECTED.clear()
    feed, asked = list(inputs), []

    def fake(prompt=""):
        asked.append(prompt)
        print(prompt, end="")
        if not feed:
            raise EOFError          # 輸入結束
        x = feed.pop(0)
        if x is KeyboardInterrupt:
            raise x
        return x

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


def after(res=OK, inputs=()):
    """掃完之後那一頁。"""
    h = home.Home(home.Actions(**{**{n: (lambda *a: None) for n in home.Actions.__dataclass_fields__},
                                  "volumes": lambda: list(STATE["plugged"]), "unreadable": list,
                                  "can_eject": lambda v: eject.plan(v.mount) is not None,
                                  "eject": app._eject_disk, "same_volume": app._same_volume}),
                  plugwatch.Watcher(lambda: frozenset()), read=lambda: input("請選擇"), interactive=False)
    return run(h.after_scan, DID, V, res, inputs=inputs)


target = eject.Target(mount="E:\\", disk_number=1, bus="USB", letters=["E:"])

ck.section("A) 什麼時候有「安全退出」")
rv, out, q = after(inputs=["0"])
ck("不能退出的碟（內接／系統碟）沒有這一項，說明怎麼拔", "安全退出，接下一顆" not in out
   and "安全移除硬體" in out and not EJECTED)
STATE["target"] = target
rv, out, q = after(inputs=["", "0"])
ck("★ 外接碟第一項就是；直接按 Enter 不退出", "1  安全退出，接下一顆" in out and not EJECTED)
for x, name in ((KeyboardInterrupt, "Ctrl+C"), ("0", "0"), ("q", "Q")):
    rv, out, q = after(inputs=[x])
    ck(f"★ {name} 不退出", not EJECTED and len(q) == 1)
rv, out, q = after(inputs=[])
ck("★ 輸入結束不退出", not EJECTED)

ck.section("B) 選了安全退出")
rv, out, q = after(inputs=["1", ""])
ck("退出一次，說可以拔了，離開這一頁", EJECTED == [target] and "可以拔了" in out and len(q) == 2, str(q))
STATE["result"] = (False, "還有程式或服務在使用它")
rv, out, q = after(inputs=["1", "", "0"])
ck("★ 退出失敗：說明原因、叫人先別拔，不可以說已安全退出，留在原頁",
   "還有程式" in out and "先別拔" in out and "已安全退出" not in out and len(q) == 3)
STATE["result"] = (True, "")
other = volumes.Volume(mount="E:\\", serial="BBBB-0002", filesystem="NTFS")
STATE["plugged"] = [other]
rv, out, q = after(inputs=["1", "", "0"])
ck("★ 回答前碟換掉了：不退出那顆新的", not EJECTED and "剛才變了" in out)
rv, out, q = run(app._eject_disk, V, inputs=[""])
ck("★ 退出那一步自己也會再確認一次", rv is False and not EJECTED and "剛才變了" in out)
STATE["plugged"] = [V]
STATE["target"] = eject.Target(mount="E:\\", disk_number=1, bus="USB", letters=["E:", "F:"])
rv, out, q = after(inputs=["1", "", "0"])
ck("★ 同一個裝置的其他代號會一起退出：先講、先問，直接按 Enter 不退", "F:" in out
   and "一起退出" in out and "[y/N]" in q[1] and not EJECTED)
rv, out, q = after(inputs=["1", "y", ""])
ck("  答 Y 才退", len(EJECTED) == 1)

ck.section("C) 碟出事之後不碰掛載點")
for status in ("offline", "identity_changed", "identity_unknown"):
    for stage in ("walk", "probe"):
        rv, out, q = after(res={stage: {"status": status}}, inputs=["0"])
        ck(f"★ {stage} {status}：不查、沒有這一項、不退", not PLANNED and "安全退出" not in out and not EJECTED)
rv, out, q = after(res={"walk": {"status": "done"}, "probe": {"status": "interrupted"}}, inputs=["0"])
ck("使用者自己停掉的：照樣可以安全退出", "1  安全退出，接下一顆" in out)

sys.exit(ck.finish())
