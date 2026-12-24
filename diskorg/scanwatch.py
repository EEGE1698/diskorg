"""掃描期間讀取停止鍵與磁碟機代號變化。"""
from __future__ import annotations

import os
import sys
import time
import unicodedata


class ScanWatch:
    def __init__(self, getwch, kbhit, watcher, clock, ask, out):
        self.getwch = getwch
        self.kbhit = kbhit
        self.watcher = watcher
        self.clock = clock
        self.ask = ask
        self.out = out
        self.arrived: list[str] = []
        self._last_tick: float | None = None
        self._last_poll: float | None = None
        self._disabled = False

    def tick(self) -> None:
        if self._disabled:
            return
        try:
            now = self.clock()
            if self._last_tick is not None and now - self._last_tick < 0.25:
                return
            self._last_tick = now
            stop = False
            while self.kbhit():
                key = self.getwch()
                if key in ("\x00", "\xe0"):
                    if self.kbhit():
                        self.getwch()
                    continue
                normalized = unicodedata.normalize("NFKC", key).casefold()
                if normalized in ("q", "ㄆ"):
                    stop = True
            if stop and self._confirmed_stop():
                raise KeyboardInterrupt

            now = self.clock()
            if self._last_poll is None or now - self._last_poll >= 1.0:
                self._last_poll = now
                for kind, mount in self.watcher.poll():
                    letter = str(mount)[:1].upper()
                    if kind == "plugged":
                        self.arrived.append(letter)
                        self.out(f"{letter}: 已接上,回首頁後處理")
                    elif kind == "unplugged" and _same_mount(mount, self._mount):
                        self.out("硬碟已離線,掃描會暫停,已完成的部分會保存")
        except KeyboardInterrupt:
            raise
        except Exception as e:
            self._disabled = True
            try:
                self.out(f"掃描提示已停用：{type(e).__name__}: {e}")
            except KeyboardInterrupt:
                raise
            except Exception:
                pass

    def _confirmed_stop(self) -> bool:
        answer = self.ask("要停止掃描嗎?進度會保存。1 停止　0 繼續")
        return unicodedata.normalize("NFKC", str(answer)).strip() == "1"

    @property
    def _mount(self):
        return getattr(self, "mount", None)


def _same_mount(left, right) -> bool:
    return bool(right) and str(left).rstrip("\\/").casefold() == str(right).rstrip("\\/").casefold()


def for_console(mount) -> ScanWatch | None:
    if os.name != "nt" or not getattr(sys.stdin, "isatty", lambda: False)():
        return None
    try:
        import ctypes
        handle = ctypes.windll.kernel32.GetStdHandle(-10)
        mode = ctypes.c_uint()
        if not ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return None
        import msvcrt
        from .plugwatch import Watcher
        watch = ScanWatch(
            msvcrt.getwch, msvcrt.kbhit, Watcher(), time.monotonic,
            input, print)
        watch.mount = mount
        return watch
    except Exception:
        return None
