"""健康檢查測試：SMART 解析、判定規則、趨勢比對、schema v1→v2 升級。"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402
from diskorg import config  # noqa: E402
config = _bootstrap.isolate("test3")


import diskorg.db as db          # noqa: E402
import diskorg.report as report  # noqa: E402

from diskorg import disks, health, volumes  # noqa: E402
from diskorg.health import smartctl, verdict  # noqa: E402

config.ensure_dirs()
db.init_db()

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


# ===================================================== A. smartctl JSON 解析
print("\nA. smartctl JSON 解析")


def ata(**over):
    """一顆健康的 4TB USB 硬碟，格式照 smartctl -j -a 的真實輸出。"""
    attrs = {
        5: ("Reallocated_Sector_Ct", 100, 36, 0),
        9: ("Power_On_Hours", 78, 0, 19842),
        10: ("Spin_Retry_Count", 100, 97, 0),
        12: ("Power_Cycle_Count", 99, 0, 1436),
        187: ("Reported_Uncorrect", 100, 0, 0),
        188: ("Command_Timeout", 100, 0, 0),
        193: ("Load_Cycle_Count", 62, 0, 76331),
        194: ("Temperature_Celsius", 38, 0, 38),
        196: ("Reallocated_Event_Count", 100, 0, 0),
        197: ("Current_Pending_Sector", 100, 0, 0),
        198: ("Offline_Uncorrectable", 100, 0, 0),
        199: ("UDMA_CRC_Error_Count", 200, 0, 0),
        4: ("Start_Stop_Count", 99, 0, 1440),
    }
    attrs.update(over.pop("attrs", {}))
    table = []
    for aid, (name, val, thresh, raw) in attrs.items():
        table.append({
            "id": aid, "name": name, "value": val, "worst": val,
            "thresh": thresh,
            "thresholds": {"value": thresh},
            "flags": {"prefailure": aid in (5, 10, 196, 197)},
            "raw": {"value": raw, "string": str(raw)},
        })
    doc = {
        "device": {"name": "/dev/sdb", "type": "sat", "protocol": "ATA"},
        "model_name": "ST4000LM024-2AN17V",
        "serial_number": "WCC7K1AB",
        "firmware_version": "0001",
        "rotation_rate": 5400,
        "user_capacity": {"bytes": 4000787030016},
        "smart_support": {"available": True, "enabled": True},
        "smart_status": {"passed": True},
        "power_on_time": {"hours": 19842},
        "power_cycle_count": 1436,
        "temperature": {"current": 38},
        "ata_smart_attributes": {"table": table},
    }
    doc.update(over)
    return doc


p = smartctl.parse(ata())
check("型號/序號/韌體", p["model"] == "ST4000LM024-2AN17V"
      and p["serial"] == "WCC7K1AB" and p["firmware"] == "0001")
check("通電時數 19842", p["power_on_hours"] == 19842, str(p["power_on_hours"]))
check("通電次數 1436", p["power_cycles"] == 1436, str(p["power_cycles"]))
check("磁頭起降 76331", p["load_cycles"] == 76331, str(p["load_cycles"]))
check("溫度 38", p["temperature_c"] == 38, str(p["temperature_c"]))
check("重配磁區 0", p["reallocated"] == 0)
check("待處理 0", p["pending"] == 0)
check("CRC 0", p["crc_errors"] == 0)
check("SMART 通過", p["smart_ok"] == 1)
check("容量", p["capacity_bytes"] == 4000787030016)

# 溫度屬性 raw 常常塞成 "38 (Min/Max 25/45)"，要只取第一個數字
p2 = smartctl.parse(ata(temperature={}, attrs={
    194: ("Temperature_Celsius", 38, 0, 0)}))
raw_doc = ata()
for a in raw_doc["ata_smart_attributes"]["table"]:
    if a["id"] == 194:
        a["raw"] = {"value": 193273528358, "string": "38 (Min/Max 25/45)"}
raw_doc.pop("temperature")
p3 = smartctl.parse(raw_doc)
check("溫度 raw 打包字串只取第一個數字", p3["temperature_c"] == 38,
      str(p3["temperature_c"]))

# prefail 屬性低於門檻 → 直接算失敗
bad = ata()
for a in bad["ata_smart_attributes"]["table"]:
    if a["id"] == 5:
        a["value"] = 30           # 門檻是 36
check_doc = smartctl.parse(bad)
check("prefail 低於門檻視為失敗", check_doc["smart_ok"] == 0)

# NVMe
nvme_doc = {
    "device": {"name": "/dev/nvme0", "type": "nvme"},
    "model_name": "Samsung SSD 980 1TB",
    "serial_number": "S6P0NL0T",
    "smart_status": {"passed": True},
    "nvme_smart_health_information_log": {
        "critical_warning": 0, "temperature": 44, "percentage_used": 7,
        "media_errors": 0, "unsafe_shutdowns": 19,
        "power_cycles": 812, "power_on_hours": 3301,
    },
}
pn = smartctl.parse(nvme_doc)
check("NVMe 剩餘壽命 93%", pn["ssd_life_pct"] == 93, str(pn["ssd_life_pct"]))
check("NVMe 溫度 44", pn["temperature_c"] == 44)
check("NVMe 通電時數", pn["power_on_hours"] == 3301)

# ===================================================== B. 判定規則
print("\nB. 判定規則")

base = {"source": "smartctl", "smart_ok": 1, "reallocated": 0, "pending": 0,
        "uncorrectable": 0, "crc_errors": 0, "temperature_c": 38,
        "win_event_errors": 0, "scan_read_errors": 0}

v, r = verdict.judge(dict(base))
check("全零 → 良好", v == "good", v)

v, r = verdict.judge({**base, "pending": 1})
check("待處理 1 → 危險", v == "danger", v)

v, r = verdict.judge({**base, "reallocated": 4})
check("重配 4 → 注意", v == "watch", v)

v, r = verdict.judge({**base, "reallocated": 80})
check("重配 80 → 危險", v == "danger", v)

v, r = verdict.judge({**base, "crc_errors": 12})
check("CRC 12 → 注意", v == "watch", v)
check("CRC 理由提到線材", any("線" in x for x in r), r[0] if r else "")

v, r = verdict.judge({**base, "smart_ok": 0})
check("SMART 自評失敗 → 危險", v == "danger", v)

v, r = verdict.judge({**base, "temperature_c": 62})
check("溫度 62 → 危險", v == "danger", v)

v, r = verdict.judge({**base, "scan_read_errors": 3})
check("掃描讀取失敗 3 → 危險", v == "danger", v)

v, r = verdict.judge({**base, "win_event_errors": 2,
                      "_events": [{"Id": 153, "Time": "x"}]})
check("事件 153 → 注意", v == "watch", v)

v, r = verdict.judge({**base, "win_event_errors": 1,
                      "_events": [{"Id": 7, "Time": "x"}]})
check("事件 7 壞區塊 → 危險", v == "danger", v)

v, r = verdict.judge({"source": "none", "win_event_errors": 0,
                      "scan_read_errors": 0})
check("讀不到 SMART → unknown 而非 good", v == "unknown", v)
check("unknown 明說不等於健康", any("不等於" in x for x in r), r[0] if r else "")

# 事件記錄對不上實體碟號時，不可以靜靜回報 0 筆
v, r = verdict.judge({**base, "_events_attributable": False,
                      "_events_system_total": 14})
check("事件對不上碟號仍判良好", v == "good", v)
check("但要講出「沒有結論」", any("沒有結論" in x for x in r), "; ".join(r)[:90])
check("良好時第一句是正面的", r[0].startswith("SMART 各項數值正常"), r[0])

# 趨勢：絕對值不高，但在惡化
prev = {"reallocated": 0, "pending": 0, "uncorrectable": 0, "crc_errors": 0,
        "reported_uncorrect": 0, "media_errors": 0, "command_timeout": 0}
v, r = verdict.judge({**base, "reallocated": 2}, prev=prev)
check("重配 0→2 → 危險（惡化壓過絕對值）", v == "danger", v)
check("理由講出惡化", any("惡化" in x for x in r), "; ".join(r)[:80])

v, r = verdict.judge({**base, "reallocated": 2},
                     prev={**prev, "reallocated": 2})
check("重配 2→2 沒變 → 只算注意", v == "watch", v)

# ===================================================== C. 端到端 + 趨勢儲存
print("\nC. 端到端寫入與趨勢")

os.makedirs(_bootstrap.FIX, exist_ok=True)
vol = volumes.Volume(mount=_bootstrap.FIX, label="健康測試", serial="HTEST-01",
                     filesystem="NTFS", drive_type="removable",
                     capacity_bytes=4 * 1000**4, free_bytes=1 * 1000**4)
did = disks.register(vol, "健康測試碟", pool="backup", media_type="SMR")

# 假裝第一次檢查：一切正常
snap1 = {"disk_id": did, "checked_at": db.now_iso(), "source": "smartctl",
         **smartctl.parse(ata()), "win_event_errors": 0, "scan_read_errors": 0}
snap1["verdict"], snap1["reasons"] = verdict.judge(snap1, None, None)
health._insert(snap1)
disks.update_disk(did, health_verdict=snap1["verdict"],
                  health_checked_at=snap1["checked_at"])
check("第一次判定良好", snap1["verdict"] == "good", snap1["verdict"])

# 第二次：長出 3 個重配磁區
import time  # noqa: E402
time.sleep(1.05)
worse = ata()
for a in worse["ata_smart_attributes"]["table"]:
    if a["id"] == 5:
        a["raw"] = {"value": 3, "string": "3"}
    if a["id"] == 9:
        a["raw"] = {"value": 20100, "string": "20100"}
worse["power_on_time"] = {"hours": 20100}
snap2 = {"disk_id": did, "checked_at": db.now_iso(), "source": "smartctl",
         **smartctl.parse(worse), "win_event_errors": 0, "scan_read_errors": 0}
prev_row = health.latest(did)
snap2["verdict"], snap2["reasons"] = verdict.judge(snap2, prev_row, None)
health._insert(snap2)
disks.update_disk(did, health_verdict=snap2["verdict"],
                  health_checked_at=snap2["checked_at"])
check("第二次因惡化判定危險", snap2["verdict"] == "danger", snap2["verdict"])

dl = health.delta(did)
check("delta 抓到重配 0→3", dl.get("reallocated") == (0, 3, 3), str(dl.get("reallocated")))
check("delta 抓到通電時數增加", dl.get("power_on_hours") == (19842, 20100, 258),
      str(dl.get("power_on_hours")))

hist = health.history(did)
check("歷史有兩筆", len(hist) == 2, str(len(hist)))
check("最新在最前面", hist[0]["verdict"] == "danger")
check("理由存得回來", len(health.parse_reasons(hist[0])) > 0)

# ===================================================== D. 掃描讀取失敗統計
print("\nD. 掃描讀取失敗統計")
# 讀取錯誤要歸屬到某一次掃描場次，判定只看最近幾次
_cur = db.execute("INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status)"
                  " VALUES(?,?,?,?,'done')", (did, "/x", "probe", db.now_iso()))
_run = int(_cur.lastrowid)
db.log_error(did, _run, "E:/影片/壞掉.mp4", "probe",
             "[WinError 1117] The request could not be performed because of "
             "an I/O device error")
db.log_error(did, _run, "E:/文件/也壞了.docx", "probe",
             "[Error 23] Data error (cyclic redundancy check)")
db.log_error(did, _run, "E:/正常.txt", "probe", "PermissionError: 存取被拒")
db.log_error(did, _run, "E:/照片/20241117 生日/x.jpg", "probe",
             "[Errno 2] No such file or directory")
n = health.scan_read_errors(did)
check("只算 I/O 類錯誤，權限與日期資料夾都不算", n == 2, str(n))

# 舊的錯誤不該永久影響判定
for i in range(4):
    db.execute("INSERT INTO scan_run(disk_id,mount_point,phase,started_at,status)"
               " VALUES(?,?,?,?,'done')", (did, "/x", "probe", db.now_iso()))
check("舊場次的錯誤不列入最近幾次的判定", health.scan_read_errors(did) == 0,
      str(health.scan_read_errors(did)))
check("歷史總數仍查得到", health.scan_read_errors_lifetime(did) == 2,
      str(health.scan_read_errors_lifetime(did)))

# ===================================================== E. schema v1 → v2 升級
print("\nE. 舊資料庫升級")
db.close()
old = config.DATA_DIR / "old_v1.db"
import sqlite3  # noqa: E402
c = sqlite3.connect(old)
c.executescript("""
CREATE TABLE disk (
    disk_id INTEGER PRIMARY KEY, nickname TEXT NOT NULL UNIQUE,
    volume_serial TEXT, volume_label TEXT, filesystem TEXT,
    capacity_bytes INTEGER, free_bytes INTEGER, drive_type TEXT,
    pool TEXT DEFAULT 'unassigned', is_portable INTEGER DEFAULT 0,
    media_type TEXT DEFAULT 'unknown', form_factor TEXT, notes TEXT,
    registered_at TEXT, last_seen_at TEXT, last_mount TEXT,
    scan_state TEXT DEFAULT 'never', scan_completed_at TEXT,
    active INTEGER DEFAULT 1);
