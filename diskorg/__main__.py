"""進入點：`python -m diskorg`，或 scripts\\launch.py（開始.bat 走的是這條）。

這一層只做三件事，程式本體在 app.main()：
  1. 要求系統管理員權限（「開始（系統管理員）」帶 --admin）——在拿鎖之前做，
     重開成功這個視窗就直接結束
  2. 沒有被接住的錯誤：存到 data\\logs\\程式出錯_<時間>.txt，用中文說在哪裡
     （以前視窗一關，錯誤就跟著消失，使用者只知道「一閃就不見了」）
  3. 用系統管理員權限重開的視窗（--elevated）外面沒有 start.cmd 幫忙 pause，
     出錯時要自己停下來讓人看
"""
from __future__ import annotations

import sys
import time


def run(argv: list[str] | None = None, *, root: str | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    elevated = "--elevated" in argv
    try:
        rc = _run(argv, root)
    except SystemExit as e:
        code = e.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    except KeyboardInterrupt:
        print("\n  已中斷。")
        rc = 0
    except BaseException:
        from .firstrun import crash_report
        rc = crash_report()
    if rc and elevated:
        _pause("按 Enter 關閉這個視窗…")
    return rc


def _pause(text: str) -> None:
    try:
        input(f"\n  {text}")
    except BaseException:
        pass


def _run(argv: list[str], root: str | None) -> int:
    from . import APP_NAME, __version__, ui, winadmin

    if root:
        # 只有從 scripts\launch.py（開始.bat）進來才整理：測試與開發者用
        # `python -m diskorg` 不會碰程式資料夾裡的任何檔案。
        from .firstrun import tidy_note, tidy_old_root_files
        for line in tidy_note(tidy_old_root_files(root)):
            ui.info(line)

    admin = winadmin.is_admin()
    if "--admin" in argv and "--elevated" not in argv and winadmin.IS_WINDOWS \
            and not admin:
        ui.info("正在向 Windows 要系統管理員權限：等一下會跳出一個視窗問")
        ui.info("「是否允許此應用程式變更你的裝置」，請按「是」。")
        if winadmin.relaunch_elevated():
            ui.ok("已經用系統管理員權限開了一個新視窗，在那邊繼續就好。這個視窗會自己關掉。")
            time.sleep(2.5)
            return 0
        ui.warn("沒有拿到系統管理員權限（可能在那個視窗按了「否」）。")
        if not ui.ask_yes_no("要用一般權限繼續嗎？（掃描照常，只是讀不到硬碟健康 SMART）",
                             default=True, cancel=False):
            return 0

    ui.set_title(f"{APP_NAME} v{__version__}" + ("（系統管理員）" if admin else ""))
    from .app import main
    return main()


if __name__ == "__main__":
    sys.exit(run())
