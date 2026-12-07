"""偵測目前在線的磁碟區（Windows 用 ctypes，不需要額外套件）。

重點：硬碟的身分認的是「卷序號 volume serial」，不是碟機代號。
同一顆碟今天是 E: 明天是 G: 都認得出來。
"""
from __future__ import annotations

import json
import os
import shutil
import string
import subprocess
from dataclasses import dataclass, field

from .config import IS_WINDOWS

DRIVE_TYPE_NAMES = {
    0: "未知",
    1: "無效",
    2: "removable",
    3: "fixed",
    4: "network",
    5: "cdrom",
    6: "ramdisk",
}


@dataclass
class Volume:
    mount: str                 # "E:\\"  或 POSIX 的掛載點
    label: str = ""
    serial: str = ""           # "1A2B-3C4D"
    filesystem: str = ""       # NTFS / exFAT / FAT32
    drive_type: str = "unknown"
    capacity_bytes: int = 0
    free_bytes: int = 0
    model: str = ""            # 實體碟型號（best effort）
    bus_type: str = ""         # USB / SATA / NVMe（best effort）
    media_type: str = ""       # HDD / SSD（best effort，PowerShell 給的）
    extra: dict = field(default_factory=dict)

    @property
    def used_bytes(self) -> int:
        return max(0, self.capacity_bytes - self.free_bytes)

    def describe(self) -> str:
        from .ui import fmt_size
        bits = [self.mount]
        if self.label:
            bits.append(f"「{self.label}」")
        bits.append(self.filesystem or "未知FS")
        bits.append(f"{fmt_size(self.capacity_bytes)}")
        bits.append(f"剩 {fmt_size(self.free_bytes)}")
        if self.bus_type:
            bits.append(self.bus_type)
        if self.model:
            bits.append(self.model)
        return "  ".join(bits)


# ---------------------------------------------------------------- Windows
def _list_windows_volumes() -> list[Volume]:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    k32.GetLogicalDrives.restype = wintypes.DWORD
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k32.GetDriveTypeW.restype = wintypes.UINT
    k32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
    ]
    k32.GetVolumeInformationW.restype = wintypes.BOOL
    k32.GetDiskFreeSpaceExW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_ulonglong),
        ctypes.POINTER(ctypes.c_ulonglong),
        ctypes.POINTER(ctypes.c_ulonglong),
    ]
    k32.GetDiskFreeSpaceExW.restype = wintypes.BOOL

    # 關掉「找不到磁碟」的系統彈窗。
    # 一定要還原：SetErrorMode 是整個行程的全域狀態，設了不還原等於
    # 永久改掉這支程式其他地方（還有之後載入的任何函式庫）的錯誤行為。
    prev_mode = None
    try:
        prev_mode = k32.SetErrorMode(1)  # SEM_FAILCRITICALERRORS
    except Exception:
        pass

    out: list[Volume] = []
    mask = k32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if not (mask >> i) & 1:
            continue
        root = f"{letter}:\\"
        dtype = k32.GetDriveTypeW(root)
        type_name = DRIVE_TYPE_NAMES.get(dtype, "未知")
        if type_name in ("cdrom", "無效", "未知"):
            continue

        name_buf = ctypes.create_unicode_buffer(261)
        fs_buf = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD(0)
        max_comp = wintypes.DWORD(0)
        flags = wintypes.DWORD(0)
        got = k32.GetVolumeInformationW(
            root, name_buf, 261, ctypes.byref(serial),
            ctypes.byref(max_comp), ctypes.byref(flags), fs_buf, 261)
        if not got:
            # 讀不到通常是沒插媒體（讀卡機空槽），跳過
            continue

        total = ctypes.c_ulonglong(0)
        free = ctypes.c_ulonglong(0)
        avail = ctypes.c_ulonglong(0)
        # BitLocker 鎖住、讀卡機空槽等情況會失敗，此時 total/free 留在 0。
        # 不檢查的話容量會被記成 0，而 rebind_candidates 把「容量未知」當成
        # 「什麼都放得下」，排程階段會算出錯誤的配置。
        if not k32.GetDiskFreeSpaceExW(root, ctypes.byref(avail),
                                       ctypes.byref(total), ctypes.byref(free)):
            total.value = 0
            free.value = 0

        s = serial.value & 0xFFFFFFFF
        out.append(Volume(
            mount=root,
            label=name_buf.value or "",
            serial=f"{(s >> 16) & 0xFFFF:04X}-{s & 0xFFFF:04X}",
            filesystem=fs_buf.value or "",
            drive_type=type_name,
            capacity_bytes=int(total.value),
            free_bytes=int(free.value),
        ))

    if prev_mode is not None:
        try:
            k32.SetErrorMode(prev_mode)
        except Exception:
            pass

    _enrich_windows(out)
    return out


