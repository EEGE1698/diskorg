# diskorg v0.2 DEBUG Report

## Result

已完成程式碼檢查、修正與回歸測試。

### 修正的實際問題

1. **完整重掃會留下幽靈檔案**
   - 原因：`walk_disk()` 只新增／更新看到的檔案，從未刪除已經不存在的 DB row。
   - 影響：刪除、搬家、重新命名後，報表仍會顯示不存在的舊檔案。
   - 修正：schema v3 為 `folder` 加入 `seen_at`；完整 walk 成功後 reconciliation，刪除本次未看到的 file/folder。
   - 中斷或 walk 失敗時不做 reconciliation，因此不會因半掃描誤刪資料。

2. **空碟／沒有 pending 檔案時可能卡在 `probing`**
   - 修正：walk 完成後若沒有 pending，直接標記 `done`；`probe_disk()` 沒有 pending 時也同步更新狀態。

3. **schema migration 版本不一致**
   - 修正：SCHEMA_VERSION 由 2 升至 3，v1/v2 DB 自動補 `folder.seen_at`。

4. **開發 fixture 對 ExifTool／7-Zip 有硬依賴**
   - 原本缺工具時 fixture 直接失敗，連 smoke test 都無法啟動。
   - 修正：optional tool 缺失時跳過對應測試素材，但仍建立其他 fixture。

5. **smoke.py 原本可能「0 個檔案也算通過」**
   - 修正：加入 fixture 檔案數與 probe 結果 assertions。

6. **smoke2.py 依賴先前手動執行 smoke.py**
   - 修正：smoke2 可獨立建立 fixture。

7. **新增重掃一致性測試**
   - `tests/smoke4_rescan.py`
   - 覆蓋刪除、重新命名、新增、空資料夾、資料夾刪除。

## Regression tests

| Test | Result |
|---|---|
| `tests/smoke.py` | PASS |
| `tests/smoke2.py` | PASS |
| `tests/smoke3_health.py` | PASS |
| `tests/smoke4_rescan.py` | PASS |
| Python AST/compileall | PASS |

## Environment limitation

目前執行環境沒有 ExifTool、7-Zip、smartmontools，因此無法在這裡做真實 Windows SMART / ExifTool / 7-Zip 整合測試。
ffmpeg、ffprobe、Pillow 可正常工作。

`Spreadsheet runtime warmup ...` 訊息是執行環境自己的 Python 啟動元件錯誤，不是 diskorg 的 traceback；diskorg 測試本身仍可完成。

## Important

這次修正的是「編目一致性」與「測試可靠性」，沒有改變資料內容本身，也沒有加入任何網路上傳功能。
