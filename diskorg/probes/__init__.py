"""各種 metadata 探測器。每一個都保證不丟例外，失敗回 None。"""


import json as _json


def capped_json(d: dict, limit: int = 8000, drop: frozenset = frozenset()) -> str:
    """把 dict 轉成 JSON，超過上限就**丟欄位**，不是切字串。

    ★ 舊版是 `json.dumps(...)[:8000]`。那個寫法在超過上限時會產生
      **一段不合法的 JSON**——而且不會有人發現，因為當時沒有人去解析它。
      現在 signals 會把 raw_json 讀回來萃取分類訊號，一旦解析失敗，
      那個檔案就靜靜地沒有任何訊號。
      規格 §2 說「一顆碟只插一次」，靜靜漏掉的代價是重插八顆碟。

    丟的順序是「值最長的先丟」——長值通常是 UserComment、XMP 之類的大區塊，
    而分類要用的 Make/Model/SerialNumber/DateTimeOriginal 都很短。
    """
    clean = {k: v for k, v in (d or {}).items() if k not in drop}
    out = _json.dumps(clean, ensure_ascii=False)
    if len(out) <= limit:
        return out
    by_len = sorted(clean, key=lambda k: len(str(clean[k])), reverse=True)
    for k in by_len:
        clean.pop(k, None)
        clean["_truncated"] = True
        out = _json.dumps(clean, ensure_ascii=False)
        if len(out) <= limit:
            return out
    return _json.dumps({"_truncated": True}, ensure_ascii=False)
