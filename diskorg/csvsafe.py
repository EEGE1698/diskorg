"""匯出 CSV 的唯一寫法：用 Excel 打開時，不讓任何一格被當成公式。

★ v0.9.5（第 13 輪審查）：檔名、資料夾名、文件作者、相機欄位都會原樣寫進 CSV。
  以 = + - @（或 Tab、CR）開頭的格子，Excel 會當成公式：
    * `-1.jpg`、`+1 筆記.txt`、`@2x.png` 這種正常的檔名會顯示成 #NAME?
    * 從網路下載的檔案、別人給的文件，作者欄位可以是 `=HYPERLINK(...)` 之類的公式
  所以這幾種開頭的格子前面一律加一個 '（Excel 就會當成文字）。
  代價：那些格子在 Excel 裡會多看到一個 '。程式自己不讀這些 CSV
  （要給程式讀的是編目本身，或每碟的 JSONL 清單檔，那些保持原樣）。

  程式裡**不要直接用 csv.writer**——一律用這裡的 writer（smoke19 會掃整個程式檢查）。
"""
from __future__ import annotations

import csv

# OWASP 的 CSV Injection 清單
RISKY = ("=", "+", "-", "@", "\t", "\r")


def cell(value):
    """一格。只動「以危險字元開頭的文字」，數字、空的、其他文字原樣。"""
    if isinstance(value, str) and value.startswith(RISKY):
        return "'" + value
    return value


class writer:
    """跟 csv.writer 一樣用：writerow／writerows。"""

    def __init__(self, fp, **kw):
        self._w = csv.writer(fp, **kw)

    def writerow(self, row) -> None:
        self._w.writerow([cell(v) for v in row])

    def writerows(self, rows) -> None:
        for r in rows:
            self.writerow(r)
