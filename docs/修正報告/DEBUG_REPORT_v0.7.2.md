# DEBUG REPORT v0.7.2 — 自己審自己

你說「錯誤百出，隨便審都有」。我自己審了一輪，五條線平行查，
結論是：**你說對了，而且最嚴重的那個是我自己弄壞的。**

九支測試在修之前**全部通過**——所以下面每一條都是測試沒蓋到的路徑。

---

## P0：整個健康檢查功能死了兩個版本，而且是無聲的

`diskorg/health/__init__.py` 用了 `load_settings`，但**沒有 import 它**。
`check_disk()` 一呼叫就 `NameError`。

斷點就在我 v0.6 自己寫的那行註解下面：

```python
# 設定檔的 health.event_days 以前沒接上，改了也沒用（永遠是預設 180 天）
ev = winevent.collect(disk_number=..., disk_id=...,
                      days=int(load_settings()["health"].get("event_days", 180)))
#                          ^^^^^^^^^^^^^ 從來沒有 import
```

**為什麼兩個版本沒人發現**：三個呼叫端全部包在 `except Exception` 裡，
畫面上只寫「健康檢查跳過」——跟「外接盒不傳 SMART」長得一模一樣。

**後果比「看不到健康狀態」嚴重得多**（實測）：

```
[錯誤] 檢查失敗：name 'load_settings' is not defined
  disk_health 列數 = 0
  disk.health_verdict = None
  → policy._verdict() 永遠回 "unknown"
  → can_hold_irreplaceable() 永遠回 True
  → risk_summary() 永遠是空的
  → 報表的「0. ⚠ 現在就該處理」那一節永遠不出現
```

也就是說：**你選 (b)（危險的碟不放不可再生的資料）換來的那套保護，
從來沒有機會觸發過。** v0.7 那一整版的功能是空轉的。

**為什麼八個版本的測試都沒抓到**：`smoke3_health.py` 和 `make_report_fixture.py`
都是自己組好 snapshot 再直接呼叫 `health._insert()`，**剛好繞過唯一壞掉的那一層**。

> 測試繞過的那一層，就是沒有測試的那一層。

**修法**：補 import；`smoke3_health.py` 新增 H 段**真的呼叫 `check_disk()`**
並驗證它寫進 `disk_health` 與 `disk.health_verdict`。
把 import 拿掉再跑一次確認新測試抓得到（會 FAIL）。

另外把三個呼叫端的 `except Exception` 拆開：
`NameError` / `AttributeError` / `TypeError` / `ImportError` 是**程式自己的 bug**，
要用紅字大聲講並停下來，不可以跟「這顆碟讀不到 SMART」混在一起印。

---

## P1：migration 用 SQL `lower()`，走訪用 `casefold()` → 還在的檔案被永久標成消失

`db.py` 的 `_backfill_path_keys()`：`SET path_key = lower(rel_path)`。
**SQLite 的 `lower()` 只處理 ASCII。**
而 `scanner.path_key()` 用 `casefold()`——它的註解還特別解釋了為什麼不能用 `lower()`。

實測（v4→v6 升級後重新走訪，兩個檔案都實際存在）：

```
rel_path='相簿/ÄBC.txt'
  migration 算的 path_key = '相簿/Äbc.txt'   ← lower() 沒動到 Ä
  走訪算的            = '相簿/äbc.txt'
walk 回傳 {'bad_rows': 1, 'gone': 1, 'reconciled': True}
scan_error: UNIQUE constraint failed: file.disk_id, file.rel_path
report.missing_files() → [('相簿/ÄBC.txt', ...)]   ← 檔案明明還在
```

配不到既有列 → 走 INSERT → 撞 `UNIQUE(rel_path)` → 被當壞列吞掉 →
`seen_run` 永遠不更新 → 對帳標成 missing。**每次重掃都再發生一次。**

**修法**：改成 Python 逐列 `casefold()` 回寫。

---

## P1：探測收尾認不出碟，卻顯示「已完成」

`probe_disk` 的收尾是手寫白名單 `("offline", "identity_changed")`，
v0.7 新增 `identity_unknown` 時沒跟上。實測三種例外的對照：

