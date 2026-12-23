"""v0.9.7：掃描結束後詢問「要安全退出這顆碟嗎？」。

真的退出硬體這裡測不到（eject.eject 換成假的）；測的是什麼時候問、什麼時候不可以問、
回答之後做什麼。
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
from diskorg import app, eject, volumes  # noqa: E402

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
app.list_volumes = lambda: STATE["plugged"]


def run(res=OK, inputs=()):
    PLANNED.clear()
    EJECTED.clear()
    feed, asked = list(inputs), []

    def fake(prompt=""):
        asked.append(prompt)
        print(prompt, end="")
        if not feed:
            raise EOFError          # Ctrl+C／輸入結束
        return feed.pop(0)

    real, buf = builtins.input, io.StringIO()
    builtins.input = fake
    try:
        with redirect_stdout(buf):
            rv = app._offer_eject(V, res)
    finally:
        builtins.input = real
    return rv, buf.getvalue(), [p for p in asked if "安全退出" in p]


target = eject.Target(mount="E:\\", disk_number=1, bus="USB", letters=["E:"])

ck.section("A) 什麼時候問")
rv, out, q = run()
ck("不能退出的碟（內接／系統碟）不問", rv is False and not q and not EJECTED)
STATE["target"] = target
rv, out, q = run(inputs=[""])
ck("外接碟會問，預設是否 [y/N]", len(q) == 1 and "[y/N]" in q[0])
ck("★ 直接按 Enter 不退出", rv is False and not EJECTED)
rv, out, q = run()
ck("★ Ctrl+C／輸入結束不退出", rv is False and not EJECTED)
rv, out, q = run(inputs=["n"])
ck("答 N 不退出", rv is False and not EJECTED)

ck.section("B) 答 Y")
rv, out, q = run(inputs=["y", ""])
ck("退出一次，說可以拔了", rv is True and EJECTED == [target] and "可以拔了" in out)
STATE["result"] = (False, "還有程式或服務在使用它")
rv, out, q = run(inputs=["y", ""])
ck("★ 退出失敗：說明原因、叫人先別拔，不可以說已安全退出",
   rv is True and "還有程式" in out and "先別拔" in out and "已安全退出" not in out)
STATE["result"] = (True, "")
STATE["plugged"] = [volumes.Volume(mount="E:\\", serial="BBBB-0002", filesystem="NTFS")]
rv, out, q = run(inputs=["y", ""])
ck("★ 回答前碟換掉了：不退出那顆新的", not EJECTED and "剛才變了" in out)
STATE["plugged"] = [V]
STATE["target"] = eject.Target(mount="E:\\", disk_number=1, bus="USB", letters=["E:", "F:"])
rv, out, q = run(inputs=["n"])
ck("同一顆實體碟的其他代號有先講", "F:" in out and "一起退出" in out)

ck.section("C) 碟出事之後不碰掛載點")
for status in ("offline", "identity_changed", "identity_unknown"):
    for stage in ("walk", "probe"):
        rv, out, q = run(res={stage: {"status": status}}, inputs=["y"])
        ck(f"★ {stage} {status}：不查、不問、不退", not PLANNED and not q and not EJECTED)
rv, out, q = run(res={"walk": {"status": "done"}, "probe": {"status": "interrupted"}},
                 inputs=["n"])
ck("使用者自己按 Ctrl+C 中斷的：照樣問", len(q) == 1)

sys.exit(ck.finish())
