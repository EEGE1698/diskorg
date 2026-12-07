# DEBUG REPORT v0.6

對象：第 7 份稽核（3 P0 + 12 P1 + 約 15 P2）
方法：一樣逐條 grep 原始碼、能重現的實際跑一次。

**這是目前為止品質最高的一份。** 三個 P0 全部成立，而且第 1、2 條合起來
是整個①階段最大的破口——比 v0.4 那輪的拔碟問題還嚴重，因為它**不會有任何
徵兆**：畫面顯示一切正常，編目卻是錯的。

命中率：P0 3/3、P1 7/12（3 條 v0.5 已修、2 條不成立）、P2 大部分成立。

---

## 一、P0：三條全中

### 1. 掃描選單認碟只看卷序號 → 克隆碟／exFAT 撞號會掃錯碟 ★

兩個獨立的洞串在一起，威力乘起來：

**洞 A：掃描路徑繞過所有檢查。**

```python
online = {v.serial: v for v in list_volumes()}   # app.py
v = online.get(d["volume_serial"])
```

「硬碟管理」走的是 `match_online()`，有容量／標籤衝突檢查；掃描不走那條，
自己用卷序號配。而 FAT/exFAT 的 VolumeID 是格式化當下由時間戳導出的 32 位數：

- 磁碟複製工具做出來的克隆碟，序號**必然**跟來源相同
- 同一批、同工具、相近時間格式化的 exFAT 碟可能撞號

規格的媒體池正好就是多顆同級距 exFAT。空標籤 + 同容量時，
連 `serial_conflict()` 都是放行的（實測確認）。

**洞 B：掃描一開始會把登記的身分蓋掉。**

```python
if actual.volume_guid and actual.volume_guid != (d["volume_guid"] or ""):
    fields["volume_guid"] = actual.volume_guid        # scanner._make_guard
```

無條件覆寫。所以掃到克隆碟時，不只檔案寫進錯的 `disk_id`，
**連登記的身分都被改成克隆碟的**——原碟之後永遠對不上，
而且沒有任何痕跡可以看出發生過什麼事。

**修法（四處）：**

- `register()` 當下就寫入 `volume_guid` 與 `disk_serial`
  （舊版這兩欄是空的，要等第一次掃描才補——而傷害正好發生在第一次掃描）
- 新的 `match_volume()`：**GUID → 實體碟序號 → 卷序號**，卷序號只當備援
- 新的 `identity_conflict()`：卷序號配上了但 GUID／實體序號不符 → 直接擋
- 掃描選單改走 `match_online()`，身分不符的碟顯示「⚠身分不符」並說明處置
- `_make_guard()` 改成**先比對再說**：登記已有 GUID 而現在讀到的不同 →
  丟 `DiskIdentityChanged`。覆寫只在欄位本來就空的時候做

### 2. 身分驗證在列舉失敗時退化成「幾乎不驗」 ★★ 最嚴重

`identity.snapshot()` 每次都呼叫 `list_volumes()`，而那條路無條件跑
PowerShell（`Get-Partition` / `Get-Disk` / `Get-PhysicalDisk`，逾時 25 秒）。
列舉失敗但路徑還在時，退回一個**只有 `st_dev` 的 fallback 指紋**。

`compare()` 的規則是「兩邊都有值才比」。fallback 的 GUID 與卷序號都是空的
→ **這兩項完全不比**。Windows 上 `st_dev` 就是卷序號，克隆碟這兩個都一樣。

也就是說：**v0.4 加的 GUID 防護，在列舉失敗時會自動消失。**
而列舉最容易失敗的時機（USB 忙、WMI 逾時），正是最需要防護的時候。

稽核另外指出 `smoke5_unplug.py` 把 `list_volumes` 整段 fake 掉，測不到這條退路——
這點也對，所以這次新寫的 `smoke7_identity.py` 直接對 `compare()` 餵退化指紋。

**修法：**

- 新的 `identity.probe_mount()`：三個便宜的 Win32 呼叫，**不開任何行程**
  （`GetVolumeNameForVolumeMountPointW` + `GetVolumeInformationW`
  + `GetDiskFreeSpaceExW`，加 `os.stat().st_dev`）
- `snapshot(mount)` 預設走這條；`snapshot(mount, full=True)` 才走
  PowerShell 那條，只有登記／重新綁定這種一次性動作才用
- **新增第四種判定 `identity_unknown`**：基準有 GUID／卷序號、現在讀不到
  → 不是通過，是「這一刻無法確認」。守衛會退讓重試三次（0.2/0.5/1.0 秒），
  仍然讀不到就停下來——寧可中斷一次掃描，也不要在身分未確認時繼續寫入

