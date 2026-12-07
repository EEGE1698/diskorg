"""smartctl（smartmontools）包裝。

Windows 上讀 SMART 需要**系統管理員權限**，沒有的話 smartctl 會直接說裝置打不開。
程式會偵測並提示，不會靜靜地回報「一切正常」。

外接碟的麻煩：USB 外接盒是一個橋接晶片，SMART 指令要能穿過去才讀得到。
所以這裡會依序輪試好幾種 -d 型別，成功的記在 disk.smart_type，下次直接用。
"""
from __future__ import annotations

import json
import os

from .. import tools
from ..config import IS_WINDOWS, load_settings

# 輪試順序：先試自動，再試最常見的 SATA-over-USB，最後才試冷門橋接晶片
TYPE_CANDIDATES = [
    "auto", "sat", "sat,12", "sat,16",
    "usbjmicron", "usbasm1352r", "usbsunplus", "usbprolific", "usbcypress",
    "nvme", "scsi", "ata",
]

# ★ 只准對「確定是這顆硬碟」的裝置試的型別。
#
# `-d sat,12` 送的是 SCSI ATA PASS-THROUGH(12)，操作碼 0xA1——
# 跟光碟燒錄機的 MMC **BLANK（抹除光碟）** 是同一個操作碼
# （sg3_utils 的 sg_sat_identify 說明文件原文："The SCSI ATA PASS-THROUGH (12)
# command's opcode is 0xa1 and it clashes with the MMC set's BLANK command
# used by cd/dvd writers"）。
# 以前這張清單會對 `smartctl --scan` 列出來的**每一個**裝置輪試，
# USB 外接燒錄機很多就是以 SCSI 裝置出現——裡面放著一片 RW 光碟的話，
# 讀健康數據的動作可能變成抹掉那片光碟。第①段不准寫任何使用者的媒體。
#
# 所以 sat,12 只用在 /dev/pdN（由「這個磁碟區所在的實體碟編號」直接推出來，
# 一定是硬碟，不會是光碟機）；掃描清單裡的其他裝置一律不試。
AUTHORITATIVE_ONLY_TYPES = {"sat,12"}

# 看名字就知道是光碟機的裝置，連試都不要試
_OPTICAL_PREFIXES = ("/dev/sr", "/dev/scd", "/dev/cd", "/dev/dvd")


def _looks_optical(name: str) -> bool:
    n = str(name or "").lower()
    return n.startswith(_OPTICAL_PREFIXES)

_WIN_HINTS = [
    r"%ProgramFiles%\smartmontools\bin\smartctl.exe",
    r"%ProgramFiles(x86)%\smartmontools\bin\smartctl.exe",
    r"%LOCALAPPDATA%\Microsoft\WinGet\Links\smartctl.exe",
    r"C:\Program Files\smartmontools\bin\smartctl.exe",
]


def found() -> str | None:
    override = (load_settings().get("tools", {}) or {}).get("smartctl", "").strip()
    if override:
        return override if os.path.isfile(override) else None
    import shutil
    p = shutil.which("smartctl")
    if p:
        return p
    if IS_WINDOWS:
        import glob
        for pattern in _WIN_HINTS:
            expanded = os.path.expandvars(pattern)
            if "%" in expanded:
                continue
            for hit in sorted(glob.glob(expanded), reverse=True):
                if os.path.isfile(hit):
                    return hit
    return None


def is_admin() -> bool:
    # 判斷與重開都在 winadmin.py（一個地方），這裡只是轉過去。
    from .. import winadmin
    return winadmin.is_admin()


def relaunch_elevated() -> bool:
    """用系統管理員權限重開這個程式。成功送出回 True。

    ★ v0.9.4：以前在這裡組 PowerShell 的 Start-Process（路徑有單引號就壞、
      而且靠工作目錄找程式——系統管理員視窗的工作目錄可能是 System32，
      新視窗一閃就關）。現在統一走 winadmin.relaunch_elevated()。
    """
    from .. import winadmin
    return winadmin.relaunch_elevated()


# ---------------------------------------------------------------- 呼叫
def _run_json(args: list[str], timeout: float = 60.0) -> dict | None:
    exe = found()
    if not exe:
        return None
    code, out, err = tools.run([exe, "-j"] + args, timeout=timeout)
    if not out:
        return None
    try:
        return json.loads(out)
    except Exception:
        return None


