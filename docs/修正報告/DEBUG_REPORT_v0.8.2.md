# DEBUG REPORT v0.8.2 — 對帳的交易收尾、連結判定、編目備份

第 10 輪稽核（你自己解開 v0.8.1 的壓縮包跑出來的）四項全部成立，全部修了。
另外把規格 v3 §16.1 的**編目備份**做出來——你自己的結論是
「不要開完整探測 8 顆，直到 §16 有備份」，那就先把它補上，
不要留一個「記得手動複製 catalog.db」的步驟給自己忘。

測試 11 支 → 12 支，新增 `smoke12_txn_links.py`（49 項）。

---

## 1. P1：`reconcile()` 失敗時 COMMIT 而不是 ROLLBACK —— 成立

你引的那段一字不差：

```python
        db.execute("UPDATE file SET missing_since=...")
        db.execute("UPDATE folder SET missing_since=...")
        _safe_commit()
    except Exception as e:
        _safe_commit()   # ← 應為 ROLLBACK
```

我把修正拆掉重現，實測輸出就是你描述的那個狀態：

```
PASS  確實觸發了 folder 那句失敗              1
FAIL  ★ 資料庫裡一筆 missing 都沒有            4 筆被標成消失
FAIL  ★ scan_run 與資料庫一致                 gone_files=0 / 實際 missing=4
```

**`gone_files=0`（宣稱沒對帳）而資料庫裡 4 筆被標成消失。**
呼叫端與資料庫從此不一致，而且沒有任何地方會發現。

修法照你說的：新增 `_safe_rollback()`，與 `db.transaction()` 語意一致
（成功 COMMIT、例外 ROLLBACK）。順便補了另一個洞：
`_safe_commit()` 自己失敗時（它內部會 ROLLBACK）以前不看回傳值，
現在會回報「對帳的交易收尾失敗，已全部丟棄」。

你說「機率低（要 folder 那句單獨失敗）」——同意，但機率低不是理由。
規格 §4 說不備份的碟編目是唯一的記錄。

---

## 2. P2：`_is_reparse()` 的 fail-open —— 成立，而且我把它改成三值

```python
# 舊
except OSError:
    return False        # ← 判不出來 = 「不是連結」
```

你的描述完全正確：`follow_links=false` 仍可能走進 junction，
把別卷的檔寫進這顆 `disk_id`，而**身分守衛擋不住**
——它驗的是「掛載點還是同一顆碟嗎」，掛載點從頭到尾沒變，
變的是我們自己走到了別的卷上。

改成 `reparse_state(entry)` 回 **`yes` / `no` / `unknown`** 三值。
`unknown` 在走訪迴圈的處理是：**不進去 + 計入 `dir_errors`**。
為什麼要計入而不只是跳過：我們刻意沒列舉那個子樹，
上一趟編在那裡的列這一趟不會被看到，對帳照跑就會把它們標成消失（原則 26）。

關於你的建議「應拿同一個 DirEntry 的屬性判斷」——
我用的就是 `entry.stat(follow_symlinks=False).st_file_attributes`
（在 Windows 上這一呼叫不需要系統呼叫，官方文件明寫）。
**刻意不用 `entry.is_symlink()`**：Windows 的 junction 是
`IO_REPARSE_TAG_MOUNT_POINT`、符號連結是 `IO_REPARSE_TAG_SYMLINK`，
Python 對這兩者的 `is_symlink()` 回值跨版本有差異；
`FILE_ATTRIBUTE_REPARSE_POINT` 這個位元對兩者都是 1，是唯一穩定的判準。

---

## 3. P2：目錄循環只 `continue` —— 成立，而且底下還有一層更糟的

你說的「不進 n_skip 也不進 dir_errors，對帳仍會跑」成立，已改成計入
`dir_errors`（理由同上：那個子樹這一趟刻意沒列舉）。

**但查下去發現一件更嚴重的事：那個迴圈保險在 Windows 上整個是死的。**

`_dir_key()` 用 `(st_dev, st_ino)` 認目錄身分，而 Python 官方文件明寫
`os.DirEntry.stat()` 的 `st_ino` / `st_dev` / `st_nlink` 在 Windows
**"always set to zero"**。所以 `_dir_key()` 永遠回 `None`
→ `visited_dirs` 永遠是空的 → **`follow_links=true` 時 A→B→A 會無界走訪**。
你說「預設 false，真機預設路徑碰不到」是對的，但只要有人把它打開就會踩到。

修法照原則 29（無法確認就不要開始）：**開掃前檢查這個平台拿不拿得到
目錄身分，拿不到又開了 `follow_links` 就直接拒絕**，訊息說清楚要改哪個設定、
以及為什麼要等 FileId 那一版（《整合計畫》N3-a）。
與其一邊走一邊出錯，不如在起點講清楚。

```
PASS  ★ 拿不到目錄身分 + follow_links=true → 開掃前就拒絕  DirIdentityUnavailable
```

---

## 4. P2：雲端佔位檔每次重走訪都被打回 pending —— 成立，而且比你說的更該拿掉

```sql
-- FILE_SQL 的舊條件
WHEN ... OR file.quick_hash IS NULL THEN 'pending'
```

我追了一下這條的實際作用範圍：