INSERT INTO disk(nickname, volume_serial, filesystem, capacity_bytes)
VALUES ('舊資料庫的碟','OLD-0001','exFAT', 500000000000);
PRAGMA user_version=1;
""")
c.commit()
c.close()

db._conn = None
db.DB_PATH = old
config.DB_PATH = old
conn = db.init_db()
cols = {r[1] for r in conn.execute("PRAGMA table_info(disk)")}
check("v1 資料庫補上 smart_serial", "smart_serial" in cols)
check("v1 資料庫補上 health_verdict", "health_verdict" in cols)
# 不要寫死版號：每次 schema 升版都要回來改一次測試，遲早會忘。
check(f"user_version 升到最新版 {db.SCHEMA_VERSION}",
      conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION,
      str(conn.execute("PRAGMA user_version").fetchone()[0]))
dcols = {r[1] for r in conn.execute("PRAGMA table_info(disk)")}
check("v1 資料庫補上 volume_guid", "volume_guid" in dcols)
check("v1 資料庫補上 walk_status", "walk_status" in dcols)
fcols = {r[1] for r in conn.execute("PRAGMA table_info(file)")}
check("v1 資料庫補上 file.missing_since", "missing_since" in fcols)
check("v1 資料庫補上 file.seen_run", "seen_run" in fcols)
check("v1 資料庫補上 file.path_key", "path_key" in fcols)
check("v1 資料庫補上 file.hash_kind", "hash_kind" in fcols)
row = conn.execute("SELECT nickname, filesystem FROM disk").fetchone()
check("原有資料沒動", row[0] == "舊資料庫的碟" and row[1] == "exFAT", str(tuple(row)))
check("disk_health 表建起來了",
      bool(conn.execute("SELECT name FROM sqlite_master WHERE name='disk_health'"
                        ).fetchone()))

# ===================================================== F. SMART 不可張冠李戴
print("\nF. SMART 裝置比對")


class _FakeDisk(dict):
    def __getitem__(self, k):
        return self.get(k)


diskA = _FakeDisk(smart_serial="WDWX11AAAAAAA1",
                  capacity_bytes=4000787030016)
parsedB = {"serial": "WD-WX11BBBBBBB2", "model": "WDC WD40EZRZ-00GXCB0",
           "capacity_bytes": 4000787030016}

check("序號矛盾 → 不採用（同型號同容量也不行）",
      smartctl._matches(parsedB, diskA, "", "WDC WD40EZRZ-00GXCB0") is False)
check("兩邊序號都有且矛盾 → 不採用",
      smartctl._matches(parsedB, diskA, "WD-WX11AAAAAAA1",
                        "WDC WD40EZRZ-00GXCB0") is False)

parsedA = {"serial": "WD-WX11AAAAAAA1", "model": "WDC WD40EZRZ-00GXCB0",
           "capacity_bytes": 4000787030016}
check("序號相符 → 採用", smartctl._matches(parsedA, diskA, "", "") is True)

# Windows 對某些 ATA 碟會把序號相鄰字元對調
swapped = {"serial": "DW-XW11AAAAAA1", "model": "x", "capacity_bytes": 1}
diskS = _FakeDisk(smart_serial="", capacity_bytes=1)
check("位元組對調的序號也認得出來",
      smartctl._matches({"serial": smartctl._swap_pairs("WDWX11AAAAAAA1")},
                        diskA, "", "") is True)

fresh = _FakeDisk(smart_serial="", capacity_bytes=4000787030016)
check("第一次檢查也不准靠型號＋容量猜（同型號同容量會認錯）",
      smartctl._matches(parsedB, fresh, "", "WDC WD40EZRZ-00GXCB0") is False)
check("對方沒有序號 → 一律不認",
      smartctl._matches({"serial": "", "model": "WDC WD40EZRZ-00GXCB0",
                         "capacity_bytes": 4000787030016},
                        fresh, "", "WDC WD40EZRZ-00GXCB0") is False)

# ===================================================== H. 真的呼叫 check_disk()
#
# ★ 這一段是 v0.7.2 補的，因為**整個健康檢查功能死了兩個版本都沒被發現**：
#   health/__init__.py 少 import 一個名字，check_disk() 一呼叫就 NameError，
#   而三個呼叫端都包在 except Exception 裡 → 畫面只寫「健康檢查跳過」，
#   看起來跟「外接盒不傳 SMART」一模一樣。
#
#   為什麼八個版本都沒抓到：這支測試（還有 make_report_fixture）都是自己
#   組好 snapshot 再直接呼叫 health._insert()，剛好繞過唯一壞掉的那一層。
#   **測試繞過的那一層，就是沒有測試的那一層。**
#
#   後果不只是「看不到健康狀態」：health_verdict 永遠 NULL
#   → policy._verdict() 回 unknown → can_hold_irreplaceable() 永遠 True
#   → risk_summary() 永遠是空的 → 使用者選 (b) 換來的保護完全沒生效。
print("\nH. check_disk() 這個進入點本身要能跑（不是只測內部函式）")
import tempfile  # noqa: E402
probe_dir = tempfile.mkdtemp()
try:
    snap = health.check_disk(did, probe_dir, quiet=True)
    ran = True
except Exception as e:
    ran = f"{type(e).__name__}: {e}"
check("★ check_disk() 呼叫得起來（不是 NameError）", ran is True, str(ran))
if ran is True:
    check("回傳有 verdict", bool(snap.get("verdict")), str(snap.get("verdict")))
    check("★ 真的寫進 disk_health 表",
          db.scalar("SELECT COUNT(*) FROM disk_health WHERE disk_id=?",
                    (did,), 0) >= 1)
    check("★ 真的寫回 disk.health_verdict（policy 靠這個欄位）",
          disks.get_disk(did)["health_verdict"] is not None,
          str(disks.get_disk(did)["health_verdict"]))
    from diskorg import policy  # noqa: E402
    check("policy 讀得到判定（不是永遠 unknown）",
          policy._verdict(disks.get_disk(did)) == snap["verdict"],
          f'{policy._verdict(disks.get_disk(did))} vs {snap["verdict"]}')

print("\nH2. 設定檔的 event_days 要真的傳到 winevent.collect()")
seen = {}
_real_collect = health.winevent.collect
health.winevent.collect = lambda **kw: (seen.update(kw) or
                                        {"count": 0, "events": [],
                                         "attributable": True})
try:
    s_ = config.load_settings()
    s_["health"]["event_days"] = 47
    config.save_settings(s_)
    health.check_disk(did, probe_dir, quiet=True)
finally:
    health.winevent.collect = _real_collect
check("★ event_days 有傳下去（舊版完全沒接）", seen.get("days") == 47,
      str(seen.get("days")))

db.close()
print("\n" + ("全部通過。" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