_PS_SCRIPT = r"""
$ErrorActionPreference='SilentlyContinue'
$rows = @()
foreach ($p in (Get-Partition | Where-Object { $_.DriveLetter })) {
    $d  = Get-Disk -Number $p.DiskNumber
    $pd = Get-PhysicalDisk | Where-Object { $_.DeviceId -eq $d.Number } | Select-Object -First 1
    $rows += [pscustomobject]@{
        Letter     = [string]$p.DriveLetter
        Model      = [string]$d.FriendlyName
        BusType    = [string]$d.BusType
        MediaType  = [string]$pd.MediaType
        Serial     = [string]$d.SerialNumber
        DiskSize   = [int64]$d.Size
        DiskNumber = [int]$p.DiskNumber
    }
}
$rows | ConvertTo-Json -Compress
"""


def _enrich_windows(vols: list[Volume]) -> None:
    """用 PowerShell 補型號／匯流排型別。拿不到就算了，不影響主流程。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", _PS_SCRIPT],
            capture_output=True, text=True, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode != 0 or not r.stdout.strip():
            return
        data = json.loads(r.stdout)
        if isinstance(data, dict):
            data = [data]
        by_letter = {str(d.get("Letter", "")).upper(): d for d in data}
        for v in vols:
            d = by_letter.get(v.mount[0].upper())
            if not d:
                continue
            v.model = (d.get("Model") or "").strip()
            v.bus_type = (d.get("BusType") or "").strip()
            v.media_type = (d.get("MediaType") or "").strip()
            v.extra["disk_serial"] = (d.get("Serial") or "").strip()
            v.extra["disk_size"] = d.get("DiskSize")
            v.extra["disk_number"] = d.get("DiskNumber")
    except Exception:
        return


# ---------------------------------------------------------------- POSIX
def _list_posix_volumes() -> list[Volume]:
    """給開發／測試用的替代實作。正式環境是 Windows。"""
    seen: dict[int, Volume] = {}
    candidates = ["/"]
    for base in ("/media", "/mnt", "/run/media", "/Volumes"):
        if os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                p = os.path.join(base, name)
                if os.path.isdir(p):
                    candidates.append(p)
    for p in candidates:
        try:
            st = os.stat(p)
            du = shutil.disk_usage(p)
        except OSError:
            continue
        if st.st_dev in seen:
            continue
        seen[st.st_dev] = Volume(
            mount=p if p.endswith(os.sep) else p + os.sep,
            label=os.path.basename(p.rstrip("/")) or "root",
            serial=f"DEV-{st.st_dev:08X}",
            filesystem="posix",
            drive_type="fixed",
            capacity_bytes=du.total,
            free_bytes=du.free,
        )
    return list(seen.values())


def list_volumes() -> list[Volume]:
    try:
        return _list_windows_volumes() if IS_WINDOWS else _list_posix_volumes()
    except Exception as e:
        from . import ui
        ui.error(f"偵測磁碟區失敗：{e}")
        return []


def volume_at(mount: str) -> Volume | None:
    mount_n = os.path.normpath(mount).lower()
    for v in list_volumes():
        if os.path.normpath(v.mount).lower() == mount_n:
            return v
    return None