| 丟出的例外 | walk_status | scan_state | ③收得下嗎 |
|---|---|---|---|
| `DiskVanished` | offline | offline | ✗ |
| `DiskIdentityChanged` | identity_changed | identity_changed | ✗ |
| `DiskIdentityUnknown` | **done** | **done（顯示「已完成」）** | **✓ 放行** |

**修法過程值得記**：我第一次改成用 `INCOMPLETE_STATES`，
結果 `smoke2` 立刻紅——因為那個集合含 `interrupted`，
於是探測按 Ctrl+C 又會把已完成的走訪打成 interrupted，
**正是 v0.6 修掉的那個 bug 重演**。

所以新增了 `DISK_FAULT_STATES = ("offline", "identity_changed", "identity_unknown")`：
「碟本身出問題」跟「這一段沒跑完」是兩件事，不可以混用。

---

## P1：v0.7.1 的 partial 修正留了一個尾巴

翻轉 `partial → pending` 在 `_safe_begin()` **之前**，而連線是 autocommit，
所以**立刻落地、不會被 rollback 收回**。於是任何「開跑但沒跑完」的探測
（測速的 limit、Ctrl+C、掃到一半拔碟）都會把 partial 留在 pending：

```
掃完       scan_state=done    pending=0   partial=60  trusted=(True,'')
測速之後   scan_state=probing pending=57  partial=3   trusted=(False,'掃描狀態是「探測中」…')
```

`partial` 不算在 `left` 裡、`pending` 算——所以這顆碟從 done 掉成 probing，
第③段從此拒收它。**那正是 v0.7.1 要消滅的後果，只是搬到了「有沒有跑完」後面。**

**修法**：
- 翻轉改成要明確要求（`retry_partial=True`）——「完整掃描」「只補探測」會開，測速不開
- 記下被翻的 `file_id`，**收尾時把這一輪沒真的處理到的還原成 partial**
- `changed` 不用記：它本來就算在 `left` 裡，翻前翻後 `left` 不變

`smoke9` 補了 C2／C3 兩段釘住：預設不動 partial、`limit=1` 翻 2 個只跑 1 個時狀態仍是 done。

---

## P1：`backup` 池被推成「可再取得」，跟自己上面的註解相反

`policy.py` 的註解寫著「**只把 media 池標成可再取得，其餘一律留 NULL**」，
下面卻有 `if pool == "backup": return REPLACEABLE`，理由是「鏡像來源在別處」。

那個推論太大膽：**來源還在不在，正是這整套系統要解決的問題，不能當前提。**
來源碟壞了、或搬完把來源刪了，備份碟上那一份就是唯一的一份——
標成可再取得會讓③排到危險碟、④複製完刪來源。

而且 `app.py` 對 media 池有一整段確認流程，對 backup **一個字都沒有**。

**修法**：backup 改成留未判定。

---

## P1：媒體池的確認可以被繞過（改池不會問）

那段警告只在**登記時**跑。`_edit_disk` 改池是直接 `update_disk(pool=...)`，
改成 media 完全不會被問——整道防線繞過去。

**修法**：抽成 `_confirm_media_pool()`，登記／手動新增／改池**三處都走**。
改池時另外處理既有編目：
- 改成 media：既有的列不會自動變成可再取得（走訪只填 NULL 的列），講清楚要重掃
- 從 media 改走：已標成可再取得的列不會自動收回，**問要不要改回未判定**（預設是）

---

## P1：`rebind()` 兩個身分欄位語意不一致

`volume_guid` 無條件寫（讀不到就寫空字串），`disk_serial` 只在讀得到時才寫。

實體碟序號要跑 PowerShell 才拿得到，而外接碟常常逾時。
逾時那次 rebind 會**留著舊碟的**實體序號，等下次讀到新碟真正的序號：

```
rebind 後  volume_guid='{新}'  disk_serial='OLD-PHYS-SERIAL'   ← 一個換了一個沒換
identity_conflict: 實體碟序號不符：登記的是 OLD-PHYS-SERIAL，現在這顆是 NEW-PHYS-SERIAL
match_online -> suspect=1   → 又變成「⚠身分不符」掃不了
```

**就是 v0.7.1 修掉的那個 bug，換一欄重演。**