def scan_devices() -> list[dict]:
    """smartctl --scan-open：列出它自己找得到的裝置。"""
    data = _run_json(["--scan-open"], timeout=45) or {}
    devs = data.get("devices") or []
    if devs:
        return devs
    data = _run_json(["--scan"], timeout=45) or {}
    return data.get("devices") or []


def read_device(device: str, dtype: str | None = None,
                timeout: float = 60.0) -> dict | None:
    """讀一個裝置的完整 SMART。讀不到回 None。"""
    args = ["-a"]
    if dtype and dtype != "auto":
        args += ["-d", dtype]
    args.append(device)
    data = _run_json(args, timeout=timeout)
    if not data:
        return None
    if not _has_payload(data):
        return None
    return data


def _has_payload(data: dict) -> bool:
    return bool(
        data.get("ata_smart_attributes")
        or data.get("nvme_smart_health_information_log")
        or data.get("smart_status")
        or data.get("power_on_time")
    )


# ---------------------------------------------------------------- 綁定到硬碟
def read_for_disk(d, mount: str | None = None, quiet: bool = False,
                  budget_sec: float = 75.0) -> dict | None:
    """找出這顆登記碟對應的實體裝置並讀 SMART。讀不到回 None。

    budget_sec 是總時間上限。沒有它的話，一個不回應的外接盒最壞會輪試
    12 種 -d 型別 × 45 秒逾時 = 9 分鐘，而畫面上寫的是「先花幾秒讀一下」。
    """
    import time as _time
    if not found():
        return None

    deadline = _time.monotonic() + budget_sec

    from .. import ui
    from ..volumes import list_volumes

    disk_number = None
    ps_serial = ""
    ps_model = ""
    vol = volume_for(d, mount, list_volumes())
    if vol is not None:
        n = vol.extra.get("disk_number")
        disk_number = int(n) if n is not None else None
        ps_serial = (vol.extra.get("disk_serial") or "").strip()
        ps_model = vol.model or ""

    # 候選裝置：先用 Windows 的實體碟編號直接定址（最準），再退回掃描結果
    candidates: list[tuple[str, str | None]] = []
    stored_type = d["smart_type"] or None
    if IS_WINDOWS and disk_number is not None:
        candidates.append((f"/dev/pd{disk_number}", stored_type))
    for dev in scan_devices():
        name = dev.get("name")
        if name and not _looks_optical(name):
            candidates.append((name, stored_type or dev.get("type")))

    tried: set[tuple[str, str | None]] = set()
    for device, first_type in candidates:
        authoritative_dev = (IS_WINDOWS and disk_number is not None
                             and device == f"/dev/pd{disk_number}")
        # 已經知道哪種 -d 有效（存在 disk.smart_type）就不要再輪試整份清單
        if first_type:
            types = [first_type] + [t for t in TYPE_CANDIDATES if t != first_type]
        else:
            types = list(TYPE_CANDIDATES)
        if not authoritative_dev:
            # ★ 不確定是這顆碟的裝置（`--scan` 列出來的其他裝置）：
            #   只用 smartctl 自己判斷的型別（或 auto），**不輪試廠商專用的
            #   pass-through 指令**（usbjmicron／usbsunplus／usbcypress…）。
            #   那些是送給特定橋接晶片的私有指令，送錯對象的後果沒人保證，
            #   而對象可能是你的另一顆資料碟。sat,12 更不行（見上面）。
            types = [t for t in dict.fromkeys([first_type or "auto", "auto"])
                     if t and t not in AUTHORITATIVE_ONLY_TYPES]
        for dtype in types:
            if _time.monotonic() > deadline:
                if not quiet:
                    ui.warn("SMART 讀取超過時間上限，先跳過（外接盒可能不支援傳遞）。")
                return None
            key = (device, dtype)
            if key in tried:
                continue
            tried.add(key)
            remaining = max(5.0, deadline - _time.monotonic())
            data = read_device(device, dtype, timeout=min(45.0, remaining))
            if not data:
                continue
            parsed = parse(data)
            parsed["device"] = device
            parsed["device_type"] = data.get("device", {}).get("type") or dtype
            # /dev/pdN 是從「這個磁碟區所在的實體碟編號」直接推出來的，
            # 是 Windows 上唯一權威的對應。這條路徑不需要再靠型號猜。
            authoritative = (IS_WINDOWS and disk_number is not None
                             and device == f"/dev/pd{disk_number}")
            if authoritative or _matches(parsed, d, ps_serial, ps_model):
                if not quiet:
                    ui.info(f"SMART 來源：{device}"
                            f"（-d {parsed['device_type']}）"
                            f" {parsed.get('model') or ''}")
                return parsed
            # 讀到了但不是這顆碟，繼續找
            break   # 同一個裝置不用再換型別
    return None


