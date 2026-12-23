"""測試共用的開場：路徑隔離 + fixture 自備。

為什麼要有這個檔案：

  v0.7.1 之前，`smoke.py` 與 `smoke2.py` 都假設 `/tmp/testdisk` 已經存在，
  要先手動跑 `make_fixture.py` 才行。使用者直接執行時兩支都當場崩潰——
  而我在報告裡卻寫「九支全 PASS」。**測試如果不能獨立跑起來，
  「全部通過」這句話就沒有意義。**

  更糟的是 `smoke.py` 當時連一個 assert 都沒有、也沒有 sys.exit，
  它只有崩潰才會失敗，跑完印個 DONE 就被我當成通過。

所以現在：
  * 每支測試自己建 fixture（不存在才建），不依賴執行順序
  * 每支測試都有 check()/FAIL/sys.exit 的收尾
  * `run_all.py` 是唯一該用的入口，它會回報真正的成敗

★★ v0.9.1：測試**只能**碰沙盒（系統暫存資料夾底下的 diskorg_test_sandbox）。

  以前每支測試各自改 config.DATA_DIR／DB_PATH……，但**沒有一支改到
  BACKUP_DIR**（它是 v0.8.2 才加的，而改路徑的那幾行散在十一支測試裡）。
  於是任何會呼叫 scanner.scan() 的測試都把備份寫進**真正的 data/backups**，
  而備份完會順手 prune_backups() —— 使用者照 README 跑一次 run_all.py，
  自己的舊備份就被測試產生的假備份擠掉、刪掉了。
  smoke3 還會把 event_days=47 存進**真正的** config/settings.json，
  smoke.py 會照真正設定裡的 second_copy_dir 把測試編目複製到使用者的外接碟。

  同一個形狀又出現一次：**加了新東西（BACKUP_DIR），沒回頭找所有碰它的地方**。
  所以這次不再靠「每支測試記得改對每一個常數」，改成：
    1. 只有 isolate() 一個地方改路徑，而且是**整組**改（PATH_ATTRS）
    2. 改完之後掃過所有已載入的 diskorg 模組，把「import 時抄走的舊值」也換掉
    3. 最後 assert 每一個路徑都在沙盒裡，不在就當場結束（不是印警告）
    4. run_all.py 另外對真正的 data/ exports/ config/ 做前後快照，
       有任何一個檔案被動到，那支測試就算失敗
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 沙盒：測試唯一可以寫、可以刪的地方。刻意放在系統暫存資料夾，
# 而不是專案資料夾底下——專案資料夾是使用者放 data/、config/、
# 以及自己手動備份（data_old、settings_備份.json……）的地方。
SANDBOX = Path(tempfile.gettempdir()) / "diskorg_test_sandbox"
# 假硬碟（fixture）放這裡。各支測試共用，run_all 每支之間會整個清掉。
FIX = str(SANDBOX / "fx")

# config 裡所有「會落地」的路徑。新增路徑常數時**一定要加進這裡**，
# 否則 assert_sandboxed() 不會檢查它——smoke14 有一條斷言會比對
# config 模組裡所有 Path 型別的常數跟這個清單是不是一致。
PATH_ATTRS = ("CONFIG_DIR", "DATA_DIR", "THUMB_DIR", "EXPORT_DIR", "LOG_DIR",
              "DB_PATH", "BACKUP_DIR", "SETTINGS_PATH", "EXCLUDE_RULES_PATH",
              "KEYWORD_RULES_PATH")


def inside_sandbox(p) -> bool:
    try:
        a = os.path.normcase(os.path.realpath(str(p)))
        b = os.path.normcase(os.path.realpath(str(SANDBOX)))
    except OSError:
        return False
    return a == b or a.startswith(b + os.sep)


def sandbox_paths(tag: str) -> dict:
    base = SANDBOX / tag
    data = base / "data"
    cfg = base / "config"
    return {
        "CONFIG_DIR": cfg,
        "DATA_DIR": data,
        "THUMB_DIR": data / "thumbs",
        "LOG_DIR": data / "logs",
        "DB_PATH": data / "catalog.db",
        "BACKUP_DIR": data / "backups",
        "EXPORT_DIR": base / "exports",
        "SETTINGS_PATH": cfg / "settings.json",
        "EXCLUDE_RULES_PATH": cfg / "exclude_rules.txt",
        "KEYWORD_RULES_PATH": cfg / "keyword_rules.txt",
    }


def isolate(tag: str):
    """把所有會落地的路徑指到這支測試自己的沙盒資料夾，並清乾淨。

    回傳 config 模組。一定要在 `db.init_db()` 之前呼叫。
    """
    from diskorg import config
    new = sandbox_paths(tag)
    old = {k: getattr(config, k) for k in PATH_ATTRS}
    shutil.rmtree(SANDBOX / tag, ignore_errors=True)
    for k, v in new.items():
        setattr(config, k, v)
    # 已經載入的模組裡，import 當下抄走的舊值（例如 db.DB_PATH、
    # report.EXPORT_DIR、probes.thumbs.THUMB_DIR、app 的一整串）也要換掉。
    for name, mod in list(sys.modules.items()):
        if mod is None or mod is config or not name.startswith("diskorg"):
            continue
        for k in PATH_ATTRS:
            cur = getattr(mod, k, None)
            if cur is not None and cur == old[k]:
                setattr(mod, k, new[k])
    # 設定快取可能是在改路徑之前載入的（真正的 settings.json）
    config._settings_cache = None
    s = config.load_settings(reload=True)
    # 測試一律不准放第二份備份到任何地方
    s.setdefault("backup", {})["second_copy_dir"] = ""
    s["backup"]["second_copy_id"] = ""
    assert_sandboxed()
    # 測試用的「硬碟」是暫存資料夾，不是磁碟機根目錄。Windows 讀不到資料夾的卷序號，
    # 掃描會停在「無法確認身分」——所以身分偵測走開發環境（非 Windows）那條路。
    # 真的磁碟區身分偵測由 docs/真機驗證清單.md 負責。
    from diskorg import identity, volumes
    identity.IS_WINDOWS = False
    # PowerShell 查型號與碟序號一次要好幾秒（開發環境沒有這一步），
    # 會讓「剛改過的檔案要複驗」那幾項超過時間窗、測不到
    volumes._enrich_windows = lambda vols: None
    # 測試不可以真的跳出系統管理員視窗。畫面上「要用系統管理員重開嗎」預設是 Y，
    # 測試只要餵一個 Enter 就會開出真的程式（真的發生過）。要測重開的自己換掉這個函式。
    from diskorg import winadmin
    winadmin._shell_execute = lambda *a, **k: 0
    return config


def assert_sandboxed() -> None:
    """每一個已載入 diskorg 模組裡的路徑常數都必須在沙盒裡。"""
    bad = []
    for name, mod in list(sys.modules.items()):
        if mod is None or not name.startswith("diskorg"):
            continue
        for k in PATH_ATTRS:
            v = getattr(mod, k, None)
            if v is None:
                continue
            if not inside_sandbox(v):
                bad.append(f"{name}.{k} = {v}")
    if bad:
        raise SystemExit("測試隔離失敗（會碰到真正的資料夾），拒絕執行：\n  "
                         + "\n  ".join(bad))


def fixture_path(name: str) -> str:
    return FIX + "/" + name


# make_fixture.py 建完最後一步寫的記號（放在假碟資料夾旁邊）。內容是版本：
# 假碟的內容改了就換版本，舊的半套／舊版假碟會被重建。
FIXTURE_VERSION = "2"


def fixture_marker(path: str) -> str:
    return str(path).rstrip("/\\") + ".complete"


def _fixture_ok(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    try:
        with open(fixture_marker(path), encoding="utf-8") as f:
            return f.read().strip() == FIXTURE_VERSION
    except OSError:
        return False


def ensure_fixture(path: str | None = None) -> str:
    """確保 fixture **完整**存在；不完整或不存在就重建。回傳路徑。

    ★ 以前只看「資料夾存在而且不是空的」。make_fixture.py 在沒裝 ffmpeg 的環境
      建到一半就崩了，留下半套假碟，這裡照樣當成可以用——smoke2.py 接著就
      找不到「文件」資料夾。現在只認 make_fixture.py 最後寫的完成記號。
    """
    path = path or fixture_path("testdisk")
    if _fixture_ok(path):
        return path
    script = os.path.join(TESTS, "make_fixture.py")
    r = subprocess.run([sys.executable, script, path],
                       capture_output=True, text=True)
    if not _fixture_ok(path):
        raise SystemExit(
            f"建不出完整的測試用假碟 {path}：\n{r.stdout[-500:]}\n{r.stderr[-500:]}")
    return path


class Checker:
    """最小的斷言收集器。收尾一定要呼叫 finish()。"""

    def __init__(self, title: str = ""):
        self.failed: list[str] = []
        self.n = 0
        if title:
            print(title)

    def __call__(self, name, cond, extra=""):
        self.n += 1
        print(f"  {'PASS' if cond else 'FAIL'}  {name}"
              + (f"  {extra}" if extra else ""))
        if not cond:
            self.failed.append(name)
        return bool(cond)

    def section(self, text: str):
        print(f"\n{text}")

    def finish(self):
        print("\n" + (f"全部通過。（{self.n} 項）" if not self.failed
                      else f"失敗 {len(self.failed)} 項：{self.failed}"))
        sys.exit(1 if self.failed else 0)
