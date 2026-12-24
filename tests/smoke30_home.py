"""首頁與接上硬碟的流程：倒數、辨識後進對的頁、換了碟不寫入、掃完帶到下一步。"""
from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("home")
from diskorg import arrive, db, disks, home, identity, nav, plugwatch, ui, volumes  # noqa: E402

ck = _bootstrap.Checker("smoke30：首頁與接上硬碟的流程")
config.ensure_dirs()
db.init_db()
GUIDS: dict = {}
identity.volume_guid_for = lambda m: GUIDS.get(str(m), "")
arrive.top_folders = lambda m: ["照片"]
ui.pause = lambda *a, **k: None
SIZE = 500107862016


def vol(mount, n, label="", number=1, status="ok", **kw):
    GUIDS[mount] = f"{{G{n}}}" if status == "ok" else ""
    extra = {"disk_serial": "SAME", "partition_style": "MBR", "disk_signature": str(n),
             "disk_size": SIZE, "partition_offset": 1048576}
    if number is not None:
        extra["disk_number"] = number
    else:
        extra = {}
    return volumes.Volume(**{**dict(mount=mount, label=label or f"L{n}", serial=f"S{n}",
                                    filesystem="NTFS", drive_type="fixed", capacity_bytes=5 * 10 ** 11,
                                    free_bytes=10 ** 11, bus_type="USB", extra=extra,
                                    read_status=status), **kw})


