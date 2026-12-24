"""首頁，以及硬碟接上之後的流程：接上 → 倒數 → 辨識 → 進到該去的那一頁。

「辨識」只認是哪一顆，不讀檔案內容。會寫入的事（建檔、掃描、確認同一顆、退出）全部由
Actions 執行，而且執行前都要再確認一次插著的還是同一顆：畫面停著的時候，同一個代號
可能已經換了一顆硬碟。
"""
from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from typing import Callable

from . import arrive, disks, nav, plugwatch, scanner, ui
from .volumes import Volume

LOCK_CHECK_SECONDS = 5          # 列舉要跑 PowerShell，不能更密
EXPLAIN = "只辨識硬碟身分，不讀取檔案內容，也不會改動檔案"


@dataclass
class Actions:
    volumes: Callable[[], list]             # 現在讀得到的磁碟區
    unreadable: Callable[[], list]          # 上一次列舉時上鎖或讀不到的
    header: Callable[[], list]              # 首頁最上面的狀況文字
    register: Callable                      # (vol) -> 登記列 | None，會問名字
    register_only: Callable                 # (vol) 僅建檔
    reattach: Callable                      # (vol) 接回原有建檔
    confirm_same: Callable                  # (登記列, vol) -> bool
    scan: Callable                          # (登記列, vol) -> dict | None
    rescan_full: Callable                   # (登記列, vol) -> dict | None
    identified: Callable                    # (vol) 記下這次辨識讀到的資料
    can_eject: Callable                     # (vol) -> bool，內接或不確定的不給退
    health: Callable                        # (vol, 登記列 | None)
    export: Callable                        # (登記列)
    disk_data: Callable                     # (登記列)
    eject: Callable                         # (vol) -> bool
    same_volume: Callable                   # (a, b) -> bool
    is_system: Callable                     # (vol) -> bool
    disks_page: Callable
    add_page: Callable
    other_page: Callable


def _key(mount) -> str:
    return os.path.normcase(os.path.normpath(str(mount))).rstrip("\\/")


def _letter(mount) -> str:
    text = str(mount)
    return text[:2] if text[1:2] == ":" else text.rstrip("\\/")


class _Events:
    """磁碟機代號的變化，加上「原本上鎖的解鎖了」（代號不會變，只能重新列舉才知道）。"""

    def __init__(self, home: "Home", watcher, clock):
        self.home, self.watcher, self.clock = home, watcher, clock
        self.checked = clock()

    def poll(self) -> list:
        events = list(self.watcher.poll())
        locked = {_key(v.mount) for v in self.home.unreadable if v.read_status == "locked"}
        if locked and not events and self.clock() - self.checked >= LOCK_CHECK_SECONDS:
            self.home._look()
            self.checked = self.clock()
            events = [("unlocked", v.mount) for v in self.home.online if _key(v.mount) in locked]
        return events


