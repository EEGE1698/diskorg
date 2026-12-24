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


class Quit(Exception):
    """使用者按 Q：離開整個程式。由 app.main() 接住。"""


def _quit_key(raw: str) -> bool:
    return _norm(raw).lower() in ("q", "ㄆ")        # ㄆ：注音輸入法沒切走時的 Q 鍵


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
        print(f"    0 {back_label}　Q 離開")
        raw = _input_line("\n  請選擇編號： ")
        if raw is None:
            return "0"
        if _quit_key(raw):
            raise Quit
        raw = _norm(raw)
        if raw == "0":
            return "0"
        if raw.isdecimal() and 1 <= int(raw) <= len(options):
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
        if _quit_key(raw):
            raise Quit
        raw = _norm(raw)
        if raw == "0" and allow_back:
            return -1
        if raw.isdecimal() and 1 <= int(raw) <= len(items):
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
        if _quit_key(raw):
            raise Quit
        raw = _norm(raw).lower()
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
                if a.strip().isdecimal() and b.strip().isdecimal():
                    for n in range(int(a), int(b) + 1):
                        if 1 <= n <= len(items):
                            picked.add(n - 1)
                        else:
                            bad = True
                else:
                    bad = True
            elif part.isdecimal() and 1 <= int(part) <= len(items):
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
        raw = _norm(raw).lower()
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


def ask_name(prompt: str, default: str = "") -> str | None:
    """打一個名字。Enter = default；**Ctrl+C／輸入結束 = None（取消）**。

    ask_text() 遇到 Ctrl+C 會回傳 default。拿來幫新碟取名的話，那等於
    使用者想停下來，結果照建議名字登記、馬上開掃——Ctrl+C 的意思永遠是「我不要」
    （同 ask_yes_no 的 cancel）。
    """
    hint = f"（直接 Enter = {default}）" if default else ""
    while True:
        raw = _input_line(f"\n  {prompt}{hint}： ")
        if raw is None:
            return None
        raw = raw.strip()
        if raw:
            return raw
        if default:
            return default
        error("不能空白。")


def ask_number(prompt: str, lo: int, hi: int, empty: int | None = None) -> int | None:
    """打編號（lo～hi）。Enter = empty；empty 是 None 就不接受空白。

    Ctrl+C／輸入結束回傳 None——呼叫端要當成「離開」，不可以當成「重新來一次」，
    不然輸入結束（stdin 關掉）的時候會一直轉圈。全形數字照常認得。
    """
    while True:
        raw = _input_line(prompt)
        if raw is None:
            return None
        raw = _norm(raw)
        if not raw:
            if empty is not None:
                return empty
            error("請輸入編號。")
            continue
        # 長度上限：超過 4300 位的數字 int() 會出錯（Python 3.11 起的限制）
        if raw.isdecimal() and len(raw) <= 6 and lo <= int(raw) <= hi:
            return int(raw)
        error("沒有這個編號，請重新選。")


def ask_int(prompt: str, default: int | None = None,
            lo: int | None = None, hi: int | None = None) -> int | None:
    hint = f"（直接 Enter = {default}）" if default is not None else ""
    while True:
        raw = _input_line(f"\n  {prompt}{hint}： ")
        if raw is None:
            return default
        raw = _norm(raw)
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


def _norm(raw: str) -> str:
    """選單、Y/N、數字的輸入：全形轉半形（ＮＦＫＣ）、去掉前後空白。

    ★ v0.9.5（第 13 輪審查）：中文輸入法開著全形時打的「０」以前被當成
      「沒有這個編號」（全形「１」卻可以）、「Ｙ」「ｎ」不被接受；「²」通過了
      isdigit() 卻讓 int() 出錯，整個程式掉進出錯畫面。判斷改用 isdecimal()。
      **不放進 _input_line()**：ask_text() 的暱稱、備註要照使用者打的字存。
    """
    return unicodedata.normalize("NFKC", raw).strip()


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


def cwidth(s: str) -> int:
    """保守的顯示寬度：寬度不確定的字（East Asian「A」類，例如 …、①）也算兩格。

    中文視窗裡這些字常常佔兩格；寧可多算、少放一點字，也不要算少了讓一行折成兩行。
    """
    w = 0
    for ch in str(s):
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1
    return w


def printable(s: str) -> str:
    """換行、Tab 之類看不見的控制字元換成 ?（檔名裡可能有，會把一行拆成兩行）。"""
    return "".join(ch if ch.isprintable() else "?" for ch in str(s))


def clip(s: str, width: int) -> str:
    """裁到顯示寬度 width 以內（照 cwidth 算），裁掉的話尾巴是 ...。"""
    s = str(s)
    if cwidth(s) <= width:
        return s
    out, w = [], 0
    for ch in s:
        cw = cwidth(ch)
        if w + cw + 3 > width:
            break
        out.append(ch)
        w += cw
    return "".join(out) + "..." if width >= 3 else "".join(out)


def _term_cols() -> int:
    try:
        return int(shutil.get_terminal_size((80, 24)).columns) or 80
    except Exception:
        return 80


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
        # ★ v0.9.5（第 13 輪審查）：整行一定要比視窗窄。
        #   以前檔名用 note[:40] 裁——那是 40 個「字」，不是 40 格：40 個中文字的檔名
        #   整行 146 格，預設視窗 120 格就折行了。折行之後 \r 只回到最後一行的開頭，
        #   每 0.15 秒就多留下一行，畫面一直往下捲。補空白也一樣：上一次很長，
        #   之後每一次都補到那麼長。視窗縮小也要跟著縮，所以每次都重新量。
        limit = max(20, _term_cols() - 1)
        head = "  ".join(parts)
        line = head
        if note:
            room = limit - cwidth(head) - 2
            if room >= 8:
                line = head + "  " + clip(printable(note), room)
        line = clip(line, limit)
        w = cwidth(line)
        self._maxlen = min(max(self._maxlen, w), limit)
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
