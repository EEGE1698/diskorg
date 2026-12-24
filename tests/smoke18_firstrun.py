"""v0.9.4：第一次安裝與開啟（使用者實測回報）。

使用者原話：「README一堆修改版本，根本不是給安裝者看的，再來我照步驟執行也沒操作視窗給我，
也沒給我接下來的步驟，重點聯SETUP點下去也沒正確的字體出現，全是亂碼」。

每一段都是「修之前會發生的事」，拆掉對應的修正就會失敗：
  A 啟動檔：純 ASCII + CRLF（中文 .bat 在繁中 Windows 是亂碼、指令會被讀錯）；
    沒有括號區塊；結束碼用「等於 0」判斷（當掉是負數，`if errorlevel 1` 會當成成功）；
    requirements.txt 純 ASCII（pip 用 cp950 讀它，中文註解會讓 pip 當場出錯）
  B 第一次準備環境（scripts/setup_env.py）：舊 Python 也讀得懂、會先問、
    失敗說得出原因、成功之後直接進程式
  C 程式出錯：錯誤經過存到 data/logs、畫面用中文說在哪裡
  D 用系統管理員權限重開：在拿鎖之前、不靠工作目錄、按「否」會問要不要繼續
  E 首頁上方的「接下來建議做」
  F 舊版留在最外層的檔案搬進 docs\\舊版留下的檔案\\（搬，不刪、不蓋）
  G 文件：README 只寫安裝與使用、連結都連得到、程式碼沒有 SyntaxWarning
  H 「環境檢查」補裝套件
"""
from __future__ import annotations

import ast
import builtins
import importlib.util
import io
import locale
import os
import re
import shutil
import sys
import types
import warnings
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

config = _bootstrap.isolate("firstrun")
from diskorg import (__main__ as dmain, app, db, disks, firstrun, tools,  # noqa: E402
                     volumes, winadmin)
from diskorg import __version__  # noqa: E402
from diskorg.health import smartctl  # noqa: E402

ck = _bootstrap.Checker("=" * 70 + "\nsmoke18：第一次安裝與開啟（v0.9.4）")
config.ensure_dirs()
db.init_db()
SB = str(_bootstrap.SANDBOX)
ROOT = _bootstrap.ROOT


def rd(rel: str) -> bytes:
    with open(os.path.join(ROOT, *rel.split("/")), "rb") as f:
        return f.read()


def capture(fn, *a, inputs=(), **kw):
    """跑 fn，回傳 (回傳值, 畫面輸出)。inputs 依序餵給 input()。"""
    feed = list(inputs)
    real_input = builtins.input

    def fake_input(prompt=""):
        print(prompt, end="")
        if not feed:
            raise EOFError
        return feed.pop(0)

    buf = io.StringIO()
    builtins.input = fake_input
    try:
        with redirect_stdout(buf):
            rv = fn(*a, **kw)
    finally:
        builtins.input = real_input
    return rv, buf.getvalue()


class Patch:
    """一次換掉幾個屬性，離開時全部換回來。"""

    def __init__(self, *triples):
        self.t = triples
        self.old = []

    def __enter__(self):
        for obj, name, val in self.t:
            self.old.append((obj, name, getattr(obj, name)))
            setattr(obj, name, val)
        return self

    def __exit__(self, *exc):
        for obj, name, val in reversed(self.old):
            setattr(obj, name, val)


# ═══════════════════════════════════════════════ A：啟動檔
ck.section("A) 啟動檔：純 ASCII + CRLF、沒有括號區塊、結束碼判斷正確")
LAUNCHERS = ["開始.bat", "開始（系統管理員）.bat", "scripts/start.cmd"]


def batch_problems(data: bytes) -> list[str]:
    """一個 .bat/.cmd 檔在 Windows 命令列上會出事的寫法。"""
    out = []
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        out.append("有非 ASCII 的字（繁中 Windows 會讀成亂碼，指令也會被讀錯）")
        text = data.decode("utf-8", "replace")
    if b"\n" in data.replace(b"\r\n", b""):
        out.append("有只有 LF 的換行（goto／call :標籤會找不到）")
    if not data.endswith(b"\r\n"):
        out.append("最後一行沒有 CRLF")
    lines = text.replace("\r\n", "\n").split("\n")
    labels = {ln.strip()[1:].split()[0].lower() for ln in lines
              if ln.strip().startswith(":") and not ln.strip().startswith("::")
              and len(ln.strip()) > 1}
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        low = s.lower()
        if low.startswith("rem") and (len(s) == 3 or s[3] in " \t"):
            if "%" in s:
                out.append(f"第 {i} 行：rem 裡有 %（註解也會被展開）")
            continue
        if re.search(r"\bchcp\b", low):
            out.append(f"第 {i} 行：chcp")
        for m in re.finditer(r"\bgoto\s+:?(\w+)|\bcall\s+:(\w+)", s, re.I):
            lab = (m.group(1) or m.group(2)).lower()
            if lab != "eof" and lab not in labels:
                out.append(f"第 {i} 行：跳到不存在的標籤 {lab}")
        if re.search(r"\bif\s+(not\s+)?errorlevel\b", low):
            out.append(f"第 {i} 行：if errorlevel（當掉的負數結束碼會被當成成功）")
        if low.startswith("echo"):
            continue
        bare = re.sub(r'"[^"]*"', '""', s)               # 引號裡的不算
        bare = re.sub(r"\bin\s*\([^)]*\)", "in ()", bare, flags=re.I)  # for 的集合
        bare = bare.replace("in ()", "")
        if "(" in bare or ")" in bare:
            out.append(f"第 {i} 行：括號區塊（資料夾名有括號時會壞）")
    return out


for rel in LAUNCHERS:
    probs = batch_problems(rd(rel))
    ck(f"★ {rel}：沒有會在 Windows 命令列出事的寫法", not probs, "; ".join(probs))