class Home:
    def __init__(self, actions: Actions, watcher, countdown=None, *, read=None,
                 interactive: bool | None = None, reader=None, clock=time.monotonic,
                 sleep=time.sleep, out=None):
        self.act = actions
        self.countdown = countdown or plugwatch.Countdown()
        self.interactive = (read is None and _is_console()) if interactive is None else interactive
        self.read = read or (lambda: input("\n  請選擇： "))
        self.reader = reader
        self.sleep = sleep
        self.out = out or _write
        self.online: list[Volume] = []
        self.unreadable: list[Volume] = []
        self.trouble = ""               # 上一次列舉失敗的原因
        self.identified: set[str] = set()
        self.events = _Events(self, watcher, clock)
        self._explained: str | None = None
        self._where = "home"            # home / add 會倒數；page 只提示
        if self.interactive and self.reader is None:
            import msvcrt
            self.reader = plugwatch.LineReader(msvcrt.getwch, msvcrt.kbhit, echo=self.out)

    # ------------------------------------------------------------ 現在接著的
    def refresh(self) -> None:
        """重新列舉。讀不到就丟例外：要寫入的動作不可以拿舊清單當現況。"""
        self.online, self.unreadable = [], []
        self.online = list(self.act.volumes())
        self.unreadable = list(self.act.unreadable())
        self.trouble = ""

    def _look(self) -> None:
        """畫面用的重新列舉：讀不到就記下原因讓畫面說明，首頁照樣能用。"""
        try:
            self.refresh()
        except Exception as e:
            self.trouble = f"{type(e).__name__}: {e}"

    def find(self, mount) -> Volume | None:
        return next((v for v in self.online + self.unreadable
                     if _key(v.mount) == _key(mount)), None)

    def is_local_disk(self, vol: Volume) -> bool:
        """有實體硬碟的才自動辨識。雲端硬碟也會出現一個代號，但掃它等於把雲端整個抓下來。"""
        return (vol.read_status == "ok" and vol.extra.get("disk_number") is not None
                and vol.drive_type != "network" and not self.act.is_system(vol))

    def _line(self, vol: Volume) -> str | None:
        where = _letter(vol.mount)
        if vol.read_status == "locked":
            return f"{where} 已上鎖，解鎖後會自動辨識"
        if vol.read_status != "ok":
            return f"{where} 讀不到（錯誤碼 {vol.win32_error}）"
        if self.act.is_system(vol):
            return None
        if not self.is_local_disk(vol):
            return f"{where} {vol.label or ''}　不是實體硬碟，或讀不到硬碟資料，不會自動辨識"
        size = ui.fmt_size(vol.capacity_bytes)
        if _key(vol.mount) not in self.identified:
            return f"{where} {vol.label or '（沒有標籤）'}　{size}　還沒辨識"
        d, why = disks.identify(vol, write=False)
        name, what = vol.label or "（沒有標籤）", "新的硬碟"
        if why:
            what = "無法確定是哪一顆"
        elif d is not None:
            name, what = d["nickname"], "已建檔" if d["active"] else "已停用"
        return f"{where} {name}　{size}　{what}"

    def _name(self, mount) -> str:
        """拔掉的那顆叫什麼。只用拔掉之前讀到的資料，這時候已經讀不到它了。"""
        vol = self.find(mount)
        if vol is not None and _key(mount) in self.identified:
            res = disks.judge_volume(vol)
            if res["status"] == "known":
                return f"「{disks.get_disk(res['disk_id'])['nickname']}」"
        return _letter(mount)

    def _show_disks(self) -> None:
        lines = [x for x in map(self._line, self.online + self.unreadable) if x]
        ui.section("接著的硬碟")
        if self.trouble:
            # 「讀不到」不可以看起來像「沒有接上」
            ui.warn(f"讀不到目前接著的磁碟區（{self.trouble}），按 Enter 再讀一次")
            return
        for line in lines or ["（沒有接上外接硬碟，接上之後會自動出現）"]:
            print(f"    {line}")

    # ------------------------------------------------------------ 接上與拔除
    def _on_event(self, kind, mount) -> bool:
        """印一行，更新清單。回傳 True = 這顆要倒數。"""
        where = _letter(mount)
        if kind == "unplugged":
            print(f"\n  {self._name(mount)}已離線")
            self.identified.discard(_key(mount))
            self._look()
            return False
        if kind == "plugged":
            self.identified.discard(_key(mount))
            if self._where == "page":
                print(f"\n  {where} 已接上，回首頁後處理")
            self._look()
            vol = self.find(mount)
            if vol is None or (vol.read_status == "ok" and vol.extra.get("disk_number") is None):
                self.sleep(1)           # 剛接上時 Windows 常常還沒準備好，再讀一次
                self._look()
                vol = self.find(mount)
        else:
            print(f"\n  {where} 已解鎖")
            vol = self.find(mount)
        if vol is None:
            print(f"\n  {where} 已接上，但讀不到硬碟資料；到「新增硬碟」可以手動處理")
            return False
        if not self.is_local_disk(vol):
            line = self._line(vol)
            if line:
                print(f"\n  {line}")
            return False
        return True

    def _drain(self) -> None:
        """把還沒看過的變化處理掉（不等待）。要倒數的排進隊伍。"""
        for kind, mount in self.events.poll():
            wants = self._on_event(kind, mount)
            queue = self.countdown._queue
            if kind == "unplugged":
                for m in [m for m in queue if _key(m) == _key(mount)]:
                    queue.remove(m)
                if self.countdown.active and _key(self.countdown.mount) == _key(mount):
                    self.countdown.cancel()
            elif wants and mount not in queue and mount != self.countdown.mount:
                queue.append(mount)

    def _tick(self, remaining, mount) -> None:
        if self._explained != mount:
            self._explained = mount
            self.out(f"\n  {_letter(mount)} 已接上，{self.countdown.seconds:.0f} 秒後自動辨識硬碟"
                     f"（{EXPLAIN}）\n")
        # 只重寫這一行；打到一半的字要一起補回去
        self.out(f"\r  {_letter(mount)} {remaining:>2} 秒　Enter 立即辨識　0 跳過　請選擇： "
                 f"{self.reader.text if self.reader else ''}")

    def _wait(self) -> tuple[str, object]:
        """等一行輸入，或倒數到期。不是主控台時不倒數：Enter = 辨識排第一的那顆。"""
        if self.interactive:
            if not self.countdown.active and not self.countdown._queue:
                self.out("\n  請選擇： ")
            kind, value = plugwatch.wait_line(
                self.events, self.reader, countdown=self.countdown,
                on_event=self._on_event, on_tick=self._tick, sleep=self.sleep)
            if kind == "expired":
                self.out("\n")
            return kind, value
        self._drain()
        if not self.countdown.active and self.countdown._queue:
            self.countdown.start(self.countdown._queue.popleft())
        if self.countdown.active:
            print(f"\n  {_letter(self.countdown.mount)} 已接上。Enter 辨識硬碟（{EXPLAIN}）　0 跳過")
        try:
            return "line", self.read()
        except EOFError:
            raise nav.Quit from None

    def _take(self, kind, value) -> tuple[str | None, str | None]:
        """把一次輸入變成 (要辨識的掛載點, 打的字)。倒數時 Enter = 立即辨識，0 = 跳過（字是 None）。"""
        self._explained = None
        if kind == "expired":
            return value, ""
        text = nav.normal(value)
        if text.lower() == "q":
            raise nav.Quit
        mount = self.countdown.mount if self.countdown.active else None
        if mount:
            self.countdown.cancel()     # 打了選單的數字也停：先做那件事
            if text in ("", "0"):
                return (mount, "") if text == "" else (None, None)
        return None, text

    # ------------------------------------------------------------ 首頁
    def run(self) -> None:
        self._look()
        self.events.poll()              # 記住現在有哪些代號，之後才知道誰是新接上的
        # 開程式之前就接著的，跟剛接上一樣處理
        self.countdown._queue.extend(v.mount for v in self.online if self.is_local_disk(v))
        while True:
            self._where = "home"
            for line in self.act.header():
                print(line)
            self._show_disks()
            pages = (("已建檔的硬碟", self.act.disks_page), ("新增硬碟", self.act.add_page),
                     ("其他", self.act.other_page))
            print()
            for n, (label, _fn) in enumerate(pages, 1):
                print(f"    {n}  {label}")
            print("    Q 離開")
            mount, text = self._take(*self._wait())
            if mount:
                self.arrived(mount)
            elif text in ("1", "2", "3"):
                label, page = pages[int(text) - 1]
                # 使用者要去做別的事：倒數停掉，那些硬碟留在清單上標「還沒辨識」
                self.countdown.cancel()
                self.countdown._queue.clear()
                self._where = "add" if text == "2" else "page"
                self._try(label, page)
                self._where = "home"
                self._look()
            elif text == "":
                self._look()            # Enter = 重新讀一次
            elif text not in (None, "0"):
                ui.warn("請輸入 1～3 或 Q")

    def page_read(self) -> str:
        """其他頁面的選單用這個讀輸入：接上或拔除時會提示；「新增硬碟」裡也會倒數。"""
        if self._where == "add":
            mount, text = self._take(*self._wait())
            if mount:
                self.arrived(mount)
                raise nav.Redraw
            return text or ""           # 跳過倒數不是「返回」，留在原頁
        self._drain()
        if not self.interactive:
            return self.read()
        self.out("\n  請選擇： ")
        # 要倒數的先排著，回首頁才開始
        idle = plugwatch.Countdown(self.countdown.seconds)
        _kind, value = plugwatch.wait_line(
            self.events, self.reader, countdown=idle, sleep=self.sleep,
            on_event=lambda kind, mount: self._queue_for_home(kind, mount))
        return value

    def _queue_for_home(self, kind, mount) -> bool:
        queue = self.countdown._queue
        if self._on_event(kind, mount):
            if mount not in queue:
                queue.append(mount)
        elif kind == "unplugged" and mount in queue:
            queue.remove(mount)
        return False

    # ------------------------------------------------------------ 辨識之後
    def _try(self, name: str, fn, *args):
        """執行一個動作。出錯要說，不可以讓整個程式關掉，也不可以當作成功。"""
        try:
            return fn(*args)
        except nav.Quit:
            raise
        except Exception as e:
            ui.error(f"{name}沒有成功：{type(e).__name__}: {e}")
            ui.pause()
            return None

    def _still(self, vol: Volume) -> Volume | None:
        self.refresh()
        now = self.find(vol.mount)
        if now is None or now.read_status != "ok" or not self.act.same_volume(now, vol):
            ui.warn("插著的硬碟剛才變了（拔掉了，或換了一顆），這次沒有執行。")
            return None
        return now

    def _write(self, name: str, fn, vol: Volume, *before):
        """會寫入的動作：先確認插著的還是這一顆，再把最新讀到的那份交給它。"""
        def go():
            now = self._still(vol)
            return None if now is None else fn(*before, now)
        return self._try(name, go)

    def arrived(self, mount) -> None:
        """辨識這一顆，進到對的頁。離開時回到呼叫的地方。"""
        before, self._where = self._where, "page"
        try:
            self._try("辨識", self._arrived, mount)
        finally:
            self._where = before

    def _arrived(self, mount) -> None:
        print(f"\n  正在辨識 {_letter(mount)}…")
        self.refresh()
        vol = self.find(mount)
        if vol is None:
            ui.warn(f"{_letter(mount)} 已經不在了。")
            return
        self.identified.add(_key(mount))
        if vol.read_status == "ok":
            self.act.identified(vol)
        while True:
            got = arrive.classify(vol, self.online)
            if got.kind in ("locked", "unreadable"):
                for fact in got.facts:
                    ui.info(fact)
                return
            if got.kind == "uncertain":
                answer = self._which(got)
                if answer is None:
                    return
                if answer == "same":
                    vol = self.find(mount) or vol
                    continue
                self._new_page(vol)
            elif got.kind == "new":
                self._new_page(vol)
            else:
                self._known_page(vol, got.disk_id)
            return

    def _facts(self, vol: Volume) -> list[str]:
        got = arrive.classify(vol, self.online)
        lines = list(got.facts) if got.kind != "new" else ["還沒建檔"]
        if got.same_disk:
            lines.append("同一顆硬碟：" + "、".join(_letter(v.mount) for v in got.same_disk))
        return lines

    def _which(self, got) -> str | None:
        """無法確定：逐項對照，只列事實，由使用者決定。選之前什麼都不寫。"""
        vol, ids = got.volume, got.candidates
        rows = [disks.get_disk(i) for i in ids]
        d = rows[0] if len(rows) == 1 else None
        if len(rows) > 1:
            n = nav.pick(f"{_letter(vol.mount)} 跟下面幾顆都有點像，先選一顆來比",
                         [r["nickname"] for r in rows], read=self.page_read)
            if n is None:
                return None
            d = rows[n - 1]
        if d is None:
            return "new"
        ui.section(f"{_letter(vol.mount)} 跟「{d['nickname']}」的對照")
        for fact in got.facts:
            ui.info(fact)
        ui.table(["項目", "建檔的", "現在讀到的", "結果"],
                 [list(r) for r in arrive.compare(vol, d["disk_id"],
                                                  arrive.top_folders(vol.mount))])
        picked: list[str] = []

        def same():
            if self._write("更新建檔資料", self.act.confirm_same, vol, d):
                picked.append("same")
            return nav.BACK

        def new():
            picked.append("new")
            return nav.BACK

        nav.run("這是哪一種？", [nav.Item(f"是同一顆（{d['nickname']}）", same),
                            nav.Item("不是，這是新的硬碟", new)], read=self.page_read)
        return picked[0] if picked else None

    def _new_page(self, vol: Volume) -> None:
        def add_and_scan():
            d = self._write("建檔", self.act.register, vol)
            if d is None:
                return None             # 取消取名或沒成功：留在這一頁
            self._scan("掃描", self.act.scan, vol, d)
            return nav.BACK

        def only_add():
            self._write("建檔", self.act.register_only, vol)
            return self._left_new(vol)

        def reattach():
            self._write("接回原有建檔", self.act.reattach, vol)
            return self._left_new(vol)

        def more():
            nav.run("其他", [nav.Item("僅建檔，稍後掃描", only_add),
                           nav.Item("接回原有建檔", reattach)], read=self.page_read)
            return self._left_new(vol)

        nav.run(f"{_letter(vol.mount)} 新的硬碟  {vol.label or ''}",
                [nav.Item("新增並掃描", add_and_scan),
                 nav.Item("健檢", lambda: self._try("健檢", self.act.health, vol, None),
                          "選配，看硬碟目前的狀況"),
                 nav.Item("其他", more, "僅建檔、接回原有建檔")],
                status=lambda: self._facts(vol),
                read=self.page_read)

    def _left_new(self, vol: Volume):
        """已經建檔了就離開「新的硬碟」這一頁，不然會讓人再建一次。"""
        return nav.BACK if disks.judge_volume(vol)["status"] == "known" else None

    def _known_page(self, vol: Volume, disk_id: int) -> None:
        def row():
            return disks.get_disk(disk_id)

        def unfinished():
            return arrive.classify(vol, self.online).kind == "unfinished"

        def data():
            self._try("硬碟資料", self.act.disk_data, row())

        def scan():
            self._scan("掃描", self.act.scan, vol, row())
            return nav.BACK

        def again():
            self._scan("重新掃描", self.act.rescan_full, vol, row())

        def more():
            first = (nav.Item("重新掃描", again, "舊清單會封存，不會刪") if unfinished() else
                     nav.Item("彙整匯出", lambda: self._try("匯出", self.act.export, row())))
            nav.run("其他", [first, nav.Item("硬碟資料", data)], read=self.page_read)

        def items():
            check = nav.Item("健檢", lambda: self._try("健檢", self.act.health, vol, row()),
                             "選配，看硬碟目前的狀況")
            if not row()["active"]:
                return [nav.Item("硬碟資料", data, "在這裡重新啟用"), check]
            return [nav.Item("繼續掃描" if unfinished() else "更新掃描", scan), check,
                    nav.Item("其他", more)]

        nav.run(f"{_letter(vol.mount)} {row()['nickname']}", items,
                status=lambda: self._facts(vol), read=self.page_read)

    # ------------------------------------------------------------ 掃完之後
    def _scan(self, name: str, fn, vol: Volume, d) -> None:
        res = self._write(name, fn, vol, d)
        if isinstance(res, dict):
            self.after_scan(d["disk_id"], vol, res)

    def after_scan(self, disk_id: int, vol: Volume, res: dict) -> None:
        states = [res[k].get("status") for k in ("walk", "probe") if res.get(k)]
        # 碟出事（拔掉、換碟、認不出）之後不碰掛載點，連能不能退出都不查
        gone = any(s in scanner.DISK_FAULT_STATES for s in states)
        can_eject = not gone and self.act.can_eject(vol)

        def row():
            return disks.get_disk(disk_id)

        def status():
            if gone:
                return [f"「{row()['nickname']}」已離線，掃描已暫停，進度已保存"]
            if arrive.classify(vol, self.online).kind == "unfinished":
                return ["還沒掃完，進度已保存，下次接上會接著掃"]
            return (["掃描完成"] + [f for f in self._facts(vol) if "讀不到" in f]
                    + ([] if can_eject else ["要拔除時，請用右下角的「安全移除硬體」"]))

        def eject():
            return nav.BACK if self._write("安全退出", self.act.eject, vol) else None

        items = [nav.Item("安全退出，接下一顆", eject)] if can_eject else []
        items += [nav.Item("彙整匯出", lambda: self._try("匯出", self.act.export, row())),
                  nav.Item("查看這顆硬碟", lambda: self._try("硬碟資料", self.act.disk_data, row()))]
        nav.run(row()["nickname"], items, status=status, read=self.page_read)


def _write(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def _is_console() -> bool:
    return os.name == "nt" and sys.stdin.isatty() and sys.stdout.isatty()