class Rig:
    """假的電腦：插著哪些碟、鍵盤打了什麼、時鐘。每圈 sleep 走一步劇本。"""

    def __init__(self, plugged=(), script=(), lines=None, scan=None):
        self.vols, self.locked, self.calls, self.now = list(plugged), [], [], 0.0
        self.script, self.keys, self.lines = list(script), [], list(lines or [])
        self.scan_result = scan or {"walk": {"status": "done"}, "probe": {"status": "done"}}
        self.enumerated, self.seen = 0, []
        self.fail = set()
        acts = {n: self.logged(n) for n in home.Actions.__dataclass_fields__}
        acts.update(volumes=self.volumes, unreadable=lambda: list(self.locked), header=lambda: ["狀況"],
                    register=self.register, confirm_same=self.confirm, scan=self.scan,
                    rescan_full=self.scan,
                    identified=lambda v: self.seen.append(v.mount), can_eject=lambda v: True,
                    same_volume=lambda a, b: a.extra.get("disk_signature") == b.extra.get("disk_signature"),
                    is_system=lambda v: v.mount == "C:\\")
        self.h = home.Home(home.Actions(**acts),
                           plugwatch.Watcher(lambda: frozenset(v.mount for v in self.vols + self.locked)),
                           plugwatch.Countdown(10, clock=lambda: self.now),
                           read=self.read_line if lines is not None else None,
                           interactive=lines is None,
                           reader=plugwatch.LineReader(lambda: self.keys.pop(0), lambda: bool(self.keys)),
                           clock=lambda: self.now, sleep=self.sleep, out=lambda s: print(s, end=""))
        nav.set_reader(self.h.page_read)

    def volumes(self):
        self.enumerated += 1
        return list(self.vols)

    def logged(self, name):
        def f(*a):
            self.calls.append((name, *[x.mount if isinstance(x, volumes.Volume) else
                                       (x["nickname"] if x is not None and not isinstance(x, (str, int)) else x)
                                       for x in a]))
            if name in self.fail:
                raise OSError("模擬失敗")
            return name == "eject"
        return f

    def register(self, v):
        self.logged("register")(v)
        return disks.get_disk(disks.register(v, f"碟{v.serial}"))

    def confirm(self, d, v):
        self.logged("confirm_same")(d, v)
        return disks.rebind(d["disk_id"], v) or True

    def scan(self, d, v):
        self.logged("scan")(d, v)
        disks.update_disk(d["disk_id"], scan_state="done", walk_status="done",
                          scan_completed_at="2026-12-24T01:00:00")
        return self.scan_result

    def sleep(self, _s):
        self.now += 1
        if self.now > 400:
            raise AssertionError("劇本跑完了還在等")
        if self.script and self.now >= self.script[0][0]:
            self.script.pop(0)[1](self)

    def read_line(self):
        if not self.lines:
            raise EOFError
        x = self.lines.pop(0)
        return x(self) or "" if callable(x) else x

    def run(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                self.h.run()
            except nav.Quit:
                pass
        self.text = buf.getvalue()
        return self

    def names(self):
        return [c[0] for c in self.calls]


def key(text):
    return lambda r: r.keys.extend(text)


def plug(*v):
    return lambda r: r.vols.extend(v)


def pull(mount):
    return lambda r: r.vols.__setitem__(slice(None), [v for v in r.vols if v.mount != mount])


def tables():
    return [[tuple(r) for r in db.q(f"SELECT * FROM {t}")] for t in ("disk", "disk_identity_observation")]


NEW = "新的硬碟  "
ck.section("A) 倒數")
before = tables()
r = Rig(script=[(3, plug(vol("E:\\", 1))), (30, key("0\r")), (32, key("q\r"))]).run()
ck("★ 接上後倒數 10 秒自動辨識，進到新硬碟那一頁", "10 秒後自動辨識硬碟" in r.text and NEW in r.text
   and "不讀取檔案內容，也不會改動檔案" in r.text and r.seen == ["E:\\"])
ck("★ 倒數到了只做辨識：什麼動作都沒執行、資料庫沒變", r.calls == [] and tables() == before, str(r.calls))
ck("  說明只印一次，之後只重寫秒數那一行", r.text.count("10 秒後自動辨識硬碟") == 1 and "\r  E:  9 秒" in r.text)
r = Rig(script=[(3, plug(vol("E:\\", 1))), (5, key("\r")), (6, key("0\r")), (8, key("q\r"))]).run()
ck("Enter 立即辨識", NEW in r.text and r.now < 12)
r = Rig(script=[(3, plug(vol("E:\\", 1))), (5, key("0\r")), (40, key("q\r"))]).run()
ck("0 跳過，之後不再問", NEW not in r.text and "還沒辨識" in r.text)
r = Rig(script=[(3, plug(vol("E:\\", 1))), (5, key("3\r")), (40, key("q\r"))]).run()
ck("★ 倒數中打選單數字：去那一頁，回來不再自動辨識", r.names() == ["other_page"] and NEW not in r.text)
r = Rig(script=[(3, plug(vol("E:\\", 1))), (5, pull("E:\\")), (40, key("q\r"))]).run()
ck("倒數中拔掉：取消，並說已離線", NEW not in r.text and "E:已離線" in r.text)
r = Rig(plugged=[vol("E:\\", 1)], script=[(2, key("\r")), (3, key("0\r")), (5, key("q\r"))]).run()
ck("開程式之前就接著的，一樣會倒數", NEW in r.text)
r = Rig(script=[(3, plug(vol("E:\\", 1), vol("F:\\", 2, number=2))), (4, key("\r")), (5, key("0\r")),
                (7, key("\r")), (8, key("0\r")), (10, key("q\r"))]).run()
ck("★ 同時接兩顆：一次處理一顆，兩顆都輪到", r.text.count(NEW) >= 2 and "E: 新的硬碟  " in r.text and "F: 新的硬碟  " in r.text)

ck.section("B) 不自動辨識的")
r = Rig(plugged=[vol("C:\\", 9)], script=[(3, plug(vol("G:\\", 5, "雲端", number=None))), (40, key("q\r"))]).run()
ck("★ 雲端硬碟不倒數，說明原因", "秒後自動" not in r.text and "G: 雲端　不是實體硬碟" in r.text)
ck("  系統碟不列出來", "C:" not in r.text)
locked = vol("E:\\", 1, status="locked")
r = Rig(script=[(20, lambda x: (x.locked.clear(), x.vols.append(vol("E:\\", 1)))), (24, key("\r")),
                (26, key("0\r")), (29, key("q\r"))])
r.locked = [locked]
r.run()
ck("★ 上鎖的說已上鎖；解鎖後自動排進倒數", "E: 已上鎖" in r.text and "已解鎖" not in r.text.split("E: 已上鎖")[0]
   and NEW in r.text)
r = Rig(script=[(60, key("q\r"))]).run()
ck("  沒有上鎖的硬碟時，等待中不重新列舉", r.enumerated == 1, str(r.enumerated))

ck.section("C) 新的硬碟")
r = Rig(plugged=[vol("E:\\", 1)], lines=["", "", "", "2", "1", "1", "q"]).run()
ck("★ 頁面上按 Enter 不執行任何事；健檢看完回到原頁；新增後直接掃、掃完可安全退出",
   r.names() == ["health", "register", "scan", "eject"] and r.calls[0] == ("health", "E:\\", None), str(r.calls))
r = Rig(plugged=[vol("E:\\", 1)], lines=["", "0", "q"]).run()
ck("★ 再接上：已建檔的那一頁，寫上次掃描日期", "E: 碟S1" in r.text and "上次掃描 12/24" in r.text and "更新掃描" in r.text)
r = Rig(plugged=[vol("E:\\", 3)], lines=["", "3", "1", "0", "0", "q"]).run()
ck("其他 → 僅建檔", "register_only" in r.names())

ck.section("D) 已建檔、沒掃完、停用")
did = disks.get_by_nickname("碟S1")["disk_id"]
r = Rig(plugged=[vol("E:\\", 1)], lines=["", "3", "1", "2", "0", "1", "2", "3", "0", "q"]).run()
ck("★ 更新掃描、匯出、硬碟資料都到得了，掃完有彙整匯出和查看",
   r.names() == ["export", "disk_data", "scan", "export", "disk_data"], str(r.calls))
disks.update_disk(did, scan_state="interrupted", walk_status="interrupted")
r = Rig(plugged=[vol("E:\\", 1)], lines=["", "3", "0", "1", "0", "q"]).run()
ck("★ 沒掃完：第一項是繼續掃描，其他裡有重新掃描", "上次掃描沒有完成" in r.text and "繼續掃描" in r.text
   and "重新掃描" in r.text and r.names() == ["scan"])
disks.update_disk(did, active=0)
r = Rig(plugged=[vol("E:\\", 1)], lines=["", "1", "0", "q"]).run()
ck("★ 停用的不能直接掃，第一項帶去重新啟用", r.names() == ["disk_data"] and "已停用" in r.text)
disks.update_disk(did, active=1)

ck.section("E) 無法確定")
same_table = vol("E:\\", 1)
GUIDS["E:\\"] = "{FORMATTED}"
amb = vol("E:\\", 777, serial="S1")
before = tables()
r = Rig(plugged=[amb], lines=["", "", "0", "q"]).run()
ck("★ 印對照表，Enter 不選，0 返回，什麼都沒寫", "無法確定" in r.text and "最上層資料夾" in r.text
   and r.calls == [] and tables() == before, str(r.calls))
ck("  對照表和選項沒有建議字眼", not any(w in r.text for w in ("建議", "應該", "推薦")))
r = Rig(plugged=[amb], lines=["", "2", "0", "q"]).run()
ck("選不是：進新的硬碟那一頁", NEW in r.text and r.calls == [])
r = Rig(plugged=[amb], lines=["", "1", "0", "q"]).run()
ck("★ 選是同一顆：更新登記，進已建檔的頁，不直接掃", r.names() == ["confirm_same"] and "更新掃描" in r.text)

ck.section("F) 畫面停著的時候換了一顆")


def swap(answer):
    def f(rig):
        rig.vols[:] = [vol("E:\\", 888)]
        return answer
    return f


count = len(disks.list_disks())
r = Rig(plugged=[vol("E:\\", 50)], lines=["", swap("1"), "0", "q"]).run()
ck("★ 新硬碟：不建檔也不掃", r.calls == [] and "剛才變了" in r.text and len(disks.list_disks()) == count)
r = Rig(plugged=[vol("E:\\", 777, serial="S1")], lines=["", swap("1"), "0", "q"]).run()
ck("★ 已建檔：不掃", r.calls == [] and "剛才變了" in r.text)

ck.section("G) 掃到一半拔掉、動作失敗")
r = Rig(plugged=[vol("E:\\", 777, serial="S1")], lines=["", "1", "2", "0", "q"],
        scan={"walk": {"status": "offline"}}).run()
ck("★ 說已離線、進度已保存，而且不提供安全退出", "已離線，掃描已暫停，進度已保存" in r.text
   and "安全退出" not in r.text and r.names() == ["scan", "disk_data"], str(r.calls))
r = Rig(plugged=[vol("E:\\", 777, serial="S1")], lines=["", "2", "0", "3", "q"])
r.fail = {"health", "other_page"}
r.run()
ck("★ 動作失敗：說出原因、留在原頁，程式不關掉", r.text.count("沒有成功：OSError: 模擬失敗") == 2
   and r.names() == ["health", "other_page"], str(r.calls))

ck.section("H) 其他頁面")


def opening(where):
    """開一個真的子頁面，中途接上硬碟。"""
    r = Rig(script=[(2, key(where + "\r")), (5, plug(vol("H:\\", 60))), (30, key("0\r")), (32, key("0\r")),
                    (60, key("0\r")), (62, key("q\r"))])
    page = lambda: nav.run("子頁面", [nav.Item("甲", lambda: None)])
    r.h.act.add_page = r.h.act.other_page = page
    return r.run()


r = opening("3")
first_home = r.text.split("回首頁後處理")
ck("★ 在其他頁只提示一行，回首頁才倒數", len(first_home) == 2 and "秒後自動" not in first_home[0]
   and "秒後自動辨識硬碟" in first_home[1])
r = opening("2")
ck("★ 在新增硬碟頁也會倒數、辨識，看完回到那一頁", "回首頁後處理" not in r.text and NEW in r.text
   and r.text.rindex("子頁面") > r.text.index(NEW))

r = Rig(script=[(2, key("2\r")), (5, plug(vol("H:\\", 61))), (7, key("0\r")), (30, key("1\r")), (32, key("0\r")),
                (34, key("q\r"))])
hits = []
r.h.act.add_page = lambda: nav.run("子頁面", [nav.Item("甲", lambda: hits.append(r.now))])
r.run()
ck("★ 在新增硬碟頁按 0 跳過倒數：留在原頁，不會變成返回", len(hits) == 1 and NEW not in r.text, str(hits))

nav.set_reader(None)
db.close()
sys.exit(ck.finish())
