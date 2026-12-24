"""共用的終端機選單框架。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
import unicodedata

from . import ui
from .ui import Quit


class Redraw(Exception):
    """讀輸入的中途去做了別的事（例如硬碟接上），畫面要重畫一次。"""


@dataclass(frozen=True)
class Item:
    label: str
    action: Callable[[], object] | None
    note: str = ""


BACK = object()

_PHONETIC_KEYS = str.maketrans({"ㄅ": "1", "ㄉ": "2", "ˇ": "3",
                                "ㄢ": "0", "ㄆ": "q"})
_GRAY = "\x1b[90m"
_RESET = "\x1b[0m"


def _plain_read() -> str:
    return input("\n  請選擇： ")


_reader: Callable[[], str] = _plain_read


def set_reader(read: Callable[[], str] | None) -> None:
    """換掉所有選單讀輸入的方式（首頁用它一邊等輸入一邊看有沒有接上硬碟）。None = 換回來。"""
    global _reader
    _reader = read or _plain_read


def _width() -> int:
    return max(1, ui._term_cols())


def _fit(text: object, width: int) -> str:
    return ui.clip(ui.printable(str(text)), max(0, width))


def normal(raw: str) -> str:
    return unicodedata.normalize("NFKC", raw).strip().translate(_PHONETIC_KEYS)


def _menu_items(items) -> tuple[Item, ...]:
    result = tuple(items)
    if not result:
        raise ValueError("選單至少需要一個項目")
    if len(result) > 3:
        raise ValueError("選單最多只能有三個項目")
    return result


def render(title, items, status=(), home=False) -> str:
    items = _menu_items(items)
    width = _width()
    lines = [_fit(title, width)]
    if isinstance(status, str):
        status = (status,)
    for line in status:
        lines.append(_fit(line, width))
    for number, item in enumerate(items, 1):
        prefix = f"  {number}  "
        room = max(0, width - ui.dwidth(prefix))
        label = _fit(item.label, room)
        line = prefix + label
        if item.note:
            separator = " － "
            note_room = width - ui.dwidth(line) - ui.dwidth(separator)
            if note_room > 0:
                note = _fit(item.note, note_room)
                line += separator + _GRAY + note + _RESET
            else:
                note_prefix = " " * ui.dwidth(prefix)
                note = _fit(item.note, max(0, width - ui.dwidth(note_prefix)))
                lines.append(line)
                lines.append(note_prefix + _GRAY + note + _RESET)
                continue
        lines.append(line)
    lines.append("Q 離開" if home else "0 返回　Q 離開")
    return "\n".join(lines)


def _print_invalid(count: int) -> None:
    ui.warn(f"請輸入 1～{count}、0 或 Q")


def _read_choice(count: int, read) -> int | None:
    while True:
        try:
            raw = (read or _reader)()
        except EOFError:
            raise Quit from None
        except KeyboardInterrupt:
            return None                 # Ctrl+C = 返回上一層
        value = normal(raw)
        if not value:
            continue
        if value.lower() == "q":
            raise Quit
        if value == "0":
            return None
        if value.isdecimal() and len(value) <= len(str(count)) and 1 <= int(value) <= count:
            return int(value)
        _print_invalid(count)


def choose(title, items, status=(), home=False, read=None) -> Item | None:
    items = _menu_items(items)
    while True:
        current_status = status() if callable(status) else status
        print("\n" + render(title, items, current_status, home=home))
        number = _read_choice(len(items), read)
        if number is None:
            if home:
                continue
            return None
        return items[number - 1]


def run(title, items, status=None, home=False, read=None) -> None:
    while True:
        current_items = items() if callable(items) else items
        current_status = status() if callable(status) else status
        try:
            selected = choose(title, current_items, current_status or (), home, read)
        except Redraw:
            continue
        if selected is None:
            return
        if selected.action is None:
            ui.warn("這一項還不能用")
            continue
        if selected.action() is BACK:
            return


def _list_screen(title: str, labels) -> None:
    width = _width()
    print("\n" + _fit(title, width))
    for index, label in enumerate(labels, 1):
        prefix = f"  {index}  "
        print(prefix + _fit(label, max(0, width - ui.dwidth(prefix))))
    print("0 返回　Q 離開")


def pick(title, labels, read=None) -> int | None:
    labels = tuple(labels)
    while True:
        _list_screen(title, labels)
        try:
            number = _read_choice(len(labels), read) if labels else _read_empty_pick(read)
        except Redraw:
            continue
        if number is None:
            return None
        return number


def _read_empty_pick(read) -> None:
    while True:
        try:
            raw = (read or _reader)()
        except EOFError:
            raise Quit from None
        except KeyboardInterrupt:
            return None                 # Ctrl+C = 返回上一層
        value = normal(raw)
        if not value:
            continue
        if value.lower() == "q":
            raise Quit
        if value == "0":
            return None
        ui.warn("清單是空的，請輸入 0 或 Q")


def _bad_many(text: str, count: int) -> str | None:
    if not text:
        return None
    picked: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            return "請輸入有效的編號"
        if "-" in part:
            start, sep, end = part.partition("-")
            if not sep or not start.isdecimal() or not end.isdecimal():
                return f"無效範圍：{part}"
            if len(start) > len(str(max(1, count))):
                return f"編號 {start} 超出範圍 1～{count}"
            if len(end) > len(str(max(1, count))):
                return f"編號 {end} 超出範圍 1～{count}"
            a, b = int(start), int(end)
            if a > b:
                return f"無效範圍：{part}"
            for number in range(a, b + 1):
                if not 1 <= number <= count:
                    return f"編號 {number} 超出範圍 1～{count}"
                picked.add(number)
        elif part.isdecimal():
            if len(part) > len(str(max(1, count))):
                return f"編號 {part} 超出範圍 1～{count}"
            number = int(part)
            if not 1 <= number <= count:
                return f"編號 {number} 超出範圍 1～{count}"
            picked.add(number)
        else:
            return f"無效編號：{part}"
    return None if picked else "請輸入有效的編號"


def pick_many(title, labels, read=None) -> list[int] | None:
    labels = tuple(labels)
    while True:
        _list_screen(title, labels)
        try:
            raw = (read or _reader)()
        except EOFError:
            raise Quit from None
        except KeyboardInterrupt:
            return None                 # Ctrl+C = 返回上一層
        value = normal(raw).lower().replace("、", ",")
        if not value:
            continue
        if value == "q":
            raise Quit
        if value == "0":
            return None
        if value == "a":
            return list(range(1, len(labels) + 1))
        bad = _bad_many(value, len(labels))
        if bad:
            ui.warn(bad)
            continue
        picked = set()
        for part in value.split(","):
            if "-" in part:
                start, _, end = part.partition("-")
                picked.update(range(int(start), int(end) + 1))
            else:
                picked.add(int(part))
        return sorted(picked)