def volume_for(d, mount: str | None, volumes: list):
    """這顆登記碟現在是哪一個磁碟區？認不準就回 None。

    ★ 有掛載點就**只認掛載點**（呼叫端在掃描流程裡已經驗過那個掛載點上的
      就是這顆碟）。以前是「卷序號相同 或 掛載點相同，取第一個」——
      克隆碟或 exFAT 撞號（同一個卷序號）同時插著時，列表裡排前面的那顆
      會被拿去讀 SMART，/dev/pdN 又被當成權威來源直接採用：
      **A 碟的健康數據記到 B 碟名下**，一顆正在壞的碟可能被記成「良好」。
    沒有掛載點時才退回卷序號，而且要**剛好一個**磁碟區符合才算。
    """
    if mount:
        want = str(mount).rstrip("\\/").lower()
        for vol in volumes:
            if str(vol.mount).rstrip("\\/").lower() == want:
                return vol
        return None
    serial = d["volume_serial"] if d is not None else None
    if not serial:
        return None
    hits = [v for v in volumes if v.serial and v.serial == serial]
    return hits[0] if len(hits) == 1 else None


def _matches(parsed: dict, d, ps_serial: str, ps_model: str) -> bool:
    """判斷讀到的裝置是不是這顆登記碟。寧可錯過也不要張冠李戴。

    最重要的一條：**序號矛盾就是硬否決，不准往下掉到型號比對。**

    舊版寫成「序號比不上就試型號＋容量」，於是兩顆同型號同容量的碟
    （買一對同款 4TB 外接碟很常見）一定互相命中。後果是 A 碟存進 B 碟的
    SMART 數值，趨勢比對還會拿 B 的乾淨數字跟 A 的舊快照比——
    待處理磁區從 4 變成 0 不會觸發任何警告，正在壞的碟被報成「良好」。
    這比讀不到危險得多。
    """
    s = _norm(parsed.get("serial"))
    known = [_norm(x) for x in (d["smart_serial"], ps_serial) if _norm(x)]

    if s and known:
        # 兩邊都有序號 → 只認序號，對不上就是不同顆碟，不再往下猜
        return any(s == k or s == _swap_pairs(k) or _swap_pairs(s) == k
                   for k in known)

    if s and not known:
        # 第一次檢查、還沒有已知序號可比。
        # 這裡刻意**不**允許只靠型號＋容量認：你有可能同時插著兩顆
        # 同型號同容量的碟，猜錯就是把 A 的健康數據記到 B 頭上。
        # 真正安全的第一次綁定走的是 read_for_disk 裡的 /dev/pdN 權威路徑
        # （由這個磁碟區所在的實體碟編號直接推出來）。
        # 那條路走不通時，寧可回報「讀不到」也不要猜。
        return False

    # 對方連序號都拿不到 → 不認，寧可回報讀不到
    return False


def _model_and_cap_match(parsed: dict, d, ps_model: str) -> bool:
    cap = parsed.get("capacity_bytes") or 0
    dcap = d["capacity_bytes"] or 0
    model_ok = bool(ps_model) and _norm(ps_model) in _norm(parsed.get("model") or "")
    # 容差收到 1%：4TB 的 5% 是 200GB，同級距的不同碟一定都落在範圍內
    cap_ok = bool(cap and dcap and abs(cap - dcap) / max(cap, dcap) < 0.01)
    return model_ok and cap_ok


def _norm(s) -> str:
    return "".join(ch for ch in str(s or "") if ch.isalnum()).upper()


def _swap_pairs(s: str) -> str:
    """Windows 對某些 ATA 碟會把序號的相鄰字元對調，這裡還原回去比對。"""
    out = []
    for i in range(0, len(s) - 1, 2):
        out.append(s[i + 1])
        out.append(s[i])
    if len(s) % 2:
        out.append(s[-1])
    return "".join(out)


