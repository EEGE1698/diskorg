from __future__ import annotations

import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

from diskorg.identity_v2 import judge, table_id_from_getdisk, table_id_from_layout  # noqa: E402
from diskorg.volumes import FVE_E_LOCKED_VOLUME, volume_read_status  # noqa: E402

ck = _bootstrap.Checker("smoke23 磁碟身分判定")


def layout(style_id: int, data: bytes = b"") -> str:
    raw = bytearray(24)
    raw[:4] = style_id.to_bytes(4, "little")
    raw[8:8 + len(data)] = data
    return raw.hex()


def disk(**changes):
    values = {
        "volume_guid": "VOL-A", "table_id": "GPT:11111111-2222-3333-4444-555555555555",
        "disk_bytes": 1_000_000, "drive_serial": "Drive-ABC-123",
        "volume_serial": "VOL-SERIAL-A", "label": "FAKE-DISK",
        "capacity_bytes": 500_000, "partition_offset": 1_048_576,
        "adapter_serial": "ADAPTER-A", "adapter_model": "MODEL-A",
        "adapter_bus": "USB",
    }
    values.update(changes)
    return values


def status(actual, *registered):
    return judge(actual, list(registered))["status"]


ck.section("分割表識別碼與來源一致性")
gpt_guid = uuid.UUID("00112233-4455-6677-8899-aabbccddeeff")
gpt_style, gpt_id = table_id_from_layout(layout(1, gpt_guid.bytes_le))
ck("GPT layout 與 Get-Disk 得到相同識別碼",
   gpt_style == "GPT" and gpt_id == table_id_from_getdisk("GPT", "{" + str(gpt_guid) + "}", None)
   and gpt_id == "GPT:00112233-4455-6677-8899-aabbccddeeff"
   and gpt_id != table_id_from_getdisk("GPT", "{10112233-4455-6677-8899-aabbccddeeff}", None),
   f"{gpt_style} {gpt_id}")

mbr_data = (0x1234ABCD).to_bytes(4, "little")
mbr_style, mbr_id = table_id_from_layout(layout(0, mbr_data))
ck("MBR layout 與負數 Get-Disk 簽章得到相同識別碼",
   mbr_style == "MBR" and mbr_id == "MBR:1234ABCD"
   and table_id_from_getdisk("MBR", None, 0x1234ABCD - 0x100000000) == mbr_id
   and table_id_from_getdisk("MBR", None, 0x1234ABCE) != mbr_id,
   f"{mbr_style} {mbr_id}")

bad_ids = [
    table_id_from_layout(layout(0, bytes(4)))[1],
    table_id_from_layout(layout(1, bytes(16)))[1],
    table_id_from_layout("not hex")[1],
    table_id_from_layout("0100")[1],
]
ck("零簽章、零 GUID、壞十六進位及過短資料都回空識別碼",
   bad_ids == ["", "", "", ""]
   and table_id_from_getdisk("MBR", None, 0) == ""
   and table_id_from_getdisk("GPT", "{00000000-0000-0000-0000-000000000000}", None) == "",
   str(bad_ids))

ck.section("磁碟身分證據")
base = disk()
three = [disk(table_id=f"GPT:00000000-0000-0000-0000-{n:012d}",
              volume_guid=f"VOL-{n}", volume_serial=f"SER-{n}", label="",
              drive_serial=f"Drive-FAKE-{n}") for n in (1, 2, 3)]
ck("同容量同轉接器序號的三顆不同分割表互不相認",
   status(base, *three) == "new"
   and all(not judge(base, [row])["candidates"] for row in three))

ck("更換轉接器後仍以分割表和實體容量認出同一顆",
   status(disk(adapter_serial="ADAPTER-NEW", adapter_model="MODEL-NEW", adapter_bus="SATA"),
          disk(adapter_serial="ADAPTER-OLD", adapter_model="OTHER")) == "known"
   and status(disk(table_id="GPT:99999999-2222-3333-4444-555555555555",
                   volume_guid="VOL-OTHER", volume_serial="SER-OTHER", label="",
                   drive_serial="Drive-OTHER"), base) == "new")

formatted = disk(volume_guid="VOL-NEW", volume_serial="VOL-SERIAL-NEW")
ck("格式化後磁碟區識別變更仍可認出原磁碟",
   status(formatted, base) == "known"
   and status(disk(table_id="GPT:99999999-2222-3333-4444-555555555555",
                   volume_guid="VOL-NEW", volume_serial="VOL-SERIAL-NEW", label="",
                   drive_serial="Drive-OTHER"), base) == "new")

