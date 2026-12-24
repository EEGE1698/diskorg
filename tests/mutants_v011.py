"""反向驗證（v0.11.0）：每次拆掉一道保護，跑相關測試，看測試有沒有失敗。只動暫存的副本。

    python tests/mutants_v011.py
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

SRC = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable
OUT = pathlib.Path(tempfile.mkdtemp(prefix="diskorg_mut_"))
H, A, N, P = "home.py", "app.py", "nav.py", "pages.py"
M = [
 ("執行前不再確認同一顆", H, "            return None if now is None else fn(*before, now)", "            return fn(*before, now or vol)", "30 20"),
 ("倒數到了直接掃", H, "            self.act.identified(vol)\n", "            self.act.identified(vol)\n            self.act.scan(None, vol)\n", "30 20"),
 ("無法確定時 Enter 當成同一顆", N, "        if not value:\n            continue\n        if value.lower() == \"q\":\n            raise Quit\n        if value == \"0\":\n            return None\n        if value.isdecimal()", "        if not value:\n            return 1\n        if value.lower() == \"q\":\n            raise Quit\n        if value == \"0\":\n            return None\n        if value.isdecimal()", "30 20 28"),
 ("雲端硬碟也倒數", H, 'vol.extra.get("disk_number") is not None\n                and', 'True\n                and', "30"),
 ("系統碟也自動辨識", H, "and not self.act.is_system(vol))", ")", "30 20"),
 ("讀不到當成沒接上", H, "            self.trouble = f\"{type(e).__name__}: {e}\"", "            pass", "20"),
 ("碟出事後照樣查能不能退出", H, "can_eject = not gone and self.act.can_eject(vol)", "can_eject = self.act.can_eject(vol)", "21 30"),
 ("出事後照樣給安全退出", H, "        gone = any(s in scanner.DISK_FAULT_STATES for s in states)", "        gone = False", "21 30"),
 ("不能退出時沒提醒", H, '([] if can_eject else ["要拔除時', '([] if True else ["要拔除時', "21 20"),
 ("停用的也能掃", H, '            if not row()["active"]:\n                return [nav', '            if False:\n                return [nav', "30 20"),
 ("在新增頁跳過變成返回", H, 'return text or ""', 'return text or "0"', "30"),
 ("動作失敗不說", H, '            ui.error(f"{name}沒有成功：{type(e).__name__}: {e}")\n', "", "30 20"),
 ("退出前不再確認", A, "    if not _still_same(v):\n        return False\n    done, why", "    done, why", "21"),
 ("一起退出不問", A, '        if not ui.ask_yes_no("要一起退出嗎？", default=False):\n            return False\n', "", "21"),
 ("已建檔的又登記一次", A, "    if known is not None and not why:\n", "    if False:\n", "20"),
 ("一鍵登記套用媒體池建議", A, "    pool = disks.quick_pool(v)\n", "    pool = disks.guess_pool(v)\n", "20"),
 ("完整重掃不封存", A, '            new_id, moved = disks.archive_catalog(d["disk_id"])', '            new_id, moved = 0, 0', "20"),
 ("完整重掃不問", A, '        if not ui.ask_yes_no("要完整重掃嗎？", default=False):\n            return None\n', "", "20"),
 ("備份失敗照樣重掃", A, '            ui.info("舊清單沒有動，也沒有開始掃。先解決備份的問題（通常是空間不夠）。")\n            ui.pause()\n            return None', '            ui.info("舊清單沒有動，也沒有開始掃。先解決備份的問題（通常是空間不夠）。")\n            new_id, moved = 0, 0', "20"),
 ("沒掃完也存清單檔", A, "    if d2 and policy.disk_is_scan_trusted(d2)[0]:\n        ui.ok(\"這顆碟掃完了。\")\n        try:", "    if d2:\n        ui.ok(\"這顆碟掃完了。\")\n        try:", "20"),
 ("新增頁換碟照樣登記", P, "        if v is None or not app._still_same(v):", "        if v is None:", "20"),
 ("新增頁取名後換碟照樣掃", P, "        if d is not None and app._still_same(v):", "        if d is not None:", "20"),
 ("系統碟不問就登記", P, '        if not ui.ask_yes_no("還是要新增它嗎？", default=False):\n            return None\n', "", "20"),
 ("沒接上也進掃描頁", P, "    if _online(disk_id) is None:\n        return\n", "", "24_menu"),
 ("掃描前不再確認在線", P, "            found = _online(disk_id)\n", "            found = seen\n", "24_menu 20"),
 ("格式化過的直接當已建檔", "arrive.py", "    if why:\n        return Arrival(\"uncertain\"", "    if False:\n        return Arrival(\"uncertain\"", "22 _flow 29"),
 ("Q 停不下掃描", "scanwatch.py", 'raise KeyboardInterrupt', 'pass', "31"),
 ("爭議區改了不備份", A, "                changed = True\n                continue", "                continue", "24_menu"),
]


def one(m):
    name, f, a, b, tests = m
    d = OUT / str(M.index(m))
    shutil.copytree(SRC, d, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "data", "exports", "config"))
    p = d / "diskorg" / f
    s = p.read_text(encoding="utf-8").replace("\r\n", "\n")
    n = s.count(a)
    if not n or (n > 1 and f != "scanwatch.py"):
        return False, f"??  {name}：要改的地方出現 {n} 次"
    p.write_text(s.replace(a, b), encoding="utf-8", newline="\n")
    for t in tests.split():
        path = sorted((d / "tests").glob(f"smoke{t}*.py"))[0]
        tmp = d / "_tmp" / t
        tmp.mkdir(parents=True)
        env = {**os.environ, "TEMP": str(tmp), "TMP": str(tmp), "PYTHONUTF8": "1"}
        try:
            rc = subprocess.run([PY, str(path)], cwd=d, env=env, capture_output=True, timeout=90,
                                stdin=subprocess.DEVNULL).returncode
        except subprocess.TimeoutExpired:
            rc = "卡住"
        if rc:
            return True, f"抓到    {name}：{path.name}"
    return False, f"★漏掉  {name}"


def main() -> int:
    missed = 0
    with cf.ThreadPoolExecutor(6) as ex:
        for ok, line in ex.map(one, M):
            missed += not ok
            print(line, flush=True)
    print(f"共 {len(M)} 道，漏掉 {missed} 道。暫存副本在 {OUT}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