**修法**：兩欄同一套語意（讀得到就寫、讀不到就清）。
兩個都讀不到時 `rebind()` 回 `False`，畫面要告訴使用者
「這顆碟之後只能靠卷序號認，擋不住克隆碟」。

---

## P1（v5 migration）：註解說降級，SQL 卻寫 `done`

```python
# 保守起見降級成 incomplete，讓使用者知道要重掃一次才算數。
conn.execute("UPDATE disk SET walk_status='done' WHERE scan_state='done'")
```

註解與程式相反，而且是往危險的方向：v0.4 以前那些**從未做過身分驗證**的編目
升級後直接被當成可信。已改成照註解走（`incomplete`）。

---

## P2：一批比較小的

| 問題 | 修法 |
|---|---|
| 三個純顯示畫面每次重繪都寫 8～12 筆 UPDATE（`touch_seen` + 身分回填），`synchronous=FULL` 之下各自 fsync | `match_online(write=False)` 純查詢版；身分回填回歸「刻意動作」才做 |
| 同樣三個畫面各開一次 PowerShell（逾時 25 秒），一趟操作 3～4 次 | `_online_maps()` 加 4 秒快取 |
| 列舉失敗時無聲把每顆碟畫成「不在線」 | 記下錯誤並顯示「讀不到，下面的在線欄位不可信」 |
| `_speed_test` 的查詢少了 `missing_since IS NULL`、也沒算 partial → 推估整顆碟的時間是錯的 | 改用 `disk_stats()` |
| 報表 HTML／CSV／編目狀態／掃描前的表格**全都沒有 partial 欄位**（算出來了沒人用） | 四處都補「metadata缺」 |
| 報表狀態顏色表漏 `identity_unknown`，最該紅的顯示成黃色 | 改成從 `INCOMPLETE_STATES` 推導 |
| `app.py` 自己再實作一次「`scan_state == 'done'` 才可信」 | 改用 `policy.disk_is_scan_trusted()`（policy.py 開頭就寫了不能有兩份實作） |

---

## 查過但確認乾淨的（免得再查一遍）

- **介面／回傳形狀不一致：0 個。** AST 掃過 `diskorg/` + `tests/` 每個呼叫端，
  比對參數個數、關鍵字名稱、tuple 解包長度，含 v0.7 從 4→5-tuple 的 `_parse_slt`
- **migration 欄位完整性：乾淨。** 實建 v1/v2/v3/v4/v5 舊庫升級，
  比對 13 個表的欄位集合與全新建立完全一致，索引也一致
- `disk_stats()` 新增 `partial` key 沒有造成任何 KeyError（8 個呼叫點全查）
- `policy` 的函式對 Row / dict / 缺欄位 / None 四種輸入都安全
- 清空的 GUID 不會造成跨碟誤認（`match_volume` 三段查詢都有 `<>''` 護欄）
- `seen_ids` 在 30 萬檔的碟上佔 17.1 MB（實測 tracemalloc），可忽略

死碼：`identity.Fingerprint.fallback` 與 `.extra`、`identity_conflict(how)` 參數、
`health._scan_read_errors_old()`——都留著沒動，不影響正確性，但下次清理可以順手。

---

## 回歸測試（九支，全 PASS）

新增／改動：
- `smoke3_health.py` +H/H2：**真的呼叫 `check_disk()`**、驗證 `event_days` 有傳下去
- `smoke9_probe_loop.py` +C2/C3：預設不動 partial、翻了沒跑完要還原
- `smoke8_policy.py`：backup 池改成留未判定

---

## 我自己的結論

這一輪 8 個 P0/P1 裡，**5 個是我自己在 v0.6 / v0.7 / v0.7.1 弄出來的**：
漏 import、白名單沒跟上、翻轉沒還原、backup 池推論、rebind 不對稱。

共同的形狀是同一個：**加了新東西之後，沒有回頭找「所有會碰到那個東西的地方」。**
而且修 bug 的過程本身就會製造 bug——這次用 `INCOMPLETE_STATES` 取代白名單，
當場把 v0.6 修過的問題放回去，靠 `smoke2` 才抓到。

所以真機那三項還是要做。程式測試只能證明「我想得到的情況是對的」。
