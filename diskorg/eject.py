"""安全退出外接碟（卸載＋安全移除硬體），做的事跟工作列的「安全移除硬體」一樣。

只用 ctypes，不需要系統管理員、不需要額外套件。**不寫任何檔案**：請 Windows 把
裝置移除，Windows 會先把快取寫完；還有程式開著上面的檔案時會拒絕（那就不退出）。

只有「確定是外接的」才給退：匯流排是 USB／1394／SD／MMC。內接碟（SATA／NVMe…）、
系統碟、程式自己所在的碟、讀不出匯流排的，plan() 一律回 None——不問。
"""
from __future__ import annotations

import os
import string
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import IS_WINDOWS

# STORAGE_BUS_TYPE（winioctl.h）裡，拔得掉的那幾種
EXTERNAL_BUSES = {4: "1394", 7: "USB", 12: "SD", 13: "MMC"}

# 「安全移除」是對碟的上一層裝置送的；只有上一層是這幾種才送——是控制器或集線器的話，
# 移掉的就不只這顆碟
SAFE_PARENTS = ("USB\\", "SD\\", "1394\\", "SBP2\\")

_IOCTL_GET_DEVICE_NUMBER = 0x002D1080
_IOCTL_QUERY_PROPERTY = 0x002D1400
_FILE_DEVICE_DISK = 7


@dataclass
class Target:
    mount: str                 # "E:\\"
    disk_number: int
    bus: str
    letters: list = field(default_factory=list)   # 同一顆實體碟上的所有代號


def _letter(path: str) -> str:
    p = str(path or "")
    if len(p) >= 2 and p[1] == ":" and p[0].upper() in string.ascii_uppercase:
        return p[0].upper()
    return ""


# ---------------------------------------------------------------- Win32
def _kernel32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.GetLogicalDrives.restype = wintypes.DWORD
    return k32


def _ioctl(path: str, code: int, inbuf: bytes, outlen: int) -> bytes | None:
    """開 path（不要求讀寫權限，只問裝置資訊）送一個 IOCTL。失敗回 None。"""
    import ctypes
    from ctypes import wintypes
    k32 = _kernel32()
    h = k32.CreateFileW(path, 0, 3, None, 3, 0, None)    # 分享讀寫、OPEN_EXISTING
    if h is None or h == wintypes.HANDLE(-1).value:
        return None
    try:
        out = ctypes.create_string_buffer(outlen)
        got = wintypes.DWORD(0)
        src = ctypes.create_string_buffer(inbuf, len(inbuf)) if inbuf else None
        if not k32.DeviceIoControl(h, code, src, len(inbuf), out, outlen,
                                   ctypes.byref(got), None):
            return None
        return out.raw[:got.value]
    finally:
        k32.CloseHandle(h)


def _disk_number(path: str) -> int | None:
    raw = _ioctl(path, _IOCTL_GET_DEVICE_NUMBER, b"", 12)
    if not raw or len(raw) < 8:
        return None
    kind, number = (int.from_bytes(raw[i:i + 4], "little") for i in (0, 4))
    return number if kind == _FILE_DEVICE_DISK else None


def _bus_type(letter: str) -> int | None:
    # STORAGE_PROPERTY_QUERY{StorageDeviceProperty, PropertyStandardQuery}
    # STORAGE_DEVICE_DESCRIPTOR.BusType 在位移 28
    raw = _ioctl(f"\\\\.\\{letter}:", _IOCTL_QUERY_PROPERTY, bytes(12), 1024)
    if not raw or len(raw) < 32:
        return None
    return int.from_bytes(raw[28:32], "little")


def _letter_disk(letter: str) -> int | None:
    return _disk_number(f"\\\\.\\{letter}:")


def _all_letters() -> list[str]:
    mask = _kernel32().GetLogicalDrives()
    return [c for i, c in enumerate(string.ascii_uppercase) if (mask >> i) & 1]


def _disk_devinst(disk_number: int) -> int | None:
    """實體碟編號 → 裝置節點（devnode）。"""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD),
                    ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

    class IFACE(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("guid", GUID),
                    ("flags", wintypes.DWORD), ("reserved", ctypes.c_void_p)]

    class DEVINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("guid", GUID),
                    ("devinst", wintypes.DWORD), ("reserved", ctypes.c_void_p)]

    disk_guid = GUID(0x53F56307, 0xB6BF, 0x11D0,
                     (ctypes.c_ubyte * 8)(0x94, 0xF2, 0x00, 0xA0, 0xC9, 0x1E, 0xFB, 0x8B))
    sa = ctypes.WinDLL("setupapi", use_last_error=True)
    sa.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR,
                                        wintypes.HWND, wintypes.DWORD]
    sa.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    sa.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD,
        ctypes.POINTER(IFACE)]
    sa.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(IFACE), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(DEVINFO)]
    sa.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

    # DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    hset = sa.SetupDiGetClassDevsW(ctypes.byref(disk_guid), None, None, 0x12)
    if hset is None or hset == ctypes.c_void_p(-1).value:
        return None
    try:
        i = 0
        while True:
            iface = IFACE()
            iface.cbSize = ctypes.sizeof(IFACE)
            if not sa.SetupDiEnumDeviceInterfaces(
                    hset, None, ctypes.byref(disk_guid), i, ctypes.byref(iface)):
                return None
            i += 1
            detail = ctypes.create_string_buffer(2048)
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize 是固定值，不是緩衝區大小
            size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            ctypes.memmove(detail, ctypes.byref(wintypes.DWORD(size)), 4)
            info = DEVINFO()
            info.cbSize = ctypes.sizeof(DEVINFO)
            if not sa.SetupDiGetDeviceInterfaceDetailW(
                    hset, ctypes.byref(iface), detail, 2048, None, ctypes.byref(info)):
                continue
            path = ctypes.wstring_at(ctypes.addressof(detail) + 4)
            if _disk_number(path) == disk_number:
                return info.devinst
    finally:
        sa.SetupDiDestroyDeviceInfoList(hset)


