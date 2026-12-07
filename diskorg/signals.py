"""分類訊號：從已經讀到的 metadata 裡，萃取「可以拿來分群」的東西。

要解決的問題是使用者這一句：

    「同一個裝置、同一批時間、同樣的截圖資料夾……盡可能找尋適合分類的資訊」

規格 §2 的鐵律是「**一顆碟只插一次**」。所以凡是「碟在線才讀得到」的東西，
第①段就必須全部收走——漏掉一個欄位，代價是八顆碟重插一輪。
這個模組就是把「已經讀到但被丟掉」的欄位撿回來，變成可以 GROUP BY 的鍵。

---
★ 這個模組**只做觀察，不做判定**。

`form=screenshot` 的意思是「這看起來像螢幕截圖」，**不是**「這個可以刪」。
截圖常常是收據、對話紀錄、驗證碼、保單——**弄丟就再也拿不到**。
所以這裡產生的任何訊號都**不可以**寫進 `file.replaceable`
（原則 21／22：第①段只斷言使用者自己宣告過的事）。
要用這些訊號做分類，是第②段的工作，而且要經過使用者確認。

---
★ 每個訊號都要帶「來源」與「可信度」，因為它們差很多。

| conf | 意思 | 例子 |
|---|---|---|
| 1 | 確定 | 相機機身序號、EXIF 拍攝時間 |
| 2 | 可能 | 廠牌+機型（同型號的手機幾百萬支）、影片容器裡的建立時間 |
| 3 | 推測 | **檔名樣式** |

規格 §3 明講「**檔名可能是亂碼，判定不得依賴檔名**」。
所以檔名推出來的東西一律 conf=3，只能當提示，不能單獨成立。
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

# ---------------------------------------------------------------- 訊號種類
KIND_DEVICE = "device"     # 哪一台裝置拍/產生的
KIND_FORM = "form"         # 這是什麼形態的東西（截圖／相機照片／掃描／轉檔…）
KIND_APP = "app"           # 哪個軟體產生或處理過
KIND_PERSON = "person"     # 作者／擁有者
KIND_PLACE = "place"       # 粗略地點（格點，不存精確座標）
KIND_SERIES = "series"     # 檔名序號家族（IMG_1234 的 "IMG"）
KIND_ALBUM = "album"       # 音樂專輯／藝人

ALL_KINDS = (KIND_DEVICE, KIND_FORM, KIND_APP, KIND_PERSON,
             KIND_PLACE, KIND_SERIES, KIND_ALBUM)

CONF_CERTAIN = 1
CONF_LIKELY = 2
CONF_GUESS = 3

KIND_LABELS = {
    KIND_DEVICE: "裝置", KIND_FORM: "形態", KIND_APP: "軟體",
    KIND_PERSON: "作者", KIND_PLACE: "地點", KIND_SERIES: "檔名家族",
    KIND_ALBUM: "專輯",
}
CONF_LABELS = {CONF_CERTAIN: "確定", CONF_LIKELY: "可能", CONF_GUESS: "推測"}

# 拍攝時間的來源，越前面越可信
SRC_EXIF = "exif"          # EXIF DateTimeOriginal —— 真正的快門時間
SRC_VIDEO = "video"        # 影片容器的 creation_time
SRC_DOC = "doc"            # Office/PDF 的建立時間
SRC_NAME = "filename"      # 從檔名解出來的（Screenshot_20240115_…）
SRC_MTIME = "mtime"        # 檔案系統時間 —— **複製一次就沒了**，最不可信
SRC_LABELS = {SRC_EXIF: "EXIF 拍攝時間", SRC_VIDEO: "影片建立時間",
              SRC_DOC: "文件建立時間", SRC_NAME: "檔名裡的日期",
              SRC_MTIME: "檔案修改時間（不可靠）"}


def _s(v) -> str:
    if v is None:
        return ""
    return str(v).strip().strip("\x00")[:200]


# ================================================================ 裝置
#
# 「同一個裝置」有兩種強度完全不同的答案：
#   序號   → 世界上只有那一台（CONF_CERTAIN）
#   廠牌機型 → 同型號手機有幾百萬支（CONF_LIKELY）
# 混在一起會讓第②段以為「這 3 萬張都是同一台拍的」。所以值本身帶前綴，
# 而且另外存 conf，GROUP BY 的時候看得出來自己在分什麼。
_SERIAL_KEYS = ("SerialNumber", "BodySerialNumber", "InternalSerialNumber",
                "CameraSerialNumber")


def device_from_exif(raw: dict) -> tuple[str, int, str]:
    """回傳 (device_key, conf, 給人看的說明)。拿不到就回 ("", 0, "")。"""
    if not raw:
        return "", 0, ""
    make = _s(raw.get("Make"))
    model = _s(raw.get("Model"))
    for k in _SERIAL_KEYS:
        sn = _s(raw.get(k))
        # 有些機器把序號填成 0 或空字串
        if sn and sn.strip("0 ") and sn.lower() not in ("unknown", "n/a"):
            who = (f"{make} {model}".strip() or "相機")
            return f"serial:{sn}", CONF_CERTAIN, f"{who}（機身序號 {sn}）"
    if make or model:
        return (f"model:{make}|{model}", CONF_LIKELY,
                f"{make} {model}".strip() + "（只比對到機型，同型號很多台）")
    return "", 0, ""


# 影片的裝置資訊藏在容器 tag 裡，各家名字不同
_VIDEO_MAKE_KEYS = ("com.apple.quicktime.make", "make", "manufacturer",
                    "com.android.manufacturer")
_VIDEO_MODEL_KEYS = ("com.apple.quicktime.model", "model",
                     "com.android.model", "com.xiaomi.model")


def device_from_video(tags: dict) -> tuple[str, int, str]:
    if not tags:
        return "", 0, ""
    low = {str(k).lower(): v for k, v in tags.items()}
    make = _s(next((low[k] for k in _VIDEO_MAKE_KEYS if low.get(k)), ""))
    model = _s(next((low[k] for k in _VIDEO_MODEL_KEYS if low.get(k)), ""))
    if make or model:
        return (f"model:{make}|{model}", CONF_LIKELY,
                f"{make} {model}".strip() + "（影片容器記的機型）")
    return "", 0, ""


# ================================================================ 拍攝時間
#
# ★ 為什麼不能用 mtime 當「同一批時間」的依據：
#   複製、解壓縮、從雲端下載、用檔案總管搬移——每一個都會把 mtime 改成「現在」。
#   一顆整理過的碟上，幾萬張不同年份的照片可能有**完全相同**的 mtime。
#   真正的時間在 EXIF DateTimeOriginal（快門按下去的那一刻），
#   那個值只要檔案內容沒被重新編碼就不會變。
_DT_PATTERNS = (
    "%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%fZ",
)


def parse_time(v) -> float | None:
    """把各種格式的時間字串轉成 epoch 秒。轉不出來回 None。"""
    t = _s(v)
    if not t or t.startswith("0000"):
        return None
    t = t.replace(" ", " ")
    for fmt in _DT_PATTERNS:
        try:
            dt = datetime.strptime(t, fmt)
            if dt.tzinfo is not None:
                return dt.timestamp()
            # 沒有時區資訊就當本地時間——EXIF 本來就不帶時區
            return dt.replace(tzinfo=None).timestamp()
        except ValueError:
            continue
    # 最後試 ISO
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else dt.timestamp()
    except Exception:
        return None


# 檔名裡的日期。**只當提示**（conf=3），因為規格說檔名可能是亂碼。
_NAME_DATE = re.compile(
    r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:[-_ T]?([01]\d|2[0-3])[-_.:]?([0-5]\d)(?:[-_.:]?([0-5]\d))?)?(?!\d)")


def time_from_name(name: str) -> float | None:
    m = _NAME_DATE.search(name or "")
    if not m:
        return None
    y, mo, d, hh, mm, ss = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(hh or 0),
                        int(mm or 0), int(ss or 0)).timestamp()
    except ValueError:
        return None


# ================================================================ 檔名家族
#
# `IMG_1234.JPG` / `DSC01234.JPG` / `PXL_20230612_...` —— 前綴代表「哪一類來源」，
# 數字代表「同一台裝置的連續序號」。同一個家族 + 連號 = 同一次拍攝/匯入的強提示。
# 但**只是提示**（conf=3）：規格 §3 說檔名可能是亂碼。
_SERIES = re.compile(r"^([A-Za-z][A-Za-z_\-]{0,11}?)[ _\-]?(\d{3,8})$")


def series_of(name: str) -> tuple[str, int] | None:
    """回傳 (家族前綴, 序號)。認不出來回 None。"""
    stem = os.path.splitext(name or "")[0]
    m = _SERIES.match(stem.strip())
    if not m:
        return None
    prefix, num = m.group(1).upper().rstrip("_-"), m.group(2)
    if not prefix:
        return None
    return prefix, int(num)


# ================================================================ 形態
#
# 常見螢幕解析度。截圖的尺寸會**剛好**等於螢幕，這是不靠檔名的判準。
# （靠檔名的判準會被「螢幕擷取畫面 2024-01-15.png」改名成「a.png」打敗。）
_SCREENS = {
    # 手機直向
    (1080, 1920), (1080, 2340), (1080, 2400), (1170, 2532), (1179, 2556),
    (1284, 2778), (1290, 2796), (1440, 2560), (1440, 3040), (1440, 3200),
    (750, 1334), (828, 1792), (1125, 2436), (1242, 2688), (960, 1280),
    # 平板
    (1536, 2048), (1620, 2160), (1668, 2388), (2048, 2732), (1200, 1920),
    # 桌機
    (1280, 720), (1280, 800), (1366, 768), (1440, 900), (1600, 900),
    (1680, 1050), (1920, 1080), (1920, 1200), (2560, 1080), (2560, 1440),
    (2560, 1600), (2880, 1800), (3440, 1440), (3840, 2160), (5120, 1440),
}
_SCREENS = _SCREENS | {(h, w) for w, h in _SCREENS}     # 橫向也算

# 通訊軟體會把 EXIF 洗掉並改成自己的命名。這是「別人傳給我的」的提示。
_MESSENGER = re.compile(
    r"(?i)^(img-\d{8}-wa\d+|vid-\d{8}-wa\d+|line_|signal-|telegram|"
    r"fb_img_|messenger_|wechat|mmexport\d+|微信图片|qq图片)")
# 螢幕截圖的常見命名（多語）
_SHOT_NAME = re.compile(
    r"(?i)(screen[ _-]?shot|screenshot|螢幕擷取|螢幕快照|屏幕截图|截圖|截图|"
    r"스크린샷|capture d.écran|bildschirmfoto)")
# 重新編碼過的痕跡（下載的、轉檔的，不是相機原始檔）
_REENCODED = re.compile(r"(?i)(lavf|handbrake|x264|x265|ffmpeg|vidcoder|"
                        r"mediacoder|xvid|divx|shana|obs)")


def form_of(*, width=None, height=None, has_camera=False, ext="",
            name="", software="", encoder="") -> list[tuple[str, int, str]]:
    """判斷「這是什麼形態的東西」。回傳 [(值, conf, 說明), …]，可能多個。

    ★ 回傳值是**觀察**不是分類。`screenshot` 不代表可以刪
      ——截圖常常是收據、對話紀錄、保單，弄丟就再也拿不到。
    """
    out: list[tuple[str, int, str]] = []
    nm = name or ""
    e = (ext or "").lower()

    is_screen_size = (width and height and (int(width), int(height)) in _SCREENS)
    name_says_shot = bool(_SHOT_NAME.search(nm))

    if has_camera:
        out.append(("camera", CONF_CERTAIN, "有相機 EXIF，是拍出來的"))
    elif is_screen_size and e in (".png", ".jpg", ".jpeg", ".webp", ".heic"):
        # 沒有相機資訊 + 尺寸剛好是螢幕 → 截圖。PNG 更強（截圖預設存 PNG）
        conf = CONF_LIKELY if e == ".png" else CONF_GUESS
        if name_says_shot:
            conf = CONF_LIKELY
        out.append(("screenshot", conf,
                    f"沒有相機資訊，尺寸 {width}×{height} 剛好是常見螢幕解析度"))
    elif name_says_shot:
        out.append(("screenshot", CONF_GUESS, "檔名看起來是截圖（只憑檔名，不可靠）"))

    if _MESSENGER.search(nm):
        out.append(("messenger", CONF_GUESS,
                    "檔名是通訊軟體的命名樣式（別人傳來的？只憑檔名）"))
    if encoder and _REENCODED.search(encoder):
        out.append(("reencoded", CONF_LIKELY,
                    f"編碼器是 {encoder}，不是相機原始檔（轉檔或下載的）"))
    if software and re.search(r"(?i)(photoshop|lightroom|gimp|affinity|"
                              r"capture one|luminar|snapseed)", software):
        out.append(("edited", CONF_LIKELY, f"被 {software} 編輯過"))
    if software and re.search(r"(?i)(scan|epson|canoscan|fujitsu|scansnap)",
                              software):
        out.append(("scan", CONF_LIKELY, f"掃描器產生（{software}）"))
    return out


# ================================================================ 地點
def place_grid(lat, lon, step: float = 0.05) -> str:
    """把座標降到格點。

    存格點而不是精確座標：分群只需要「是不是同一個地方」，
    而精確座標是敏感資訊。0.05 度大約 5 公里，夠分「這趟旅行」。
    """
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return ""
    if not (-90 <= la <= 90 and -180 <= lo <= 180) or (la == 0 and lo == 0):
        return ""
    return f"{round(la / step) * step:.2f},{round(lo / step) * step:.2f}"


# ================================================================ 統整
class Extracted:
    """一個檔案萃取出來的東西。"""

    __slots__ = ("capture_time", "capture_src", "device_key", "device_conf",
                 "device_label", "signals")

    def __init__(self):
        self.capture_time: float | None = None
        self.capture_src: str = ""
        self.device_key: str = ""
        self.device_conf: int = 0
        self.device_label: str = ""
        self.signals: list[tuple[str, str, int, str]] = []   # kind,value,conf,source

    def add(self, kind: str, value: str, conf: int, source: str):
        v = _s(value)
        if not v:
            return
        key = (kind, v)
        if any((k, x) == key for k, x, _c, _s2 in self.signals):
            return
        self.signals.append((kind, v, int(conf), source))

    def as_dict(self) -> dict:
        return {"capture_time": self.capture_time, "capture_src": self.capture_src,
                "device_key": self.device_key, "device_conf": self.device_conf,
                "device_label": self.device_label, "signals": list(self.signals)}


def extract(*, name: str = "", ext: str = "", kind: str = "",
            mtime: float | None = None,
            exif: dict | None = None, video_tags: dict | None = None,
            media: dict | None = None, doc: dict | None = None,
            width=None, height=None) -> Extracted:
    """把一個檔案能拿到的分類訊號全部萃出來。

    全部是**純函式**：只吃已經讀到的 metadata，不碰檔案系統，不開檔。
    所以它可以在第①段即時跑，也可以事後拿 `raw_json` 重跑一次補資料
    （見 `scanner.backfill_signals()`）——不用重插硬碟。
    """
    ex = Extracted()
    exif = exif or {}
    video_tags = video_tags or {}
    media = media or {}
    doc = doc or {}

    # ---- 裝置
    dk, dc, dl = device_from_exif(exif)
    if not dk:
        dk, dc, dl = device_from_video(video_tags)
    if dk:
        ex.device_key, ex.device_conf, ex.device_label = dk, dc, dl
        ex.add(KIND_DEVICE, dk, dc, SRC_EXIF if exif else SRC_VIDEO)

    # ---- 拍攝時間：照可信度由高到低試
    for val, src in (
        (exif.get("DateTimeOriginal"), SRC_EXIF),
        (exif.get("SubSecDateTimeOriginal"), SRC_EXIF),
        (exif.get("CreateDate"), SRC_EXIF),
        (video_tags.get("creation_time"), SRC_VIDEO),
        (doc.get("created"), SRC_DOC),
    ):
        t = parse_time(val)
        if t:
            ex.capture_time, ex.capture_src = t, src
            break
    if ex.capture_time is None:
        t = time_from_name(name)
        if t:
            ex.capture_time, ex.capture_src = t, SRC_NAME
    if ex.capture_time is None and mtime:
        # ★ 最後才用 mtime，而且一定要標明來源。
        #   複製／解壓／下載都會改掉它，拿它當「同一批時間」會把
        #   「同一天被複製的」誤認成「同一天拍的」。
        ex.capture_time, ex.capture_src = float(mtime), SRC_MTIME

    # ---- 形態
    has_cam = bool(_s(exif.get("Make")) or _s(exif.get("Model")))
    w = width if width is not None else exif.get("ImageWidth") or media.get("width")
    h = height if height is not None else exif.get("ImageHeight") or media.get("height")
    soft = _s(exif.get("Software") or exif.get("CreatorTool") or doc.get("app"))
    enc = _s(video_tags.get("encoder") or video_tags.get("handler_name"))
    for val, conf, why in form_of(width=w, height=h, has_camera=has_cam, ext=ext,
                                  name=name, software=soft, encoder=enc):
        ex.add(KIND_FORM, val, conf,
               SRC_NAME if conf == CONF_GUESS else SRC_EXIF)

    # ---- 軟體
    if soft:
        ex.add(KIND_APP, soft, CONF_CERTAIN, SRC_EXIF)
    if enc:
        ex.add(KIND_APP, enc, CONF_CERTAIN, SRC_VIDEO)

    # ---- 作者
    for v in (exif.get("Artist"), exif.get("Creator"), exif.get("OwnerName"),
              doc.get("creator"), doc.get("last_modified_by")):
        ex.add(KIND_PERSON, _s(v), CONF_LIKELY, SRC_EXIF)

    # ---- 地點
    g = place_grid(exif.get("GPSLatitude"), exif.get("GPSLongitude"))
    if g:
        ex.add(KIND_PLACE, g, CONF_CERTAIN, SRC_EXIF)

    # ---- 檔名家族
    fam = series_of(name)
    if fam:
        ex.add(KIND_SERIES, fam[0], CONF_GUESS, SRC_NAME)

    # ---- 專輯（音樂）
    for key in ("album", "ALBUM", "TALB"):
        v = _s(video_tags.get(key))
        if v:
            ex.add(KIND_ALBUM, v, CONF_CERTAIN, SRC_VIDEO)
            break
    for key in ("artist", "ARTIST", "album_artist"):
        v = _s(video_tags.get(key))
        if v:
            ex.add(KIND_PERSON, v, CONF_CERTAIN, SRC_VIDEO)
            break

    return ex
