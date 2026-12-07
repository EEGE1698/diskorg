# DEBUG REPORT v0.8 — 災難安全審查

對象：你這一輪的災難情境清單（拔碟／瞬斷／換碟／強制關閉／檔案變動／編目不一致）。

**先講一件事：你審的是 v0.7.1，但我上一輪已經出了 v0.7.2。**
那一版修了 8 個 P0/P1，其中最嚴重的是**整個健康檢查功能死了兩個版本**
（`health/__init__.py` 少一行 import，而三個呼叫端都用 `except Exception` 吞掉）。
後果是 `health_verdict` 永遠 NULL → `risk_summary()` 永遠是空的 →
你選 (b) 換來的保護從來沒觸發過。你的審查基準要換成 v0.7.2 之後才對得上。

不過你這一輪提的三件事，我對 v0.7.2 重新驗了一次，**兩件成立、一件要修但理由跟你說的不同**。

---

## 你的發現一：測試不能宣稱全 PASS —— 完全正確，而且比你看到的更糟

你只講了「fixture 路徑不存在」。實際重現之後還有一層：

```
=== 直接跑 smoke.py（沒有先建 fixture）===
diskorg.identity.DiskVanished: 開始掃描前就讀不到 /tmp/testdisk
=== 各測試有沒有 sys.exit ===
smoke.py                     0     ← 零個
smoke2.py                    0     ← 零個
```

而且：

```
tests/smoke.py:0     ← assert 的數量
```

**`smoke.py` 一個 assert 都沒有、也沒有 sys.exit。** 它只是個示範腳本，
只有崩潰才會失敗，跑完印一個 `DONE` 就被我算成「通過」。
我上一輪寫「九支全 PASS」時把它算進去了——那句話當時就不成立。

**修法**：

- 新增 `tests/_bootstrap.py`：路徑隔離 + **fixture 自備**（不存在就自己建），
  外加一個最小的 `Checker`（`check()` / `FAIL` / `sys.exit`）
- `smoke.py` 補上 15 條真的斷言（走訪乾淨收尾、`bad_rows==0`、掃完是 done、
  編目檔數與走訪一致、雜湊都有配方、報表／CSV／快照都產得出來且非空）
- `smoke2.py` 自備 fixture
- **新增 `tests/run_all.py`**：唯一該用的入口，**只看退出碼，不看畫面印了什麼**

```
python tests/run_all.py
```

現在「全 PASS」這句話有明確的意思了。

---

## 你的發現二：`_make_guard()` 的補值 —— 成立，但兩個欄位的情況相反

你說的那段是這個：

```python
if expect.volume_guid and not actual.volume_guid:
    actual.volume_guid = expect.volume_guid
if expect.disk_serial and not actual.disk_serial:
    actual.disk_serial = expect.disk_serial
```

我實際量了它們各自的效果：

| 補哪一欄 | 巡檢時的實際效果 |
|---|---|
| `disk_serial` | **完全沒有作用。** `probe_mount()` 根本不讀實體碟序號（那要 PowerShell，巡檢刻意不跑），所以 `compare()` 的「兩邊都有值才比」永遠跳過它。實測補與不補結果完全相同 |
| `volume_guid` | **反而是唯一讓巡檢抓得到換碟的東西。** 基準沒有 GUID → `compare` 連那一關都不跑 → 換成別顆碟回 `ok`。實測：補了才會回 `identity_changed` |

所以「拿掉補值」會讓事情變糟。但你的原則是對的——**缺少的實際識別資訊不該由舊資料填回去**，
那等於宣稱驗過了一件其實沒驗的事，而且把「不知道」這個資訊洗掉。

**正確的修法是往你的原則再前一步：開始掃描前就無法確認身分，就不要開始。**

```python
unverifiable = [欄位 for 欄位 in (volume_guid, volume_serial)
                if 登記表有 and 這個平台的巡檢讀得到 and 現在讀不出來]
if unverifiable:
    raise DiskIdentityUnknown("開始掃描前無法確認這顆碟的身分：讀不到…")
```

這樣基準指紋裡**只會有真的讀到而且對得上的東西**，不需要任何補值。
另外新增 `identity.patrol_can_read(欄位)` 明確回答「巡檢在這個平台讀不讀得到」——
`disk_serial` 永遠 False（要 PowerShell），非 Windows 一律 False（只有 st_dev 與容量）。
不然會變成「要求一個本來就讀不到的欄位」，掃描永遠開不起來。

---

## 你的發現三：`compare()` 沒有可比對欄位時回 OK —— 成立，已改

```python
# 舊
if not comparable:
    return OK, "（沒有任何可比對的識別欄位，身分無法確認）"
# 新
if not comparable:
    return UNKNOWN, "沒有任何可比對的識別欄位，這一刻無法確認身分"
```

你說「跟真正的安全閘門不一致」完全對：`IdentityGuard.check()` 只看結果、不看訊息，
所以那句話等於沒說——一顆什麼都讀不到的碟會被一路放行寫進既有編目。