# 反過來：檢查器真的抓得到舊版 setup.bat 那種寫法
OLD_STYLE = ("@echo off\nchcp 65001 >nul\nif errorlevel 1 (\n"
             "    echo [錯誤] 找不到 Python。\n    goto :nowhere\n)\n").encode("utf-8")
_p = " ".join(batch_problems(OLD_STYLE))
ck("  檢查器抓得到舊寫法：中文、LF、chcp、if errorlevel、括號、不存在的標籤",
   all(k in _p for k in ("非 ASCII", "LF", "chcp", "if errorlevel", "括號", "nowhere")), _p[:120])

START = rd("scripts/start.cmd").decode("ascii")
BAT = rd("開始.bat").decode("ascii")
BAT_ADMIN = rd("開始（系統管理員）.bat").decode("ascii")
ck("  start.cmd 一開始就切到程式資料夾（不信任工作目錄）",
   START.index('cd /d "%~dp0.."') < START.index("set \"VPY="))
ck("  程式用絕對路徑的 launch.py 開，而且帶 -X utf8",
   '"%VPY%" -X utf8 "%DISKORG_HOME%\\scripts\\launch.py" %*' in START)
ck("  第一次：找到的 Python 跑 setup_env.py；好了才接著開程式",
   '%SYSPY% "%DISKORG_HOME%\\scripts\\setup_env.py" %*' in START
   and START.index("setup_env.py") < START.index(":run"))
ck("  找 Python 是「跑得起來」才算（Microsoft Store 的 python 捷徑會被排除）",
   '%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 3)"' in START
   and "where py" not in START.lower())
ck("  .venv 壞了（Python 被移除）會說怎麼修，不會一閃就關",
   '"%VPY%" -c "import sys" >nul 2>&1' in START and "goto brokenvenv" in START)
ck("  一般的「開始」不要求系統管理員；系統管理員那個帶 --admin",
   "--admin" not in BAT and 'start.cmd" --admin %*' in BAT_ADMIN)
for b, name in ((BAT, "開始.bat"), (BAT_ADMIN, "開始（系統管理員）.bat")):
    chk = b.find('if not exist "%~dp0scripts\\start.cmd" goto notextracted')
    ck(f"  {name}：先確認 scripts 在（沒解壓縮就雙擊時不會一閃就關）",
       0 < chk < b.find('call "%~dp0scripts\\start.cmd"'))
    m = re.search(r"Unescape\('([^']*)'\)", b)
    msg = m.group(1).encode("ascii").decode("unicode_escape") if m else ""
    ck(f"  {name}：沒解壓縮就雙擊，會用中文說「先全部解壓縮」",
       "全部解壓縮" in msg and "scripts" in msg and "(English)" in b, msg.strip()[:40])

for name in re.findall(r"call :say (\w+)", START):
    zh = os.path.join(ROOT, "scripts", f"msg_{name}.txt")
    en = os.path.join(ROOT, "scripts", f"msg_{name}_en.txt")
    try:
        zt = open(zh, "rb").read().decode("utf-8-sig")
        et = open(en, "rb").read().decode("ascii")
    except (OSError, UnicodeDecodeError) as e:
        zt = et = ""
        print("     ", e)
    ck(f"  訊息 {name}：中文（UTF-8）與英文（ASCII）兩份都在", bool(zt) and bool(et))
ck("  找不到 Python 的訊息有安裝指令、而且說裝完要重新雙擊",
   "winget install -e --id Python.Python.3.12" in
   open(os.path.join(ROOT, "scripts", "msg_no_python.txt"), encoding="utf-8-sig").read()
   and "再雙擊一次" in open(os.path.join(ROOT, "scripts", "msg_no_python.txt"),
                         encoding="utf-8-sig").read())

# requirements.txt：pip 在繁中 Windows 用 cp950 讀它（實際的 pip 程式碼，不是猜的）
REQ = rd("requirements.txt")
ck("★ requirements.txt 是純 ASCII", all(b < 128 for b in REQ))
try:
    from pip._internal.utils.encoding import auto_decode
except Exception:
    auto_decode = None
if auto_decode is not None:
    _real_pref = locale.getpreferredencoding
    locale.getpreferredencoding = lambda do_setlocale=True: "cp950"
    try:
        try:
            auto_decode(REQ)
            new_ok = True
        except UnicodeDecodeError:
            new_ok = False
        old_req = "# 只有兩個必要套件，其餘功能都靠外部工具（見 INSTALL.md）\nPillow>=10.0.0\n"
        try:
            auto_decode(old_req.encode("utf-8"))
            old_fails = False
        except UnicodeDecodeError:
            old_fails = True
    finally:
        locale.getpreferredencoding = _real_pref
    ck("★ 用 pip 自己的讀法（cp950）：舊的 requirements.txt 讀不了、現在的讀得了",
       old_fails and new_ok)
else:
    print("     （這裡的 pip 沒有 auto_decode，跳過實際比對）")

# ═══════════════════════════════════════════════ B：第一次準備環境
ck.section("B) scripts/setup_env.py：舊 Python 讀得懂、會先問、失敗說得出原因")
SE_PATH = os.path.join(ROOT, "scripts", "setup_env.py")
se_src = open(SE_PATH, encoding="utf-8").read()
tree = ast.parse(se_src)
modern = []
for node in ast.walk(tree):
    if isinstance(node, (ast.JoinedStr, ast.AnnAssign, ast.NamedExpr, ast.Nonlocal,
                         ast.YieldFrom, ast.AsyncFunctionDef, ast.Await)):
        modern.append(f"{type(node).__name__}@{node.lineno}")
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        if a.kwonlyargs or a.posonlyargs or node.returns is not None or any(
                x.annotation is not None for x in a.args + a.kwonlyargs):
            modern.append(f"新式參數或型別標註@{node.lineno}")
    if isinstance(node, ast.Raise) and node.cause is not None:
        modern.append(f"raise from@{node.lineno}")
