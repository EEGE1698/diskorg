"""plugwatch 的隔離測試；只用假的時鐘、輸入與磁碟機清單。"""
from __future__ import annotations

import ctypes
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

_bootstrap.isolate("plugwatch")
from diskorg import plugwatch  # noqa: E402

ck = _bootstrap.Checker("smoke27_plugwatch")


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Keys:
    def __init__(self, items=()):
        self.items = list(items)

    def hit(self):
        return bool(self.items)

    def get(self):
        return self.items.pop(0)


ck.section("磁碟機辨識")
samples = [frozenset({"C:\\", "E:\\"}), OSError("read failed"),
           frozenset({"C:\\", "F:\\"})]


def read_sample():
    value = samples.pop(0)
    if isinstance(value, Exception):
        raise value
    return value


w = plugwatch.Watcher(read_sample)
ck("第一次只記基準", w.poll() == [])
ck("讀取失敗回空", w.poll() == [])
ck("失敗後基準不變且排序正確", w.poll() == [("unplugged", "E:\\"), ("plugged", "F:\\")])

mask_api = type("Api", (), {})()
calls = []


def get_mask():
    calls.append(True)
    return (1 << 2) | (1 << 4)


get_mask.argtypes = None
get_mask.restype = None
mask_api.GetLogicalDrives = get_mask
ck("GetLogicalDrives 設定 ctypes 參數", plugwatch._logical_drive_mask(mask_api) == 20
   and get_mask.argtypes == [] and get_mask.restype is ctypes.c_uint32)
with patch.object(plugwatch.os, "name", "posix"):
    non_windows = plugwatch.drive_letters()
ck("非 Windows 回傳空集合", non_windows == frozenset())
if os.name == "nt":
    ck("實際呼叫含 C 磁碟機", "C:\\" in plugwatch.drive_letters())

ck.section("倒數與輸入")
clock = FakeClock()
timer = plugwatch.Countdown(2.5, clock)
timer.start("E:\\")
ck("倒數狀態與無條件進位", timer.active and timer.mount == "E:\\" and timer.remaining() == 3)
clock.now = 2.5
ck("倒數到期", timer.expired() and timer.remaining() == 0)
timer.cancel()
ck("取消倒數", not timer.active and timer.mount is None)

keys = Keys(["甲", "乙", "\b", "\x00", "\x00", "x"])
echoed = []
reader = plugwatch.LineReader(keys.get, keys.hit, echoed.append)
ck("功能鍵丟棄並支援全形退格", reader.feed() is None and reader.text == "甲x"
   and "\b \b\b \b" in echoed)
keys.items.extend(["\r"])
ck("Enter 回傳行並可回傳空行", reader.feed() == "甲x" and reader.feed() is None)
keys.items.append("\n")
ck("空行可回傳", reader.feed() == "")
keys.items.append("\x03")
try:
    reader.feed()
    interrupted = False
except KeyboardInterrupt:
    interrupted = True
ck("Ctrl+C 丟 KeyboardInterrupt", interrupted)

ck.section("主迴圈與佇列")
clock = FakeClock()
states = [frozenset({"C:\\"}), frozenset({"C:\\", "E:\\", "F:\\"})]


def state_read():
    return states.pop(0) if states else frozenset({"C:\\", "E:\\", "F:\\"})


watcher = plugwatch.Watcher(state_read)
watcher.poll()
timer = plugwatch.Countdown(1, clock)
events, ticks = [], []


def fake_sleep(delay):
    clock.now += delay


result = plugwatch.wait_line(
    watcher, plugwatch.LineReader(lambda: "", lambda: False), countdown=timer,
    on_event=lambda kind, mount: events.append((kind, mount)) or kind == "plugged",
    on_tick=lambda remaining, mount: ticks.append((remaining, mount)),
    sleep=fake_sleep, interval=0.5)
ck("同一圈兩顆依字母排隊，第一顆到期", result == ("expired", "E:\\")
   and events == [("plugged", "E:\\"), ("plugged", "F:\\")])
ck("on_tick 每秒最多一次", len(ticks) == 2 and all(mount == "E:\\" for _, mount in ticks))
ck("佇列跨 wait_line 保留，但還沒開始數", not timer.active and list(timer._queue) == ["F:\\"])

clock = FakeClock()
levels = [frozenset({"C:\\"}), frozenset({"C:\\", "E:\\", "F:\\"}),
          frozenset({"C:\\", "F:\\"})]
watcher = plugwatch.Watcher(lambda: levels.pop(0) if levels else frozenset({"C:\\", "F:\\"}))
watcher.poll()
timer = plugwatch.Countdown(5, clock)
res = plugwatch.wait_line(watcher, plugwatch.LineReader(lambda: "", lambda: False),
                          countdown=timer,
                          on_event=lambda kind, mount: kind == "plugged",
                          sleep=lambda delay: setattr(clock, "now", clock.now + delay),
                          interval=0.5)
ck("拔除倒數目標會取消並切到佇列", res == ("expired", "F:\\"))

clock = FakeClock()
levels = [frozenset({"C:\\"}), frozenset({"C:\\", "E:\\", "F:\\"}),
          frozenset({"C:\\", "E:\\"})]
watcher = plugwatch.Watcher(lambda: levels.pop(0) if levels else frozenset({"C:\\", "E:\\"}))
watcher.poll()
timer = plugwatch.Countdown(1, clock)
res = plugwatch.wait_line(watcher, plugwatch.LineReader(lambda: "", lambda: False),
                          countdown=timer,
                          on_event=lambda kind, mount: kind == "plugged",
                          sleep=lambda delay: setattr(clock, "now", clock.now + delay),
                          interval=0.5)
ck("拔除佇列中的磁碟會移除它", res == ("expired", "E:\\") and not timer._queue)

clock = FakeClock()
watcher = plugwatch.Watcher(lambda: frozenset({"C:\\"}))
watcher.poll()
timer = plugwatch.Countdown(1, clock)
timer.start("E:\\")
typed = Keys(["字"])
reader = plugwatch.LineReader(typed.get, typed.hit)
steps = [0]


def type_then_enter(delay):
    clock.now += delay
    steps[0] += 1
    if steps[0] == 2:
        typed.items.append("\r")


paused_result = plugwatch.wait_line(watcher, reader, countdown=timer,
                                    sleep=type_then_enter, interval=1)
ck("輸入文字時暫停倒數並送出", paused_result == ("line", "字")
   and timer.remaining() == 1 and timer.active)
_now = [0.0]
_cd = plugwatch.Countdown(10, clock=lambda: _now[0])
_drives = [frozenset({"C:\\"}), frozenset({"C:\\", "E:\\", "F:\\"})]
_w = plugwatch.Watcher(lambda: _drives.pop(0) if len(_drives) > 1 else _drives[0])
_w.poll()
_r = plugwatch.LineReader(lambda: "", lambda: False)
def _sleep(_s): _now[0] += 1
_first = plugwatch.wait_line(_w, _r, countdown=_cd, on_event=lambda k, m: True, sleep=_sleep)
_now[0] += 500                      # 第一顆處理了很久
_begin = _now[0]
_second = plugwatch.wait_line(_w, _r, countdown=_cd, on_event=lambda k, m: True, sleep=_sleep)
ck("第二顆等第一顆處理完才開始數，不會一回來就過期",
   (_first, _second) == (("expired", "E:\\"), ("expired", "F:\\")) and _now[0] - _begin >= 10,
   str((_first, _second, _now[0] - _begin)))
ck.finish()