# ---------------------------------------------------------------- 解析
# ATA 屬性代號 -> 我們的欄位名
ATA_MAP = {
    5: "reallocated",
    10: "spin_retry",
    187: "reported_uncorrect",
    188: "command_timeout",
    193: "load_cycles",
    196: "realloc_events",
    197: "pending",
    198: "uncorrectable",
    199: "crc_errors",
    4: "start_stops",
    9: "power_on_hours",
    12: "power_cycles",
}
SSD_LIFE_IDS = (177, 231, 233, 202)


def parse(data: dict) -> dict:
    out: dict = {
        "model": data.get("model_name") or data.get("scsi_model_name"),
        "serial": data.get("serial_number"),
        "firmware": data.get("firmware_version"),
        "rotation_rpm": data.get("rotation_rate"),
        "capacity_bytes": (data.get("user_capacity") or {}).get("bytes"),
        "smart_supported": _b((data.get("smart_support") or {}).get("available")),
        "smart_ok": _b((data.get("smart_status") or {}).get("passed")),
        "power_on_hours": (data.get("power_on_time") or {}).get("hours"),
        "power_cycles": data.get("power_cycle_count"),
        "temperature_c": (data.get("temperature") or {}).get("current"),
        "raw_json": None,
    }

    attrs = ((data.get("ata_smart_attributes") or {}).get("table")) or []
    by_id = {}
    for a in attrs:
        aid = a.get("id")
        if aid is None:
            continue
        by_id[aid] = a
        key = ATA_MAP.get(aid)
        if key and out.get(key) is None:
            out[key] = _raw(a, aid)

    # 這幾個上面的 top-level 欄位比屬性表可靠，已經有值就不覆蓋
    for aid, key in ((9, "power_on_hours"), (12, "power_cycles")):
        if out.get(key) is None and aid in by_id:
            out[key] = _raw(by_id[aid], aid)

    if out.get("temperature_c") is None:
        for aid in (194, 190):
            if aid in by_id:
                out["temperature_c"] = _raw(by_id[aid], aid)
                break

    for aid in SSD_LIFE_IDS:
        if aid in by_id:
            v = by_id[aid].get("value")     # 正規化值就是剩餘壽命百分比
            if isinstance(v, int) and 0 <= v <= 100:
                out["ssd_life_pct"] = v
                break

    # NVMe
    nvme = data.get("nvme_smart_health_information_log")
    if nvme:
        out["power_on_hours"] = nvme.get("power_on_hours", out.get("power_on_hours"))
        out["power_cycles"] = nvme.get("power_cycles", out.get("power_cycles"))
        out["media_errors"] = nvme.get("media_errors")
        out["unsafe_shutdowns"] = nvme.get("unsafe_shutdowns")
        pu = nvme.get("percentage_used")
        if isinstance(pu, int):
            out["ssd_life_pct"] = max(0, 100 - pu)
        if out.get("temperature_c") is None:
            out["temperature_c"] = nvme.get("temperature")
        if nvme.get("critical_warning"):
            out["smart_ok"] = 0

    # 低於門檻的預警屬性（prefail），直接視為失敗
    for a in attrs:
        flags = a.get("flags") or {}
        thresh = (a.get("thresholds") or {}).get("value")
        val = a.get("value")
        if (flags.get("prefailure") and isinstance(val, int)
                and isinstance(thresh, int) and thresh > 0 and val <= thresh):
            out["smart_ok"] = 0

    out["raw_json"] = json.dumps(_slim(data), ensure_ascii=False)[:60000]
    return out


def _slim(data: dict) -> dict:
    keep = ("device", "model_name", "serial_number", "firmware_version",
            "user_capacity", "rotation_rate", "smart_status", "power_on_time",
            "power_cycle_count", "temperature", "ata_smart_attributes",
            "nvme_smart_health_information_log", "ata_smart_error_log",
            "smartctl")
    return {k: data[k] for k in keep if k in data}


def _raw(attr: dict, aid: int) -> int | None:
    raw = attr.get("raw") or {}
    v = raw.get("value")
    if not isinstance(v, int):
        return None
    # 溫度／逾時等屬性會把好幾個數字塞在同一個 raw 裡，取字串的第一個數字比較準
    if aid in (194, 190, 188):
        s = str(raw.get("string") or "")
        num = ""
        for ch in s:
            if ch.isdigit():
                num += ch
            elif num:
                break
        if num:
            try:
                return int(num)
            except ValueError:
                pass
        return v & 0xFF if aid in (194, 190) else v
    return v


def _b(v) -> int | None:
    if v is None:
        return None
    return 1 if v else 0