順帶解掉稽核的 P1-12：巡檢每 3 秒一次、每批 commit 前還要再 force 一次，
舊版等於掃描全程每幾秒開一個 PowerShell 行程列舉所有磁碟。現在完全不開。

### 3. 「重新綁定後清舊編目」會連登記一起刪掉

```python
disks.rebind(...)
if ui.ask_yes_no("這顆碟的舊編目資料要一起清掉嗎？（格式化過的話應該要）"):
    disks.delete_disk(d["disk_id"], wipe_catalog=True)
    ui.warn("注意：這會連登記一起刪除，請重新登記。")
```

問句說的是「清編目」，做的是「刪掉整顆碟的登記」——暱稱、池、備註、
剛綁好的新序號全部消失。而那句警告出現在**使用者已經按下 Y 之後**。

**修法：** 新增 `wipe_catalog_keep_disk()`，只刪 file／folder／archive_*／
*_meta／scan_run／scan_error 與該碟的縮圖目錄，保留 disk 列與新序號，
`scan_state` 設回 `never`。問句也改成「要清掉這顆碟的舊檔案清單（N 筆）嗎？
（登記本身會保留）」。

---

## 二、P1：7 條成立

| # | 問題 | 處置 |
|---|---|---|
| 5 | 單一檔案 `stat()` 失敗只 `continue`，不計入 `dir_errors` → 走訪仍以「乾淨」收尾 → 對帳把**還在碟上**的檔案標成消失 | 計入 `n_dir_errors`，等於整趟不對帳 |
| 6 | 探測中當機會把**已完成的走訪**打成 `interrupted`，只補探測救不回來，非得整顆重走訪 | 只有 `scan_state=='walking'` 或 `walk_status=='walking'` 才改 |
| 7 | 壓縮檔目錄表失敗仍標 `done`：`probe()` 回的是錯誤 dict（truthy）不是 None，呼叫端只看 `if not res` | 判準改成 `meta["list_ok"]`；`7z` exit code≠0 一律失敗（不管有沒有 stdout）；找不到分隔線回 `list_ok=0` 而不是「0 筆且成功」 |
| 8 | 雜湊灌了大小前綴，`b2sum` 算不出同一個值——§4 說要能「在他處認出同一個檔」 | `full_hash` 改**純內容**，實測 `== hashlib.blake2b(內容)`；`quick` 保留前綴（那是內部去重鍵）；配方加版本號 `v2` 隔開新舊 |
| 9 | 匯出缺「已消失」與 `probe_state`；快照沒有 folder／archive_entry | 新增 `已消失檔案_*.csv`；主清單加探測狀態；快照改成含資料夾、含消失列、含壓縮檔目錄表 |
| 11 | 手動登記容量單位 | **v0.5 已修**（見該份報告），這次確認仍正確 |
| 12 | 巡檢把掃描拖成「每 3 秒卡 25 秒」 | 同 P0-2，已解 |

**不成立的兩條：**

- **P1-4「做過健康檢查後無法刪碟（FK）」** —— v0.5 已修。實際跑過：
  建 disk + disk_health + disk_event 後 `delete_disk()` 正常完成，
  沒有 `IntegrityError`。稽核測的是 v0.4.x。
  但它附帶提的「縮圖目錄也要一併清」**是真的**，已補（`_wipe_thumbs()`）。
- **P2「規則檔／顯示用 utf-8，設定用 utf-8-sig」** —— v0.5 就統一成
  `utf-8-sig` 了，`grep` 確認過。

**P1-10（大檔沒有 CRC32）暫不做。** 論點是對的：媒體池全是 GB 級大檔，
§7 最重要的比對反而最弱。但「對候選開全檔雜湊」需要先有候選名單，
而候選名單來自跨碟比對——那是階段②的核心工作，在①做等於把②的一半搬過來。
已記進專案文件當成②的第一優先，並且 `archive_entry.entry_crc` 現在
一定會進快照，②要用的時候原料是齊的。

---

## 三、P2：修掉的

