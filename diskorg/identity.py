"""磁碟身分指紋與掃描期間的持續驗證。

為什麼需要這個：

    A 碟 = E:  →  開始掃描  →  USB 線被碰到  →  A 碟斷線
              →  Windows 釋放 E:  →  B 碟剛好被掛成 E:
              →  掃描器繼續讀 E:\\...  →  B 碟的檔案寫進 A 碟的 disk_id

掃描開始前驗一次身分是不夠的。碟機代號是作業系統隨時可以回收再發的資源，
而外接碟的線材接觸不良是常態不是例外。所以身分要**全程持續驗證**。

指紋用四個東西，任何一個對不上就停：

  volume_guid    Windows 給每個磁碟區的 GUID（\\?\\Volume{...}\\）。最可靠的一個：
                 它不隨碟機代號變動，而且複製碟被插上時 Windows 會因為
                 磁碟簽章衝突而重新簽章，通常會得到不同的 GUID。
  volume_serial  卷序號。格式化會變，克隆碟會相同，所以不能單獨用。
  disk_serial    實體碟的序號（Get-Disk 給的）。USB 外接盒可能不傳，有就用。
  capacity       容量。粗，但撞號時往往是唯一的差異。

規則：**只要有任何一個「兩邊都有值」的欄位對不上，就判定身分改變。**
沒有值的欄位不參與判斷（外接盒不傳序號很常見，不能因此就拒絕）。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

from .config import IS_WINDOWS

# 判定結果
OK = "ok"
OFFLINE = "offline"           # 掛載點不見了 / 讀不到
CHANGED = "identity_changed"  # 掛載點還在，但已經不是同一顆碟
UNKNOWN = "identity_unknown"  # 該有的識別欄位這一刻讀不到 → 不准當成通過


class DiskVanished(Exception):
    """掃描途中碟不見了。"""


class DiskIdentityUnknown(Exception):
    """這一刻無法確認身分（該有的識別欄位讀不到）。

    跟 DiskIdentityChanged 不同：那個是「確定換碟了」，這個是「不知道」。
    處理方式一樣保守——停下來、不要寫入——但訊息要講清楚，
    因為多半只是碟忙一下，重試就會過。
    """


class DiskIdentityChanged(Exception):
    """掃描途中掛載點被另一顆碟接管。這是最危險的一種，絕不能繼續寫入。"""


@dataclass
class Fingerprint:
    volume_guid: str = ""
    volume_serial: str = ""
    disk_serial: str = ""
    filesystem: str = ""
    capacity_bytes: int = 0
    label: str = ""
    dev_id: int = 0        # os.stat().st_dev。Windows 上這是卷序號，
                           # 換一顆碟就會變，而且不需要列舉磁碟區就拿得到。
    fallback: bool = False # True = 列舉不到磁碟區，只靠檔案系統本身認
    extra: dict = field(default_factory=dict)

    def describe(self) -> str:
        bits = []
        if self.volume_guid:
            bits.append(f"GUID={self.volume_guid[:20]}…")
        if self.volume_serial:
            bits.append(f"卷序號={self.volume_serial}")
        if self.disk_serial:
            bits.append(f"碟序號={self.disk_serial}")
        if self.capacity_bytes:
            from .ui import fmt_size
            bits.append(fmt_size(self.capacity_bytes))
        return "  ".join(bits) or "（沒有任何可比對的識別資訊）"


# ---------------------------------------------------------------- 取得指紋
def volume_guid_for(mount: str) -> str:
    r"""Windows：取得 \\?\Volume{GUID}\ 路徑。拿不到回空字串。"""
    if not IS_WINDOWS:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetVolumeNameForVolumeMountPointW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        k32.GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL
        root = mount if mount.endswith("\\") else mount + "\\"
        buf = ctypes.create_unicode_buffer(64)
        if k32.GetVolumeNameForVolumeMountPointW(root, buf, 64):
            return buf.value or ""
    except Exception:
        pass
    return ""


def patrol_can_read(field: str) -> bool:
    """巡檢（probe_mount）在這個平台讀不讀得到這個識別欄位？

    這個函式存在的理由：**不可以要求一個本來就讀不到的欄位**，
    也**不可以把讀不到的欄位當成沒問題**。兩件事要分開講清楚：

      disk_serial —— 要跑 PowerShell 才拿得到，而巡檢刻意不跑（那會把掃描
                     拖垮，見 probe_mount 的說明）。所以巡檢**永遠**讀不到它，
                     拿它當基準是自欺欺人：compare() 的「兩邊都有值才比」
                     會讓它每次都被跳過。
      Windows 以外 —— probe_mount 只拿得到 st_dev 與容量，GUID 與卷序號
                     本來就不存在，不能因此拒絕開始掃描。
    """
    if field == "disk_serial":
        return False
    if not IS_WINDOWS:
        return False
    return field in ("volume_guid", "volume_serial")


def _dev_id(path: str) -> int:
    try:
        return int(os.stat(path).st_dev)
    except OSError:
        return 0


def probe_mount(mount: str) -> "Fingerprint | None":
    r"""只用 Win32 直接讀這一個掛載點的身分。掛載點不在回 None。

    為什麼要有這個：原本 snapshot() 是呼叫 list_volumes()，而那條路
    每次都會順便跑 PowerShell（Get-Partition / Get-Disk / Get-PhysicalDisk，
    逾時 25 秒）去補型號與實體碟序號。守衛每 3 秒 check 一次、每批 commit
    前還要再 force 一次——等於掃描全程每幾秒就開一個 PowerShell 行程列舉
    所有磁碟。外接碟掃描時這條很容易逾時，於是：

      (a) 走訪被拖到幾乎停擺；
      (b) 更糟——逾時就退回「只有 st_dev」的 fallback 指紋，
          而 compare() 的規則是「兩邊都有值才比」，
          於是 GUID 跟卷序號**完全不比**。v0.4 加的 GUID 防護
          正好在最需要它的時候失效。

    這裡改成三個便宜的 Win32 呼叫，不開行程、不碰 PowerShell：
      GetVolumeNameForVolumeMountPointW → GUID
      GetVolumeInformationW             → 卷序號 + 檔案系統 + 標籤
      GetDiskFreeSpaceExW               → 容量
    加上 os.stat().st_dev。實體碟序號（disk_serial）拿不到，
    但那本來就是登記時抓一次存起來的，巡檢不需要重抓。
    """
    try:
        if not os.path.isdir(mount):
            return None
    except OSError:
        return None

    root = mount if mount.endswith(("\\", "/")) else mount + os.sep
    fp = Fingerprint(dev_id=_dev_id(mount))
    # GUID 的查詢放在平台分支**之前**：production 是 Windows，
    # 而在 Windows 以外 volume_guid_for() 本來就回空字串，行為不變。
    # 好處是這一行成為所有平台共用的單一入口，測試才有辦法替換它去
    # 真正跑到「GUID 不符」那條路——不然那段程式永遠只能靠讀的。
    fp.volume_guid = volume_guid_for(root) or volume_guid_for(mount)

    if not IS_WINDOWS:
        # 開發／測試環境：st_dev + 容量就是全部能拿到的東西
        try:
            import shutil as _sh
            fp.capacity_bytes = int(_sh.disk_usage(mount).total)
        except OSError:
            pass
        return fp

    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    try:
        k32.GetVolumeInformationW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
        k32.GetVolumeInformationW.restype = wintypes.BOOL
        name_buf = ctypes.create_unicode_buffer(261)
        fs_buf = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD(0)
        mc = wintypes.DWORD(0)
        fl = wintypes.DWORD(0)
        if k32.GetVolumeInformationW(root, name_buf, 261, ctypes.byref(serial),
                                     ctypes.byref(mc), ctypes.byref(fl),
                                     fs_buf, 261):
            s = serial.value & 0xFFFFFFFF
            fp.volume_serial = f"{(s >> 16) & 0xFFFF:04X}-{s & 0xFFFF:04X}"
            fp.filesystem = fs_buf.value or ""
            fp.label = name_buf.value or ""
    except Exception:
        pass

    try:
        k32.GetDiskFreeSpaceExW.argtypes = [
            wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong)]
        k32.GetDiskFreeSpaceExW.restype = wintypes.BOOL
        total = ctypes.c_ulonglong(0)
        free = ctypes.c_ulonglong(0)
        avail = ctypes.c_ulonglong(0)
        if k32.GetDiskFreeSpaceExW(root, ctypes.byref(avail),
                                   ctypes.byref(total), ctypes.byref(free)):
            fp.capacity_bytes = int(total.value)
    except Exception:
        pass

    return fp


def from_volume(vol) -> Fingerprint:
    """從一個已偵測到的 Volume 做出指紋。"""
    return Fingerprint(
        volume_guid=volume_guid_for(vol.mount),
        volume_serial=vol.serial or "",
        disk_serial=str(vol.extra.get("disk_serial") or ""),
        filesystem=vol.filesystem or "",
        capacity_bytes=int(vol.capacity_bytes or 0),
        label=vol.label or "",
        dev_id=_dev_id(vol.mount),
    )


def from_disk_row(d) -> Fingerprint:
    """從資料庫裡登記的資料做出指紋。"""
    def _g(key, default=""):
        try:
            v = d[key]
        except (KeyError, IndexError, TypeError):
            return default
        return v if v is not None else default

    return Fingerprint(
        volume_guid=_g("volume_guid"),
        volume_serial=_g("volume_serial"),
        disk_serial=_g("disk_serial"),
        filesystem=_g("filesystem"),
        capacity_bytes=int(_g("capacity_bytes", 0) or 0),
        label=_g("volume_label"),
    )


def snapshot(mount: str, full: bool = False):
    """重新讀取這個掛載點現在的指紋。掛載點不在就回 None。

    預設走 probe_mount()：三個 Win32 呼叫，不開行程。掃描守衛用這條。
    `full=True` 才走 list_volumes()（含 PowerShell），因為只有那條拿得到
    實體碟序號。登記、重新綁定這種一次性的動作才需要。

    ★ 這裡以前有一個很危險的退路：列舉失敗就回一個只有 st_dev 的
      fallback 指紋。因為 compare() 只比「兩邊都有值」的欄位，
      fallback 的 GUID 與卷序號都是空的 → 這兩項完全不比 →
      整個 GUID 防護在列舉失敗時自動消失。而列舉失敗最常發生的時機，
      正是外接碟忙碌／USB 不穩的時候，也就是最需要防護的時候。
      現在 probe_mount() 不靠列舉，拿不到 GUID 就是真的拿不到，
      compare() 會把它當成「該有卻沒有」而拒絕通過（見 compare）。
    """
    # 要省的是 Windows 上那條會開 PowerShell 的列舉。POSIX 的列舉只是
    # 讀 /proc 與 stat，本來就便宜，而且開發／測試環境靠的就是它，
    # 所以非 Windows 一律走列舉那條。
    if full or not IS_WINDOWS:
        from .volumes import list_volumes
        target = os.path.normpath(str(mount)).lower()
        try:
            for v in list_volumes():
                if os.path.normpath(v.mount).lower() == target:
                    return from_volume(v)
        except Exception:
            pass
    return probe_mount(mount)


# ---------------------------------------------------------------- 比對
def compare(expect: Fingerprint, actual: Fingerprint | None) -> tuple[str, str]:
    """回傳 (結果, 說明)。結果是 OK / OFFLINE / CHANGED。"""
    if actual is None:
        return OFFLINE, "掛載點已經不存在（碟被拔掉或斷線）"

    # 只比對「兩邊都有值」的欄位。外接盒不傳序號很常見，不能因此就拒絕。
    if expect.volume_guid and actual.volume_guid:
        if expect.volume_guid != actual.volume_guid:
            return CHANGED, (f"磁碟區 GUID 不同：原本 {expect.volume_guid[:24]}…，"
                             f"現在 {actual.volume_guid[:24]}…")
    if expect.volume_serial and actual.volume_serial:
        if expect.volume_serial != actual.volume_serial:
            return CHANGED, (f"卷序號不同：原本 {expect.volume_serial}，"
                             f"現在 {actual.volume_serial}")
    if expect.disk_serial and actual.disk_serial:
        if _norm(expect.disk_serial) != _norm(actual.disk_serial):
            return CHANGED, (f"實體碟序號不同：原本 {expect.disk_serial}，"
                             f"現在 {actual.disk_serial}")
    if expect.capacity_bytes and actual.capacity_bytes:
        a, b = expect.capacity_bytes, actual.capacity_bytes
        if abs(a - b) / max(a, b) > 0.01:
            from .ui import fmt_size
            return CHANGED, (f"容量不同：原本 {fmt_size(a)}，現在 {fmt_size(b)}")
    if expect.filesystem and actual.filesystem:
        if expect.filesystem.upper() != actual.filesystem.upper():
            return CHANGED, (f"檔案系統不同：原本 {expect.filesystem}，"
                             f"現在 {actual.filesystem}（這顆碟被重新格式化過）")
    if expect.dev_id and actual.dev_id and expect.dev_id != actual.dev_id:
        return CHANGED, (f"檔案系統識別碼不同：原本 {expect.dev_id}，"
                         f"現在 {actual.dev_id}（掛載點換成別的磁碟區了）")

    # ---- 「該有卻讀不到」不等於通過
    #
    # GUID 與卷序號是這套防護的骨幹。基準有、現在讀不到，代表這一刻
    # 根本沒辦法確認身分——不能因為「沒得比」就放行，那正好是換碟
    # 最容易得逞的縫隙（舊版的 fallback 指紋就是這樣把 GUID 比對整個跳過的）。
    #
    # disk_serial 不算在內：那要跑 PowerShell 才拿得到，巡檢時本來就不重抓，
    # 讀不到是常態而非異常。
    missing = []
    if expect.volume_guid and not actual.volume_guid:
        missing.append("磁碟區 GUID")
    if expect.volume_serial and not actual.volume_serial:
        missing.append("卷序號")
    if missing:
        return UNKNOWN, ("讀不到" + "、".join(missing)
                         + "，這一刻無法確認身分（碟正忙或連線不穩）")

    # ★ 一個可比對的欄位都沒有 —— 這是 UNKNOWN，不是 OK。
    #
    # 舊版回 OK 只附一句「身分無法確認」，而呼叫端（IdentityGuard.check）
    # 只看結果不看訊息，於是那句話等於沒說：一顆什麼都讀不到的碟會被
    # 一路放行寫進既有編目。閘門的意義就是「不確定時不要過」，
    # 把「我不知道」寫成 OK 等於把閘門拆掉。
    comparable = any((expect.volume_guid and actual.volume_guid,
                      expect.volume_serial and actual.volume_serial,
                      expect.disk_serial and actual.disk_serial,
                      expect.dev_id and actual.dev_id,
                      expect.capacity_bytes and actual.capacity_bytes))
    if not comparable:
        return UNKNOWN, "沒有任何可比對的識別欄位，這一刻無法確認身分"
    return OK, ""


def _norm(s) -> str:
    return "".join(ch for ch in str(s or "") if ch.isalnum()).upper()


FIELD_NAMES = {
    "volume_guid": "磁碟區 GUID",
    "volume_serial": "卷序號",
    "disk_serial": "實體碟序號",
}


def differs(field_name: str, a: str, b: str) -> bool:
    """兩個識別值算不算不同。序號要正規化（大小寫、分隔符號各家寫法不一）。"""
    if not a or not b:
        return False
    if field_name == "disk_serial":
        return _norm(a) != _norm(b)
    return str(a).strip() != str(b).strip()


# ---------------------------------------------------------------- 守衛
class IdentityGuard:
    """掃描期間持續確認「我現在讀的還是同一顆碟」。

    用法：
        guard = IdentityGuard(mount, expect)
        guard.check()            # 節流：距離上次超過 interval 秒才真的去讀
        guard.check(force=True)  # 一定去讀（每批 commit 前後都要 force）

    check() 在身分不對時直接丟例外，讓呼叫端不可能「忘了處理」。
    """

    def __init__(self, mount: str, expect: Fingerprint,
                 interval: float = 3.0):
        self.mount = mount
        self.expect = expect
        self.interval = interval
        self._last = 0.0
        self.checks = 0
        self.unknown_retries = 0
        self.last_reason = ""

    def check(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last) < self.interval:
            return
        self._last = now
        self.checks += 1

        # 先做最便宜的檢查：掛載點還在不在
        try:
            if not os.path.isdir(self.mount):
                raise DiskVanished(f"{self.mount} 已經不存在")
        except OSError as e:
            raise DiskVanished(f"{self.mount} 讀不到：{e}") from e

        result, why = compare(self.expect, snapshot(self.mount))

        # 「讀不到」多半只是碟忙了一下（USB 在傳大檔、系統在做別的事），
        # 重試幾次就會過。所以先退讓再判定——但**絕不放行**：
        # 連續重試都讀不到就停，寧可中斷一次掃描，也不要在身分未確認的
        # 狀態下繼續寫入編目。
        if result == UNKNOWN:
            for wait in (0.2, 0.5, 1.0):
                time.sleep(wait)
                result, why = compare(self.expect, snapshot(self.mount))
                if result != UNKNOWN:
                    break
                self.unknown_retries += 1

        self.last_reason = why
        if result == OFFLINE:
            raise DiskVanished(why)
        if result == CHANGED:
            raise DiskIdentityChanged(why)
        if result == UNKNOWN:
            raise DiskIdentityUnknown(why)

    def check_now(self) -> tuple[str, str]:
        """不丟例外的版本，給需要自己判斷的地方用。"""
        try:
            self.check(force=True)
            return OK, self.last_reason
        except DiskVanished as e:
            return OFFLINE, str(e)
        except DiskIdentityChanged as e:
            return CHANGED, str(e)
        except DiskIdentityUnknown as e:
            return UNKNOWN, str(e)
