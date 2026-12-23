"""Windows 卷列舉的身分欄位與讀取失敗分流。"""
from __future__ import annotations

import ctypes
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from diskorg import volumes  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}"
          + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


class FakeCall:
    def __init__(self, fn):
        self.fn = fn

    def __call__(self, *args):
        # 真的 ctypes 會擋參數個數不符；假的不擋的話，宣告寫錯測試照樣全過，
        # 真機上卻一顆硬碟都列不出來（開發時真的發生過）。
        types = getattr(self, "argtypes", None)
        if types is not None and len(args) != len(types):
            raise TypeError(f"takes {len(types)} arguments ({len(args)} given)")
        return self.fn(*args)


class FakeKernel32:
    def __init__(self):
        self.last_error = 0
        self.types = {"E": 3, "F": 3, "G": 2, "H": 3,
                      "I": 5, "J": 3}
        self.failures = {"F": -0x7FCF0000, "G": 5,
                         "H": 21, "I": 21, "J": 1112}
        mask = sum(1 << (ord(letter) - ord("A")) for letter in self.types)
        self.GetLogicalDrives = FakeCall(lambda: mask)
        self.GetDriveTypeW = FakeCall(lambda root: self.types[root[0]])
        self.GetVolumeInformationW = FakeCall(self.volume_info)
        self.GetDiskFreeSpaceExW = FakeCall(self.free_space_ex)
        self.GetDiskFreeSpaceW = FakeCall(self.free_space)
        self.SetErrorMode = FakeCall(lambda mode: 0)

    @staticmethod
    def put(pointer, value):
        pointer._obj.value = value

    def volume_info(self, root, name, name_len, serial, max_comp,
                    flags, filesystem, fs_len):
        letter = root[0]
        if letter in self.failures:
            self.last_error = self.failures[letter]
            return 0
        name.value = "假測試卷"
        filesystem.value = "NTFS"
        self.put(serial, 0x12345678)
        return 1

    def free_space_ex(self, root, avail, total, free):
        self.put(avail, 80_000)
        self.put(total, 100_000)
        self.put(free, 80_000)
        return 1

    def free_space(self, root, sectors, bytes_per_sector, free, total):
        self.put(sectors, 8)
        self.put(bytes_per_sector, 512)
        self.put(free, 100)
        self.put(total, 200)
        return 1


print("smoke25: Windows 磁碟區讀取")
kernel = FakeKernel32()
with patch.multiple(volumes, IS_WINDOWS=True), \
        patch.object(ctypes, "WinDLL", lambda *a, **k: kernel, create=True), \
        patch.object(ctypes, "get_last_error", lambda: kernel.last_error, create=True), \
        patch.object(volumes.subprocess, "run", lambda *a, **k: SimpleNamespace(
            returncode=0, stdout=json.dumps({
                "Letter": "E", "Model": "假型號", "BusType": "USB",
                "MediaType": "SSD", "Serial": "假序號", "DiskSize": 9000,
                "DiskNumber": 7, "PartitionStyle": "GPT", "Guid": "假磁碟 GUID",
                "Signature": "假簽章", "UniqueId": "假唯一值",
                "PartOffset": 2048, "PartSize": 8000, "PartGuid": "假分割 GUID",
            }))):
    # 同一輪列舉會同時產生可讀與不可讀兩份，PowerShell 只執行一次。
    readable, unreadable = volumes._list_windows_volumes()
    check("PowerShell 身分欄位全部進 extra", readable[0].extra == {
        "cluster_bytes": 4096, "disk_serial": "假序號", "disk_size": 9000,
        "disk_number": 7, "partition_style": "GPT", "disk_guid": "假磁碟 GUID",
        "disk_signature": "假簽章", "unique_id": "假唯一值",
        "partition_offset": 2048, "partition_size": 8000,
        "partition_guid": "假分割 GUID"}, str(readable[0].extra))
    check("既有 disk_serial/disk_size/disk_number 保留",
          all(k in readable[0].extra for k in
              ("disk_serial", "disk_size", "disk_number")))
    check("locked 與 access denied 進不可讀清單",
          [(v.mount, v.read_status, v.win32_error) for v in unreadable] ==
          [("F:\\", "locked", 0x80310000), ("G:\\", "unreadable", 5)])
    check("負的 get_last_error 仍辨識 locked",
          unreadable[0].read_status == "locked", str(unreadable[0].win32_error))
    check("兩種無媒體錯誤都不進任一清單",
          not any(v.mount.startswith(("H:", "I:", "J:"))
                  for v in readable + unreadable))
    check("可讀卷容量與叢集大小有讀取", readable[0].capacity_bytes == 100000
          and readable[0].free_bytes == 80000
          and readable[0].extra["cluster_bytes"] == 4096)
    volumes.list_volumes()
    public_unreadable = volumes.list_unreadable()
    check("公開 list_unreadable 回傳 locked 與拒絕存取卷",
          [(v.mount, v.read_status) for v in public_unreadable] ==
          [("F:\\", "locked"), ("G:\\", "unreadable")])

for label, result in (
        ("PowerShell 失敗", SimpleNamespace(returncode=1, stdout="")),
        ("PowerShell 壞 JSON", SimpleNamespace(returncode=0, stdout="{壞 JSON"))):
    kernel = FakeKernel32()
    with patch.multiple(volumes, IS_WINDOWS=True), \
            patch.object(ctypes, "WinDLL", lambda *a, **k: kernel, create=True), \
            patch.object(ctypes, "get_last_error", lambda: kernel.last_error, create=True), \
            patch.object(volumes.subprocess, "run", lambda *a, **k: result):
        found = volumes.list_volumes()
        check(f"{label}時可讀卷照樣列出", len(found) == 1 and found[0].mount == "E:\\")
        check(f"{label}時沒有偽造 PowerShell 欄位",
              not any(k in found[0].extra for k in ("partition_style", "disk_guid")))
        check(f"{label}時 list_volumes 不含讀不到的卷",
              all(v.read_status == "ok" for v in found))

print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