| 問題 | 修法 |
|---|---|
| `ExifSession.dead` 後永不重啟，之後每張照片都走 oneshot（慢 20～50 倍） | 一次性呼叫連續成功 20 次就把常駐行程救回來，重開失敗 5 次才放棄 |
| Pillow 89MP 上限 → 大圖縮圖失敗 → **永遠 partial**，整顆碟回不到 done | 上限拉到 500MP；真的超過回 `SKIP`（刻意跳過，不重試）；JPEG 用 `draft()` 省記憶體 |
| `zipfile.infolist()` 無上限，異常 zip 可炸記憶體 | 先看中央目錄宣告幾筆，超過硬上限直接交給 7z |
| `settings.json` 工具路徑寫錯 → 快取 None，不再搜 PATH，畫面只顯示「未安裝」 | 回退 PATH 並警告一次（說清楚是設定寫錯，不是沒裝） |
| `SetErrorMode(SEM_FAILCRITICALERRORS)` 設了不還原（行程全域狀態） | 存舊值，用完還原 |
| 重設探測含 missing 列 → 再探全部失敗，碟再也回不到 done | 加 `WHERE missing_since IS NULL` |
| `health.event_days` 設定完全沒接到 `winevent.collect()` | 接上 |
| 溫度是 `float` 時整段溫度判定被靜靜跳過（稽核說的是 0°C，實際問題是型別） | 改 `isinstance(temp, (int, float))` |
| 走訪實際每 1000 筆才 commit（`commit_every * 5`），設定寫 200 | 倍數改成看得到的設定 `scan.walk_batch_multiplier` |
| 進度列用 `len()` 不算中文寬度，長行殘留在畫面上 | 改用 `dwidth()` |
| 發布包帶了 `data_z/`、`exports_z/` 測試庫 | 打包前清乾淨 |

---

## 四、回歸測試

| 測試 | 結果 |
|---|---|
| `smoke.py` 端到端 | 通過 |
| `smoke2.py` 探測／EXIF／fd／重掃 | 通過 |
| `smoke3_health.py` SMART／趨勢／升級 | 通過 |
| `smoke4_rescan.py` 對帳／幽靈列 | 通過 |
| `smoke5_unplug.py` 拔碟／換碟 | 通過 |
| `smoke6_schema.py` 大小寫／雜湊配方／效能 | 通過 |
| **`smoke7_identity.py`（新，40 項）** | 通過 |

`smoke7` 釘住的是這一輪：登記就寫身分、克隆碟被擋下、登記的 GUID 不會被蓋掉、
退化指紋不准回 ok、清編目不刪登記、探測中斷不打壞走訪、壓縮檔假成功、
`full` 雜湊 `== hashlib.blake2b(內容)`、已消失 CSV 與快照內容。

寫這份測試時順便發現 `probe_mount()` 在非 Windows 完全不查 GUID，
等於那段比對邏輯在測試裡永遠跑不到（只能用看的）。已把 GUID 查詢提到
平台分支之前——production 行為不變（Windows 以外本來就回空字串），
但那條路現在真的被執行到了。

---

## 五、還沒解決的

**等你回答（第四次問了）**：健康判定為「危險」的碟，第③階段分配時要
（a）完全不分配，還是（b）只是不放「弄丟就再也拿不到」的資料？
這題不回答我沒辦法開始寫③。

**等你在真機上驗**（Linux 測不到）：

1. **長路徑**：`E:\_t\結尾空白 \` 與 `E:\_t\結尾點.\` 各放一個檔案，
   走訪後確認 CSV 裡兩個都在
2. **拔碟**：不重要的 USB 碟掃到一半直接拔，應顯示「掃到一半碟不見了」
   而非「已完成」，重插能續掃
3. **（新增）`dir /s` 檔數對帳**：掃完之後在該碟根目錄跑
   `dir /s /a-d | find "個檔案"`，跟報表的檔案數比對。
   差太多就是走訪漏了東西——這是最直接的完整性檢查

這三項通過之前，先不要拿 8 顆重要的碟全量跑。

---

## 六、稽核品質記錄（累積七份）

| | 引用的識別字 | 真的存在？ | 命中 |
|---|---|---|---|
| 1–3 | `os.walk`、`shell=True`、`db.insert_file()` | ✗ | 約 2 / 20 |
| 4 | `match_online()`、`_refresh_scan_state()`、`dir_errors` | ✓ | 4 / 4 P0 |
| 5 | `CHUNK_SIZE`、`ThreadPoolExecutor` | ✗ | 1 / 12 |
| 6 | schema 欄位、設定鍵名 | ✓ | 7 / 16 |
| **7（這份）** | `_make_guard`、`_via_7z`、`commit_every * 5`、`identity.snapshot()` | ✓ | **3/3 P0** |

這份還多做了一件前面都沒有的事：**它自己去跑了一次**
（`DELETE_DISK_FAIL IntegrityError`）。那條剛好是 v0.5 已經修掉的，
所以結論過時——但方法是對的，而且它明確標示了哪些是實測、哪些是推論。
這比「全部用斷定句寫」有用太多。