ck("★ 沒有新版才有的語法（f-string、型別標註、:= …）：Python 太舊時要能用中文說清楚",
   not modern, ", ".join(modern[:6]))
ck("  有 from __future__ import print_function（Python 2 也能印出說明）",
   "from __future__ import print_function" in se_src)
ck("  版本檢查在做任何事之前",
   se_src.index("if sys.version_info < MIN_VERSION:") < se_src.index("return setup(ROOT)"))

spec = importlib.util.spec_from_file_location("se_test", SE_PATH)
se = importlib.util.module_from_spec(spec)
spec.loader.exec_module(se)

reqs = se.read_requirements(ROOT)
ck("  requirements.txt 讀得出來，而且每個套件都知道 import 名字與用途",
   [n for _s, n in reqs] == ["pillow", "pillow-heif"]
   and all(n in se.PACKAGES for _s, n in reqs), str(reqs))


class FakeSys(types.ModuleType):
    pass


def with_version(ver):
    fs = FakeSys("sys")
    fs.__dict__.update(sys.__dict__)
    fs.version_info = ver
    return fs


with Patch((se, "sys", with_version((3, 8, 10, "final", 0)))):
    rc38, out38 = capture(se.main)
ck("  Python 3.8：回傳 3，中文說版本太舊、給安裝指令",
   rc38 == 3 and "版本太舊" in out38 and "3.8" in out38 and "winget install" in out38)
with Patch((se, "sys", with_version((3, 5, 2, "final", 0)))):
    rc35, out35 = capture(se.main)
ck("  Python 3.5（印中文可能出錯）：改用英文說",
   rc35 == 3 and "needs Python 3.10" in out35 and all(ord(c) < 128 for c in out35))

RT = os.path.join(SB, "_fr_root")


def new_root():
    shutil.rmtree(RT, ignore_errors=True)
    os.makedirs(RT)
    shutil.copy2(os.path.join(ROOT, "requirements.txt"), RT)
    return RT


# ★ 這裡也一律換成假的：程式被拆壞（不問就裝）時，測試不可以真的建 venv、連網路裝套件
did_work = []
no_work = ((se, "run_logged", lambda *a, **k: did_work.append(a[0]) or 1),
           (se, "install_packages", lambda *a, **k: did_work.append("pip") or []))
new_root()
with Patch(*no_work):
    rcn, outn = capture(se.setup, RT, inputs=["n"])
ck("★ 先問「要開始嗎」：回答 N 什麼都不做（沒有 .venv、沒有紀錄檔、沒有跑任何指令）",
   rcn == 2 and "要開始嗎" in outn and "什麼都沒有做" in outn and not did_work
   and not os.path.exists(os.path.join(RT, ".venv"))
   and not os.path.exists(os.path.join(RT, "data")))
new_root()
with Patch(*no_work):
    rce, oute = capture(se.setup, RT, inputs=[])
ck("  沒有人回答（輸入被關掉）也當成「不要」", rce == 2 and not did_work
   and not os.path.exists(os.path.join(RT, ".venv")))
ck("  問之前先說清楚要做什麼、要網路、不會碰硬碟上的檔案",
   all(k in outn for k in (".venv", "Pillow".lower(), "需要網路", "一個都不會碰")))

calls = []


def fake_run_ok(cmd, log, show=True, indent="      ", tail=None):
    calls.append(cmd)
    if "venv" in cmd:
        vp = se.venv_python(RT)
        os.makedirs(os.path.dirname(vp), exist_ok=True)
        open(vp, "w").close()
    log.write("fake " + " ".join(cmd))
    return 0


new_root()
with Patch((se, "run_logged", fake_run_ok),
           (se, "install_packages", lambda p, r, log, tails=None: [])):
    rcy, outy = capture(se.setup, RT, inputs=["", ""])
logs = sorted(os.listdir(os.path.join(RT, "data", "logs"))) if os.path.isdir(
    os.path.join(RT, "data", "logs")) else []
ck("★ 按 Enter（=Y）：建 .venv、裝套件、說「準備好了」、按 Enter 進程式（回傳 0）",
   rcy == 0 and "準備好了" in outy and "按 Enter 進入程式……" in outy
   and os.path.isfile(se.venv_python(RT)), outy[-80:])
ck("  建 .venv 用的是正在跑的這個 Python", calls and calls[0][:3] == [sys.executable, "-m", "venv"])
ck("  安裝紀錄寫在 data/logs/安裝紀錄_<時間>.txt，畫面有說在哪",
   len(logs) == 1 and logs[0].startswith("安裝紀錄_") and "安裝紀錄：data" in outy, str(logs))

new_root()
with Patch((se, "run_logged", fake_run_ok),
           (se, "install_packages", lambda p, r, log, tails=None: [r[1]])):
    rcf, outf = capture(se.setup, RT, inputs=["", ""])
ck("  套件裝不起來：說是哪一個、做什麼用、多半是網路，問要不要先開程式（Y → 0）",
   rcf == 0 and "pillow-heif" in outf and "HEIC" in outf and "網路" in outf
   and "其他 → 設定 → 外部工具" in outf and "先開程式嗎" in outf)
new_root()
with Patch((se, "run_logged", fake_run_ok),
           (se, "install_packages", lambda p, r, log, tails=None: [r[1]])):
    rcf2, _o = capture(se.setup, RT, inputs=["", "n"])
