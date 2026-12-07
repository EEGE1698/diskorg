# 對照 TreeSize Free 4.8.1 — 相似度與可借鏡之處

分析對象：使用者上傳的 `TreeSizeFree-Portable.zip`（`TreeSizeFree.exe` 4.8.1.610，
Delphi／PE32+ x64，61MB）。做法是讀它的 UI 資源字串（14,358 條 UTF-16）
盤點**功能集**，不反組譯程式邏輯。凡是說「TreeSize 有某功能」都附得出字串證據。

---

## 一、先講結論：重疊度大約三成，而且不在你以為的地方

**TreeSize Free 是「單碟、即時、不留編目」的空間分析器；
diskorg 是「多碟、離線、持久編目」的資產庫。**
真正重疊的只有「走訪一棵樹、把大小加起來、列出最大的資料夾」這一段。

最關鍵的一點：**TreeSize Free 沒有重複檔案搜尋。**

```
TSProSearchDuplicateFilesAction      ← Pro 專屬，Free 版只是升級誘導按鈕
TSProSearchObsoleteFilesAction       ← 同上（找過期檔案）
TSProStatisticsAction                ← 同上（統計）
TSProExportDataAction                ← 同上（進階匯出）
?mtm_campaign=LearnMoreFromApp&mtm_kwd=80_duplicates
```

`TSPro` 前綴的 Action 在 Free 的 binary 裡只是導到購買頁的樁。
所以如果你想的是「它的搜尋能不能幫我找跨碟重複」——**Free 版做不到，
Pro 才有，而且 Pro 也只在同一次掃描的範圍內找。**

它的「搜尋」實際上是 `SearchInTreeAction` + `FilterAction`：
在**已經掃好的那一棵樹裡**做檔名／副檔名過濾與高亮，
語法是 `*.ext;*.ext2` 分號分隔的 glob（也支援 RegEx）。
關掉程式就沒了——Free 版沒有任何「存檔掃描結果 / 載入掃描結果」的功能
（`xml-reports_and_snapshots.shtml` 是 Pro 的文件頁）。

| | TreeSize Free | diskorg |
|---|---|---|
| 掃完之後碟拔掉還查得到 | ✗ 記憶體，關掉就沒 | ✅ SQLite 持久編目 |
| 跨碟比對 | ✗ | ✅ 整個規格的核心 |
| 找重複檔案 | ✗（Pro 才有） | ✅ 雜湊 + 配方 + 確信度 |
| 硬碟身分驗證（換碟／拔碟） | ✗ 只認碟機代號 | ✅ GUID→序號→卷序號 + 全程巡檢 |
| 「掃描完成」有嚴格語意 | ✗ | ✅ 8 種不可信狀態 |
| 可否再生／該放哪顆碟 | ✗ | ✅ `replaceable` + `policy.py` |
| SMART／健康判定 | ✗ | ✅ 三來源 + 趨勢 |
| 影音／EXIF metadata | ✗ | ✅ ffprobe + ExifTool 常駐 |
| 壓縮檔內目錄表 | ✗ | ✅ `archive_entry` + CRC32 |

反過來它有、我沒有的，見下一節。

---

## 二、值得借鏡的（按價值排序，A/B 是真的該補）

### A.（P1）配置大小 Allocated 與浪費空間 Wasted

TreeSize 的證據：
```
CmdColumnAllocated        Allocated Space      AllocatedSpaceColumnAction
Wasted Space              Bytes per Cluster    UserDefinedClusterSize
ShowCompressedInBlueAction                     CompressionColumnAction
```

diskorg 只有 `file.size_bytes`（邏輯大小），`grep -i alloc` 在 `diskorg/` 裡
命中的全部是 SMART 的 `reallocated`（已重新配置磁區），**跟檔案配置大小無關**。

**為什麼這是正確性問題而不是裝飾**：Windows 把 4TB 碟格成 exFAT 時
預設 cluster 就是 128KB。平均每個檔案浪費約半個 cluster（64KB），
與檔案本身多大無關，所以 30 萬檔就是：

| cluster | 30 萬檔的浪費 |
|---|---|
| 32 KB | 4.6 GiB |
| 64 KB | 9.2 GiB |
| **128 KB（4TB exFAT 預設）** | **18.3 GiB** |
| 256 KB | 36.6 GiB |

第③段用邏輯大小算「這顆碟放得下」會算錯，而且是往**「放得下」**的方向錯
——第④段的 BAT 跑到一半碟滿。

