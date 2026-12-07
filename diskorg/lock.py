"""同一時間只准開一個 diskorg。

為什麼需要：兩個視窗同時開著（最常見的是「用系統管理員權限重開」之後
舊視窗沒關），會出兩件事：

  1. 第二個視窗一啟動，close_orphan_runs() 就把第一個視窗**正在跑**的掃描
     當成「上次沒正常結束」標成中斷。
  2. 兩邊同時走訪同一顆碟時，各自的對帳都會把「對方這一趟看到、自己這一趟
     沒看到」的檔案標成消失——還在碟上的檔案被記成不見了。

鎖是作業系統層級的檔案鎖（Windows 用 msvcrt.locking，其他用 fcntl.flock），
程式結束、當掉、被強制關閉時作業系統會自動放掉，不會留下「鎖死」的殘骸。
"""
from __future__ import annotations

import os
import time

_fh = None


def acquire(path, wait_seconds: float = 0.0) -> bool:
    """拿鎖。拿到回 True。wait_seconds > 0 時會重試到時間用完。"""
    global _fh
    if _fh is not None:
        return True
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        fh = None
        try:
            fh = open(path, "a+")
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                fh.seek(0)
                fh.truncate()
                fh.write(str(os.getpid()))
                fh.flush()
            except OSError:
                pass
            _fh = fh
            return True
        except OSError:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)


def release() -> None:
    global _fh
    if _fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            try:
                _fh.seek(0)
                msvcrt.locking(_fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        _fh.close()
    except OSError:
        pass
    _fh = None