---

## 新的 P0（你的清單第 5 項，我實測到了）

> DB 編目與實際硬碟內容不一致時，會不會誤判資料已備份。

**會。而且是最糟的組合。** 場景：編目資料庫所在的碟滿了 / I/O 錯誤。

實測輸出（20 個檔案全部還在碟上）：

```
>>> 走訪回報狀態: done  bad_rows: 20  dir_errors: 0  對帳: True  gone: 20
>>> ★ 被標成「已消失」: 20 筆（檔案全部還在碟上）
       d/f18.bin 實際存在: True
       d/f09.bin 實際存在: True
>>> 碟狀態: done
```

程式**知道**有 20 筆寫不進去（`bad_rows: 20`），卻還是回報 `done`、`dir_errors: 0`，
於是對帳照跑——那 20 筆的 `seen_run` 沒更新，在對帳眼裡「這趟沒看到」與
「這趟寫不進去」長得一模一樣，所以全部被標成消失。而碟的狀態是 `done`，
`policy.disk_is_scan_trusted()` 放行，第③段會把它當成已驗證的編目收下。

編目同時宣稱「這 20 個檔案不見了」（它們都在）**和**「我是可信的」。
規格 §4 說不備份的碟編目是唯一的記錄——記錯成「不見了」會讓人以為資料真的丟了。

**修法**：`bad_rows > 0` 跟 `dir_errors > 0` 一樣，兩件事都要擋——
不可以是 `done`，而且完全不對帳。道理一樣：
**這一趟沒有成功記錄完所有看到的東西，就不能拿「沒看到」推論「不存在」。**
`reconcile()` 自己也加了第二道防線（呼叫端漏傳也擋得住）。

修好之後：

```
>>> 狀態 incomplete  bad_rows 20  對帳 False  gone 0
>>> 被誤標成已消失: 0
>>> ③收得下嗎: (False, '掃描狀態是「不完整」，不是「已完成」')
>>> 原因: 有 20 筆寫不進資料庫（磁碟滿了或 I/O 錯誤），這一趟的編目不完整
```

---

## 新的 P1：`failed` 的列留著舊雜湊，去重會用它

你的清單「Hash 中途讀取失敗後，是否可能留下看似有效的 hash」——**會**，
但真正的危險不在「留著」，而在**誰會去用它**。

一顆開始壞的碟，某個檔案這次 I/O 讀取失敗被標成 `failed`，
但 `quick_hash` 欄位還留著**上一次**算的值。而 `quick_dupe_preview()` 的條件是：

```sql
WHERE quick_hash IS NOT NULL AND size_bytes > 0 AND missing_since IS NULL
-- 沒有過濾 probe_state
```

於是去重看到雜湊相同，把它算成「另一份的重複」→ 那「另一份」被判定可以刪。
**唯一讀得出來的那一份被刪掉，剩下讀不出來的這一份。**

舊雜湊本身要留著（§4：編目是唯一的記錄，要知道那個檔案曾經是什麼），
所以修的是**使用端**：

- `quick_dupe_preview()` 加 `AND probe_state NOT IN ('failed','changed')`
- 新增 `policy.hash_usable_for_dedup(列)` 給第②④段共用，
  連同 `HASH_NOT_USABLE_STATES = ("failed","changed")`——不要各自寫一套

---

## 新的 P1：持續被寫入的檔案會被判成完整

你的清單「檔案被另一個程式持續寫入，是否會被判定為完整」——**會**。

`_changed_during_probe()` 是探測前後各 stat 一次，只抓得到**雜湊那段時間內**
落下的寫入。一個正在下載的小檔案，雜湊可能剛好在兩次寫入的空檔之間跑完，
前後 stat 完全相同 → 一份**半截的內容**被記成 `done`，欄位裡還有雜湊。

實測（一個每 2ms 追加 4KB 的檔案）：`probe_state = done`，`quick_hash` 有值。

**修法**：加一道「收尾複驗」。探測完 mtime 還很新（預設 8 秒內，
設定鍵 `scan.settle_seconds`）的檔案登記起來，整輪結束後再 stat 一次；
還在變就標 `changed`、清掉雜湊、下輪重跑。

這裡我第一版寫錯過，值得記：我原本寫「不用 sleep，時間自然會過去」——
那只在檔案多的時候成立。一顆只有一個檔案的碟，迴圈結束到複驗只差 1 毫秒，
寫入的程式剛好還沒寫下一筆，複驗什麼都看不到（測試就是這樣沒抓到）。
改成**整輪一次**的最小間隔 0.4 秒（不是每檔一次）。

還有一個純粹是我的疏忽：複驗清單我命名為 `fresh`，而批次迴圈的
「還沒處理過的列」也叫 `fresh`，兩個互相蓋掉，直接炸在解包上
（`ValueError: too many values to unpack`）。測試抓到的。已改名。

---

## 新增 `tests/smoke10_disaster.py`（10 段，60+ 項）

