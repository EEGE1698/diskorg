"""路徑常數、設定檔載入、Windows 長路徑處理。

設定檔在 config/settings.json，改完存檔即生效（下次啟動）。
所有預設值都寫在下面 DEFAULTS，缺哪一項就用預設，不會壞。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

# ---------------------------------------------------------------- 專案路徑
ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
THUMB_DIR = DATA_DIR / "thumbs"
EXPORT_DIR = ROOT / "exports"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "catalog.db"
# 編目自己的備份（規格 v3 §16）。
# 規格 §4 說「沒有備份 → 目錄是唯一的記錄」，而那份記錄就是上面那個
# catalog.db，放在系統碟上。它掛掉，媒體池那幾顆不備份的碟上曾經有什麼
# 就再也查不到——§4 的要求在實務上會變成空的。
BACKUP_DIR = DATA_DIR / "backups"

SETTINGS_PATH = CONFIG_DIR / "settings.json"
EXCLUDE_RULES_PATH = CONFIG_DIR / "exclude_rules.txt"
KEYWORD_RULES_PATH = CONFIG_DIR / "keyword_rules.txt"

IS_WINDOWS = os.name == "nt"


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, DATA_DIR, THUMB_DIR, EXPORT_DIR, LOG_DIR, BACKUP_DIR):
        d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 預設設定
DEFAULTS: dict = {
    "scan": {
        # 每處理幾個檔案寫一次 DB（越小越耐斷，越大越快）
        "commit_every": 200,
        # 這些資料夾名稱整個跳過（不分大小寫）
        "skip_dir_names": [
            "$RECYCLE.BIN",
            "System Volume Information",
            "$SysReset",
            "Recovery",
            "Config.Msi",
            "found.000",
            "@eaDir",
            ".Trash-1000",
            "#recycle",
        ],
        # 這些副檔名不編目（系統垃圾）
        "skip_extensions": [".sys", ".swp", ".tmp", ".part", ".crdownload"],
        # 小於這個大小的檔案仍編目，但不做重量級探測（縮圖／ffprobe）
        # 走訪的批次是 commit_every 的幾倍。走訪只讀目錄資訊，很輕，
        # 批次大一點比較快；探測每筆都是重活，用 commit_every 本身。
        "walk_batch_multiplier": 5,
        # 探測完之後，mtime 在這麼多秒內的檔案要再 stat 一次確認它不是
        # 正在被寫入（下載中、日誌檔）。exFAT 的 mtime 只有 2 秒精度，
        # 所以要比它大一些。0 = 關掉這道檢查（不建議）。
        "settle_seconds": 8,
        "probe_min_bytes": 0,
        # 掃描時是否跟隨捷徑／連結（建議 false，避免無限迴圈）
        "follow_links": False,
    },
    "hash": {
        # 快速雜湊：頭 / 中 / 尾 各取這麼多 MB
        "quick_chunk_mb": 1,
        # 小於這個大小的檔案直接算全檔雜湊（反正很快）
        "full_hash_below_mb": 8,
        "algorithm": "blake2b",
    },
    "thumbs": {
        "enabled": True,
        "max_edge": 512,
        "jpeg_quality": 78,
        # 影片抽幾張做聯絡表（給之後的 VLM 用）
        "video_frames": 4,
        # 大於這個大小的影片才抽縮圖（避免一堆小片段浪費時間）
        "video_min_mb": 20,
    },
    "archive": {
        "enabled": True,
        # 壓縮檔大於這個大小就跳過目錄表讀取（避免超久）。單位是 GiB（1024³）
        "max_size_gib": 50,
        # 目錄表超過這麼多筆就只存前 N 筆（避免 DB 爆炸）
        "max_entries": 20000,
    },
    "probe": {
        "ffprobe": True,
        "exif": True,
        "office": True,
    },
    "policy": {
        # §6 媒體池（exFAT）的檔案大小地板。單位 MiB（1024²）
        "media_pool_floor_mib": 100,
        # §5 關鍵字指定的目標碟容量級距。
        #
        # 單位一律是 GiB（1024³），不是硬碟包裝上寫的 GB（1000³）。
        # 這件事一定要講清楚：廠商標的「500GB」= 500×10^9 bytes = 465.7 GiB。
        # 一邊寫 500 一邊用 1024³ 去算的話，這顆碟會落在級距外，
        # 關鍵字指定規則就找不到目標碟。
        #
        # 410～560 GiB 對應到包裝上的約 440～601 GB，
        # 涵蓋所有標示 500GB 的碟（實際 465.7 GiB）。
        "keyword_tier_min_gib": 410,
        "keyword_tier_max_gib": 560,
        # §3 目錄深度上限
        "max_depth": 3,
    },
    "tools": {
        # 留空 = 自動從 PATH 找。找不到時可在這裡填絕對路徑，例如：
        # "ffprobe": "C:\\\\ffmpeg\\\\bin\\\\ffprobe.exe"
        "ffprobe": "",
        "ffmpeg": "",
        "exiftool": "",
        "sevenzip": "",
        "smartctl": "",
    },
    "health": {
        # 掃描前自動讀一次 SMART（幾秒鐘，碟反正已經插著）
        "auto_check_before_scan": True,
        # Windows 事件記錄往回看幾天
        "event_days": 180,
        # 判定為「危險」時，掃描前先問一次要不要繼續
        "warn_before_scan_on_danger": True,
    },
    # 編目自己的備份（規格 v3 §16）
    "backup": {
        # 每次掃描開始前備份一次。
        # 時機刻意是「開始前」而不是「結束後」：掃描是唯一會大量改動編目、
        # 又唯一可能因為拔碟／斷電而中途失敗的操作。壞掉之前那一份才有價值。
        "before_scan": True,
        # 每顆碟走訪完也備份一次（一顆一顆掃的話，中途壞掉不用全部重來）
        "after_each_disk": True,
        # 保留最近幾份（另外每個月固定留一份，不受這個數字影響）
        "keep_recent": 6,
        # 第二份備份要放的資料夾。留空 = 只放在本機 data/backups。
        # ★ 強烈建議填一顆外接碟上的路徑：只放本機的話，
        #   系統碟掛掉時編目與備份一起沒了，等於沒有備份。
        "second_copy_dir": "",
        # 第二份位置的識別碼（v0.9.2）。選碟時自動產生，同一個碼寫在那個資料夾的
        # diskorg_第二份備份位置.json 裡；兩邊對得上才會放第二份、才會整理舊備份。
        # 不要手動改——要換位置請用「設定 → 編目備份的第二份」。
        "second_copy_id": "",
    },
}

_settings_cache: dict | None = None


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# 設定驗證表：欄位 -> (型別, 最小, 最大)
_SPEC = {
    ("scan", "commit_every"): (int, 1, 100000),
    ("scan", "walk_batch_multiplier"): (int, 1, 100),
    ("scan", "settle_seconds"): ((int, float), 0, 600),
    ("scan", "skip_dir_names"): (list, None, None),
    ("scan", "skip_extensions"): (list, None, None),
    ("scan", "probe_min_bytes"): (int, 0, None),
    ("scan", "follow_links"): (bool, None, None),
    ("hash", "quick_chunk_mb"): (int, 1, 1024),
    ("hash", "full_hash_below_mb"): (int, 0, 102400),
    ("hash", "algorithm"): (str, None, None),
    ("thumbs", "enabled"): (bool, None, None),
    ("thumbs", "max_edge"): (int, 32, 4096),
    ("thumbs", "jpeg_quality"): (int, 1, 100),
    ("thumbs", "video_frames"): (int, 1, 16),
    ("thumbs", "video_min_mb"): (int, 0, None),
    ("archive", "enabled"): (bool, None, None),
    ("archive", "max_size_gib"): ((int, float), 0, None),
    ("archive", "max_entries"): (int, 0, 1000000),
    ("probe", "ffprobe"): (bool, None, None),
    ("probe", "exif"): (bool, None, None),
    ("probe", "office"): (bool, None, None),
    ("policy", "media_pool_floor_mib"): (int, 0, None),
    ("policy", "keyword_tier_min_gib"): ((int, float), 0, None),
    ("policy", "keyword_tier_max_gib"): ((int, float), 0, None),
    ("policy", "max_depth"): (int, 1, 10),
    ("health", "auto_check_before_scan"): (bool, None, None),
    ("health", "event_days"): (int, 1, 3650),
    ("health", "warn_before_scan_on_danger"): (bool, None, None),
    ("backup", "before_scan"): (bool, None, None),
    ("backup", "after_each_disk"): (bool, None, None),
    ("backup", "keep_recent"): (int, 1, 200),
    ("backup", "second_copy_dir"): (str, None, None),
    ("backup", "second_copy_id"): (str, None, None),
}

_ALGOS = ("blake2b", "sha256", "md5")

# 舊鍵名 -> 新鍵名。舊設定檔照樣能用，不會噴一堆「不認得的欄位」。
_RENAMES = {
    ("archive", "max_size_gb"): ("archive", "max_size_gib"),
    ("policy", "media_pool_floor_mb"): ("policy", "media_pool_floor_mib"),
    ("policy", "keyword_tier_min_gb"): ("policy", "keyword_tier_min_gib"),
    ("policy", "keyword_tier_max_gb"): ("policy", "keyword_tier_max_gib"),
}


def validate_settings(cfg: dict) -> tuple[dict, list[str]]:
    """檢查設定值，回傳 (修正後的設定, 問題清單)。

    壞掉的設定要在啟動時就講出來並改回安全值，不能等到掃到一半才炸——
    那時候可能已經跑了好幾個小時。修正一律往安全的方向靠。
    """
    problems: list[str] = []
    out = copy.deepcopy(cfg)

    # 先把舊鍵名搬到新鍵名（單位正名：GB→GiB、MB→MiB）
    for (osec, okey), (nsec, nkey) in _RENAMES.items():
        body = out.get(osec)
        if isinstance(body, dict) and okey in body:
            val = body.pop(okey)
            target = out.setdefault(nsec, {})
            if isinstance(target, dict) and nkey not in target:
                target[nkey] = val

    for (section, key), (typ, lo, hi) in _SPEC.items():
        if not isinstance(out.get(section), dict):
            out[section] = copy.deepcopy(DEFAULTS.get(section, {}))
            problems.append(f"設定區段 [{section}] 不見了或型別不對，已還原預設")
            continue
        if key not in out[section]:
            out[section][key] = DEFAULTS[section][key]
            continue
        v = out[section][key]
        if typ is bool:
            # bool 要先判：Python 的 bool 是 int 的子類別
            if not isinstance(v, bool):
                out[section][key] = DEFAULTS[section][key]
                problems.append(
                    f"{section}.{key} 必須是 true/false（收到 {v!r}），"
                    f"已還原成 {DEFAULTS[section][key]}")
            continue
        if typ is list:
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                out[section][key] = list(DEFAULTS[section][key])
                problems.append(f"{section}.{key} 必須是字串清單，已還原預設")
            continue
        if isinstance(v, bool) or not isinstance(v, typ):
            out[section][key] = DEFAULTS[section][key]
            problems.append(f"{section}.{key} 型別不對（收到 {v!r}），"
                            f"已還原成 {DEFAULTS[section][key]}")
            continue
        if lo is not None and v < lo:
            out[section][key] = lo
            problems.append(f"{section}.{key} = {v} 太小，已改成下限 {lo}")
        elif hi is not None and v > hi:
            out[section][key] = hi
            problems.append(f"{section}.{key} = {v} 太大，已改成上限 {hi}")

    algo = out.get("hash", {}).get("algorithm")
    if algo not in _ALGOS:
        out["hash"]["algorithm"] = DEFAULTS["hash"]["algorithm"]
        problems.append(f"hash.algorithm = {algo!r} 不支援"
                        f"（只能是 {'/'.join(_ALGOS)}），已還原")

    pol = out.get("policy", {})
    a, b = pol.get("keyword_tier_min_gib"), pol.get("keyword_tier_max_gib")
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a > b:
        pol["keyword_tier_min_gib"], pol["keyword_tier_max_gib"] = b, a
        problems.append(f"關鍵字級距的下限 {a} 大於上限 {b}，已對調")

    for name, path in (out.get("tools", {}) or {}).items():
        if path and not os.path.isfile(path):
            problems.append(f"tools.{name} 指向的檔案不存在：{path}（改用自動搜尋）")

    known = {k for k in _SPEC}
    for section, body in out.items():
        if section.startswith("_"):
            continue
        if section not in DEFAULTS:
            problems.append(f"設定裡有不認得的區段 [{section}]，已忽略")
            continue
        if not isinstance(body, dict) or section == "tools":
            continue
        for key in body:
            if (section, key) not in known:
                problems.append(f"設定裡有不認得的欄位 {section}.{key}，已忽略")

    return out, problems


# 上一次讀設定檔時有沒有解析失敗。失敗的話，那個檔案裡是使用者手打的內容，
# **只是格式錯了**（最常見：Windows 路徑的反斜線沒寫成兩個），不是垃圾。
_load_error: str | None = None


def settings_load_error() -> str | None:
    return _load_error


def load_settings(reload: bool = False) -> dict:
    global _settings_cache, _load_error
    if _settings_cache is not None and not reload:
        return _settings_cache
    user = {}
    _load_error = None
    hint = ""
    if SETTINGS_PATH.exists():
        try:
            # utf-8-sig：用記事本存檔會加 BOM，純 utf-8 讀會讓 json.loads 直接失敗
            user = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(user, dict):
                raise ValueError("最外層不是 { … }")
        except Exception as e:  # 設定檔壞掉不該讓程式起不來
            user = {}
            _load_error, hint = explain_text_file_error(e)
    merged, problems = validate_settings(_deep_merge(DEFAULTS, user))
    if _load_error:
        # ★ 以前這件事只印在 stderr，畫面上一閃就過；接著任何一個設定選單
        #   存檔，就會把**預設值**寫回去蓋掉使用者的檔案（連同裡面的
        #   second_copy_dir、工具路徑）。現在要讓啟動畫面看得到，
        #   而且 save_settings() 會先把原檔另存起來。
        # ★ v0.9.5（第 13 輪審查）：以前印的是 Python 的原文
        #   （'utf-8' codec can't decode byte 0xb3…），看不出要怎麼修；
        #   也沒說「用預設值」的後果——編目備份的第二份這次是關的。
        problems[0:0] = [
            f"設定檔讀不懂：{_load_error}。這次先全部用預設值——"
            "編目備份的第二份這次不會放（掃描時只備份在本機）",
        ] + ([hint] if hint else []) + [
            "原檔沒有被改。在「設定」選單存檔的話，原檔會先另存成 settings.讀不懂_<時間>.json",
        ]
    merged["_problems"] = problems
    _settings_cache = merged
    return _settings_cache


def explain_text_file_error(e: BaseException, name: str = "config\\settings.json") -> tuple[str, str]:
    """使用者自己會用記事本改的檔案讀不懂時：(原因, 怎麼修)，給人看的中文。"""
    if isinstance(e, UnicodeDecodeError):
        return ("不是 UTF-8 編碼（多半是用記事本另存新檔時，編碼選了「ANSI」）",
                f"修法：用記事本打開 {name} →「檔案」→「另存新檔」→ 下面的「編碼」選「UTF-8」"
                "→ 存檔，再重開程式")
    if isinstance(e, json.JSONDecodeError):
        return (f"第 {e.lineno} 行第 {e.colno} 個字附近的格式不對",
                "常見原因：少了逗號或引號、最後一項後面多了逗號、路徑裡的 \\ 要寫成 \\\\。"
                "改不回來的話，把這個檔案改名，程式會重建一份預設的")
    if isinstance(e, OSError):
        return (f"讀不到這個檔案（{e.strerror or e}）",
                "多半是被別的程式開著，或沒有權限。關掉其他程式再開一次")
    if isinstance(e, ValueError):
        return (str(e), "")
    return (f"{type(e).__name__}: {e}", "")


def save_settings(settings: dict) -> None:
    """原子寫入：先寫暫存檔再換掉，斷電也不會留下半毀的 JSON。

    ★ 蓋掉之前，舊檔一律先留一份：
      * 正常的舊檔 → settings.json.bak（每次覆蓋，只留上一版）
      * 讀不懂的舊檔 → settings.讀不懂_<時間>.json（每次都新的一份，不覆蓋）
        那裡面是使用者手打、只是格式錯了的內容，被預設值蓋掉就找不回來了。
    """
    global _settings_cache, _load_error
    ensure_dirs()
    if SETTINGS_PATH.exists():
        try:
            import shutil as _sh
            if _load_error:
                from datetime import datetime as _dt
                keep = SETTINGS_PATH.with_name(
                    f"settings.讀不懂_{_dt.now():%Y%m%d_%H%M%S}.json")
                _sh.copy2(SETTINGS_PATH, keep)
            else:
                _sh.copy2(SETTINGS_PATH, SETTINGS_PATH.with_suffix(".json.bak"))
        except OSError:
            pass
    clean = {k: v for k, v in settings.items() if not str(k).startswith("_")}
    tmp = SETTINGS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)
    _load_error = None
    _settings_cache = settings


def write_default_settings_if_missing() -> None:
    ensure_dirs()
    if not SETTINGS_PATH.exists():
        SETTINGS_PATH.write_text(
            json.dumps(DEFAULTS, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------- 長路徑
def long_path(path) -> str:
    r"""Windows 上加 \\?\ 前綴，突破 260 字元限制。

    中文檔名很容易撞到 260，這個一定要用。非 Windows 直接原樣回傳。

    絕對路徑刻意「不」走 os.path.abspath / normpath：
    那兩個在 Windows 上會呼叫 GetFullPathNameW，而它的正規化會把每一段結尾的
    空白與句點吃掉（`專輯名 ` → `專輯名`、`v1.0.` → `v1.0`）。這種名字在
    NTFS/exFAT 上完全合法，常見於從 macOS/Linux 複製過來或解壓縮產生的資料夾。
    路徑被改掉之後 scandir 會找不到，整個子樹會安靜地從編目裡消失——
    而 \\?\ 前綴的用途本來就是「跳過正規化」，先 abspath 等於自我抵銷。
    """
    p = str(path)
    if not IS_WINDOWS:
        return p
    if p.startswith("\\\\?\\"):
        return p
    if not os.path.isabs(p):
        p = os.path.abspath(p)      # 只有相對路徑才需要靠 CWD 補全
    p = p.replace("/", "\\")        # \\?\ 只認反斜線
    if p.startswith("\\\\"):        # UNC \\server\share
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def strip_long_prefix(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path