def _cfgmgr():
    import ctypes
    from ctypes import wintypes
    cm = ctypes.WinDLL("cfgmgr32")
    cm.CM_Get_Parent.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                 wintypes.ULONG]
    cm.CM_Get_Device_IDW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.ULONG,
                                     wintypes.ULONG]
    cm.CM_Request_Device_EjectW.argtypes = [
        wintypes.DWORD, ctypes.POINTER(ctypes.c_int), wintypes.LPWSTR,
        wintypes.ULONG, wintypes.ULONG]
    return cm


def _eject_node(disk_number: int) -> int | None:
    """要送「安全移除」的對象：這顆實體碟的上一層。找不到或不是外接裝置 → None。"""
    import ctypes
    from ctypes import wintypes
    devinst = _disk_devinst(disk_number)
    if devinst is None:
        return None
    cm = _cfgmgr()
    parent = wintypes.DWORD(0)
    if cm.CM_Get_Parent(ctypes.byref(parent), devinst, 0) != 0:
        return None
    ident = ctypes.create_unicode_buffer(512)
    if cm.CM_Get_Device_IDW(parent.value, ident, 512, 0) != 0:
        return None
    return parent.value if ident.value.upper().startswith(SAFE_PARENTS) else None


def _request_eject(disk_number: int) -> tuple[bool, str]:
    """對這顆實體碟的上一層（USB 裝置）送出「安全移除」。"""
    import ctypes
    node = _eject_node(disk_number)
    if node is None:
        return False, "在裝置清單裡找不到可以安全移除的裝置"
    cm = _cfgmgr()
    veto = ctypes.c_int(0)
    name = ctypes.create_unicode_buffer(260)
    rc = cm.CM_Request_Device_EjectW(node, ctypes.byref(veto), name, 260, 0)
    if rc == 0 and veto.value == 0:
        return True, ""
    return False, "還有程式或服務在使用它" + (f"（{name.value}）" if name.value else "")


# ---------------------------------------------------------------- 對外
def plan(mount: str) -> Target | None:
    """這個掛載點能不能安全退出。能 → Target；不能或不確定 → None。只查詢，不動任何東西。"""
    letter = _letter(mount)
    # 只認磁碟機根目錄（E:\），不認掛在資料夾上的磁碟區
    if not IS_WINDOWS or not letter or str(mount).rstrip("\\/")[2:]:
        return None
    try:
        number = _letter_disk(letter)
        bus = _bus_type(letter)
        if number is None or bus not in EXTERNAL_BUSES:
            return None
        node = _eject_node(number)
        if node is None:
            return None
        # 同一個裝置上的碟會一起退出（同顆碟的其他分割區、多槽外接盒的其他碟）
        numbers = {c: _letter_disk(c) for c in _all_letters()}
        gone = {number} | {n for n in set(numbers.values())
                           if n is not None and n != number and _eject_node(n) == node}
        # 系統碟、程式（與編目）所在的碟在裡面就不給退
        for own in (os.environ.get("SystemDrive", "C:"), str(Path(__file__).resolve())):
            c = _letter(own)
            if not c or c == letter or _letter_disk(c) in gone:
                return None
        letters = sorted(f"{c}:" for c, n in numbers.items() if n in gone)
        return Target(mount=mount, disk_number=number, bus=EXTERNAL_BUSES[bus],
                      letters=letters or [f"{letter}:"])
    except Exception:
        return None


def eject(target: Target, tries: int = 3) -> tuple[bool, str]:
    """安全退出。回傳（成功與否, 失敗原因）。被拒絕時等一下再試（索引／防毒常只佔一下子）。"""
    why = ""
    try:
        for i in range(tries):
            # 使用者回答問題的時間裡，代號可能已經換了一顆碟
            if _letter_disk(_letter(target.mount)) != target.disk_number:
                return False, "插著的碟剛才變了"
            ok, why = _request_eject(target.disk_number)
            if ok:
                return True, ""
            if i < tries - 1:
                time.sleep(1.5)
    except Exception as ex:
        why = f"{type(ex).__name__}: {ex}"
    return False, why