**實作**：cluster 大小一碟問一次（`GetDiskFreeSpaceW`），存 `disk.bytes_per_cluster`，
`allocated = ceil(size / cluster) * cluster` 當算出來的值，不必每檔存一欄。
**但 NTFS 壓縮檔與稀疏檔要用 `GetCompressedFileSizeW` 才準**
（TreeSize 有 `Sparse File`、`WofCompressedData` 字串，說明它分開處理）。

### B.（P1）被排除的筆數要計數 —— 直接讓真機驗證第三項變得可診斷

TreeSize 的進度行與**內部不變式檢查**：
```
%f s   Path: %s   Files Seen: %d   Folders: %d  Excluded: %d  ...
Note: (Files Seen + Excluded) differs from HierarchicalObject.SizeData.Files (%d)!
```

它自己會檢查「看到的 + 排除的 = 總數」，對不上就記一筆。

diskorg 的 `scan_run` 只有 `files_seen` / `bytes_seen` / `dir_errors`，
**沒有任何「被排除幾筆」的欄位**。而 `scanner.py` 的走訪迴圈裡有五個
靜默 `continue`：`skip_dirs` 命中、reparse point、`skip_extensions` 命中、
`is_dir()` 失敗、非一般檔案。

後果：你真機要跑的第三項是
`dir /s /b /a-d 2>nul | find /c /v ""` 跟編目數對帳，
**差額出來你分不出是系統資料夾、跳過的副檔名、junction 還是雲端佔位檔**，
只能猜。清單裡寫「差 10% 以上就停」，但沒有數字能告訴你差在哪。

**實作**：`scan_run` 加 `skipped_dirs` / `skipped_ext` / `skipped_reparse` /
`skipped_cloud` / `skipped_other` 五個計數，報表印一行
「OS 看到 N 個 = 編目 M 個 + 這五類」。純加法，不動任何安全不變式，
而且是這整份對照裡投報率最高的一項。

### C.（P2）路徑長度欄位

```
CmdColumnPathLength       PathLengthColumnAction
```

`grep -ri "path_len\|PathLength" diskorg/` → 零命中。

你的真機驗證第一項就是長路徑，而第④段產 BAT 把檔案複製到新碟時
**目標路徑通常更長**。加一欄長度 + 報表列出 ≥240 字元的，
複製之前就看得到哪些會爆。`len(rel_path)` 是現成的，只是報表加一段。

### D.（P2）SeBackupPrivilege —— 會讓更多碟進得了 done

```
heoUseBackupPrivilege;    SeBackupPrivilege    Backup-Privilege denied for user
Start {0} as Administrator ... so that folders can be scanned that are otherwise unaccessible.
```

你的規則是「有目錄讀不到 → 完全不對帳」（原則 3），這個規則是對的。
但外接碟上 ACL 拒絕的資料夾**非常常見**：別台電腦的使用者資料夾、
舊 Windows 的 `Documents and Settings`、換過帳號的 SID。
開了備份權限，這一類 `dir_errors` 會大幅減少 → 碟才進得了 `done` → ③才收得下。

**實作**：`AdjustTokenPrivileges` 啟用 `SeBackupPrivilege`（要管理員，
你已經有 `run_admin.bat`），開目錄時加 `FILE_FLAG_BACKUP_SEMANTICS`。
**必須在報表顯示「這一趟是用備份權限掃的」**，否則使用者不知道
為什麼原本讀不到的東西突然讀到了。

### E.（P2）檔案類型分組，尤其是垃圾檔群組

TreeSize 內建分組（字串裡是完整的 glob 清單），其中兩組 diskorg 完全沒有：

```
暫存/垃圾  *.bak;*.cache;*.chk;*.dmp;*.err;*.old;*.tmp;*.~*;*.$$$;*.---;*.??~;
Mac 垃圾   *._*;*.DS_Store;*.Spotlight-V100;*.apDisk;*.icns;*.fseventsd;
           *.Trash;*.Trashes;*.TemporaryItems;
```

diskorg 的 `skip_extensions` 只有五個（`.sys .swp .tmp .part .crdownload`），
`kinds.py` 沒有 junk 類別。**Mac 垃圾在外接碟上特別多**——接過 Mac 的碟
幾乎每個資料夾都有一份 `._` 檔。