clone = disk(volume_guid="VOL-CLONE", table_id="GPT:99999999-2222-3333-4444-555555555555",
             drive_serial="Drive-CLONE-999")
ck("複製碟只有磁碟區序號相同時列為不確定",
   status(clone, base) == "uncertain"
   and status(disk(volume_serial="VOL-SERIAL-OTHER", table_id=clone["table_id"],
                   drive_serial=clone["drive_serial"], volume_guid="VOL-OTHER", label=""), base) == "new")

ck("兩筆都強符合時整體不確定",
   status(base, disk(disk_id=11), disk(disk_id=12)) == "uncertain"
   and judge(base, [disk(disk_id=11), disk(disk_id=12)])["disk_id"] is None)

ck("只有轉接器序號相同不認定為同一顆",
   status(disk(table_id="GPT:99999999-2222-3333-4444-555555555555",
               volume_guid="VOL-OTHER", drive_serial="Drive-OTHER", volume_serial="SER-OTHER",
               label=""),
          disk(adapter_serial="ADAPTER-A", table_id="GPT:88888888-2222-3333-4444-555555555555",
               volume_guid="VOL-OLD", drive_serial="Drive-OLD", volume_serial="SER-OLD",
               label="")) == "new"
   and status(disk(adapter_serial="ADAPTER-B"), base) == "known")

part_a = disk(partition_offset=1_048_576, volume_guid="VOL-PART-A", drive_serial="",
              volume_serial="SER-PART-A", label="")
part_b = disk(partition_offset=2_097_152, volume_guid="VOL-PART-B", drive_serial="",
              volume_serial="SER-PART-B", label="")
ck("同一實體磁碟的不同分割區不互認",
   status(part_a, part_b) == "new"
   and status(disk(partition_offset=part_a["partition_offset"], volume_guid="VOL-OTHER",
                   volume_serial="SER-OTHER", label="", drive_serial=""), part_a) == "known")

ck("硬碟本身序號忽略標點大小寫且衝突不會誤認",
   status(disk(table_id="", disk_bytes=None, volume_guid="VOL-OTHER",
               volume_serial="SER-OTHER", label="", drive_serial=" drive abc 123 "), base) == "known"
   and status(disk(table_id="", disk_bytes=None, volume_guid="VOL-OTHER",
                   volume_serial="SER-OTHER", label="", drive_serial="DRIVE-XYZ"), base) == "new"
   and status(disk(table_id="", disk_bytes=None, volume_guid="VOL-OTHER",
                   volume_serial="SER-OTHER", label="", drive_serial="---"), base) == "new")

ck("候選明細標示實際強依據與強矛盾",
   judge(disk(drive_serial="DRIVE-DIFFERENT"), [base])["candidates"][0]["status"] == "uncertain"
   and any(row["field"] == "drive_serial" and row["result"] == "不同"
           for row in judge(disk(drive_serial="DRIVE-DIFFERENT"), [base])["candidates"][0]["rows"])
   and not judge(disk(table_id="GPT:99999999-2222-3333-4444-555555555555",
                      volume_guid="VOL-OTHER", drive_serial="DRIVE-OTHER",
                      volume_serial="SER-OTHER", label=""), [base])["candidates"])

ck.section("磁碟區讀取狀態")
ck("BitLocker 鎖定錯誤保留 locked 狀態",
   volume_read_status(FVE_E_LOCKED_VOLUME) == "locked"
   and volume_read_status(5) != "locked")
ck("其他磁碟區讀取錯誤仍標示 unreadable",
   volume_read_status(5) == "unreadable"
   and volume_read_status(FVE_E_LOCKED_VOLUME + 1) == "unreadable")

ck.section("分割表識別碼要配精確容量")
only_table = dict(volume_guid=None, drive_serial=None, volume_serial=None, label="", capacity_bytes=None)
ck("★ 識別碼相同、容量也相同：認得", status(disk(**only_table), disk(**only_table)) == "known")
ck("★ 識別碼相同、但有一邊讀不到容量：不能只憑識別碼就認",
   status(disk(**only_table, disk_bytes=None), disk(**only_table)) != "known"
   and status(disk(**only_table), disk(**only_table, disk_bytes=None)) != "known")

sys.exit(ck.finish())
