"""路徑的比對鍵：同一個檔案在 NTFS／exFAT 上「算不算同一個名字」。

★ 以前用 str.casefold()（完整的大小寫摺疊）。它會把 NTFS 認為**不同**的名字
  摺成一樣：`straße` 與 `strasse`、`ﬁle`（連字）與 `file`。NTFS／exFAT 用的是
  逐字元的簡單大小寫對照表（$UpCase），`ß` 不會變成 `ss`。
  於是同一個資料夾裡這樣兩個不同的檔案，以前會在編目裡搶同一列——
  其中一個永遠不會被記錄，而 v0.9.1 的「只差大小寫」偵測又會把它當成衝突，
  讓那顆碟永遠到不了「已完成」。

做法：逐字元摺疊，但**只接受一個字元換一個字元**的摺法；會變成好幾個字元的
（ß→ss、ﬁ→fi、ŉ→ʼn）保持原字。絕大多數檔名（中文、ASCII、一般拉丁字母）
casefold 本來就是一對一，結果跟以前完全一樣——所以只有極少數的列需要換鍵。
"""
from __future__ import annotations


def key(text) -> str:
    s = str(text or "")
    k = s.casefold()
    if len(k) == len(s):
        # casefold 不會把一個字元變成零個，所以長度一樣 = 每個字元都是一對一
        return k
    out = []
    for ch in s:
        f = ch.casefold()
        out.append(f if len(f) == 1 else ch)
    return "".join(out)


def needs_rekey(text) -> bool:
    """用舊方法（完整 casefold）算出來的鍵跟現在的不一樣嗎？"""
    s = str(text or "")
    return len(s.casefold()) != len(s)