**注意做法要跟 TreeSize 相反**：這些**不該進 `skip_extensions`**（那會變成
靜默跳過，又製造一批說不清的差額），該歸成 `kind='junk'`
並在第①段就給 `replaceable=1`。編目要看得見，才知道清掉能省多少。

### F.（P3）Treemap

```
ClassicUIToggleTreemapAction  TreemapLevelOfDetail  TreemapShowEmptySpace
```

純視覺。你的報表已經有「第二層資料夾」表格，treemap 是同一份資料的另一種畫法，
HTML 報表加個 squarified treemap 大概 100 行 JS。有用，但不影響正確性。

### 它有、但對你沒用的

`FileOwner` / `Permissions` / `Author` / `Version` 欄位（單機帳號用不到）、
網路磁碟與網域掃描（Free 版還明文拒絕：`Non-Professional Edition() refuses path:`，
文案是「Only the Professional Edition supports scanning network drives within
Windows domains and on Windows servers」）、`OpticalMediaSize`（燒片估算）。

---

## 三、明確不該學的三件事

1. **不要學「不存編目」。** TreeSize Free 每次重掃、關掉就沒。
   你的整份規格建立在「碟拔掉之後編目還在」，這是架構差異而不是它的優點。

2. **不要學 MFT 直讀。** TreeSize 確實直接讀 NTFS 的 Master File Table
   （`.HasSufficientMemory : Not sufficient memory to fill the MftRoot
   (%d MFT entries / %d Bytes memory available).`、`<MFT INDEX start:`）來換速度。
   對你是負投報率：① 媒體池全是 exFAT，**exFAT 沒有 MFT**；
   ② 直讀要 raw volume handle，一個偏移算錯就是讀到別的扇區；
   ③ 你真正的瓶頸是**探測**（雜湊／ffprobe／EXIF），不是走訪——
   `scandir` 走 30 萬檔是分鐘級，探測是小時級。

3. **不要學多執行緒走訪。** 它有 `SingleThreadedScanAction` 可以關掉，
   說明連它自己都知道有狀況。你的 `synchronous=FULL` + 每批 commit 前
   強制驗身分，跟平行寫入直接衝突；而且平行讀**外接 USB 機械碟**通常更慢
   （尋道抖動）。

---

## 四、對照時順手發現的兩個 diskorg 問題

### ① `entry.is_dir()` 的 OSError 沒有計數（`scanner.py` 走訪迴圈）

```python
try:
    is_dir = entry.is_dir(follow_symlinks=follow)
except OSError:
    continue          # ← 沒有 log_error、沒有 n_dir_errors += 1
```

這跟 v0.8 已經修掉的 `stat()` 失敗是**完全同一類**，只是在上面一層。
失敗的話這個項目既沒被編目，又會在下一趟對帳被標成消失——
而 `dir_errors` 是 0，所以**對帳照跑**。原則 26 那句話一樣適用：
這一趟沒有成功記錄完所有看到的東西，就不能拿「沒看到」推論「不存在」。

### ② junction / symlink 被靜默跳過

```python
if not follow and _is_reparse(entry):
    continue          # ← 完全沒有痕跡
```

`follow_links` 預設是 `false`，所以每個 junction 底下的**整棵子樹就這樣不見了，
而且編目裡看不出來發生過這件事**。這正是真機驗證清單第一項最在意的
失效方式（整棵子樹靜靜消失、不報錯）。

TreeSize 的做法是把它當成一個節點顯示出來，標 `Mount Point / Symbolic Link`
並給 `Reparse Point Tag`。diskorg 至少要 `log_error(..., "reparse-skip", ...)`
並計入新的 `skipped_reparse`，讓它在報表上看得到。

---

## 五、授權

TreeSize Free 4.8.1 是 JAM Software 的專有軟體（免費供私人使用，
4.7.3 起不支援 Windows Server，組織內使用要 Professional）。
使用者的用途是自用非商用，用它本身沒問題。

**借鏡的界線**：這份對照借的是**概念**（配置大小、排除計數、路徑長度欄位、
備份權限、垃圾檔分類），這些都是檔案系統的通用做法，不是 TreeSize 的專有設計；
diskorg 是 Python，TreeSize 是 Delphi，本來也沒有可抄的程式碼。
**不要把它的任何檔案或內建清單原封不動放進 diskorg 的發布包**，
垃圾檔副檔名要自己列一份（那些字串本身是格式事實，但清單編排不要照搬）。