這一支不看功能有沒有跑通，只問：**出事的時候會不會留下看起來正常但其實錯的編目？**

| 段 | 情境 | 驗什麼 |
|---|---|---|
| A | A 碟拔除、B 碟接替同一個掛載點 | 開掃前就擋下；B 的檔案一筆都沒混進 A 的 disk_id；A 的 GUID／實體序號沒被蓋掉 |
| B | USB 瞬斷，身分暫時讀不出來 | 回 `identity_unknown` 不是 `ok`；守衛會停不會放行；退讓重試 3 次共 1.7 秒 |
| C | 掃到一半被接管 | 已 commit 的留（25/40）、未 commit 的丟；不會因此把既有檔案標成消失；`identity_ok=0` |
| D | 強制關閉（`os._exit(9)`，子行程） | WAL 保住已 commit 的 50 筆；`scan_run` 停在 running；重開收拾成 aborted；**不對帳** |
| E | DB 寫入失敗 | 不會顯示完成；不對帳 |
| F | 刪除／改名／搬移 | 三種都正確標記；消失的列不刪；沒消失的不誤標 |
| F2 | 有目錄讀不到 | 完全不對帳 |
| G | 探測途中檔案被換掉 | 作廢的雜湊沒留下；不算完成 |
| G2 | 雜湊 I/O 失敗 | 標 `failed`；**去重不會用它的舊雜湊** |
| G3 | 檔案持續被寫入 | 收尾複驗抓到，標 `changed`、清雜湊 |
| G4 | DB 寫不進去（上面那個 P0） | 不對帳、不是 done、**0 筆誤標消失** |
| H | 大小變了但 mtime 沒變 | 抓得到；而「大小與 mtime 都沒變」是已知限制，測試也寫明 |
| I | 重掃與中斷交錯 | 檔案數不變、沒有重複列、沒有誤標、`seen_run` 收斂成一個 |
| J | `done` 的語意 | 八種不可信狀態全部拒收；只有 `done` 放行；`interrupted` **不在** `DISK_FAULT_STATES` |

---

## 現在的測試狀態

```
✓ smoke.py                 端到端                          0.7s
✓ smoke2.py                探測／中斷續作／fd                5.2s
✓ smoke3_health.py         SMART／check_disk 進入點          1.3s
✓ smoke4_rescan.py         編目對帳                         0.6s
✓ smoke5_unplug.py         拔碟／換碟                       2.2s
✓ smoke6_schema.py         大小寫／雜湊配方／效能              1.4s
✓ smoke7_identity.py       認碟／克隆碟／身分退化              0.2s
✓ smoke8_policy.py         (b) 放置規則                     0.2s
✓ smoke9_probe_loop.py     探測迴圈／partial                1.4s
✓ smoke10_disaster.py      災難情境                        3.7s
全部 10 支通過，共 17 秒。
```

### 這個「通過」本身也驗過了

上一輪的教訓是「一支永遠不會失敗的測試被我算成通過」，所以這次多做一步：
**把這一輪最嚴重的那個 P0 修正拆掉，看測試會不會真的失敗。**

```
（在複本裡把 `if status == "done" and n_bad:` 改成 `if False and n_bad:`）
✗ smoke10_disaster.py      災難情境
      FAIL  ★ 有寫不進去的列 → 狀態不可以是 done  done
      FAIL  而且說得出原因
失敗 1 / 10 支
離開碼 = 1
```

會失敗，離開碼是 1。也就是說 `run_all.py` 印的「全部通過」這次是有內容的：
它真的在偵測，不是印一行好看的字。**發布的壓縮包也是解開之後重跑一次
全部 10 支才交付的**（25 個模組全部匯入成功、10 支全過）。

**但我要把話講清楚**：這代表「我想得到的災難情境是對的」，不代表安全。
你清單裡的 P2 全部是 Linux 容器測不到的：BitLocker、USB 睡眠喚醒、
USB Hub 重置、網路磁碟消失、junction/symlink、真正的 `GetFullPathNameW` 行為。
真機三項（長路徑／拔碟／`dir /s` 檔數對帳）還是得做，清單在 `真機驗證清單.md`。

---

## 我同意你的原則，而且把它寫進程式了

> 任何無法確認硬碟身份的情況，都不能繼續把資料寫進該碟的既有編目。

現在有三個地方實作它：

1. `_make_guard()` —— 開掃前登記表有、巡檢讀得到、但現在讀不出來 → 拒絕開始
2. `compare()` —— 該有的識別欄位讀不到、或完全沒有可比對欄位 → `identity_unknown`
3. `IdentityGuard.check()` —— `identity_unknown` 退讓重試三次，仍讀不到就丟例外停止

加上這一輪的推論：**「這一趟沒有成功記錄完所有看到的東西」也不能推論「檔案不存在」**
（`bad_rows` 與 `dir_errors` 同級），以及**「讀不出來的列的雜湊不能拿來做刪除決定」**。
