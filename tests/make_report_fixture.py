"""產一份含健康資料的報表，用來目視檢查版面。開發用。"""
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("rep")


import diskorg.db as db                # noqa: E402
import diskorg.probes.thumbs as pt     # noqa: E402
import diskorg.report as report        # noqa: E402

config.ensure_dirs()
config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
db.init_db()

from diskorg import disks, health, scanner, volumes  # noqa: E402
from diskorg.health import smartctl, verdict         # noqa: E402


def ata(reallocated=0, pending=0, crc=0, hours=19842, cycles=1436, temp=38,
        passed=True, serial="WCC7K1AB", model="ST4000LM024-2AN17V"):
    spec = {
        5: ("Reallocated_Sector_Ct", 100, 36, reallocated),
        9: ("Power_On_Hours", 78, 0, hours),
        12: ("Power_Cycle_Count", 99, 0, cycles),
        187: ("Reported_Uncorrect", 100, 0, 0),
        193: ("Load_Cycle_Count", 62, 0, 76331),
        194: ("Temperature_Celsius", temp, 0, temp),
        197: ("Current_Pending_Sector", 100, 0, pending),
        198: ("Offline_Uncorrectable", 100, 0, 0),
        199: ("UDMA_CRC_Error_Count", 200, 0, crc),
        4: ("Start_Stop_Count", 99, 0, cycles + 4),
    }
    table = [{"id": aid, "name": n, "value": v, "worst": v, "thresh": t,
              "thresholds": {"value": t},
              "flags": {"prefailure": aid in (5, 197)},
              "raw": {"value": raw, "string": str(raw)}}
             for aid, (n, v, t, raw) in spec.items()]
    return {
        "device": {"name": "/dev/sdb", "type": "sat"},
        "model_name": model, "serial_number": serial,
        "firmware_version": "0001", "rotation_rate": 5400,
        "user_capacity": {"bytes": 4000787030016},
        "smart_support": {"available": True, "enabled": True},
        "smart_status": {"passed": passed},
        "power_on_time": {"hours": hours},
        "power_cycle_count": cycles,
        "temperature": {"current": temp},
        "ata_smart_attributes": {"table": table},
    }


def add_health(disk_id, doc=None, source="smartctl", win=0, readerr=0, prev=None):
    snap = {"disk_id": disk_id, "checked_at": db.now_iso(), "source": source,
            "win_event_errors": win, "scan_read_errors": readerr}
    if doc:
        snap.update(smartctl.parse(doc))
    snap["verdict"], snap["reasons"] = verdict.judge(snap, prev, None)
    health._insert(snap)
    disks.update_disk(disk_id, health_verdict=snap["verdict"],
                      health_checked_at=snap["checked_at"])
    return snap


# --- 三顆碟，健康狀況各異
v1 = volumes.Volume(mount=_bootstrap.FIX + "/testdisk", label="媒體A", serial="AAAA-0001",
                    filesystem="exFAT", drive_type="removable",
                    capacity_bytes=500 * 1000**3, free_bytes=90 * 1000**3)
d1 = disks.register(v1, "媒體碟A-500GB", pool="media", is_portable=True,
                    media_type="CMR")
scanner.scan(d1, _bootstrap.FIX + "/testdisk")

v2 = volumes.Volume(mount="/x", label="備份", serial="BBBB-0002",
                    filesystem="NTFS", drive_type="removable",
                    capacity_bytes=4000 * 1000**3, free_bytes=3200 * 1000**3)
d2 = disks.register(v2, "4TB備份碟", pool="backup", is_portable=True,
                    media_type="SMR", notes="規格 §8 專任備份，鏡像排最後")

v3 = volumes.Volume(mount="/y", label="舊碟", serial="CCCC-0003",
                    filesystem="exFAT", drive_type="removable",
                    capacity_bytes=1000 * 1000**3, free_bytes=120 * 1000**3)
d3 = disks.register(v3, "1TB舊碟", pool="unassigned", is_portable=True)

# 媒體碟A：良好
add_health(d1, ata())

# 4TB：CRC 錯誤（線材問題）→ 注意
add_health(d2, ata(crc=18, hours=4210, cycles=380, temp=41,
                   serial="ZDH9TEST", model="ST4000LM024-2AN17V"))

# 1TB 舊碟：先良好，再惡化 → 危險
p1 = add_health(d3, ata(reallocated=0, hours=41000, cycles=5100,
                        serial="OLD1TB", model="WDC WD10JMVW"))
time.sleep(1.05)
prev_row = health.latest(d3)
db.log_error(d3, None, "Z:/影片/2018/婚禮母帶.mov", "probe",
             "[WinError 1117] I/O device error")
db.log_error(d3, None, "Z:/照片/2016/IMG_2231.CR2", "probe",
             "[Error 23] Data error (cyclic redundancy check)")
add_health(d3, ata(reallocated=6, pending=2, hours=41300, cycles=5140, temp=47,
                   serial="OLD1TB", model="WDC WD10JMVW"),
           readerr=health.scan_read_errors(d3), prev=prev_row)

p = report.build_html(str(config.EXPORT_DIR / "報表.html"))
print("HTML:", p, os.path.getsize(p), "bytes")
db.close()
