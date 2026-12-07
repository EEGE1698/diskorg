"""常駐 ExifTool 行程（-stay_open）。

為什麼要這樣做：每張照片都開一次 exiftool.exe，在 Windows 上大概 0.2～0.5 秒，
五萬張就是好幾個小時。常駐模式一張約 5～15ms，差兩個數量級。
規格要求「一顆碟只插一次」，這個差別是成敗關鍵。

任何一步出問題就把行程收掉並標記失效，呼叫端自動退回 Pillow / 一次性呼叫。
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading

from .. import tools
from ..config import long_path


# 一次性呼叫連續成功這麼多次，就試著把常駐行程重開起來
_REVIVE_AFTER = 20
# 但重開失敗這麼多次之後就放棄，不要一直白費工
_MAX_DEATHS = 5


class ExifSession:
    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout
        self.proc: subprocess.Popen | None = None
        self._q: queue.Queue[str] | None = None
        self._thread: threading.Thread | None = None
        self._seq = 0
        self.dead = False
        self.fallback_count = 0
        self.deaths = 0            # 常駐行程掛過幾次
        self._since_death = 0      # 上次掛掉之後，一次性呼叫成功了幾次

    # ------------------------------------------------------------ 生命週期
    def start(self) -> bool:
        if self.proc is not None:
            return True
        if self.dead:
            return False
        exe = tools.find("exiftool")
        if not exe:
            self.dead = True
            return False
        try:
            self.proc = subprocess.Popen(
                [exe, "-stay_open", "True", "-@", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=tools.NO_WINDOW,
            )
        except Exception:
            self.proc = None
            self.dead = True
            return False

        self._q = queue.Queue()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()
        return True

    def _reader(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for raw in self.proc.stdout:
                self._q.put(raw.decode("utf-8", "replace"))
        except Exception:
            pass
        finally:
            try:
                self._q.put("\x00EOF\x00")
            except Exception:
                pass

    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.write(b"-stay_open\nFalse\n")
                p.stdin.flush()
            p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def note_oneshot_ok(self) -> None:
        """一次性呼叫成功了一次。累積夠多次就把常駐行程救回來。

        為什麼要救：一張照片常駐約 10ms、一次性 0.2～0.5 秒，差 20～50 倍。
        五萬張照片的碟，掛掉之後不重開就是從 8 分鐘變成好幾個小時，
        而規格要求「一顆碟只插一次」。掛掉的原因多半是一時的
        （某張壞檔讓 exiftool 自己結束、記憶體一時吃緊），不是永久的。

        重開的條件是「一次性呼叫連續成功 N 次」——代表 exiftool 執行檔
        本身沒問題，只是剛才那次不順。真的壞掉時一次性也會失敗，
        計數歸零，就不會無限重開。
        """
        if not self.dead:
            return
        self._since_death += 1
        if self._since_death >= _REVIVE_AFTER and self.deaths < _MAX_DEATHS:
            self.dead = False
            self._since_death = 0

    def note_oneshot_fail(self) -> None:
        self._since_death = 0

    def _die(self) -> None:
        """常駐行程掛了。標記起來，之後改走一次性呼叫（慢，但有資料）。"""
        self.dead = True
        self.deaths += 1
        self._since_death = 0
        p = self.proc
        self.proc = None
        if p is None:
            return
        for stream in (p.stdin, p.stdout):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        try:
            p.kill()
        except Exception:
            pass
        try:
            p.wait(timeout=5)      # 不 wait 會在 POSIX 留殭屍、Windows 留 handle
        except Exception:
            pass

    # ------------------------------------------------------------ 查詢
    def get(self, path: str, tags: list[str] | None = None) -> dict | None:
        """回傳單一檔案的 metadata dict；失敗回 None。"""
        # ★ 常駐模式的參數是**一行一個**餵進 exiftool 的。
        #   檔名裡如果有換行（Linux／NAS 寫過的碟上是合法的），
        #   換行後面那段會被當成另一個參數——例如 `-overwrite_original`
        #   或 `-delete_original!`，那就是對使用者的碟**寫入／刪除**。
        #   有控制字元的路徑一律不走常駐模式（呼叫端會改走一次性呼叫，
        #   那條是每個參數分開傳，不會被切開）。
        if any(ch in path for ch in "\r\n\x00"):
            return None
        if not self.start():
            return None
        assert self.proc is not None and self.proc.stdin is not None

        self._seq += 1
        token = f"ready{self._seq}"
        args = ["-j", "-n", "-charset", "filename=utf8", "-fast2", "-m", "-q"]
        if tags:
            args += [f"-{t}" for t in tags]
        # 中文檔名很容易超過 260 字元，沒加前綴 exiftool 會直接找不到檔
        args += [long_path(path), f"-execute{self._seq}"]

        try:
            self.proc.stdin.write(("\n".join(args) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except Exception:
            self._die()
            return None

        chunks: list[str] = []
        sentinel = "{" + token + "}"
        while True:
            try:
                line = self._q.get(timeout=self.timeout)
            except queue.Empty:
                self._die()
                return None
            if line == "\x00EOF\x00":
                self._die()
                return None
            if line.strip() == sentinel:
                break
            chunks.append(line)

        text = "".join(chunks).strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except Exception:
            return None
        if isinstance(data, list):
            return data[0] if data else None
        return data if isinstance(data, dict) else None


_session: ExifSession | None = None


def session() -> ExifSession:
    global _session
    if _session is None:
        _session = ExifSession()
    return _session


def shutdown() -> None:
    global _session
    if _session is not None:
        _session.close()
        _session = None


def oneshot(path: str, tags: list[str] | None = None) -> dict | None:
    """不用常駐行程的備援路徑。"""
    exe = tools.find("exiftool")
    if not exe:
        return None
    argv = [exe, "-j", "-n", "-charset", "filename=utf8", "-fast2", "-m", "-q"]
    if tags:
        argv += [f"-{t}" for t in tags]
    argv.append(long_path(path))
    code, out, _err = tools.run(argv, timeout=40)
    if code != 0 or not out:
        return None
    try:
        data = json.loads(out)
        return data[0] if isinstance(data, list) and data else None
    except Exception:
        return None
