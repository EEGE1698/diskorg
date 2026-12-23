"""健康判定規則。

要調閾值就改 THRESHOLDS，不用動邏輯。

判定哲學：
  * 寧可誤報「注意」，不要漏報。這批資料的定義是「弄丟就再也拿不到」。
  * **趨勢比絕對值重要。** 一顆碟有 4 個重新配置磁區、放著三年沒變，
    比一顆上個月 0 個、這個月 4 個的碟安全得多。所以每次檢查都存一筆。
  * 讀不到 SMART 不等於健康。外接盒擋掉就誠實說「不知道」，
    不要因為沒看到壞消息就報平安。
"""
from __future__ import annotations

THRESHOLDS = {
    # 重新配置磁區（壞軌已經被備用磁區換掉）
    "reallocated_watch": 1,
    "reallocated_danger": 50,
    # 待處理磁區：現在讀不出來、還沒被換掉。最危險的一個數字。
    "pending_danger": 1,
    # 離線無法修正
    "uncorrectable_danger": 1,
    # UDMA CRC：傳輸錯誤，通常是線或外接盒，不是碟片本身
    "crc_watch": 1,
    # 回報的無法修正錯誤
    "reported_uncorrect_watch": 1,
    # 主軸重試
    "spin_retry_watch": 1,
    # 指令逾時
    "command_timeout_watch": 50,
    # 溫度（攝氏）
    "temp_watch": 55,
    "temp_danger": 60,
    # SSD 剩餘壽命 %
    "ssd_life_watch": 30,
    "ssd_life_danger": 10,
    # 通電時數（外接碟通常遠低於此）
    "power_on_hours_watch": 30000,
    # 磁頭起降次數，一般標稱 30 萬～60 萬次
    "load_cycles_watch": 300000,
    # NVMe 媒體錯誤
    "media_errors_danger": 1,
}

# 會被拿來比對趨勢的欄位
TREND_KEYS = [
    "reallocated", "pending", "uncorrectable", "crc_errors",
    "reported_uncorrect", "command_timeout", "spin_retry", "realloc_events",
    "media_errors", "power_on_hours", "power_cycles", "load_cycles",
    "win_event_errors", "scan_read_errors",
]

# 惡化就直接判危險的欄位（這些數字只該一直是 0）
CRITICAL_GROWTH = ["reallocated", "pending", "uncorrectable",
                   "reported_uncorrect", "media_errors"]

ORDER = {"good": 0, "unknown": 1, "watch": 2, "danger": 3}
LABELS = {"good": "正常", "watch": "有過紀錄", "danger": "建議備份",
          "unknown": "無法讀取"}
NOT_CHECKED = "未健檢"

# 壞區塊事件多久以內算「現在的問題」。更早的只當紀錄看：硬碟會把壞區塊換掉，
# 幾個月前發生過一次、之後沒再出現，不代表現在有危險。
RECENT_EVENT_DAYS = 30


def label(v: str | None) -> str:
    return LABELS.get(v, v) if v else NOT_CHECKED


def worse(a: str, b: str) -> str:
    return a if ORDER.get(a, 0) >= ORDER.get(b, 0) else b


