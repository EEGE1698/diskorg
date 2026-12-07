# DEBUG REPORT v0.8.1 — 檔數對帳與錯誤成因

《整合計畫》的第一批：**N2-a**（排除筆數計數器）、**N2-d**（連結不再靜默跳過）、
**N2-e**（`is_dir()` 的 OSError 要計數）、**N6-a 的錯誤分類**。
這一批的共同特徵是**只加計數與紀錄，不改任何判斷邏輯**。

schema 升到 **v7**。測試從 10 支變 11 支，新增 `smoke11_accounting.py`（67 項）。

---

## 1. 修了什麼

### 1-1　`is_dir()` 的 OSError 以前是靜默跳過（跟 v0.8 那個 P0 同一類）

```python
# 以前
try:
    is_dir = entry.is_dir(follow_symlinks=follow)
except OSError:
    continue          # ← 沒有 log_error、沒有 n_dir_errors += 1
```

跟 v0.8 剛修掉的 `stat()` 失敗**完全同類，只是在上面一層**：
連「這是檔案還是資料夾」都問不出來，所以這個項目既沒被編目，
又會在下一趟對帳被標成消失——而 `dir_errors` 是 0，**對帳照跑**。

把修正拆掉重跑，實測結果：

```
FAIL  ★ is_dir 失敗計入了 dir_errors          0
FAIL  ★ 狀態降成 incomplete（不是 done）      done
FAIL  ★ 完全不對帳                            True
FAIL  ★ 那個讀不到的檔案沒有被標成消失        5 vs 6   ← 檔案還在碟上
```

**最後一行是重點**：一個還在碟上的檔案被標成「已消失」，而碟的狀態是
`done`。原則 26 那句話一樣適用：這一趟沒有成功記錄完所有看到的東西，
就不能拿「沒看到」推論「不存在」。

修好之後：`dir_errors=1` → `incomplete` → 不對帳 → 誤標 0 筆 →
`policy.disk_is_scan_trusted()` 回 False。

### 1-2　四類「跳過」以前一個數字都沒留

走訪迴圈有四處 `continue`。實測一顆 50,000 檔的基準碟編目只有 45,908，
差的 4,092 是 `skip_extensions` 命中的 `.tmp`——但當時**沒有任何欄位說得出
那 4,092 是誰**。而真機驗證清單第三項寫「差 10% 以上就停」，
卻沒有數字能告訴你差在哪，只能猜。

`scan_run` 加了五欄（schema v7）：

| 欄位 | 內容 |
|---|---|
| `skipped_dirs` | 整棵沒走的資料夾數（`skip_dir_names` 命中） |
| `skipped_ext` | 副檔名命中 `skip_extensions` |
| `skipped_reparse` | 連結目錄（junction／symlink），未跟隨 |
| `skipped_other` | 非一般檔案（裝置節點、FIFO、socket） |
| `skip_accounted` | **這一趟有沒有在數** |

**`skip_accounted` 為什麼必須存在**：「跳過 0 筆」與「當時根本沒在數」
在前四欄裡都是 0。沒有這個旗標，報表就會對 v0.8.1 之前的舊場次
印出一個**錯的等式**。v7 migration 刻意把舊場次留成 0，報表看到就說
「這一趟沒有記錄跳過筆數，重掃一次才有對帳資料」。不要用 `-1` 之類的
魔術值代替這一欄。

**跳過絕對不可以併進 `dir_errors`**——那會擋掉對帳（原則 3／26），
把一個正常的掃描變成不完整。測試 B 段專門驗這件事。

### 1-3　連結目錄不再靜默跳過

```python
# 以前
if not follow and _is_reparse(entry):
    continue          # ← 完全沒有痕跡
```

`follow_links` 預設 `false`，所以每個 junction 底下的**整棵子樹就這樣不見，
而編目裡看不出發生過這件事**——正是真機驗證清單第一項最在意的失效方式。
現在記一筆 `skip-reparse` 並計數。

**修的過程發現一個跨平台不一致**：Windows 的 junction 有 `DIRECTORY` 屬性，
會在 `is_dir` 分支被抓到；Linux 的符號連結 `is_dir(follow_symlinks=False)`
回 `False`，會掉到**檔案分支**去，被算成 `skipped_other`。
同一件事在兩個平台走不同分支，計數卻必須落在同一欄，否則兩台機器的
數字不可比。所以檔案分支也加了 `_is_reparse` 判斷。
（這是測試先跑出 `skipped_reparse=0 / skipped_other=1` 才發現的。）

### 1-4　「讀不到」現在分得出成因

`dir_errors: 37` 這個數字不能告訴你要做什麼。新增 `scan_error.cause`：

| 成因 | 該做什麼 |
|---|---|
| **權限** | 用 `run_admin.bat` 提權 |
| **IO** | 換線、換孔、換外接盒——**而且這是碟要壞的警訊** |
| **路徑太長** | 長路徑處理的問題 |
| **碟沒就緒** | 重插 |
| **被鎖定** | 關掉正在用它的程式 |
| **不存在** | 檔案在走訪與探測之間被刪了 |

