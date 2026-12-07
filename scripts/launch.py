"""diskorg 的啟動檔：「開始.bat」（經 scripts\\start.cmd）與「用系統管理員權限重開」都從這裡進來。

★ 不依賴目前的工作目錄。用系統管理員權限開的程式，Windows 可能把工作目錄
  設成 C:\\Windows\\System32；這時候 `python -m diskorg` 會找不到程式、視窗一閃就關。
  所以這裡用自己的位置找到程式資料夾，切過去再開。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv):
    os.chdir(ROOT)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from diskorg.__main__ import run
    return run(argv, root=ROOT)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