def judge(snap: dict, prev=None, disk=None) -> tuple[str, list[str]]:
    """回傳 (verdict, reasons)。reasons 是給人看的中文句子。"""
    t = THRESHOLDS
    v = "good"
    reasons: list[str] = []

    def flag(level: str, text: str) -> None:
        nonlocal v
        v = worse(v, level)
        reasons.append(text)

    has_smart = snap.get("source") == "smartctl"

    # ---------------- SMART 本身
    if has_smart:
        if snap.get("smart_ok") == 0:
            flag("danger", "SMART 整體健康自評：失敗。這顆碟自己說它快不行了。")

        pending = _i(snap.get("pending"))
        if pending >= t["pending_danger"]:
            flag("danger", f"待處理磁區 {pending} 個 —— 現在就有讀不出來的區域，"
                           "資料可能已經在流失。")

        unc = _i(snap.get("uncorrectable"))
        if unc >= t["uncorrectable_danger"]:
            flag("danger", f"離線無法修正 {unc} 個磁區。")

        realloc = _i(snap.get("reallocated"))
        if realloc >= t["reallocated_danger"]:
            flag("danger", f"已重新配置磁區 {realloc} 個，備用磁區消耗嚴重。")
        elif realloc >= t["reallocated_watch"]:
            flag("watch", f"已重新配置磁區 {realloc} 個。數字不動就還好，"
                          "會長就要換碟。")

        crc = _i(snap.get("crc_errors"))
        if crc >= t["crc_watch"]:
            flag("watch", f"UDMA CRC 錯誤 {crc} 次 —— 這通常是傳輸線或外接盒的問題，"
                          "不一定是碟片壞。先換線、換孔試試。")

        ru = _i(snap.get("reported_uncorrect"))
        if ru >= t["reported_uncorrect_watch"]:
            flag("watch", f"回報 {ru} 次無法修正的錯誤。")

        sr = _i(snap.get("spin_retry"))
        if sr >= t["spin_retry_watch"]:
            flag("watch", f"主軸啟動重試 {sr} 次，馬達可能開始無力。")

        ct = _i(snap.get("command_timeout"))
        if ct >= t["command_timeout_watch"]:
            flag("watch", f"指令逾時 {ct} 次。")

        temp = snap.get("temperature_c")
        # 用 (int, float)：smartctl 有些裝置回的是小數，
        # 只認 int 的話整段溫度判定會被靜靜跳過（不是報錯，是什麼都不做）。
        if isinstance(temp, (int, float)) and not isinstance(temp, bool):
            temp = int(temp)
            if temp >= t["temp_danger"]:
                flag("danger", f"溫度 {temp}°C，過熱。")
            elif temp >= t["temp_watch"]:
                flag("watch", f"溫度 {temp}°C 偏高，長時間搬資料要注意散熱。")

        life = snap.get("ssd_life_pct")
        if isinstance(life, int):
            if life <= t["ssd_life_danger"]:
                flag("danger", f"SSD 剩餘壽命 {life}%。")
            elif life <= t["ssd_life_watch"]:
                flag("watch", f"SSD 剩餘壽命 {life}%。")

        me = _i(snap.get("media_errors"))
        if me >= t["media_errors_danger"]:
            flag("danger", f"NVMe 媒體錯誤 {me} 次。")

        poh = _i(snap.get("power_on_hours"))
        if poh >= t["power_on_hours_watch"]:
            flag("watch", f"累積通電 {poh:,} 小時（約 {poh / 8760:.1f} 年），"
                          "屆齡但未必有問題。")

        lc = _i(snap.get("load_cycles"))
        if lc >= t["load_cycles_watch"]:
            flag("watch", f"磁頭起降 {lc:,} 次，接近一般標稱壽命。")

    # ---------------- 趨勢：比絕對值更重要
    if prev is not None:
        for k in CRITICAL_GROWTH:
            a, b = snap.get(k), _prev(prev, k)
            if a is None or b is None:
                continue
            if a > b:
                flag("danger",
                     f"{_zh(k)}從 {b} 增加到 {a} —— 正在惡化中。"
                     "這比數字大小本身嚴重得多，趕快把不可再生的資料移走。")

        for k in ("crc_errors", "command_timeout"):
            a, b = snap.get(k), _prev(prev, k)
            if a is not None and b is not None and a > b:
                flag("watch", f"{_zh(k)}從 {b} 增加到 {a}，先換傳輸線與外接盒再觀察。")

    # ---------------- 我們自己量到的
    sre = _i(snap.get("scan_read_errors"))
    if sre > 0:
        life = _i(snap.get("_read_errors_lifetime"))
        extra = ""
        if life > sre:
            extra = f"（更早以前另外還有 {life - sre} 次，已不列入判定）"
        flag("danger", f"最近幾次掃描有 {sre} 個檔案讀不出來{extra}。"
                       "這是實際發生的資料損失，不是預測。"
                       "先換傳輸線與外接盒再掃一次——接觸不良也會長這樣。")

    wee = _i(snap.get("win_event_errors"))
    if wee > 0:
        last = max((str(e.get("Time") or "") for e in (snap.get("_events") or [])),
                   default="")
        flag("watch", f"Windows 事件記錄裡有 {wee} 筆這顆碟的錯誤"
                      + (f"（最近一次 {event_day(last)}）。" if last else "。"))
        serious = [e for e in (snap.get("_events") or []) if e.get("Id") in (7, 52)]
        if serious:
            e = max(serious, key=lambda x: str(x.get("Time") or ""))
            flag("danger" if _is_recent(e.get("Time")) else "watch",
                 f"{event_day(e.get('Time'))} "
                 + ("曾有壞區塊紀錄。" if e["Id"] == 7 else "曾預告即將故障。"))
    elif snap.get("_events_attributable") is False:
        total = _i(snap.get("_events_system_total"))
        reasons.append(
            "事件記錄這一項沒有結論：讀不到接碟紀錄或這顆硬碟的分割表，"
            f"沒辦法確認錯誤是不是它的（系統裡目前有 {total} 筆磁碟相關事件）。"
            "這不代表沒事，只代表查不出來。")

    # ---------------- 讀不到任何 SMART
    if not has_smart:
        if v == "good":
            v = "unknown"
        if wee == 0 and sre == 0:
            reasons.insert(0,
                           "讀不到 SMART（外接盒可能不支援傳遞，或沒有系統管理員權限）。"
                           + ("掃描讀取" if snap.get("_events_attributable") is False
                              else "事件記錄與掃描讀取都")
                           + "沒發現問題，但這不等於碟是好的。")
        else:
            reasons.insert(0, "讀不到 SMART，以下判斷只根據事件記錄與掃描結果。")

    if not reasons:
        reasons.append("所有檢查項目都正常。")
    elif v == "good" and has_smart:
        # 判定是良好、但有附註（例如事件記錄查不出來）時，別讓附註看起來像警告
        reasons.insert(0, "SMART 各項數值正常。")
    return v, reasons


