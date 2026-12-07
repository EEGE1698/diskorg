# v0.3 修正報告

你給了三份審查意見（外加一份別的工具產的報告），我另外請一個 agent
**實際跑過程式碼**做了一輪審查。這份文件把所有意見放在一起核對，
說明哪些是真的、哪些是誤判，以及修了什麼。

---

## 一、你貼的意見，逐條核對

我對每一條都實際去程式碼裡查過（`grep`、實跑）。

### ✅ 真的，已修

| 意見 | 實際情況 | 修法 |
|---|---|---|
| `config.py` 設定檔寫入沒有原子性 | 屬實。`write_text` 中途斷電會留下半毀的 JSON | 改成先寫 `.tmp` 再 `os.replace` |
| 規則檔／設定檔沒指定 `utf-8-sig` | 屬實。記事本存成 BOM 會讓 `json.loads` 直接失敗 | 讀取改用 `utf-8-sig` |

### ❌ 描述的東西在這份程式碼裡不存在

| 意見 | 實際情況 |
|---|---|
| 「`DB` 類別用 `sqlite3.connect()` 沒有 `with`」 | **沒有 `DB` 類別**。用的是模組層級單一連線 + WAL + 明確 `close()`，這是刻意的設計（WAL 模式下反覆開關連線反而更糟）。不過交易收尾確實有真問題，見下面【4】 |
| 「`os.walk` / `Path.stat()` 會丟 UnicodeEncodeError」 | **沒有用 `os.walk`，也沒有用 `pathlib.stat`**，用的是 `os.scandir`，而且每個 entry 都有 `except OSError`。不過代理字元確實會讓 `sqlite3` 炸掉，見下面【4】 |
| 「subprocess 字串組裝有命令注入風險」 | 全部都是 list 形式 argv，`shell` 保持預設 `False`。`grep -rn "shell=True"` 零結果 |
| 「`winevent.py` 在非 Windows 會拋 FileNotFoundError」 | 第 69 行就是 `if not IS_WINDOWS: return []`。而且 Linux 容器裡跑了四支測試都沒事 |
| 「Probe 沒有廣義例外捕獲，壞檔會中斷掃描」 | 每個 probe 自己 `except Exception: return None`，`_probe_one` 外面在 `probe_disk` 裡還有 per-file 的 try。實測壞檔只會讓那一列標成 failed |
| 「report.py 空資料會 ZeroDivisionError」 | 所有除法都有 `if total else "-"` 守衛。**我實際跑了空資料庫產報表 + 匯 CSV，都正常** |
| 「hashing 一次讀取區塊過大」 | 本來就是 1MB 分段 `update()`，而且大檔本來就只讀頭中尾三段 |
| 「volumes 應該用 Volume 序號而非磁碟機代號」 | **這正是現行做法**，`disk.volume_serial` 就是識別依據 |
| 「thumbs 暫存檔沒清」 | 本來就是 `mkdtemp` + `finally: rmtree` |
| 「違反三道閘門、有 API 上傳」 | `grep -rniE "requests\|urllib\|http\|socket\|api_key"` **零結果**。這一版完全沒有對外連線 |
| 「缺 BAT 產生器」 | BAT 是規格 §11 的階段④，本來就還沒做。而且程式裡沒有任何搬移／刪除使用者檔案的程式碼 |
| 「archive.py 只做解壓測試，沒把清單匯入比對索引」 | `archive_entry` 表存在，有 `entry_path`/`entry_size`/`entry_crc`，並建了 crc/size/name 三個索引。**而且從不解壓** |
| 「沒有分池與 SMR 排程欄位」 | `disk.pool`（main/media/backup）、`media_type`（SMR/CMR/SSD）、`is_portable` 都在，登記時就會問。排程本身是階段③ |

**這幾份意見有一個共同點：描述的是「一般 Python 專案常見問題」，而不是這份程式碼實際長的樣子。**
拿來當檢查清單可以，但不要當成已確認的缺陷——照著改反而會把對的東西改壞。

---

## 二、實際跑過程式碼找到的問題（這些才是重點）

依嚴重度排序。每一條都有對應的回歸測試。

### 【1】重掃會留下幽靈檔案 — 會給出錯誤編目

**情境**：掃過一顆碟 → 刪掉某個資料夾 → 再掃一次。
舊版只新增／更新看到的檔案，**從不處理已經消失的列**，所以編目會宣稱那些
檔案還在。資料夾大小也跟著錯。

**為什麼致命**：階段②會拿編目判斷「這份已經有備份了」。編目說有、實際沒有，
就可能刪掉唯一的一份。這正是「弄丟就再也拿不到」的反面。

**修法**：schema v3 加入對帳。每趟走訪用 `run_id` 標記看到的列，走訪完整結束後
把沒看到的標成 `missing_since`。三個關鍵設計：

