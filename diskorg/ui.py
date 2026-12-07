"""選單式終端介面。

原則：使用者永遠只需要「輸入數字」或「Y/N」，不需要記任何指令。
需要打字的地方（例如硬碟暱稱）都會標示清楚，且可以直接按 Enter 用預設值。
"""
from __future__ import annotations

import os
import shutil
import sys
import time
import unicodedata

# Windows 終端機的 ANSI 支援
if os.name == "nt":
    try:
        import ctypes

        k = ctypes.windll.kernel32
        k.SetConsoleMode(k.GetStdHandle(-11), 7)
    except Exception:
        pass


def set_title(text: str) -> None:
    """視窗標題列（Windows）。以前標題是 C:\\Windows\\System32\\cmd.exe，
    看不出這個黑色視窗就是程式本身。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(str(text))
    except Exception:
        pass


def _w() -> int:
    try:
        return max(40, min(shutil.get_terminal_size().columns, 120))
    except Exception:
        return 80


def clear() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def hr(ch: str = "─") -> None:
    print(ch * _w())


def title(text: str, sub: str = "") -> None:
    print()
    hr("═")
    print(f"  {text}")
    if sub:
        print(f"  {sub}")
    hr("═")


def section(text: str) -> None:
    print()
    print(f"── {text} " + "─" * max(0, _w() - dwidth(text) - 5))


def info(text: str) -> None:
    print(f"    {text}")


def ok(text: str) -> None:
    print(f"  [OK] {text}")


def warn(text: str) -> None:
    print(f"  [注意] {text}")


def error(text: str) -> None:
    print(f"  [錯誤] {text}")


def pause(text: str = "按 Enter 繼續…") -> None:
    try:
        input(f"\n  {text}")
    except (EOFError, KeyboardInterrupt):
        print()


# ---------------------------------------------------------------- 輸入
def ask_menu(header: str, options: list[tuple[str, str]], back_label: str = "返回") -> str:
    """數字選單。options 是 [(代號, 顯示文字), ...]，回傳代號。

    代號 "0" 保留給返回／離開，由 back_label 決定顯示文字。
    """
    while True:
        section(header)
        for i, (_key, label) in enumerate(options, start=1):
            print(f"    {i}) {label}")
        print(f"    0) {back_label}")
        raw = _input_line("\n  請選擇編號： ")
        if raw is None:
            return "0"
        raw = raw.strip()
        if raw == "0":
            return "0"
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        error("沒有這個編號，請重新選。")


def ask_pick(header: str, items: list[str], allow_back: bool = True,
             back_label: str = "返回") -> int:
    """從一串項目挑一個，回傳索引（0 起算）；選返回回傳 -1。"""
    if not items:
        warn("沒有可選的項目。")
        return -1
    while True:
        section(header)
        for i, label in enumerate(items, start=1):
            print(f"    {i:>2}) {label}")
        if allow_back:
            print(f"     0) {back_label}")
        raw = _input_line("\n  請選擇編號： ")
        if raw is None:
            return -1
        raw = raw.strip()
        if raw == "0" and allow_back:
            return -1
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return int(raw) - 1
        error("沒有這個編號，請重新選。")


def ask_multi(header: str, items: list[str], back_label: str = "返回") -> list[int]:
    """多選。可輸入 1,3,5 或 1-4 或 all。回傳索引列表；空列表 = 取消。"""
    if not items:
        warn("沒有可選的項目。")
        return []
    while True:
        section(header)
        for i, label in enumerate(items, start=1):
            print(f"    {i:>2}) {label}")
        print(f"     0) {back_label}")
        info("（可輸入 1,3,5 或 1-4 或 all 全選）")
        raw = _input_line("\n  請選擇： ")
        if raw is None:
            return []
        raw = raw.strip().lower()
        if raw in ("0", ""):
            return []
        if raw == "all":
            return list(range(len(items)))
        picked: set[int] = set()
        bad = False
        for part in raw.replace("，", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, _, b = part.partition("-")
                if a.strip().isdigit() and b.strip().isdigit():
                    for n in range(int(a), int(b) + 1):
                        if 1 <= n <= len(items):
                            picked.add(n - 1)
                        else:
                            bad = True
                else:
                    bad = True
            elif part.isdigit() and 1 <= int(part) <= len(items):
                picked.add(int(part) - 1)
            else:
                bad = True
        if bad or not picked:
            error("輸入看不懂，請重新選。")
            continue
        return sorted(picked)


def ask_yes_no(question: str, default: bool | None = True,
               cancel: bool = False) -> bool:
    """Y/N。Enter = default；**Ctrl+C = cancel（預設是「否」）**。

    ★ 以前 Ctrl+C 回傳的是 default。「開始？[Y/n]」「還是要繼續掃描嗎？[Y/n]」
      的 default 是 Y——使用者按 Ctrl+C 想停下來，結果是**開始讀一顆危險的碟**。
      Ctrl+C 的意思永遠是「我不要」，所以它有自己的值，跟 Enter 分開。
      少數問句「否」反而是比較危險的那邊（例如「要把它們改回未判定嗎？」），
      那些呼叫端要自己傳 cancel=True；設定開關類的傳 cancel=目前的值（＝不改）。
    """
    hint = "[Y/n]" if default is True else ("[y/N]" if default is False else "[y/n]")
    while True:
        raw = _input_line(f"\n  {question} {hint} ")
        if raw is None:
            return bool(cancel)
        raw = raw.strip().lower()
        if not raw and default is not None:
            return default
        if raw in ("y", "yes", "是", "1"):
            return True
        if raw in ("n", "no", "否", "0"):
            return False
        error("請回答 Y 或 N。")


def ask_text(prompt: str, default: str = "", allow_empty: bool = False) -> str:
    hint = f"（直接 Enter = {default}）" if default else ""
    while True:
        raw = _input_line(f"\n  {prompt}{hint}： ")
        if raw is None:
            return default
        raw = raw.strip()
        if not raw:
            if default or allow_empty:
                return default
            error("不能空白。")
            continue
        return raw


def ask_int(prompt: str, default: int | None = None,
            lo: int | None = None, hi: int | None = None) -> int | None:
    hint = f"（直接 Enter = {default}）" if default is not None else ""
    while True:
        raw = _input_line(f"\n  {prompt}{hint}： ")
        if raw is None:
            return default
        raw = raw.strip()
        if not raw:
            return default
        try:
            v = int(raw)
        except ValueError:
            error("請輸入數字。")
            continue
        if lo is not None and v < lo:
            error(f"不能小於 {lo}。")
            continue
        if hi is not None and v > hi:
            error(f"不能大於 {hi}。")
            continue
        return v


def _input_line(prompt: str) -> str | None:
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return None


# ---------------------------------------------------------------- 表格
def dwidth(s: str) -> int:
    """終端機顯示寬度。中文是兩格，用 len() 對齊會歪掉。"""
    w = 0
    for ch in str(s):
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def pad(s: str, width: int, align: str = "<") -> str:
    s = str(s)
    fill = max(0, width - dwidth(s))
    if align == ">":
        return " " * fill + s
    return s + " " * fill


def table(headers: list[str], rows: list[list[str]], indent: int = 2) -> None:
    if not rows:
        info("（無資料）")
        return
    cols = len(headers)
    widths = [dwidth(h) for h in headers]
    for r in rows:
        for i in range(cols):
            widths[i] = max(widths[i], dwidth(r[i]) if i < len(r) else 0)
    lead = " " * indent
    print(lead + "  ".join(pad(h, widths[i]) for i, h in enumerate(headers)))
    print(lead + "  ".join("-" * widths[i] for i in range(cols)))
    for r in rows:
        cells = [str(r[i]) if i < len(r) else "" for i in range(cols)]
        print(lead + "  ".join(pad(cells[i], widths[i]) for i in range(cols)))


# ---------------------------------------------------------------- 進度
class Progress:
    """單行進度顯示，不用外部套件，Ctrl+C 也不會弄亂畫面。"""

    def __init__(self, total: int | None = None, label: str = "處理中"):
        self.total = total
        self.label = label
        self.n = 0
        self.bytes = 0
        self.t0 = time.time()
        self._last = 0.0
        self._maxlen = 0

    def step(self, n: int = 1, nbytes: int = 0, note: str = "") -> None:
        self.n += n
        self.bytes += nbytes
        now = time.time()
        if now - self._last < 0.15:
            return
        self._last = now
        self.render(note)

    def render(self, note: str = "") -> None:
        el = max(0.001, time.time() - self.t0)
        rate = self.n / el
        parts = [f"  {self.label}"]
        if self.total:
            pct = 100.0 * self.n / max(1, self.total)
            parts.append(f"{self.n:,}/{self.total:,} ({pct:5.1f}%)")
            if rate > 0:
                eta = (self.total - self.n) / rate
                parts.append(f"剩約 {fmt_duration(eta)}")
        else:
            parts.append(f"{self.n:,} 筆")
        if self.bytes:
            parts.append(fmt_size(self.bytes))
        parts.append(f"{rate:.0f}/s")
        if note:
            parts.append(note[:40])
        line = "  ".join(parts)
        # 用 dwidth 不用 len()：檔名裡的中文一個字佔兩格，
        # 拿 len() 算補空白會補不夠，上一行比較長時尾巴會殘留在畫面上。
        w = dwidth(line)
        self._maxlen = max(self._maxlen, w)
        sys.stdout.write("\r" + line + " " * max(0, self._maxlen - w))
        sys.stdout.flush()

    def done(self, note: str = "") -> None:
        self.render(note)
        sys.stdout.write("\n")
        sys.stdout.flush()


# ---------------------------------------------------------------- 格式化
def fmt_size(n: int | float | None) -> str:
    if n is None:
        return "-"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024.0:
            return f"{n:,.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024.0
    return f"{n:,.1f}EB"


def fmt_duration(sec: float | None) -> str:
    if sec is None:
        return "-"
    sec = int(sec)
    if sec < 60:
        return f"{sec}秒"
    if sec < 3600:
        return f"{sec // 60}分{sec % 60}秒"
    if sec < 86400:
        return f"{sec // 3600}時{(sec % 3600) // 60}分"
    return f"{sec // 86400}天{(sec % 86400) // 3600}時"


def fmt_pct(a: float, b: float) -> str:
    if not b:
        return "-"
    return f"{100.0 * a / b:.1f}%"
