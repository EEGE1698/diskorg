"""以不讀取磁碟內容的方式監看磁碟機代號與終端機輸入。"""
from __future__ import annotations

import ctypes
import math
import os
import time
import unicodedata
from collections import deque
from typing import Callable


def _logical_drive_mask(kernel32) -> int:
    function = kernel32.GetLogicalDrives
    function.argtypes = []
    function.restype = ctypes.c_uint32
    return int(function())


def drive_letters() -> frozenset[str]:
    if os.name != "nt":
        return frozenset()
    mask = _logical_drive_mask(ctypes.WinDLL("kernel32", use_last_error=True))
    return frozenset(f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i))


class Watcher:
    def __init__(self, read: Callable[[], frozenset[str]] = drive_letters):
        self.read = read
        self._previous: frozenset[str] | None = None

    def poll(self) -> list[tuple[str, str]]:
        try:
            current = frozenset(self.read())
        except Exception:
            return []
        if self._previous is None:
            self._previous = current
            return []
        removed = sorted(self._previous - current)
        added = sorted(current - self._previous)
        self._previous = current
        return [("unplugged", mount) for mount in removed] + [
            ("plugged", mount) for mount in added
        ]


class Countdown:
    def __init__(self, seconds: float = 10, clock: Callable[[], float] = time.monotonic):
        self.seconds = seconds
        self.clock = clock
        self._deadline: float | None = None
        self.mount: str | None = None
        self._queue: deque[str] = deque()

    @property
    def active(self) -> bool:
        return self._deadline is not None

    def start(self, mount: str) -> None:
        self.mount = mount
        self._deadline = self.clock() + self.seconds

    def remaining(self) -> int:
        if not self.active:
            return 0
        return max(0, math.ceil(self._deadline - self.clock()))

    def cancel(self) -> None:
        self._deadline = None
        self.mount = None

    def expired(self) -> bool:
        return self.active and self.clock() >= self._deadline


class LineReader:
    def __init__(self, getwch: Callable[[], str], kbhit: Callable[[], bool], echo=None):
        self.getwch = getwch
        self.kbhit = kbhit
        self.echo = echo
        self._text = ""

    @property
    def text(self) -> str:
        return self._text

    def feed(self) -> str | None:
        while self.kbhit():
            key = self.getwch()
            if key in ("\x00", "\xe0"):
                self.getwch()
                continue
            if key == "\x03":
                raise KeyboardInterrupt
            if key in ("\r", "\n"):
                result = self._text
                self._text = ""
                if self.echo:
                    self.echo("\n")
                return result
            if key in ("\b", "\x7f"):
                if self._text:
                    width = 2 if unicodedata.east_asian_width(self._text[-1]) in ("W", "F") else 1
                    self._text = self._text[:-1]
                    if self.echo:
                        self.echo("\b \b" * width)
                continue
            if len(key) == 1 and key.isprintable():
                self._text += key
                if self.echo:
                    self.echo(key)
        return None


def wait_line(watcher: Watcher, reader: LineReader, *, countdown: Countdown | None = None,
              on_event=None, on_tick=None, sleep: Callable[[float], None] = time.sleep,
              interval: float = 0.2) -> tuple[str, object]:
    countdown = countdown or Countdown()
    paused_at: float | None = None
    last_tick: float | None = None
    if not countdown.active and countdown._queue:
        countdown.start(countdown._queue.popleft())
    while True:
        line = reader.feed()
        if line is not None:
            if paused_at is not None and countdown.active:
                countdown._deadline += countdown.clock() - paused_at
            return "line", line

        events = watcher.poll()
        for kind, mount in events:
            if on_event and on_event(kind, mount) is True:
                if kind != "unplugged":
                    if countdown.active:
                        if mount not in countdown._queue and mount != countdown.mount:
                            countdown._queue.append(mount)
                    else:
                        countdown.start(mount)
            if kind == "unplugged":
                if countdown.active and countdown.mount == mount:
                    countdown.cancel()
                    if countdown._queue:
                        countdown.start(countdown._queue.popleft())
                else:
                    countdown._queue = deque(m for m in countdown._queue if m != mount)

        now = countdown.clock()
        if countdown.active and reader.text:
            if paused_at is None:
                paused_at = now
        elif paused_at is not None:
            if countdown.active:
                countdown._deadline += now - paused_at
            paused_at = None

        if countdown.active:
            remaining = countdown.remaining()
            if on_tick and (last_tick is None or now - last_tick >= 1):
                on_tick(remaining, countdown.mount)
                last_tick = now
            if paused_at is None and countdown.expired():
                mount = countdown.mount
                # 下一顆等這顆處理完、下次進來再開始數，不然它的時間會在背後跑掉
                countdown.cancel()
                return "expired", mount
        else:
            paused_at = None
            last_tick = None
        sleep(interval)
