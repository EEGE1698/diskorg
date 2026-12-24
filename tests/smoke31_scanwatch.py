"""掃描中斷提示的隔離測試。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("scanwatch")
from diskorg import db, disks, identity, scanner, volumes  # noqa: E402
from diskorg.scanwatch import ScanWatch  # noqa: E402

ck = _bootstrap.Checker("smoke31：掃描中 Q 與接上提示")
config.ensure_dirs()
settings = config.load_settings()
settings["thumbs"]["enabled"] = False
settings["backup"]["before_scan"] = False
settings["backup"]["after_each_disk"] = False
config.save_settings(settings)
db.init_db()
identity.volume_guid_for = lambda _m: "{SCANWATCH}"

base = Path(_bootstrap.SANDBOX) / "scanwatch_sources"
base.mkdir(parents=True, exist_ok=True)


def fixture(label: str, count: int = 8) -> tuple[int, str]:
    mount = base / label
    mount.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (mount / f"f{i:02}.txt").write_bytes((f"{label}-{i}" * 400).encode())
    vol = volumes.Volume(mount=str(mount), label=label, serial=label,
                         filesystem="NTFS", capacity_bytes=1000000,
                         free_bytes=500000, drive_type="fixed", bus_type="USB")
    return disks.register(vol, label, pool="main"), str(mount)


class FakeWatcher:
    def __init__(self, events=()):
        self.events = list(events)

    def poll(self):
        return self.events.pop(0) if self.events else []


def make_watch(keys=(), answer="0", watcher=None, calls=None):
    pending = list(keys)
    calls = calls if calls is not None else []
    now = [0.0]
    watch = ScanWatch(lambda: pending.pop(0), lambda: bool(pending),
                      watcher or FakeWatcher(), lambda: now[0],
                      lambda prompt: (calls.append(prompt) or answer),
                      lambda text: calls.append(text))
    watch.mount = "R:\\"
    watch._key_queue = pending
    return watch, now, calls


def files(did):
    return sorted(r[0] for r in db.q(
        "SELECT rel_path FROM file WHERE disk_id=? AND missing_since IS NULL", (did,)))


did, mount = fixture("walk-stop")
ticks = [0]
walk_watch, walk_now, _ = make_watch(["x"], "1")


def stop_walk():
    ticks[0] += 1
    walk_now[0] += 0.3
    if ticks[0] == 5:
        walk_watch._key_queue.append("q")
    walk_watch.tick()


r = scanner.scan(did, mount, do_probe=False, on_tick=stop_walk)
ck("走訪中斷回報 interrupted", r["walk"]["status"] == "interrupted", str(r["walk"]["status"]))
partial = files(did)
ck("中斷後已存部分進度", bool(partial) and len(partial) < 8, str(partial))
r2 = scanner.scan(did, mount, do_probe=False)
expected_did, expected_mount = fixture("walk-reference")
scanner.scan(expected_did, expected_mount, do_probe=False)
ck("續掃完成且檔案清單與不中斷相同",
   r2["walk"]["status"] == "done" and files(did) == files(expected_did),
   f'{r2["walk"]["status"]}: {files(did)} / {files(expected_did)}')

did_probe, mount_probe = fixture("probe-stop", 4)
scanner.scan(did_probe, mount_probe, do_probe=False)
probe_ticks = [0]
probe_watch, probe_now, _ = make_watch(["Q"], "1")


def stop_probe():
    probe_ticks[0] += 1
    probe_now[0] += 0.3
    probe_watch.tick()


pr = scanner.scan(did_probe, mount_probe, do_walk=False, on_tick=stop_probe)
ck("探測中斷回報 interrupted", pr["probe"]["status"] == "interrupted", str(pr["probe"]["status"]))

watch, now, prompts = make_watch(["ｑ"], "0")
watch.tick()
ck("全形 Q 選繼續後只詢問一次", len(prompts) == 1 and "要停止掃描嗎？" in prompts[0], str(prompts))
watch, now, prompts = make_watch(["x"])
watch.tick()
ck("其他鍵被讀掉、不詢問", prompts == [])
watch.tick()
ck("0.25 秒內 tick 直接返回", len(prompts) == 0)
watch, now, prompts = make_watch(["ㄆ"], "1")
try:
    watch.tick()
    stopped = False
except KeyboardInterrupt:
    stopped = True
ck("注音 ㄆ 可確認停止", stopped)

watch, now, prompts = make_watch()
watch.out = lambda _text: (_ for _ in ()).throw(RuntimeError("輸出錯誤"))
watch.watcher = type("BrokenWatcher", (), {
    "poll": lambda self: (_ for _ in ()).throw(RuntimeError("監看錯誤"))})()
now[0] = 1.0
watch.tick()
ck("tick 內部錯誤不會往外影響掃描", watch._disabled)

did_arrive, mount_arrive = fixture("arrival", 2)
watcher = FakeWatcher([[('plugged', 'F:\\')]])
watch, now, prompts = make_watch(watcher=watcher)
watch.tick()
ck("接上另一顆有記錄", watch.arrived == ["F"] and any("F: 已接上" in x for x in prompts),
   str((watch.arrived, prompts)))
watch, now, prompts = make_watch(watcher=FakeWatcher([[('unplugged', 'R:\\')]]))
watch.tick()
ck("拔除正在掃描的磁碟提示暫停", any("硬碟已離線" in x for x in prompts), str(prompts))

did_a, mount_a = fixture("equiv-a", 5)
did_b, mount_b = fixture("equiv-b", 5)
for source in Path(mount_a).iterdir():
    (Path(mount_b) / source.name).write_bytes(source.read_bytes())
scanner.scan(did_a, mount_a)
scanner.scan(did_b, mount_b, on_tick=lambda: None)


def tables(did):
    result = {}
    for table in ("file", "folder"):
        cols = [r[1] for r in db.q(f"PRAGMA table_info({table})")
                if r[1] not in ("disk_id", "file_id", "folder_id", "seen_run")
                and r[1] != "ctime" and "time" not in r[1]
                and not r[1].endswith(("_at", "_since"))]
        rows = db.q(f"SELECT {','.join(cols)} FROM {table} WHERE disk_id=? ORDER BY 1", (did,))
        result[table] = [tuple(row) for row in rows]
    return result


same = tables(did_a) == tables(did_b)
ck("有無 on_tick 的 file/folder 內容完全相同", same,
   "rows differ" if not same else "")

did_continue, mount_continue = fixture("continue-q", 5)
did_plain, mount_plain = fixture("continue-plain", 5)
for source in Path(mount_continue).iterdir():
    (Path(mount_plain) / source.name).write_bytes(source.read_bytes())
continue_watch, continue_now, _ = make_watch(["q"], "0")


def continue_tick():
    continue_now[0] += 0.3
    continue_watch.tick()


scanner.scan(did_continue, mount_continue, on_tick=continue_tick)
scanner.scan(did_plain, mount_plain)
ck("掃描中按 Q 選繼續，檔案清單與未按鍵相同",
   files(did_continue) == files(did_plain),
   str((files(did_continue), files(did_plain))))
keys = ["\x03"]
try:
    ScanWatch(lambda: keys.pop(0), lambda: bool(keys), type("W", (), {"poll": lambda self: []})(), lambda: 1.0, lambda _t: "0",
              lambda _t: None).tick()
    stopped = False
except KeyboardInterrupt:
    stopped = True
ck("緩衝區裡的 Ctrl+C 照樣算中斷，不會被吃掉", stopped)
ck("走完整顆會記下當時的已用空間",
   (disks.get_disk(did_plain)["scanned_used_bytes"] or 0) > 0)
db.close()
sys.exit(ck.finish())