ck("  pip 說要編譯（Python 太新、沒有對應版本）：建議改裝 3.12，不是說沒網路",
   "3.12" in " ".join(se.failure_hint({"pillow": ["error: Microsoft Visual C++ 14.0 or "
                                                  "greater is required."]}))
   and "網路" not in " ".join(se.failure_hint({"pillow": ["Failed to build pillow"]})))
ck("  .venv 裡沒有 pip：叫人把 .venv 改名重來",
   ".venv" in " ".join(se.failure_hint({"x": ["C:\\v\\python.exe: No module named pip"]})))
ck("  看不出原因：當成網路問題", "網路" in " ".join(se.failure_hint({"x": ["ReadTimeoutError"]})))
ck("  套件裝不起來、回答先不要開 → 2（start.cmd 停下來讓人看）", rcf2 == 2)


def fake_run_novenv(cmd, log, show=True, indent="      ", tail=None):
    if tail is not None:
        tail.append("C:\\x\\python.exe: No module named venv")
    return 1


new_root()
with Patch((se, "run_logged", fake_run_novenv)):
    rcv, outv = capture(se.setup, RT, inputs=[""])
ck("★ 建不出 .venv：回傳 4，而且說得出是 Python 不完整（不是只說「資料夾不能寫」）",
   rcv == 4 and "不完整" in outv and "winget install" in outv and "安裝紀錄" in outv)


def fake_run_perm(cmd, log, show=True, indent="      ", tail=None):
    if tail is not None:
        tail.append("PermissionError: [WinError 5] 存取被拒。")
    return 1


new_root()
with Patch((se, "run_logged", fake_run_perm)):
    rcp, outp = capture(se.setup, RT, inputs=[""])
ck("  其他原因（不能寫）：說搬到 D:\\diskorg 再試", rcp == 4 and "D:\\diskorg" in outp)

# 真的跑一個子行程：輸出一行一行印出來、寫進紀錄、最後幾行留著
new_root()
lg = se.Log(RT)
tail = []
rc_rl, out_rl = capture(se.run_logged, [sys.executable, "-c",
                                        "print('第一行'); print('second'); raise SystemExit(3)"],
                        lg, tail=tail)
logtxt = open(lg.path, encoding="utf-8").read() if lg.path else ""
ck("  run_logged：離開碼、畫面、紀錄、最後幾行都對（中文不會變亂碼）",
   rc_rl == 3 and "第一行" in out_rl and "第一行" in logtxt and tail[-1] == "second"
   and "離開碼 3" in logtxt)
ck("  missing_modules：真的去那個 Python 裡 import 看看",
   se.missing_modules(sys.executable, [("json", "json"), ("no-such-pkg-xyz", "no-such-pkg-xyz")])
   == [("no-such-pkg-xyz", "no-such-pkg-xyz")])

# ═══════════════════════════════════════════════ C：程式出錯
ck.section("C) 程式出錯：存到 data/logs、用中文說在哪裡")


def boom():
    raise RuntimeError("測試用的錯誤 ABC")


def logs_now():
    try:
        return sorted(n for n in os.listdir(config.LOG_DIR) if n.startswith("程式出錯_"))
    except OSError:
        return []


before = logs_now()
with Patch((app, "main", boom)):
    rc_c, out_c = capture(dmain.run, [])
after = logs_now()
new_logs = [n for n in after if n not in before]
crash_txt = open(os.path.join(config.LOG_DIR, new_logs[0]), encoding="utf-8").read() \
    if new_logs else ""
ck("★ 沒接住的錯誤：回傳 1、存一份「程式出錯_<時間>.txt」（在沙盒的 data/logs）",
   rc_c == 1 and len(new_logs) == 1 and _bootstrap.inside_sandbox(config.LOG_DIR), str(new_logs))
ck("  紀錄裡有版本、Python、完整的錯誤經過",
   f"v{__version__}" in crash_txt and "Python" in crash_txt and "Traceback" in crash_txt
   and "測試用的錯誤 ABC" in crash_txt)
ck("  畫面用中文說：出錯、紀錄在哪、只讀不寫、錯誤訊息是什麼",
   "程式出錯" in out_c and new_logs and new_logs[0] in out_c and "只「讀」你的硬碟" in out_c
   and "RuntimeError: 測試用的錯誤 ABC" in out_c)
with Patch((app, "main", boom)):
    capture(dmain.run, [])
ck("  同一秒出錯兩次：不蓋掉前一份", len(logs_now()) == len(after) + 1)


def ctrl_c():
    raise KeyboardInterrupt


n0 = len(logs_now())
with Patch((app, "main", ctrl_c)):
    rc_k, out_k = capture(dmain.run, [])
ck("  Ctrl+C 不算出錯：回傳 0、不寫紀錄", rc_k == 0 and len(logs_now()) == n0)
for code, want in ((0, 0), (None, 0), (5, 5), ("訊息", 1)):
    def ex(code=code):
        raise SystemExit(code)
    with Patch((app, "main", ex)):
        rc_s, _o = capture(dmain.run, [])
    ck(f"  SystemExit({code!r}) → {want}", rc_s == want, str(rc_s))

blocked = os.path.join(SB, "_fr_logs_is_a_file")
with open(blocked, "w") as f:
    f.write("x")
with Patch((config, "LOG_DIR", config.Path(blocked) / "logs"), (app, "main", boom)):
    rc_b, out_b = capture(dmain.run, [])
ck("  data/logs 寫不進去：錯誤經過直接印在畫面上（不會什麼都沒有）",
   rc_b == 1 and "Traceback" in out_b and "測試用的錯誤 ABC" in out_b and "存不進" in out_b)

paused = []
with Patch((app, "main", boom), (dmain, "_pause", lambda t: paused.append(t))):
    capture(dmain.run, ["--elevated"])
    n_el = len(paused)
    capture(dmain.run, [])
ck("★ 系統管理員視窗（沒有 start.cmd 幫忙 pause）出錯時自己停下來；一般的不重複停",
   n_el == 1 and len(paused) == 1)