1. **標記，不刪除**。誤判可以救（下次看到自動清掉），而且規格 §4 說不備份的碟
   目錄是唯一的記錄——要知道丟了什麼、去哪裡重抓。
2. **走訪有任何一個目錄打不開就完全不對帳**。打不開的目錄底下的檔案這趟必然
   看不到，但八成還在。用一個權限錯誤換掉整個子樹的編目是不能接受的。
3. **中斷的走訪也絕不對帳**。

比對用 `run_id` 而不是時間戳：`seen_at` 只到秒，同一秒內跑兩趟走訪會拿到相同值，
對帳會靜靜地什麼都不標記（第一版就是這樣，被測試抓出來）。

報表多了一節「這些檔案在碟上已經找不到了」，硬碟表格多一欄「已消失」。

### 【2】SMART 張冠李戴 — 正在壞的碟會被報成「良好」

**情境**：兩顆同型號同容量的碟（買一對同款 4TB 外接碟很常見）。
舊版 `_matches()` 序號比不上時會**往下掉到型號＋容量比對**，於是一定互相命中。

**後果**：A 碟存進 B 碟的 SMART 數值。更糟的是趨勢比對會拿 B 的乾淨數字跟 A 的
舊快照比——待處理磁區從 4 變成 0 不會觸發任何警告。而且掃描前的自動檢查是
`quiet=True`，連提示都不會印。

**修法**：序號矛盾改成硬否決，不准往下猜。容量容差從 5% 收到 1%
（4TB 的 5% 是 200GB，同級距的不同碟一定都落在裡面）。

### 【3】7-Zip 目錄表在 Windows 上會多解析一筆

`text.find("\n----------\n")` 在 Windows 的 CRLF 輸出下永遠找不到，
於是整份輸出（含開頭那段「壓縮檔自己」的資訊）都被當成 entry 解析。
每個非 zip 壓縮檔的內含檔數都多 1，還多一列 `entry_path` 是壓縮檔自己——
會污染階段②的「壓縮檔 vs 解壓資料夾」比對集合。

**修法**：改成逐行找分隔線（`splitlines()` 本來就吃 CRLF）。找不到分隔線就
回報讀不到，不硬吃標頭。

### 【4】中斷收尾可能整批回滾，卻回報「進度已保存」

`except KeyboardInterrupt: try: flush(); COMMIT except: pass` ——
`flush()` 一失敗，`COMMIT` 根本沒跑到，例外被 `pass` 吞掉，交易掛著沒關。
之後所有寫入都進到這個沒人 commit 的交易，最後 `db.close()` 整個 rollback。
UI 卻說「已保存進度」，而下一趟走訪會撞到
`cannot start a transaction within a transaction`。

還有一個獨立觸發點：檔名含未配對 UTF-16 代理字元時 `sqlite3` 會丟
`UnicodeEncodeError`，**每次重掃都在同一個檔案炸掉，這顆碟永遠掃不完**。

**修法**：
- 加 `_in_tx()` / `_safe_commit()` / `_safe_begin()`，只有真的在交易中才 COMMIT
- 每條路徑都有 `finally` 確保不留開著的交易
- `flush()` 整批失敗時退回逐列寫，壞的那一列記進 `scan_error` 後跳過
- 進 DB 前洗掉代理字元

### 【5】`long_path()` 會吃掉結尾空白／句點的資料夾（僅靜態分析）

`os.path.abspath()` 在 Windows 上走 `GetFullPathNameW`，它的正規化會移除路徑
各段結尾的空白與句點。`專輯名 `、`v1.0.` 這種名字在 NTFS/exFAT 上完全合法
（常見於從 macOS/Linux 複製過來或解壓縮產生的資料夾），但加了前綴後路徑對不上，
`scandir` 找不到 → **整個子樹靜靜地從編目裡消失**。