def _is_recent(when) -> bool:
    # 從今天算，不從那次健檢的日期算：重算舊紀錄時，舊日期會讓早就過去的事件變成「最近」
    from datetime import datetime, timedelta
    try:
        t = datetime.fromisoformat(str(when)[:19])
    except ValueError:
        return True      # 時間看不懂就當成最近的：寧可多提醒一次
    return datetime.now() - t <= timedelta(days=RECENT_EVENT_DAYS)


def event_day(when) -> str:
    s = str(when or "")
    try:
        return f"{int(s[5:7])}/{int(s[8:10])}"
    except ValueError:
        return "某一天"


def reminder(v: str | None, reasons: list[str]) -> str:
    """一行小字：只寫事實。沒有需要提醒的就回空字串。"""
    if v not in ("watch", "danger"):
        return ""
    for text in reasons:
        if "壞區塊" in text or "即將故障" in text:
            return text.rstrip("。") + "，重要檔案請另存一份"
    fact = next((x for x in reasons if "SMART 各項" not in x and "讀不到 SMART" not in x), "")
    fact = fact.split("。")[0].split(" ——")[0]
    return f"{fact or '健檢有過異常紀錄'}，重要檔案請另存一份"


def advice(v: str, snap: dict) -> list[str]:
    """該做什麼。"""
    if v == "danger":
        return [
            "不要把「不可再生」的資料放到這顆碟上。",
            "這顆碟上現有的不可再生資料，優先安排搬走或先鏡像一份。",
            "如果是 UDMA CRC 造成的，先換傳輸線與外接盒再測一次，"
            "很多時候不是碟壞。",
        ]
    if v == "watch":
        return [
            "還可以用，但降級使用：優先放可重新取得的東西（媒體池）。",
            "每次接上就再檢查一次，看數字有沒有繼續長。",
        ]
    if v == "unknown":
        return [
            "換一條傳輸線或直接接主機板後方 USB 孔再試一次。",
            "程式要用系統管理員權限執行才讀得到 SMART。",
            "真的讀不到就靠事件記錄與掃描讀取失敗兩個來源判斷。",
        ]
    return ["目前沒有異常。想再看的時候，隨時可以再做一次健檢。"]


_ZH = {
    "reallocated": "已重新配置磁區",
    "pending": "待處理磁區",
    "uncorrectable": "無法修正磁區",
    "crc_errors": "UDMA CRC 錯誤",
    "reported_uncorrect": "回報的無法修正錯誤",
    "command_timeout": "指令逾時",
    "spin_retry": "主軸重試",
    "realloc_events": "重新配置事件",
    "media_errors": "NVMe 媒體錯誤",
    "power_on_hours": "通電時數",
    "power_cycles": "通電次數",
    "load_cycles": "磁頭起降次數",
    "win_event_errors": "系統事件錯誤",
    "scan_read_errors": "掃描讀取失敗",
    "temperature_c": "溫度",
}


def zh(key: str) -> str:
    return _ZH.get(key, key)


_zh = zh

def _i(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _prev(prev, key):
    try:
        return prev[key]
    except (KeyError, IndexError, TypeError):
        return None