# ═══════════════════════════════════════════════ D：系統管理員
ck.section("D) 用系統管理員權限重開：拿鎖之前、不靠工作目錄、按「否」會問")


def win_argv(cmdline: str) -> list[str]:
    """Windows（CommandLineToArgvW）切參數的規則，拿來確認引號加得對。"""
    args, cur, i, inq, have = [], "", 0, False, False
    while i < len(cmdline):
        c = cmdline[i]
        if c == "\\":
            j = i
            while j < len(cmdline) and cmdline[j] == "\\":
                j += 1
            n = j - i
            if j < len(cmdline) and cmdline[j] == '"':
                cur += "\\" * (n // 2)
                if n % 2:
                    cur += '"'
                    i = j + 1
                else:
                    i = j
                have = True
                continue
            cur += "\\" * n
            i = j
            have = True
            continue
        if c == '"':
            inq = not inq
            have = True
        elif c in " \t" and not inq:
            if have:
                args.append(cur)
            cur, have = "", False
        else:
            cur += c
            have = True
        i += 1
    if have:
        args.append(cur)
    return args


odd = r"D:\工具 (2)\Eege's diskorg\scripts\launch.py"
with Patch((winadmin, "LAUNCHER", odd)):
    exe, params, cwd = winadmin.elevation_request()
ck("★ 參數是絕對路徑的 launch.py（空白、括號、單引號、中文都切得回原樣）",
   exe == sys.executable and win_argv(params) == ["-X", "utf8", odd, "--elevated"], params)
exe2, params2, cwd2 = winadmin.elevation_request()
ck("  平常的路徑：scripts/launch.py、工作目錄給程式資料夾",
   win_argv(params2)[2] == str(winadmin.LAUNCHER)
   and str(winadmin.LAUNCHER).endswith(os.path.join("scripts", "launch.py"))
   and os.path.isfile(winadmin.LAUNCHER) and cwd2 == str(winadmin.ROOT))
ck("  不再用 PowerShell 組指令（路徑有單引號就壞）",
   "Start-Process -FilePath" not in open(winadmin.__file__, encoding="utf-8").read()
   and "Start-Process -FilePath" not in open(smartctl.__file__, encoding="utf-8").read())

shell_calls = []
main_calls = []


def fake_shell(verb, exe, params, cwd, rc=42):
    shell_calls.append((verb, exe, params, cwd))
    return rc


def fake_main():
    main_calls.append(1)
    return 0


with Patch((winadmin, "IS_WINDOWS", True), (winadmin, "is_admin", lambda: False),
           (winadmin, "_shell_execute", fake_shell), (app, "main", fake_main),
           (dmain.time, "sleep", lambda s: None)):
    # 有人按 Enter 也一樣：重開成功之後不可以再問任何事、不可以往下開主程式
    rc_a, out_a = capture(dmain.run, ["--admin"], inputs=["", ""])
ck("★ --admin、不是系統管理員：送出重開請求就結束（不開主程式、不拿鎖、不再問）",
   rc_a == 0 and len(shell_calls) == 1 and shell_calls[0][0] == "runas" and not main_calls
   and "按「是」" in out_a and "自己關掉" in out_a and "沒有拿到" not in out_a
   and "[Y/n]" not in out_a, out_a[-60:])

shell_calls.clear()
with Patch((winadmin, "IS_WINDOWS", True), (winadmin, "is_admin", lambda: False),
           (winadmin, "_shell_execute", lambda *a: fake_shell(*a, rc=5)),
           (app, "main", fake_main)):
    rc_d1, out_d1 = capture(dmain.run, ["--admin"], inputs=["n"])
    n_main_after_no = len(main_calls)
    rc_d2, out_d2 = capture(dmain.run, ["--admin"], inputs=[""])
ck("  UAC 按「否」：說清楚、問要不要用一般權限繼續；N → 結束",
   rc_d1 == 0 and n_main_after_no == 0 and "沒有拿到系統管理員權限" in out_d1)
ck("  UAC 按「否」、回答繼續（Enter）→ 用一般權限開主程式", rc_d2 == 0 and len(main_calls) == 1)

shell_calls.clear()
main_calls.clear()
with Patch((winadmin, "IS_WINDOWS", True), (winadmin, "is_admin", lambda: True),
           (winadmin, "_shell_execute", fake_shell), (app, "main", fake_main)):
    capture(dmain.run, ["--admin"])
ck("  已經是系統管理員：不再要求，直接開", not shell_calls and main_calls == [1])
main_calls.clear()
with Patch((winadmin, "IS_WINDOWS", True), (winadmin, "is_admin", lambda: False),
           (winadmin, "_shell_execute", fake_shell), (app, "main", fake_main)):
    capture(dmain.run, ["--admin", "--elevated"])
ck("  重開出來的那個（--elevated）就算判斷不是系統管理員，也不會再重開一次（不會無限循環）",
   not shell_calls and main_calls == [1])
with Patch((winadmin, "IS_WINDOWS", False)):
    ck("  不是 Windows：不重開", winadmin.relaunch_elevated() is False)

relayed = []
with Patch((winadmin, "relaunch_elevated", lambda extra=(): relayed.append(1) or True)):
    r_h = smartctl.relaunch_elevated()
ck("  健康檢查裡的「用系統管理員權限重開」走同一條路", r_h is True and relayed == [1])
app_src = open(app.__file__, encoding="utf-8").read()
ck("  失敗時叫使用者改用「開始（系統管理員）」（不再提 run.bat）",
   "改雙擊資料夾裡的「開始（系統管理員）」" in app_src)

# launch.py：不管從哪裡開，都先切到程式資料夾
LP = os.path.join(ROOT, "scripts", "launch.py")
lspec = importlib.util.spec_from_file_location("launch_test", LP)
lmod = importlib.util.module_from_spec(lspec)
lspec.loader.exec_module(lmod)
got = {}
cwd0 = os.getcwd()
try:
    os.chdir(SB)
    with Patch((dmain, "run", lambda argv, root=None: got.update(argv=argv, root=root,
                                                                   cwd=os.getcwd()) or 7)):
        rc_l = lmod.main(["--x"])
finally:
    os.chdir(cwd0)
ck("★ launch.py：先切到程式資料夾（系統管理員視窗的工作目錄可能是 System32）",
   rc_l == 7 and os.path.samefile(got.get("cwd", SB), ROOT)
   and os.path.samefile(got.get("root", SB), ROOT) and got.get("argv") == ["--x"])

# ═══════════════════════════════════════════════ E：接下來建議做
ck.section("E) 首頁上方的「接下來建議做」")
from diskorg import pages  # noqa: E402
none_have = ((tools, "have", lambda k: False), (tools, "have_pillow", lambda: False),
             (tools, "have_heif", lambda: False))
all_have = ((tools, "have", lambda k: True), (tools, "have_pillow", lambda: True),
            (tools, "have_heif", lambda: True))
with Patch(*none_have):
    s0 = app.next_steps(admin=False)
ck("★ 第一次：外部工具 → 第二份備份 → 接上硬碟，照這個順序；位置跟選單一樣",
   len(s0) == 3 and s0[0].startswith(pages.WHERE["env"] + " ") and "7 樣" in s0[0]
   and s0[1].startswith(pages.WHERE["backup2"] + " ")
   and s0[2].startswith("接上要整理的硬碟") and "自動辨識" in s0[2]
   and "取個名字" in s0[2], str(s0))
with Patch(*all_have):
    s1 = app.next_steps(admin=False)
ck("  工具都裝好：環境檢查那一項消失", not any("外部工具" in x for x in s1)
   and s1[0].startswith(pages.WHERE["backup2"]))

cfg = config.load_settings(reload=True)
cfg["backup"]["second_copy_dir"] = os.path.join(SB, "_fr_second")
config.save_settings(cfg)
DK = os.path.join(SB, "_fr_disk")
os.makedirs(DK, exist_ok=True)
v = volumes.Volume(mount=DK, label="首次", serial="FR-0001", filesystem="NTFS",
                   drive_type="removable", capacity_bytes=10 ** 12, free_bytes=10 ** 11)
did = disks.register(v, "首次", pool="main")
with Patch(*all_have):
    s2 = app.next_steps(admin=False)
ck("★ 登記了一顆碟、設好第二份：只剩「還有 1 顆沒掃完」——健檢是選配，不列進建議",
   len(s2) == 1 and s2[0].startswith("還有 1 顆沒掃完") and "繼續掃描" in s2[0]
   and not any("健康檢查" in x for x in s2), str(s2))
for old in (False, True):
    # 舊版設定檔裡還留著已經拿掉的兩個開關：照樣讀得進來，結果也一樣
    cfg = config.load_settings(reload=True)
    cfg["health"]["auto_check_before_scan"] = old
    cfg["health"]["warn_before_scan_on_danger"] = old
    config.save_settings(cfg)
    problems = config.load_settings(reload=True).get("_problems") or []
    with Patch(*all_have):
        s2h = app.next_steps(admin=False)
    ck(f"  舊設定檔的自動健檢開關是 {old}：不報錯、也不會多出健檢那一項",
       not problems and s2h == s2, str((problems, s2h)))
db.execute("UPDATE disk SET health_verdict='good', scan_state='done' WHERE disk_id=?", (did,))
with Patch(*all_have):
    s3 = app.next_steps(admin=False)
ck("  全部做完：什麼都不顯示", s3 == [], str(s3))
with Patch(*all_have):
    _r, head_out = capture(app._header)
ck("  沒有要做的事：首頁上方不出現「接下來建議做」", "接下來建議做" not in head_out)
db.execute("UPDATE disk SET scan_state='walking' WHERE disk_id=?", (did,))
with Patch(*all_have):
    _r, head_out2 = capture(app._header)
ck("  有要做的：首頁上方顯示「接下來建議做」與那一項",
   "接下來建議做" in head_out2 and "→ 還有 1 顆沒掃完" in head_out2)
with Patch(*none_have):
    ck("  最多三項", len(app.next_steps(admin=False, limit=3)) <= 3)


def raise_it(*a, **k):
    raise RuntimeError("x")


with Patch((app.report, "disk_overview", raise_it)):
    ck("  算提示時出錯：不顯示提示，不可以擋住首頁", app.next_steps() == [])
cfg = config.load_settings(reload=True)
cfg["backup"]["second_copy_dir"] = ""
config.save_settings(cfg)

# ═══════════════════════════════════════════════ F：舊版檔案
ck.section("F) 舊版留在最外層的檔案：搬進 docs\\舊版留下的檔案\\（搬，不刪、不蓋）")
FR = os.path.join(SB, "_fr_tidy")
shutil.rmtree(FR, ignore_errors=True)
os.makedirs(os.path.join(FR, "DEBUG_REPORT_v9.md"))       # 名字對得上、但是資料夾：不搬
olds = {"setup.bat": b"@echo off\r\nchcp 65001\r\n", "run.bat": b"old run",
        "run_admin.bat": b"old admin", "INSTALL.md": "舊安裝".encode("utf-8"),
        "DEBUG_REPORT_v0.9.3.md": b"r093", "DEBUG_REPORT_v0.9.2_CONTINUED.md": b"cont",
        "使用與交接步驟.md": "舊步驟".encode("utf-8")}
keeps = {"README.md": b"new readme", "我的筆記.md": "我的".encode("utf-8"),
         "DEBUG_REPORT.txt": b"not a report", "開始.bat": b"new"}
for n, b in {**olds, **keeps}.items():
    with open(os.path.join(FR, n), "wb") as f:
        f.write(b)
TD = os.path.join(FR, "docs", "舊版留下的檔案")
os.makedirs(TD)
with open(os.path.join(TD, "run.bat"), "wb") as f:
    f.write(b"moved earlier")
moved = firstrun.tidy_old_root_files(FR)
ck("★ 只搬清單上的名字（舊啟動檔、舊文件、DEBUG_REPORT_v*）",
   sorted(moved) == sorted(olds), str(moved))
ck("  內容一個位元組都沒變",
   all(open(os.path.join(TD, n if n != "run.bat" else "run_2.bat"), "rb").read() == b
       for n, b in olds.items()))
ck("  目的地已經有同名的：換個名字（run_2.bat），原本那份不動",
   open(os.path.join(TD, "run.bat"), "rb").read() == b"moved earlier"
   and os.path.isfile(os.path.join(TD, "run_2.bat")))
ck("  其他檔案一個都沒動（README、自己的筆記、名字很像的、同名的資料夾）",
   all(open(os.path.join(FR, n), "rb").read() == b for n, b in keeps.items())
   and os.path.isdir(os.path.join(FR, "DEBUG_REPORT_v9.md")))
ck("  再跑一次：沒有東西要搬", firstrun.tidy_old_root_files(FR) == [])
note = " ".join(firstrun.tidy_note(moved))
ck("  畫面說搬到哪、沒有刪、以後雙擊「開始」",
   "docs\\舊版留下的檔案\\" in note and "沒有刪掉" in note and "雙擊「開始」" in note)

with open(os.path.join(FR, "run.bat"), "wb") as f:
    f.write(b"again")
with open(os.path.join(FR, "setup.bat"), "wb") as f:
    f.write(b"again2")
real_rn = db._rename_no_clobber


def flaky(src, dst):
    if src.endswith("run.bat"):
        raise PermissionError("被別的程式開著")
    return real_rn(src, dst)


with Patch((db, "_rename_no_clobber", flaky)):
    m2 = firstrun.tidy_old_root_files(FR)
ck("  搬不動的（被開著）：留在原地、其他照搬、不會出錯",
   m2 == ["setup.bat"] and os.path.isfile(os.path.join(FR, "run.bat")))
shipped = sorted(os.listdir(ROOT))
bad_ship = [n for n in shipped if n in firstrun.OLD_ROOT_FILES or firstrun._OLD_REPORT.match(n)]
ck("★ 這一版自己放在最外層的檔案，沒有一個會被當成舊檔案搬走", not bad_ship, str(bad_ship))

tidied = []
with Patch((firstrun, "tidy_old_root_files", lambda r: tidied.append(r) or []),
           (app, "main", lambda: 0)):
    capture(dmain.run, [])
    n_plain = len(tidied)
    capture(dmain.run, [], root=FR)
ck("  只有從「開始」（launch.py）進來才整理；python -m diskorg／測試不碰程式資料夾",
   n_plain == 0 and tidied == [FR])

# ═══════════════════════════════════════════════ G：文件
ck.section("G) 文件：README 只寫安裝與使用、連結都在、程式碼沒有 SyntaxWarning")
README = rd("README.md").decode("utf-8")
ck("★ README 是給安裝的人看的：開始.bat、系統管理員、解除封鎖、接下來建議做、出問題怎麼辦",
   all(k in README for k in ("開始.bat", "開始（系統管理員）", "解除封鎖", "接下來建議做",
                            "找不到 Python", "程式出錯", "升級")))
# 註解（2026-12-24，使用者決定）：這條原本連「下載」那張舊版下載表都擋，是當初寫得太寬。
# 版本介紹和舊版下載表是開發過程的紀錄，留在 README；所以只跳過下載表的那幾列，
# 其他地方出現這些字一樣算錯。
README_TEXT = "\n".join(x for x in README.splitlines()
                        if not re.match(r"\| v[\d.]+ \| \[diskorg_v[\d.]+\.zip\]\(archive/", x))
ck("★ README 沒有技術細節與舊的修正報告（舊版下載表除外）",
   not any(k in README_TEXT for k in ("DEBUG_REPORT", "schema", "smoke", "v0.9.3", "v0.9.2",
                                 "突變", "fsync", "反向驗證", "第 12 輪")), "")
ck("  README 不長（< 200 行）", README.count("\n") < 200, str(README.count("\n")))
from diskorg import __version__  # noqa: E402
ck("  README 裡的畫面跟程式現在的版本一樣", f"v{__version__}   [階段① 讀檔]" in README)
spots = re.findall(r"「((?:其他|已建檔的硬碟|新增硬碟) → [^」]+)」", README)
ck("★ README 寫到的選單位置，都是程式現在真的有的", len(spots) >= 2
   and all(any(w.startswith(x) or x.startswith(w) for w in pages.WHERE.values()) for x in spots), str(spots))
ck("  README 的首頁畫面就是程式現在的樣子",
   all(x in README for x in ("接著的硬碟", "1  已建檔的硬碟", "2  新增硬碟", "3  其他", "Q 離開")))
with Patch(*((tools, "have", lambda k: False), (tools, "have_pillow", lambda: True),
             (tools, "have_heif", lambda: True))):
    cfg = config.load_settings(reload=True)
    db.execute("UPDATE disk SET active=0 WHERE disk_id=?", (did,))
    first = app.next_steps(admin=False)
    db.execute("UPDATE disk SET active=1 WHERE disk_id=?", (did,))
ck("  README 裡「接下來建議做」三行就是程式第一次會印的", all(("→ " + x) in README for x in first),
   str(first))
for ref in ("docs\\真機驗證清單.md", "docs\\安裝細節與常見問題.md", "docs\\舊版留下的檔案\\"):
    path = os.path.join(ROOT, *ref.rstrip("\\").split("\\"))
    exists = os.path.exists(path) or ref.endswith("舊版留下的檔案\\")
    ck(f"  README 提到的 {ref} 真的在", ref in README and exists)

broken = []
for dp, dn, fn in os.walk(ROOT):
    dn[:] = [d for d in dn if d not in ("__pycache__", ".venv", "data", "config", "exports",
                                        "舊版留下的檔案")]
    for f in fn:
        if not f.endswith(".md"):
            continue
        p = os.path.join(dp, f)
        for m in re.finditer(r"\]\(([^)\s]+)\)", open(p, encoding="utf-8").read()):
            t = m.group(1).split("#")[0]
            if not t or re.match(r"^[a-z]+:", t):
                continue
            if not os.path.exists(os.path.normpath(os.path.join(dp, t))):
                broken.append(f"{os.path.relpath(p, ROOT)} → {t}")
ck("★ 所有 .md 裡的相對連結都連得到（文件搬進 docs\\ 之後）", not broken, "; ".join(broken[:5]))
root_md = [n for n in os.listdir(ROOT) if n.endswith(".md")]
ck("  最外層只剩 README.md 一份文件", root_md == ["README.md"], str(root_md))

warned = []
for sub in ("diskorg", "scripts", "tests"):
    for dp, dn, fn in os.walk(os.path.join(ROOT, sub)):
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in fn:
            if f.endswith(".py"):
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8") as fh:
                    code = fh.read()
                with warnings.catch_warnings(record=True) as w:
                    warnings.simplefilter("always")
                    compile(code, p, "exec")
                # 3.11 叫 DeprecationWarning、3.12 起叫 SyntaxWarning（而且預設會印出來）
                warned += [f"{os.path.relpath(p, ROOT)}:{x.lineno} {x.message}" for x in w
                           if issubclass(x.category, (SyntaxWarning, DeprecationWarning))]
ck("★ 程式碼沒有無效的跳脫字元（Python 3.12 起每次開程式都會印一串英文警告）",
   not warned, "; ".join(warned[:3]))
user_src = []
for dp, dn, fn in os.walk(os.path.join(ROOT, "diskorg")):
    dn[:] = [d for d in dn if d != "__pycache__"]
    for f in fn:
        if f.endswith(".py") and f != "firstrun.py":
            txt = open(os.path.join(dp, f), encoding="utf-8").read()
            if re.search(r"run_admin\.bat|run\.bat|setup\.bat", txt):
                user_src.append(f)
ck("  程式裡不再叫人用 run.bat／run_admin.bat／setup.bat", not user_src, str(user_src))

# ═══════════════════════════════════════════════ H：環境檢查補裝套件
ck.section("H) 「8) 環境檢查」補裝 Pillow／pillow-heif")
rows = [{"key": "pillow_heif", "label": "pillow-heif (Python)", "purpose": "HEIC",
         "found": False}]
installed = []
logdirs = []


class FakeSE:
    PACKAGES = se.PACKAGES
    read_requirements = staticmethod(se.read_requirements)

    class Log:
        def __init__(self, root, log_dir=None):
            self.root = root
            logdirs.append(log_dir)

        def write(self, line):
            pass

        def shown(self, root):
            return "data\\logs\\安裝紀錄_x.txt"

    failure_hint = staticmethod(se.failure_hint)

    @staticmethod
    def install_packages(py, want, log, tails=None):
        installed.append((py, want))
        return []


# ★ 用假的 setup_env：程式被拆壞（不檢查 .venv）時，測試不可以真的跑 pip、寫到真正的 data/logs
with Patch((app, "_in_program_venv", lambda: False), (app, "_load_setup_env", lambda: FakeSE)):
    r_h1, o_h1 = capture(app._offer_package_install, rows, inputs=["y", ""])
ck("  不是從「開始」開的（沒有用程式的 .venv）：不在這裡裝，說要從「開始」開",
   r_h1 is False and "雙擊「開始」" in o_h1 and not installed)
with Patch((app, "_in_program_venv", lambda: True), (app, "_load_setup_env", lambda: FakeSE)):
    r_h2, o_h2 = capture(app._offer_package_install, rows, inputs=["", ""])
ck("  補裝的紀錄寫在 config.LOG_DIR（測試時是沙盒，不是真正的 data/logs）",
   logdirs and logdirs[-1] and _bootstrap.inside_sandbox(logdirs[-1]), str(logdirs))
ck("★ 用程式的 .venv 開的：按 Enter（=Y）只裝缺的那個、裝進正在跑的這個 Python",
   r_h2 is True and installed == [(sys.executable, [("pillow-heif>=0.16.0", "pillow-heif")])]
   and "重新雙擊" not in o_h2 and "再雙擊一次「開始」" in o_h2, str(installed))
installed.clear()
with Patch((app, "_in_program_venv", lambda: True), (app, "_load_setup_env", lambda: FakeSE)):
    r_h3, _o = capture(app._offer_package_install, rows, inputs=["n"])
ck("  回答 N：不裝", r_h3 is False and not installed)
with Patch((app, "_in_program_venv", lambda: True), (app, "_load_setup_env", lambda: FakeSE)):
    r_h4, o_h4 = capture(app._offer_package_install,
                         [{"key": "something_else", "label": "x", "purpose": "y"}], inputs=[""])
ck("  requirements.txt 裡沒有的：不裝、說清楚（不會謊稱裝好了）",
   r_h4 is False and not installed and "找不到" in o_h4)
ck("  真的載入得到 scripts/setup_env.py", app._load_setup_env() is not None
   and hasattr(app._load_setup_env(), "install_packages"))

ck.finish()