而 `\\?\` 前綴的用途本來就是「跳過正規化」，先 abspath 等於自我抵銷。

**修法**：絕對路徑不再做正規化，只換斜線。
**這一項 Linux 上測不到，請在真機上驗一次**（見文末）。

### 【6】ExifTool 掛掉後，整顆碟後面的照片全都沒有 EXIF

`raw = s.get(...) if not s.dead else None` 之後才 `if raw is None and not s.dead:
oneshot(...)` ——`dead` 一旦為真，備援路徑**永遠不會被呼叫**。
而且檔案照樣被標成 `done`，沒有任何跡象告訴你要重跑。

**修法**：`dead` 之後改走一次性呼叫（慢，但有資料）。另外加了 `partial` 狀態：
該跑卻沒拿到結果的檔案不再標成 `done`，工具修好後選「只補探測」會自動重跑，
不必重新走訪目錄。

### 【7】空碟會永遠卡在「探測中」

`probe_disk` 在沒有 pending 時直接 return，跳過了設定 `done` 的那幾行。
空碟、或內容全被略過的碟，會一直顯示「還沒掃完，下次插上再選同一顆」。

**修法**：抽出 `_refresh_scan_state()`，所有早退路徑都會呼叫。

### 【8】一個日期資料夾就能讓健康的碟永久顯示「危險」

`scan_read_errors()` 用 `message LIKE '%1117%'` 比對，結果
`E:/照片/20241117 生日/x.jpg` 這種路徑也被算成讀取失敗。
而讀取失敗 > 0 直接判危險，且 `scan_error` 從不清除。

**修法**：改成比對 `WinError 1117` 這種精確樣式。

### 【9】其他

- 探測查詢每 500 筆重跑一次全表排序（30 萬列實測 73ms/批，200 萬檔約 15 分鐘純浪費）
  → 加索引 `ix_file_probe2`
- 負數 mtime（Windows FILETIME=0）讓 CSV 匯出在中途炸掉，留下不完整的檔案
  → 加防護
- SMART 輪試沒有總時間上限（最壞 9 分鐘），且此時 Ctrl+C 會關掉整個程式
  → 加 75 秒預算 + 接住 KeyboardInterrupt
- zip 讀不了時 7-Zip 的備援是死碼（`_via_zipfile` 失敗回 dict 而非 None）
- exiftool 沒吃長路徑，超過 260 字元的中文檔名拿不到 EXIF
- `_die()` 沒有 `wait()`，會留殭屍行程
- 卷序號相同的兩顆碟（克隆碟、exFAT 撞號）會被當成同一顆，檔案混進同一個 disk_id
  → 加容量／標籤交叉檢查，不符就交給使用者判斷
- `GetDiskFreeSpaceExW` 回傳值沒檢查，BitLocker 鎖住時容量會被記成 0
- 還原預設值是淺拷貝，會污染模組層級的 `DEFAULTS`
- CSV 選單選「只匯出某一顆」再返回，會靜靜地匯出全部
- `quick_chunk_mb` 設成 0 會讓所有同大小的檔案雜湊相同 → 加下限

---

## 三、確認過沒問題的地方

這些我特地查過，是對的，不要改：

- `volumes.py` 的 ctypes 宣告全部正確，包括最容易踩雷的
  `GetDiskFreeSpaceExW` 三個輸出參數順序（total 取的是 `TotalNumberOfBytes`）
- SQLite upsert 的 `CASE` 語意：SET 運算式一律針對更新前的列求值，
  所以「大小或 mtime 有變就退回 pending」真的成立
- `rollup_folders()` 的 `ORDER BY LENGTH(rel_path) DESC` 是正確的子先於父排序
- `hash_file()` 小檔路徑與 `full_hash()` 的演算法確實一致（0 / 1 / 8MB-1 / 8MB 都驗過）
- 編碼鏈完整：`chcp 65001` + `-X utf8` + stdout reconfigure + CSV `utf-8-sig`
  + 7z `-sccUTF-8` + exiftool `-charset filename=utf8`

---

## 四、測試

| 測試 | 內容 | 結果 |
|---|---|---|
| `tests/smoke.py` | 走訪／探測／各種 metadata／壓縮檔 CRC32 對照 | PASS |
| `tests/smoke2.py` | 中斷續作／重掃不重複／改檔標回 pending／影片聯絡表 | PASS |
| `tests/smoke3_health.py` | SMART 解析（ATA+NVMe）／判定／趨勢／v1→v3 升級／**裝置比對不張冠李戴** | PASS（44 項） |
| `tests/smoke4_rescan.py` | **編目對帳**：刪除／改名／回來／中斷不對帳／目錄錯誤不對帳／空碟不卡住／代理字元檔名 | PASS（46 項） |

---

## 五、還是要在真機上驗的一件事

【5】的 `long_path` 問題 Linux 上測不到，而它的失效方式是「整個子樹靜靜消失」。
掃你的第一顆碟之前，先花五分鐘做這個：

```
在某顆碟上建三個東西（用檔案總管建，名字最後真的要有空白／句點）：
    E:\_t\結尾空白 \x.txt
    E:\_t\結尾點.\y.txt
    E:\_t\<一個超過 260 字元的中文路徑>\z.txt
```

然後只登記並走訪 `E:\_t`，確認 DB 裡三個檔案都在。
不驗這一項，你不會知道 8 顆碟裡有沒有東西被吃掉。

## 六、建議的上線方式

程式本身是唯讀的，掃描不會弄壞資料——真正的風險完全在**編目的正確性**上。

1. 先做上面那個五分鐘的長路徑驗證
2. 挑**你最不在乎的那一顆碟**先單獨跑一次完整掃描
3. 用笨方法對帳：在該碟根目錄開 cmd 跑 `dir /s /b /a-d | find /c /v ""`，
   跟報表的「檔案數」比一次。差太多就先別往下推
4. 對得上再掃其他 7 顆
