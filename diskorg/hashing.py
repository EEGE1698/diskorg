"""雜湊。

快速雜湊 = 大小 + 頭 / 中 / 尾各取一段，用來做去重初篩（規格 §7）。
全檔雜湊只在候選群組成立後才算，避免整顆碟全讀一遍。

小檔（預設 8MB 以下）直接算全檔，反正很快，順便省掉第二輪；
而且既然全檔都讀了，就同時算 CRC32——壓縮檔目錄表給的正是 CRC32，
有了它才能精確比對「壓縮檔內容 vs 解壓後的檔案」（規格 §7）。
"""
from __future__ import annotations

import hashlib
import os
import zlib

from .config import load_settings, long_path

_READ_BLOCK = 1024 * 1024


def _new():
    algo = load_settings()["hash"].get("algorithm", "blake2b")
    if algo == "sha256":
        return hashlib.sha256()
    if algo == "md5":
        return hashlib.md5()
    return hashlib.blake2b(digest_size=16)


def algo_name() -> str:
    return load_settings()["hash"].get("algorithm", "blake2b")


# 配方版本。演算法的「餵法」改了就要加一號，否則新舊雜湊會被當成可比對。
# v2：full_hash 改成純內容（不再灌大小前綴），這樣才能用 b2sum -l 128
#     在別台電腦上重算出同一個值——見 full_hash() 的說明。
RECIPE_VERSION = "v2"


def _params(s: dict) -> tuple[int, int]:
    chunk_mb = max(1, int(s.get("quick_chunk_mb", 1) or 1))
    full_mb = int(s.get("full_hash_below_mb", 8))
    return chunk_mb, full_mb


def recipe(s: dict | None = None) -> str:
    """雜湊「配方」：演算法 + 抽樣參數，例如 `blake2b/c1/f8`。

    只存演算法名字是不夠的。抽樣雜湊 = H(size ‖ 頭 ‖ 中 ‖ 尾)，
    那個「頭中尾各取多少」是設定檔裡的 quick_chunk_mb，
    「多小算小檔（改走全檔）」是 full_hash_below_mb——兩個都是使用者
    用記事本就能改的。改完之後同一個檔案算出來的雜湊完全不同。

    真正的風險在第②段：跨碟去重是拿 quick_hash 相等當「候選重複」。
    A 碟去年用 chunk=1MB 掃、B 碟今年改成 4MB 再掃，同一份檔案兩邊
    雜湊不同 → 重複不會被發現（漏抓，還好）；更糟的是反過來——
    不同參數算出來的雜湊落在同一個字串空間裡，一旦哪天湊巧相等，
    就會把兩個不同的檔案判成同一份。這批資料的定義是「弄丟就再也
    拿不到」，寧可漏抓也不能誤刪。

    所以把參數一起寫進 hash_algo 欄位，第②段只要多帶一個
    `GROUP BY quick_hash, hash_algo`，配方不同的列自然就不會湊成一組。
    """
    if s is None:
        s = load_settings()["hash"]
    chunk_mb, full_mb = _params(s)
    return f"{s.get('algorithm', 'blake2b')}/c{chunk_mb}/f{full_mb}/{RECIPE_VERSION}"


def hash_file(path: str, size: int) -> dict:
    """回傳 {'quick', 'full', 'crc32', 'kind', 'algo'}。

    kind 一定要跟著雜湊一起存：
      'full'    整個檔案都讀過 → 相同就是相同，可以當定論
      'sampled' 只讀了頭/中/尾 → **只能當候選**，刪除前必須升級成全檔比對
    沒有這個標記，第②段很容易把抽樣雜湊當成「確定重複」而刪錯檔案
    （補零的 ISO、VM 磁碟映像很容易同大小又同頭中尾）。
    """
    s = load_settings()["hash"]
    # 下限 1MB：設定檔可以用記事本改，填 0 會讓大檔的雜湊只剩 H(size)，
    # 所有同大小的檔案雜湊完全相同，去重會把不同的檔案當成重複。
    chunk_mb, full_mb = _params(s)
    chunk = chunk_mb * 1024 * 1024
    full_below = full_mb * 1024 * 1024
    algo = recipe(s)
    p = long_path(path)

    # 小檔：整個讀完，順便算 CRC32。
    # 一次讀取同時餵兩個雜湊器（只多花 CPU，I/O 沒變，而 I/O 才是瓶頸）：
    #   quick = H(大小 ‖ 內容)  內部去重用的鍵
    #   full  = H(內容)         純內容，別的工具算得出來（見 full_hash）
    if size <= max(full_below, chunk * 3):
        hq = _new()
        hq.update(str(size).encode())
        hf = _new()
        crc = 0
        with open(p, "rb") as f:
            while True:
                b = f.read(_READ_BLOCK)
                if not b:
                    break
                hq.update(b)
                hf.update(b)
                crc = zlib.crc32(b, crc)
        return {"quick": hq.hexdigest(), "full": hf.hexdigest(),
                "crc32": f"{crc & 0xFFFFFFFF:08X}",
                "kind": "full", "algo": algo}

    # 大檔：只讀頭中尾
    h = _new()
    h.update(str(size).encode())
    with open(p, "rb") as f:
        h.update(f.read(chunk))
        f.seek(max(0, size // 2 - chunk // 2))
        h.update(f.read(chunk))
        f.seek(max(0, size - chunk))
        h.update(f.read(chunk))
    return {"quick": h.hexdigest(), "full": None, "crc32": None,
            "kind": "sampled", "algo": algo}


def full_hash(path: str, size: int | None = None, progress_cb=None) -> tuple[str, str]:
    """完整讀一次，回傳 (full_hash, crc32)。給去重第二輪用。

    ★ 這裡**只餵內容**，不灌大小前綴。

    以前是 H(大小 ‖ 內容)，結果 CSV 裡那一欄的 blake2b 值，
    用 b2sum、certutil、任何其他工具都算不出來——那個值只有這支程式看得懂。

    驗證方式（注意長度）：預設摘要是 blake2b-**128**（digest_size=16），
    所以要 `b2sum -l 128`；直接跑 `b2sum` 是 512 位元，對不上。
    規格 §4 說不備份的碟「編目是唯一的記錄」，而記錄的用途之一
    正是「將來在別的地方遇到同一個檔案時能認出它」。認不出來就失去意義了。

    大小本來就是 file.size_bytes 獨立的一欄，不需要再摻進雜湊裡。
    內部去重要「同大小才算候選」的效果由 quick_hash 提供（那個有前綴）。

    演算法必須跟 hash_file 的小檔路徑完全一致，否則同一個檔案
    走兩條路會得到不同的雜湊——現在兩邊都是純內容。
    """
    p = long_path(path)
    if size is None:
        size = os.path.getsize(p)
    h = _new()
    crc = 0
    with open(p, "rb") as f:
        while True:
            b = f.read(_READ_BLOCK)
            if not b:
                break
            h.update(b)
            crc = zlib.crc32(b, crc)
            if progress_cb:
                progress_cb(len(b))
    return h.hexdigest(), f"{crc & 0xFFFFFFFF:08X}"
