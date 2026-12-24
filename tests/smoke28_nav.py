from __future__ import annotations

import io
import os
import re
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

_bootstrap.isolate("nav")
from diskorg import nav, ui  # noqa: E402

ck = _bootstrap.Checker("smoke28：選單框架")


def feed(*values):
    values = iter(values)
    return lambda: next(values)


def capture(fn, *args, **kwargs):
    buf = io.StringIO()
    with redirect_stdout(buf):
        result = fn(*args, **kwargs)
    return result, buf.getvalue()


ck.section("A) 選單資料與畫面")
item = nav.Item("很長的標籤" * 20, None, "很長的灰色說明" * 20)
ck("Item 是 frozen dataclass", item.__dataclass_params__.frozen)
try:
    item.label = "改掉"
    frozen = False
except Exception:
    frozen = True
ck("欄位不能修改", frozen)
for invalid in ([], [nav.Item(str(i), None) for i in range(4)]):
    try:
        nav.render("標題", invalid)
        rejected = False
    except ValueError:
        rejected = True
    ck("空選單／超過三項會拒絕", rejected)

real_width = ui._term_cols
ui._term_cols = lambda: 60
screen = nav.render("標題" * 30, [item], ["狀況" * 30])
visible = re.sub(r"\x1b\[[0-9;]*m", "", screen)
ck("長標題、狀況、標籤和說明都不超過 60 格",
   all(ui.dwidth(line) <= 60 for line in visible.splitlines()))
ck("說明使用灰色 ANSI 色碼",
   "\x1b[90m" in nav.render("標題", [nav.Item("項目", None, "說明")]))
ck("一般頁尾和首頁頁尾", "0 返回　Q 離開" in screen
   and nav.render("首頁", [nav.Item("一", None)], home=True).endswith("Q 離開"))
ui._term_cols = real_width

ck.section("B) choose 輸入與退出")
items = [nav.Item("甲", lambda: None), nav.Item("乙", lambda: None), nav.Item("丙", None)]
ck("全形數字和空白", nav.choose("選", items, read=feed(" ２ ")) is items[1])
ck("注音鍵位 1、2、3", [nav.choose("選", items, read=feed(k)).label
                      for k in ("ㄅ", "ㄉ", "ˇ")] == ["甲", "乙", "丙"])
ck("注音 ㄢ 是返回", nav.choose("選", items, read=feed("ㄢ")) is None)
try:
    nav.choose("選", items, read=feed("ㄆ"))
except nav.Quit:
    phonetic_quit = True
else:
    phonetic_quit = False
ck("注音 ㄆ 是離開", phonetic_quit)
ck("首頁 0 重畫後可選", nav.choose("首頁", items, home=True, read=feed("0", "１")) is items[0])
empty_item, out = capture(nav.choose, "選", items, read=feed("", "2"))
ck("Enter 無聲重問", empty_item is items[1] and "請輸入" not in out)
selected, out = capture(nav.choose, "選", items, read=feed("x", "1"))
ck("無效輸入提示後繼續", selected is items[0] and "請輸入 1～3、0 或 Q" in out)
try:
    nav.choose("選", items, read=lambda: (_ for _ in ()).throw(EOFError()))
except nav.Quit:
    eof_quit = True
else:
    eof_quit = False
ck("EOF 結束選單", eof_quit)
ctrl_c = lambda: (_ for _ in ()).throw(KeyboardInterrupt())  # noqa: E731
ck("Ctrl+C = 返回上一層，不會執行任何一項、也不會關掉程式",
   nav.choose("選", items, read=ctrl_c) is None and nav.pick("選", ["甲"], read=ctrl_c) is None
   and nav.pick_many("選", ["甲"], read=ctrl_c) is None)

ck.section("C) run 動態選單與返回")
states = iter(([nav.Item("第一次", lambda: None)],
               [nav.Item("第二次", lambda: nav.BACK)]))
status_calls = []
_, out = capture(nav.run, "變動", lambda: next(states),
                 lambda: status_calls.append("更新") or [f"狀況 {len(status_calls)}"],
                 read=feed("1", "1"))
ck("每次回來都重新取項目和狀況", "第一次" in out and "第二次" in out
   and status_calls == ["更新", "更新"])
_, out = capture(nav.run, "尚未提供", [nav.Item("項目", None)], read=feed("1", "0"))
ck("空 action 顯示說明並可返回", "這一項還不能用" in out)
called = []
_, out = capture(nav.run, "返回", [nav.Item("項目", lambda: called.append(1) or nav.BACK)],
                 read=feed("1"))
ck("BACK 離開本頁", called == [1])
try:
    nav.run("例外", [nav.Item("項目", lambda: 1 / 0)], read=feed("1"))
except ZeroDivisionError:
    propagated = True
else:
    propagated = False
ck("action 例外往外傳", propagated)

ck.section("D) 清單單選與多選")
ck("pick 可選多位數", nav.pick("清單", [str(i) for i in range(12)], read=feed("１２")) == 12)
ck("pick 0 返回", nav.pick("清單", ["甲"], read=feed("0")) is None)
try:
    nav.pick("清單", ["甲"], read=feed("Q"))
except nav.Quit:
    pick_quit = True
else:
    pick_quit = False
ck("pick Q 離開", pick_quit)
ck("pick_many 範圍、全形逗號、去重排序",
   nav.pick_many("清單", list("abcdef"), read=feed("５，１-３,3")) == [1, 2, 3, 5])
result, out = capture(nav.pick_many, "清單", list("abc"), read=feed("1,4", "A"))
ck("超出範圍整次拒絕，說出編號", result == [1, 2, 3] and "編號 4" in out)
ck("pick_many 0 返回", nav.pick_many("清單", ["甲"], read=feed("0")) is None)
try:
    nav.pick_many("清單", ["甲"], read=feed("q"))
except nav.Quit:
    many_quit = True
else:
    many_quit = False
ck("pick_many Q 離開", many_quit)

ck("頓號分隔也收", nav.pick_many("挑", list("abcde"), read=lambda: "1、4、5") == [1, 4, 5])
ck.finish()