**`winerror` 必須先判，`errno` 當後備。** Windows 把 winerror 翻成 errno
會失真：`ERROR_NOT_READY (21)` 會被翻成 `ENOENT`，看起來像「檔案不存在」，
但它的意思是「碟沒就緒」——處理方式是重插，不是當成檔案消失。
測試 D 段有一條專門驗這個：

```
PASS  ERROR_NOT_READY（errno 說 ENOENT） → 碟沒就緒
PASS  ★ winerror 優先於 errno（21 不會被當成『不存在』）
```

---

## 2. 報表新增的兩區

**第 10 區「檔數對帳」**——真機驗證清單第三項的答案。每顆碟一列：
已編目、跳過（副檔名）、跳過（其他）、說得出來的合計，並附上正確的指令：

```
dir /s /b /a-d 2>nul | find /c /v ""
```

**誠實地分成「說得出的」與「未知的」兩部分。** 被整棵跳過的資料夾
（`$RECYCLE.BIN` 之類）與未跟隨的連結，**底下有幾個檔案我們不知道**
——因為刻意沒走進去。假裝對帳式完全平衡是在騙人，所以把那幾個資料夾的
**名字列出來**，讓使用者自己對它們各跑一次 `dir` 就好。

**第 11 區「讀不到的東西：成因分類」**——按 cause × stage 分組。

另外：`scan_errors()` 現在濾掉 `stage LIKE 'skip-%'`。
刻意跳過的不是錯誤，不該出現在錯誤清單裡。

---

## 3. 測試

新增 `tests/smoke11_accounting.py`，六段 67 項：
A 對帳式成立 ／ B 跳過不是錯誤（不污染 `dir_errors`、不擋對帳）／
C `is_dir()` 失敗要計數 ／ D 成因分類（含 winerror 優先）／
E 報表對帳式 ／ F **v6 → v7 migration**。

**F 段為什麼一定要有**：v0.5 有一次 `init_db()` 的順序寫錯，後果是
「所有現有資料庫都開不起來」。schema 一升版就必須驗 migration，
否則你手上那份掃了好幾顆碟的編目會打不開。F 段建一個真的 v6 資料庫，
確認升到 v7 之後五個新欄位都在、原有資料沒動、`replaceable` 仍然是 NULL
（不可再生的保守預設沒被動）、而且**舊場次的 `skip_accounted` 是 0**。

### 反向驗證（先確認測試抓得到，才算修好）

照 v0.8 開始的做法，把三項修正各自拆掉重跑：

| 拆掉什麼 | 結果 |
|---|---|
| `is_dir()` 的計數 | FAIL 6 項，離開碼 1（含「還在碟上的檔案被標成消失」） |
| `skip_extensions` 的計數 | FAIL 4 項，離開碼 1 |
| 連結的紀錄與計數 | FAIL 3 項，離開碼 1 |

三個都會失敗，所以「全部通過」這句話這次是有內容的。

```
✓ smoke.py ／ smoke2 ／ smoke3_health ／ smoke4_rescan ／ smoke5_unplug
✓ smoke6_schema ／ smoke7_identity ／ smoke8_policy ／ smoke9_probe_loop
✓ smoke10_disaster ／ smoke11_accounting
全部 11 支通過，共 18 秒。
```

壓縮包一樣是**解開之後重跑一次全部 11 支**才交付的。

---

## 4. 你會看到的變化

| 變化 | 說明 |
|---|---|
| **某些碟可能從「已完成」變「不完整」** | `is_dir()` 失敗以前不算數，現在算。**方向是正確的**（本來就不該說完成），重掃一次看成因分類就知道要換線還是提權 |
| 報表多了第 10、11 區 | 檔數對帳、成因分類 |
| 錯誤清單多了「成因」欄，而且不再混入刻意跳過的項目 | |
| 舊場次會顯示「這一趟沒有記錄跳過筆數」 | v0.8.1 之前掃的，重掃一次才有對帳資料 |

---

## 5. 這一批**沒有**碰的東西

`hash_algo` 配方（原則 13）、身分驗證順序與巡檢不呼叫 `list_volumes()`
（原則 1、15）、`synchronous=FULL`、`bad_rows`／`dir_errors` 擋對帳
（原則 26）、`replaceable IS NULL` 當成不可再生（原則 21）、
`probe_state` 的六種語意（原則 24）。一條都沒動。

下一批是 **v0.9.0 的 N1-a**（只雜湊大小撞號的檔案），那一批會動
`probe_state` 語意，所以要單獨一版。**但在做之前，先把 8 顆碟只走訪一遍
（每顆約 11 秒）量出撞號率**——撞號率 80% 的話這一項就不值得做。