| 狀態 | `quick_hash IS NULL`？ | 這條有影響嗎 |
|---|---|---|
| `done` | 不可能（`_probe_one` 先寫雜湊才回傳） | 沒有 |
| `pending` / `partial` / `changed` / `failed` | 可能 | 沒有——本來就會被重探 |
| **`skipped`** | 是 | **只有這個** |

也就是說**這條的唯一效果就是把 `skipped` 永遠復活**，而 `skipped`
目前只有一個來源：雲端佔位檔。所以不是「順便有個副作用」，
它整條就是那個副作用。直接拿掉。

而且它還是 **v0.9.0 `nohash` 的陷阱**：那個狀態刻意沒有雜湊，
留著這條就會被無限復活。提早拿掉剛好。

你說的風險我同意而且測了：**佔位檔被下載到本機（hydrate）之後**
size/mtime 通常會變，上面三個條件會接手（測試有一條驗這個）；
真的沒變就用選單的「重設探測狀態」。N2-c（v0.9.1）會在走訪階段
直接判佔位屬性，到時候這個狀態轉換才有正式的處理。

---

## 5. 規格 v3 §16.1：編目備份 —— 做了

你的結論是「走訪完請手動複製 `data\catalog.db` 到另一顆碟，再等 §16」。
手動步驟會被忘記，而這件事忘一次的代價是**整套系統的價值**
（§4：沒有備份 → 目錄是唯一的記錄）。所以直接做。

| 項目 | 做法 |
|---|---|
| 方式 | SQLite `VACUUM INTO` —— 一致的快照，不必停程式，不會抓到寫一半的 WAL |
| 時機 | **每次掃描開始前** + 每顆碟走訪完 |
| 驗證 | 備份完立刻用**唯讀連線**打開：`user_version` 對不對、`quick_check` 過不過、有幾顆碟幾筆檔案。**沒驗過的備份不算備份** |
| 保留 | 最近 N 份（預設 6）+ **每個月固定留最新一份** |
| 第二份 | 設定 `backup.second_copy_dir`，建議指到一顆外接碟 |
| 選單 | `5) 報表與匯出 → 備份編目資料庫`；沒設第二份位置時會當場問你 |

**「時機是開始前」不是隨便選的**：掃描是唯一會大量改動編目、
又唯一可能因為拔碟／斷電中途失敗的操作。壞掉之前那一份才有價值。

**「每月固定留一份」也不是隨便加的**：只留最近 N 份的話，
一天掃六顆碟就把上個月的全沖掉，而「上個月那份」正是
「我什麼時候弄丟這批檔案的」唯一線索。

備份失敗**不擋掃描**，但會明確警告。而且沒指定第二份位置時，
訊息會直說：**「只有本機這一份——系統碟掛掉就一起沒了」**。

`VACUUM INTO` 在交易中會失敗，所以呼叫前會檢查，
交易開著時直接回報「這一刻不能備份」而不是丟例外。

---

## 6. 測試

新增 `tests/smoke12_txn_links.py`，五段 49 項：
A 對帳交易收尾 ／ B reparse 三值與 unknown 的處理 ／
C 循環計數與 `follow_links` 前置檢查 ／ D 佔位檔不被復活 ／
E 編目備份（含驗證、壞檔要驗不過、交易中要拒絕、保留策略）。

### 反向驗證：四項修正各自拆掉重跑

| 拆掉什麼 | 結果 |
|---|---|
| `reconcile` 的 ROLLBACK | FAIL 3 項（含 `gone_files=0 / 實際 missing=4`） |
| reparse 的三值（回到 fail-open） | FAIL 5 項 |
| 循環計數 + `follow_links` 前置檢查 | FAIL 3 項 |
| `quick_hash IS NULL` 那條（加回去） | FAIL 2 項 |

四個都會失敗，離開碼都是 1。

```
✓ smoke ／ smoke2 ／ smoke3_health ／ smoke4_rescan ／ smoke5_unplug
✓ smoke6_schema ／ smoke7_identity ／ smoke8_policy ／ smoke9_probe_loop
✓ smoke10_disaster ／ smoke11_accounting ／ smoke12_txn_links
全部 12 支通過，共 23 秒。
```

壓縮包一樣是解開之後重跑一次全部 12 支才交付的。

---

## 7. 我同意你對「現在該做什麼」的判斷

| 你的結論 | 我的回應 |
|---|---|
| 階段①可以進真機，先用不重要的碟跑《真機驗證清單》三項 | 同意，清單沒變 |
| 不要開完整探測 8 顆，直到 §16 有備份 | **§16.1 現在做好了**。§16.2（碟上自描述清單）還沒做——那會寫東西到你的碟上，是另一個決定 |
| 走訪完手動複製 catalog.db | 現在是自動的，但**請去設定裡填 `backup.second_copy_dir`**（或用選單第一次備份時當場填）。只放系統碟等於沒有備份 |
| 8 顆只走訪，量 N1-a 撞號率 | 同意。走訪每顆約 11 秒，SQL 在《整合計畫》N1-a 那一節 |
| 80% 就別做 N1-a | 同意 |

§17（不可再生至少兩份）你說「③的事，現在沒有也不該有」——同意，
它在規格 v3 裡是待你確認的數字，不是現在要寫的程式。
