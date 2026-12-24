"""SQLite 資料庫層。

單一檔案 data/catalog.db，就是整套系統的真相來源。
用 WAL 模式，掃描中斷／斷電不會壞。
schema 版本用 PRAGMA user_version 管，以後加欄位走 MIGRATIONS。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable

from .config import DB_PATH, ensure_dirs

SCHEMA_VERSION = 11

SCHEMA_SQL = """
-- 硬碟登記 -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS disk (
    disk_id             INTEGER PRIMARY KEY,
    nickname            TEXT NOT NULL UNIQUE,   -- 使用者取的名字，貼標籤用
    volume_serial       TEXT,                   -- 卷序號，識別靠這個不靠碟機代號
    volume_label        TEXT,
    filesystem          TEXT,                   -- NTFS / exFAT / FAT32 / 未知
    capacity_bytes      INTEGER,
    free_bytes          INTEGER,
    drive_type          TEXT,                   -- fixed / removable / network
    pool                TEXT DEFAULT 'unassigned',  -- main(NTFS主池)/media(exFAT媒體池)/backup/unassigned
    is_portable         INTEGER DEFAULT 0,      -- 隨身碟：磨損敏感，排程要湊少數場次
    media_type          TEXT DEFAULT 'unknown', -- SMR / CMR / SSD / unknown
    form_factor         TEXT,                   -- 2.5吋 / 3.5吋 / 內建 ...
    volume_guid         TEXT,                   -- \\?\\Volume{...}\\ ，比卷序號可靠
    disk_serial         TEXT,                   -- Get-Disk 給的序號。USB 轉接器回報的是自己的，只記錄、不拿來認碟
    table_id            TEXT,                   -- 分割表識別碼（v10），見 identity_v2
    disk_bytes          INTEGER,                -- 整顆硬碟的精確容量，跟 table_id 一起看
    partition_offset    INTEGER,                -- 磁碟區在硬碟上的起點：同一顆硬碟的兩個分割區靠它分開
    scanned_used_bytes  INTEGER,                -- 上次走完整顆時的已用空間（free_bytes 每次接上都會更新，不能拿來比）
    walk_status         TEXT DEFAULT 'never',   -- 最後一次走訪的結果，見 scanner.STATES
    smart_serial        TEXT,                   -- smartctl 讀到的碟序號，健康檢查靠它認碟
    smart_type          TEXT,                   -- 有效的 smartctl -d 型別（USB 橋接用）
    health_verdict      TEXT,                   -- good / watch / danger / unknown
    health_checked_at   TEXT,
    health_stale        INTEGER DEFAULT 0,      -- 1 = 判定用過舊的錯誤歸屬，等分割表識別碼讀到後重算
    notes               TEXT,
    registered_at       TEXT,
    last_seen_at        TEXT,
    last_mount          TEXT,                   -- 上次看到時的碟機代號
    scan_state          TEXT DEFAULT 'never',
    -- never / walking / probing / done
    -- incomplete       有目錄讀不到，或有檔案探測失敗 → 內容不確定
    -- interrupted      使用者中斷，或程式被強制結束
    -- offline          掃描途中碟不見了
    -- identity_changed 掃描途中掛載點被另一顆碟接管（最嚴重）
    -- 只有「完整走訪 + 零 I/O 失敗」才會是 done。
    scan_completed_at   TEXT,
    active              INTEGER DEFAULT 1
);

-- 掃描場次 -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS scan_run (
    run_id       INTEGER PRIMARY KEY,
    disk_id      INTEGER NOT NULL REFERENCES disk(disk_id),
    mount_point  TEXT,
    phase        TEXT,          -- walk / probe
    started_at   TEXT,
    finished_at  TEXT,
    status       TEXT,          -- running / paused / done / aborted
    files_seen   INTEGER DEFAULT 0,
    bytes_seen   INTEGER DEFAULT 0,
    dir_errors   INTEGER DEFAULT 0,   -- 有幾個目錄打不開。>0 就不做對帳。
    reconciled   INTEGER DEFAULT 0,   -- 這趟走訪有沒有做對帳
    gone_files   INTEGER DEFAULT 0,   -- 對帳標記了幾個消失的檔案
    identity_ok  INTEGER DEFAULT 1,   -- 全程身分驗證有沒有通過
    end_reason   TEXT,                -- 非正常結束的原因（給人看的）
    note         TEXT,

    -- 這一趟「跳過了幾筆」。走訪迴圈有四處 continue，以前完全沒有留數字，
    -- 於是真機用 dir /s 對帳時差額出來沒有任何欄位說得出差在哪。
    skipped_dirs    INTEGER DEFAULT 0,  -- 整棵沒走的資料夾數（skip_dir_names 命中）
    skipped_ext     INTEGER DEFAULT 0,  -- 副檔名命中 skip_extensions
    skipped_reparse INTEGER DEFAULT 0,  -- 連結目錄（junction/symlink），未跟隨
    skipped_other   INTEGER DEFAULT 0,  -- 非一般檔案（非 Windows 的裝置節點等）
    -- ★ 「跳過 0 筆」與「當時根本沒在數」在上面四欄裡都是 0，
    --   所以要另外一個旗標分開。v7 之前的場次是 0，對帳式對它們不成立。
    skip_accounted  INTEGER DEFAULT 0
);

-- 資料夾（算大小、學第二層結構用） ------------------------------------
CREATE TABLE IF NOT EXISTS folder (
    folder_id    INTEGER PRIMARY KEY,
    disk_id      INTEGER NOT NULL REFERENCES disk(disk_id),
    rel_path     TEXT NOT NULL,     -- 相對碟根，用 / 當分隔，根目錄是 ''
    path_key     TEXT,              -- 同 file.path_key
    parent_path  TEXT,
    name         TEXT,
    depth        INTEGER,
    file_count   INTEGER DEFAULT 0, -- 直屬檔案數
    total_bytes  INTEGER DEFAULT 0, -- 直屬檔案大小
    tree_files   INTEGER DEFAULT 0, -- 含子樹
    tree_bytes   INTEGER DEFAULT 0,
    seen_at      TEXT,
    seen_run     INTEGER,
    missing_since TEXT,
    UNIQUE(disk_id, rel_path)
);
CREATE INDEX IF NOT EXISTS ix_folder_disk   ON folder(disk_id);
CREATE INDEX IF NOT EXISTS ix_folder_parent ON folder(disk_id, parent_path);
CREATE UNIQUE INDEX IF NOT EXISTS ux_folder_pathkey ON folder(disk_id, path_key);

-- 檔案主表 -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS file (
    file_id      INTEGER PRIMARY KEY,
    disk_id      INTEGER NOT NULL REFERENCES disk(disk_id),
    rel_path     TEXT NOT NULL,
    path_key     TEXT,              -- pathkey.key(rel_path)。唯一性認這個，不認 rel_path。
                                    -- NTFS/exFAT 不分大小寫，但 SQLite 的 UNIQUE 是
                                    -- binary collation：把 Foo.JPG 改名成 foo.jpg
                                    -- 會產生兩列，同一個實體檔案被算成兩份，
                                    -- 第③段的容量規劃就會算錯。
    parent_path  TEXT,
    name         TEXT,
    ext          TEXT,              -- 小寫，含點
    size_bytes   INTEGER,
    mtime        REAL,
    ctime        REAL,
    inode        INTEGER,           -- st_ino（Windows 上是 file index）
    nlink        INTEGER,           -- >1 代表硬連結：同一份實體資料有多個路徑，
                                    -- 容量只能算一次，也不該當成「重複檔案」
    kind         TEXT,              -- video/image/audio/document/archive/software/project/other
    quick_hash   TEXT,              -- 大小 + 頭中尾
    hash_kind    TEXT,              -- 'full'    = 整個檔案都讀過，可以當定論
                                    -- 'sampled' = 只讀了頭/中/尾，**只能當候選**
                                    -- 沒有這個欄位的話，第②段很容易把抽樣雜湊
                                    -- 當成「確定重複」而刪錯檔案
    -- 雜湊「配方」：演算法 + 抽樣參數，例如 blake2b/c1/f8（見 hashing.recipe）。
    -- 只記演算法名字不夠：頭中尾各取多少（quick_chunk_mb）、多小算小檔
    -- （full_hash_below_mb）都是設定檔改得動的，改完雜湊就全變了。
    -- 第②段去重一定要 GROUP BY quick_hash, hash_algo，配方不同的不能湊一組。
    hash_algo    TEXT,
    full_hash    TEXT,              -- 只有去重候選才算
    crc32        TEXT,              -- 讀過全檔時順手算，用來跟壓縮檔目錄表對照
    thumb_path   TEXT,
    probe_state  TEXT DEFAULT 'pending',  -- pending/partial/changed/done/failed/skipped
    probe_error  TEXT,
    seen_at      TEXT,           -- 最後一次走訪看到它的時間（給人看的）
    seen_run     INTEGER,        -- 最後一次看到它的 scan_run.run_id
                                 -- 對帳一定要用這個，不能用 seen_at：
                                 -- 時間戳只到秒，同一秒內跑兩趟走訪會拿到相同值，
                                 -- 對帳就完全比不出差異（實測會靜靜地什麼都不標記）
    missing_since TEXT,          -- 對帳後發現碟上已經沒有這個檔了。不刪列，只標記。

    -- 「弄丟就再也拿不到」嗎？規格對「重要」的定義就是這一句。
    -- 1=可再取得  0=不可再生  NULL=還沒判定
    --
    -- ★ NULL 不是中間值，是「當成不可再生」。見 policy.is_irreplaceable()：
    --   誤判成可再生 → 唯一的一份被放到快壞的碟上，或④複製完刪掉來源
    --                  → 資料永久消失
    --   誤判成不可再生 → 只是多用了一些好碟的空間 → 重新規劃就好
    --   兩邊代價不對稱，所以沒有明確判定之前一律往不可再生靠。
    --
    -- 使用者對「健康判定要怎麼影響分配」選的是 (b)：
    --   危險的碟不是不能用，只是不放不可再生的資料。
    -- 所以這一欄是第③段分配與第④段「複製完可不可以刪來源」共用的依據。
    replaceable     INTEGER,
    replaceable_why TEXT,        -- 為什麼這樣判（要能對使用者解釋）
    replaceable_at  TEXT,        -- 判定時間，重新分類時分得出新舊

    -- 分類訊號的兩個「熱」欄位（v8）。長尾訊號在 file_signal，見那張表。
    --
    -- ★ 這幾欄一定要同時出現在這裡**和** _V8_COLUMNS：
    --   這裡負責「新資料庫」，_V8_COLUMNS 負責「舊資料庫升級」。
    --   只加一邊的話，下面 ix_file_capture 這個索引會建在一個不存在的
    --   欄位上 —— 新資料庫靠 migration 補救才沒爆，但 SCHEMA_SQL 本身
    --   已經自相矛盾了（smoke6 直接 executescript 就會 no such column）。
    capture_time    REAL,        -- 真正的拍攝／建立時間（epoch）
    capture_src     TEXT,        -- exif / video / doc / filename / mtime
                                 -- ★ mtime 複製一次就沒了，分群不可採用
    device_key      TEXT,        -- serial:<機身序號> 或 model:<廠牌>|<機型>
    device_conf     INTEGER,     -- 1=確定（序號） 2=可能（機型）
    UNIQUE(disk_id, rel_path)
);
CREATE INDEX IF NOT EXISTS ix_file_disk   ON file(disk_id);
CREATE INDEX IF NOT EXISTS ix_file_size   ON file(size_bytes);
CREATE INDEX IF NOT EXISTS ix_file_quick  ON file(quick_hash);
CREATE INDEX IF NOT EXISTS ix_file_full   ON file(full_hash);
CREATE INDEX IF NOT EXISTS ix_file_ext    ON file(ext);
CREATE INDEX IF NOT EXISTS ix_file_crc    ON file(crc32);
CREATE INDEX IF NOT EXISTS ix_file_name   ON file(name);
CREATE INDEX IF NOT EXISTS ix_file_probe  ON file(disk_id, probe_state);
-- 探測是每 500 筆重跑一次這個查詢，沒有索引會退化成全表排序（30 萬列實測 73ms/批）
CREATE INDEX IF NOT EXISTS ix_file_probe2 ON file(disk_id, probe_state, parent_path, name);
CREATE INDEX IF NOT EXISTS ix_file_missing ON file(disk_id, missing_since);
-- rollup_folders 對每個資料夾都跑一次「這個 parent_path 底下有幾個檔案」。
-- 沒有這個索引就退化成「每個資料夾掃一次整顆碟的檔案」：
-- 實測 6 萬檔 / 3 千夾要 17.5 秒，加了索引之後 0.005 秒（快 3800 倍）。
-- 真實的 30 萬檔 / 1.5 萬夾外推是每次走訪多花 7 分鐘，而且是平方成長。
CREATE INDEX IF NOT EXISTS ix_file_parent ON file(disk_id, parent_path, missing_since);

-- 第③段每顆碟都要問一次「這上面不可再生的有幾筆、多大」，
-- 而風險盤點在每次開報表時也會問。沒有索引就是每碟全表掃一次。
CREATE INDEX IF NOT EXISTS ix_file_replaceable
    ON file(disk_id, replaceable, missing_since);
CREATE INDEX IF NOT EXISTS ix_file_inode  ON file(disk_id, inode);
-- 唯一性認 path_key（大小寫無關），不認 rel_path
CREATE UNIQUE INDEX IF NOT EXISTS ux_file_pathkey ON file(disk_id, path_key);
CREATE INDEX IF NOT EXISTS ix_file_kind   ON file(kind);
-- 「同一批時間」是對 capture_time 做範圍掃描，而且幾乎一定會先限定碟或裝置。
CREATE INDEX IF NOT EXISTS ix_file_capture ON file(capture_time);
-- 「同一個裝置拍了哪些」：GROUP BY device_key，順便帶 capture_time 讓
-- 「這台裝置的照片按時間排」不用回表。
CREATE INDEX IF NOT EXISTS ix_file_device  ON file(device_key, capture_time);

-- 分類訊號 -----------------------------------------------------------
--
-- 使用者的要求：「同一個裝置、同一批時間、同樣的截圖資料夾……
-- 盡可能找尋適合分類的資訊」。
--
-- 這張表存**長尾**訊號（形態／軟體／作者／地點／檔名家族／專輯）；
-- 會做範圍查詢與大量 GROUP BY 的 capture_time / device_key 直接放在 file 上。
--
-- ★ 這裡面的東西是「觀察」不是「判定」。`form=screenshot` 不代表可以刪
--   —— 截圖常常是收據、對話紀錄、保單。任何一列都**不可以**拿來寫
--   file.replaceable（原則 21／22）。分類是第②段的事，而且要使用者確認。
CREATE TABLE IF NOT EXISTS file_signal (
    file_id    INTEGER NOT NULL REFERENCES file(file_id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,   -- device/form/app/person/place/series/album
    value      TEXT NOT NULL,
    confidence INTEGER,         -- 1=確定 2=可能 3=推測（檔名推的一律 3）
    source     TEXT,            -- exif/video/doc/filename/mtime
    PRIMARY KEY (file_id, kind, value)
) WITHOUT ROWID;
-- 分群查詢都是「某一種訊號的某個值有哪些檔案」，所以索引要 (kind, value)。
CREATE INDEX IF NOT EXISTS ix_sig_kv ON file_signal(kind, value);

-- 爭議區 -------------------------------------------------------------
--
-- 使用者：「算了，創建一個爭議區，後面再來處理」、
--         「這些爭議區一律備份，有疑慮都丟進來」。
--
-- 放的是「需要人決定、但現在不想決定」以及「有疑慮」的東西：
--
--   要你決定的
--     same_content    內容相同（不論檔名同不同）
--     archive_copy    壓縮檔裡一份、外面解開一份（規格 §7：由使用者選留哪種）
--   有疑慮的（多半沒有要決定什麼，是要你知道）
--     unreadable      讀不出來（探測失敗，碟可能在壞）
--     unstable        探測時一直在變（下載中、被程式寫入）
--     cloud_only      雲端佔位檔，內容不在這顆碟上
--     vanished        編目有、碟上沒有了，而且別處也找不到同樣的內容
--     replaced        同一個路徑上的照片／影片／錄音被換成另一個，舊的別處找不到
--     unseen_dir      讀不到的資料夾或檔案（底下有什麼不知道）
--     skipped_dir     被「系統資料夾」規則跳過、但看起來可能是你的資料夾
--     name_clash      同一個資料夾裡兩個名字只差大小寫，只編得到其中一個
--     archive_unread  壓縮檔的目錄表讀不到或只讀到一部分（裡面有什麼不知道）
--   不用決定的
--     same_name       檔名相同但內容不同 → 兩份都留，第④段搬到同一處時改名
--
-- ★★ 這兩張表**只記錄，不執行**。整個爭議區沒有任何一條路徑會刪檔案、
--    搬檔案，也不會寫 file 表（包括 replaceable）。
--    在這裡做的「決定」只是給之後看的註記；**保護不會因為做了決定就解除**
--    （policy.deletion_blocker / must_backup 只看「在不在爭議區」）。
--
-- ★ 為什麼成員要另外一張表：同一份內容的**每一個名字與路徑都是資料**。
--   `IMG_0001.jpg` 和 `婚禮_新娘入場.jpg` 位元相同，代表你曾經替它取過名字；
--   `照片/2019/家庭旅遊/` 是你做過的分類。去重時只留一份內容，
--   這些名字與位置仍然留在這裡（規格 §4：目錄是唯一的記錄）。
CREATE TABLE IF NOT EXISTS dispute (
    dispute_id        INTEGER PRIMARY KEY,
    kind              TEXT NOT NULL,     -- 見上面的清單
    group_key         TEXT NOT NULL,     -- 重建時靠這個認出「還是同一組」
    disk_id           INTEGER,           -- 只跟一顆碟有關的（有疑慮的多半是）
    subject           TEXT,              -- 給人看的：資料夾路徑、檔名、壓縮檔名
    confirmed         INTEGER,           -- 內容相同：1=全檔比對過 0=只比對了頭中尾
    flags             TEXT,              -- cross_disk,same_disk,hardlink,hardlink_unknown,…
    n_members         INTEGER,
    n_disks           INTEGER,
    bytes_each        INTEGER,
    waste_bytes       INTEGER,           -- 如果只留一份，理論上可省多少（硬連結不算）
    suggest_action    TEXT,              -- keep_all / keep_one / user_choice / rename / look
    suggest_why       TEXT,
    suggested_file_id INTEGER,           -- 「如果只留一份，最適合的是這份」（只是建議）
    best_why          TEXT,
    members_sig       TEXT,              -- 成員集合的指紋。變了 = 上次的決定要重看
    status            TEXT DEFAULT 'open',
                      -- open 待處理 / later 稍後 / keep_all 全部保留 /
                      -- keep_one 只留一份（仍然全部備份） / noted 看過了 /
                      -- auto 不需要決定 / gone 已不成立
    decided_file_id   INTEGER,
    decided_at        TEXT,
    prev_status       TEXT,              -- 成員變了被退回 open 時，記下原本的決定
    note              TEXT,
    first_seen        TEXT,
    last_built        TEXT,
    UNIQUE(kind, group_key)
);
CREATE INDEX IF NOT EXISTS ix_dispute_status ON dispute(kind, status);
CREATE INDEX IF NOT EXISTS ix_dispute_disk ON dispute(disk_id, status);

CREATE TABLE IF NOT EXISTS dispute_member (
    dispute_id INTEGER NOT NULL REFERENCES dispute(dispute_id) ON DELETE CASCADE,
    file_id    INTEGER NOT NULL REFERENCES file(file_id) ON DELETE CASCADE,
    role       TEXT,     -- archive_copy：loose（外面那份）/ archive（壓縮檔）
    detail     TEXT,     -- archive_copy：壓縮檔裡的路徑；replaced：舊版本的說明
    PRIMARY KEY (dispute_id, file_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_dmember_file ON dispute_member(file_id);

-- 同一個路徑上的「上一個版本」 --------------------------------------
--
-- 以前走訪發現大小／時間變了，就直接在同一列上改寫：舊的雜湊、EXIF、
-- 縮圖、拍攝時間全部被新的蓋掉。對「內容被編輯」這沒問題，但對
-- 「IMG_0001.JPG 被另一張同名的照片蓋掉」（相機編號重來、匯入時選了取代）
-- 就是**舊照片曾經存在的唯一紀錄消失了**，而且它也不會出現在「已消失」裡，
-- 因為那個路徑一直都在。規格 §4：不備份的碟，目錄是唯一的記錄。
--
-- 所以內容一變，舊版本的身分（雜湊、大小、時間、拍攝時間、裝置）
-- 先搬到這張表，再清掉 file 上已經不對的欄位。由觸發器做（見 TRIGGERS_SQL），
-- 走訪與探測兩條路自動共用同一份實作。
CREATE TABLE IF NOT EXISTS file_version (
    version_id    INTEGER PRIMARY KEY,
    file_id       INTEGER NOT NULL REFERENCES file(file_id) ON DELETE CASCADE,
    disk_id       INTEGER,
    rel_path      TEXT,
    kind          TEXT,
    size_bytes    INTEGER,
    mtime         REAL,
    quick_hash    TEXT,
    full_hash     TEXT,
    crc32         TEXT,
    hash_kind     TEXT,
    hash_algo     TEXT,
    probe_state   TEXT,
    capture_time  REAL,
    capture_src   TEXT,
    device_key    TEXT,
    -- ★ 舊內容的 metadata 是**搬過來**，不是刪掉。
    --   「大小／時間變了」不一定是內容換了：FAT32 存的是當地時間，
    --   日光節約時間一切換，整顆碟的修改時間全部差一小時；有些備份工具
    --   也會重設修改時間。那種情況下 EXIF、目錄表都還是對的——
    --   如果直接刪掉，碟之後沒再插回來（或壞了），就再也找不回來。
    thumb_path    TEXT,          -- 舊內容的縮圖（探測重跑時會改名留著）
    -- 整列搬過來（JSON，每個欄位都在；不只 raw_json——fps、鏡頭、
    -- 是否加密這些只存在結構化欄位裡，raw_json 可能被截短或沒有）
    image_json    TEXT,          -- image_meta 整列
    media_json    TEXT,          -- media_meta 整列
    doc_json      TEXT,          -- doc_meta 整列
    arch_json     TEXT,          -- archive_meta 整列；完整目錄表在 file_version_entry
    replaced_at   TEXT,
    replaced_run  INTEGER
);
CREATE INDEX IF NOT EXISTS ix_fver_file ON file_version(file_id);
CREATE INDEX IF NOT EXISTS ix_fver_hash ON file_version(quick_hash, hash_algo);

-- 舊版本壓縮檔的目錄表（跟 archive_entry 同一個形狀）
CREATE TABLE IF NOT EXISTS file_version_entry (
    version_id   INTEGER NOT NULL REFERENCES file_version(version_id) ON DELETE CASCADE,
    entry_path   TEXT,
    entry_name   TEXT,
    entry_ext    TEXT,
    entry_size   INTEGER,
    entry_crc    TEXT,
    entry_mtime  TEXT,
    is_dir       INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_fvent_ver ON file_version_entry(version_id);

-- 影音 metadata（ffprobe） -------------------------------------------
CREATE TABLE IF NOT EXISTS media_meta (
    file_id         INTEGER PRIMARY KEY REFERENCES file(file_id) ON DELETE CASCADE,
    duration_sec    REAL,
    width           INTEGER,
    height          INTEGER,
    fps             REAL,
    bitrate         INTEGER,
    vcodec          TEXT,
    acodec          TEXT,
    audio_tracks    INTEGER,
    subtitle_tracks INTEGER,
    sub_langs       TEXT,
    audio_langs     TEXT,
    container       TEXT,
    tag_title       TEXT,
    raw_json        TEXT
);

-- 影像 EXIF ----------------------------------------------------------
CREATE TABLE IF NOT EXISTS image_meta (
    file_id           INTEGER PRIMARY KEY REFERENCES file(file_id) ON DELETE CASCADE,
    camera_make       TEXT,
    camera_model      TEXT,
    lens              TEXT,
    datetime_original TEXT,
    gps_lat           REAL,
    gps_lon           REAL,
    width             INTEGER,
    height            INTEGER,
    software          TEXT,
    artist            TEXT,
    has_exif          INTEGER DEFAULT 0,   -- 有相機資訊 = 自己拍的強訊號
    raw_json          TEXT
);

-- Office / PDF 內嵌欄位 ----------------------------------------------
CREATE TABLE IF NOT EXISTS doc_meta (
    file_id          INTEGER PRIMARY KEY REFERENCES file(file_id) ON DELETE CASCADE,
    creator          TEXT,
    last_modified_by TEXT,
    title            TEXT,
    company          TEXT,
    created          TEXT,
    modified         TEXT,
    app              TEXT,
    pages            INTEGER,
    raw_json         TEXT
);

-- 壓縮檔目錄表（不解壓） ---------------------------------------------
CREATE TABLE IF NOT EXISTS archive_meta (
    file_id            INTEGER PRIMARY KEY REFERENCES file(file_id) ON DELETE CASCADE,
    format             TEXT,
    entry_count        INTEGER,
    total_uncompressed INTEGER,
    is_encrypted       INTEGER DEFAULT 0,
    truncated          INTEGER DEFAULT 0,
    list_ok            INTEGER DEFAULT 0,
    error              TEXT
);
CREATE TABLE IF NOT EXISTS archive_entry (
    entry_id     INTEGER PRIMARY KEY,
    file_id      INTEGER NOT NULL REFERENCES file(file_id) ON DELETE CASCADE,
    entry_path   TEXT,
    entry_name   TEXT,
    entry_ext    TEXT,
    entry_size   INTEGER,
    entry_crc    TEXT,
    entry_mtime  TEXT,
    is_dir       INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_arch_file ON archive_entry(file_id);
CREATE INDEX IF NOT EXISTS ix_arch_crc  ON archive_entry(entry_crc);
CREATE INDEX IF NOT EXISTS ix_arch_size ON archive_entry(entry_size);
CREATE INDEX IF NOT EXISTS ix_arch_name ON archive_entry(entry_name);

-- 掃描錯誤 -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS scan_error (
    id       INTEGER PRIMARY KEY,
    disk_id  INTEGER,
    run_id   INTEGER,
    path     TEXT,
    stage    TEXT,
    message  TEXT,
    at       TEXT,
    cause    TEXT       -- 成因分類，見 classify_oserror()。
                        -- 「37 個目錄讀不到」要換線還是要提權，只有這一欄答得出來。
);
CREATE INDEX IF NOT EXISTS ix_err_disk ON scan_error(disk_id);

-- 硬碟健康快照 -------------------------------------------------------
-- 每檢查一次存一列。重點不在單次數值，而在「跟上次比有沒有變壞」。
CREATE TABLE IF NOT EXISTS disk_health (
    health_id          INTEGER PRIMARY KEY,
    disk_id            INTEGER NOT NULL REFERENCES disk(disk_id),
    checked_at         TEXT,
    source             TEXT,     -- smartctl / powershell / none
    device             TEXT,     -- smartctl 用的裝置名，例如 /dev/sdb
    device_type        TEXT,     -- sat / usbjmicron / nvme ...
    model              TEXT,
    serial             TEXT,
    firmware           TEXT,
    rotation_rpm       INTEGER,  -- 0 = SSD
    smart_supported    INTEGER,
    smart_ok           INTEGER,  -- 整體健康自評：1 通過 / 0 失敗 / NULL 讀不到

    power_on_hours     INTEGER,
    power_cycles       INTEGER,  -- 規格 §9：磨損來自通電次數
    load_cycles        INTEGER,  -- 磁頭起降
    start_stops        INTEGER,
    temperature_c      INTEGER,

    reallocated        INTEGER,  -- 05 已重新配置磁區（壞軌被換掉的數量）
    pending            INTEGER,  -- 197 待處理磁區（現在讀不出來，最危險）
    uncorrectable      INTEGER,  -- 198 無法修正
    crc_errors         INTEGER,  -- 199 UDMA CRC：線材／外接盒問題
    reported_uncorrect INTEGER,  -- 187
    command_timeout    INTEGER,  -- 188
    spin_retry         INTEGER,  -- 10
    realloc_events     INTEGER,  -- 196

    ssd_life_pct       INTEGER,  -- SSD/NVMe 剩餘壽命 %
    media_errors       INTEGER,  -- NVMe
    unsafe_shutdowns   INTEGER,  -- NVMe

    win_event_errors   INTEGER,  -- Windows 事件記錄裡的磁碟錯誤數
    scan_read_errors   INTEGER,  -- 我們自己掃描時讀不出來的檔案數

    verdict            TEXT,     -- good / watch / danger / unknown
    reasons            TEXT,     -- JSON 陣列，人看的理由
    raw_json           TEXT,
    superseded_at      TEXT      -- 有值 = 這筆已被重新計算的結果取代（保留，但不再採用）
);
CREATE INDEX IF NOT EXISTS ix_health_disk ON disk_health(disk_id, checked_at);
CREATE INDEX IF NOT EXISTS ix_run_status  ON scan_run(status);
CREATE INDEX IF NOT EXISTS ix_run_disk    ON scan_run(disk_id, run_id);

-- Windows 事件記錄裡的磁碟錯誤（去重後保留，供趨勢判讀） ----------------
CREATE TABLE IF NOT EXISTS disk_event (
    event_pk     INTEGER PRIMARY KEY,
    disk_id      INTEGER,          -- 對不上實體碟時為 NULL
    disk_number  INTEGER,          -- Windows 的 Harddisk 編號
    time_created TEXT,
    event_id     INTEGER,
    provider     TEXT,
    level        TEXT,
    message      TEXT,
    UNIQUE(time_created, event_id, provider, disk_number)
);
CREATE INDEX IF NOT EXISTS ix_devent_disk ON disk_event(disk_id, time_created);

-- 每次認碟讀到的身分資料，一次一列（v10） ------------------------------
-- 讀不到的欄位一律留空，不拿上一次的值填：填了就分不出「這次讀到」和「以前讀過」。
CREATE TABLE IF NOT EXISTS disk_identity_observation (
    observation_id   INTEGER PRIMARY KEY,
    disk_id          INTEGER,    -- 新的或無法確定時為 NULL
    status           TEXT,       -- known / new / uncertain
    observed_at      TEXT NOT NULL,
    partition_style  TEXT,       -- MBR / GPT / RAW
    table_id         TEXT,       -- 分割表識別碼："GPT:<guid>" 或 "MBR:<簽章>"
    disk_bytes       INTEGER,    -- 整顆硬碟的精確容量
    partition_layout TEXT,       -- 這個磁碟區在硬碟上的位置與大小（JSON）
    volume_guid      TEXT,
    volume_serial    TEXT,
    volume_bytes     INTEGER,
    filesystem       TEXT,
    label            TEXT,
    cluster_bytes    INTEGER,
    drive_serial     TEXT,       -- smartctl 讀到的硬碟本身序號
    adapter_serial   TEXT,       -- 轉接器回報的；換哪顆硬碟都一樣，只記錄不判定
    adapter_model    TEXT,
    adapter_bus      TEXT,
    physical_disk    TEXT        -- 當時是 Windows 的第幾號實體硬碟
);
CREATE INDEX IF NOT EXISTS ix_identity_disk ON disk_identity_observation(disk_id, observed_at);

-- 磁碟錯誤「當時接著的是哪一顆」的歸屬結果（v10） ----------------------
-- disk_event 的舊列不動；以前只看 Harddisk 編號，歸錯的由這張表更正。
CREATE TABLE IF NOT EXISTS disk_event_attribution (
    attribution_id INTEGER PRIMARY KEY,
    event_pk       INTEGER NOT NULL UNIQUE,
    disk_id        INTEGER,
    status         TEXT NOT NULL,    -- disk / unknown
    detail         TEXT
);
CREATE INDEX IF NOT EXISTS ix_evattr_disk ON disk_event_attribution(disk_id);

-- 雜項 ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

# 舊內容的 metadata 整列怎麼搬：優先用 SQLite 的 json_object（每個欄位都留）；
# 很舊的 SQLite 沒有 JSON 函式時退回只留 raw_json（init_db 會自動選）。
_ROW_JSON = {
    "image": ("image_meta", "camera_make, camera_model, lens, datetime_original,"
              " gps_lat, gps_lon, width, height, software, artist, has_exif, raw_json"),
    "media": ("media_meta", "duration_sec, width, height, fps, bitrate, vcodec,"
              " acodec, audio_tracks, subtitle_tracks, sub_langs, audio_langs,"
              " container, tag_title, raw_json"),
    "doc": ("doc_meta", "creator, last_modified_by, title, company, created,"
            " modified, app, pages, raw_json"),
    "arch": ("archive_meta", "format, entry_count, total_uncompressed,"
             " is_encrypted, truncated, list_ok, error"),
}


def _row_json_sql(which: str, use_json: bool) -> str:
    table, cols = _ROW_JSON[which]
    names = [c.strip() for c in cols.split(",")]
    if use_json:
        pairs = ", ".join(f"'{c}', {c}" for c in names)
        return f"(SELECT json_object({pairs}) FROM {table} WHERE file_id=old.file_id)"
    if "raw_json" in names:
        return f"(SELECT raw_json FROM {table} WHERE file_id=old.file_id)"
    body = " || '|' || ".join(f"COALESCE({c},'')" for c in names)
    return f"(SELECT {body} FROM {table} WHERE file_id=old.file_id)"


def _trigger_sql(use_json: bool = True, variant: str = "content") -> str:
    """內容換掉時把舊版本搬去 file_version 的觸發器。兩種時機、同一份實作：

    content —— 大小或修改時間變了（走訪、探測前的 stat 都會觸發）。
               舊的雜湊與 metadata 都已經不對了，所以搬完一起清掉。
    hash    —— **大小與修改時間都沒變，重新算出來的雜湊卻不一樣**（v0.9.2）。
               這是「內容被偷換」唯一抓得到的時機：使用者「重設探測狀態」之後
               重探，或保留時間戳的工具（標籤編輯器、同步軟體）改過內容。
               以前這種情況，新雜湊直接蓋掉舊雜湊——舊內容的最後一筆證據
               就這樣沒了，而且沒有任何人知道內容換過。
               這裡**不清雜湊**（新的那個就是這次 UPDATE 寫的），只清掉屬於舊內容
               的拍攝時間、裝置、縮圖路徑與 metadata，讓後面的探測寫新的。
    void    —— **探測把這一列作廢**（v0.9.3）：檔案在探測途中還在變，程式把狀態改成
               changed、清掉雜湊。重設探測狀態之後重探時，那一列手上拿的是
               「上一次完整探測」的雜湊——以前直接清掉，舊內容的最後一筆證據沒有搬走
               就沒了，違反「舊的搬走，不是蓋掉」。現在先搬再清。
               （清雜湊的那句 UPDATE 本身照舊：作廢的雜湊不可以留在「現在」這一列。）
    """
    if variant == "void":
        name = "trg_file_probe_voided"
        on = "AFTER UPDATE OF probe_state ON file"
        # 只搬「還在等著重探、手上拿著上一次完整探測雜湊」的列（old 是 pending）。
        # 這一輪才剛探完就作廢的（收尾複驗發現檔案還在變，old 是 done），
        # 雜湊是這一輪算的、描述的是寫到一半的內容，不是值得留的舊版本。
        when = ("new.probe_state = 'changed' AND old.probe_state = 'pending'\n"
                " AND old.quick_hash IS NOT NULL AND new.quick_hash IS NULL")
        state = "'done'"
        guard_where = "WHERE 1"
        clear = ("UPDATE file SET capture_time=NULL, capture_src=NULL,\n"
                 "        device_key=NULL, device_conf=NULL, thumb_path=NULL")
    elif variant == "hash":
        name = "trg_file_hash_changed"
        on = "AFTER UPDATE OF quick_hash ON file"
        when = ("old.quick_hash IS NOT NULL AND new.quick_hash IS NOT NULL\n"
                " AND old.quick_hash IS NOT new.quick_hash\n"
                " AND old.hash_algo IS new.hash_algo\n"
                " AND old.size_bytes IS new.size_bytes AND old.mtime IS new.mtime")
        # 「重設探測狀態」會先把狀態打回 pending 才重探——但舊雜湊是當時
        # 完整探測出來的，搬過去的那筆要記成當時的狀態（done），
        # 爭議區的「同一個檔名被換成另一個」才會把它算進來。
        state = "CASE WHEN old.probe_state = 'pending' THEN 'done' ELSE old.probe_state END"
        guard_where = "WHERE 1"
        clear = ("UPDATE file SET capture_time=NULL, capture_src=NULL,\n"
                 "        device_key=NULL, device_conf=NULL, thumb_path=NULL")
    else:
        name = "trg_file_content_changed"
        on = "AFTER UPDATE OF size_bytes, mtime ON file"
        when = "old.size_bytes IS NOT new.size_bytes OR old.mtime IS NOT new.mtime"
        state = "old.probe_state"
        guard_where = """WHERE old.quick_hash IS NOT NULL OR old.capture_time IS NOT NULL
       OR old.device_key IS NOT NULL OR old.thumb_path IS NOT NULL
       OR EXISTS (SELECT 1 FROM image_meta   WHERE file_id=old.file_id)
       OR EXISTS (SELECT 1 FROM media_meta   WHERE file_id=old.file_id)
       OR EXISTS (SELECT 1 FROM doc_meta     WHERE file_id=old.file_id)
       OR EXISTS (SELECT 1 FROM archive_meta WHERE file_id=old.file_id)
       OR EXISTS (SELECT 1 FROM archive_entry WHERE file_id=old.file_id)"""
        clear = ("UPDATE file SET quick_hash=NULL, full_hash=NULL, crc32=NULL,\n"
                 "        hash_kind=NULL, hash_algo=NULL, capture_time=NULL, capture_src=NULL,\n"
                 "        device_key=NULL, device_conf=NULL, thumb_path=NULL")
    return f"""CREATE TRIGGER IF NOT EXISTS {name}
{on}
WHEN {when}
BEGIN
    INSERT INTO file_version(file_id, disk_id, rel_path, kind, size_bytes, mtime,
        quick_hash, full_hash, crc32, hash_kind, hash_algo, probe_state,
        capture_time, capture_src, device_key, thumb_path,
        image_json, media_json, doc_json, arch_json, replaced_at, replaced_run)
    SELECT old.file_id, old.disk_id, old.rel_path, old.kind, old.size_bytes,
        old.mtime, old.quick_hash, old.full_hash, old.crc32, old.hash_kind,
        old.hash_algo, {state}, old.capture_time, old.capture_src,
        old.device_key, old.thumb_path,
        {_row_json_sql("image", use_json)},
        {_row_json_sql("media", use_json)},
        {_row_json_sql("doc", use_json)},
        {_row_json_sql("arch", use_json)},
        datetime('now','localtime'), new.seen_run
    {guard_where};
    INSERT INTO file_version_entry(version_id, entry_path, entry_name, entry_ext,
        entry_size, entry_crc, entry_mtime, is_dir)
    SELECT (SELECT MAX(version_id) FROM file_version WHERE file_id=old.file_id),
        entry_path, entry_name, entry_ext, entry_size, entry_crc, entry_mtime, is_dir
      FROM archive_entry WHERE file_id=old.file_id
       AND EXISTS (SELECT 1 FROM file_version WHERE file_id=old.file_id);
    {clear}
     WHERE file_id=new.file_id;
    DELETE FROM file_signal   WHERE file_id=new.file_id;
    DELETE FROM image_meta    WHERE file_id=new.file_id;
    DELETE FROM media_meta    WHERE file_id=new.file_id;
    DELETE FROM doc_meta      WHERE file_id=new.file_id;
    DELETE FROM archive_entry WHERE file_id=new.file_id;
    DELETE FROM archive_meta  WHERE file_id=new.file_id;
END"""


_TRIGGER_TEMPLATE = _trigger_sql(True)
_HASH_TRIGGER = _trigger_sql(True, "hash")
_VOID_TRIGGER = _trigger_sql(True, "void")


# 觸發器不能放進 SCHEMA_SQL：_split_schema() 用分號切語句，
# 觸發器本體裡本來就有分號，切開就壞了。所以獨立一份，在索引之後整段執行。
TRIGGERS_SQL = [
    # 內容變了（大小或修改時間不同）→ 舊版本（身分 + metadata + 目錄表）
    # **搬**去 file_version / file_version_entry，再把 file 上屬於舊內容的欄位清掉。
    #
    # ★ 清掉的理由：雜湊與 metadata 描述的是**舊內容**。
    #   留著的話，在重新探測之前這一列會宣稱自己是舊內容——
    #   去重會把它當成「別處那份的重複」（policy 的白名單已經擋掉 pending，
    #   但第二道防線不嫌多），分類線索會把舊照片的拍攝時間掛在新檔案上。
    # ★ 這個觸發器只在 size_bytes / mtime 真的變了才動作；
    #   走訪時沒變的幾十萬列只多一次 WHEN 判斷。
    _TRIGGER_TEMPLATE,
    # 大小與時間都沒變、重算的雜湊卻不一樣 → 一樣先把舊的搬走（v0.9.2）。
    _HASH_TRIGGER,
    # 探測把這一列作廢（檔案還在變）→ 清掉雜湊之前，先把上一次完整探測的搬走（v0.9.3）。
    _VOID_TRIGGER,
]
# 很舊的 SQLite 沒有 json_object 時用的退路（只留 raw_json）
_TRIGGER_FALLBACK = {_TRIGGER_TEMPLATE: _trigger_sql(False),
                     _HASH_TRIGGER: _trigger_sql(False, "hash"),
                     _VOID_TRIGGER: _trigger_sql(False, "void")}

# v1 -> v2 新增的欄位（舊資料庫要補上）
_V2_DISK_COLUMNS = [
    ("smart_serial", "TEXT"),
    ("smart_type", "TEXT"),
    ("health_verdict", "TEXT"),
    ("health_checked_at", "TEXT"),
]

# v5 -> v6：可否再生（使用者選了 (b)，見 policy.py）
_V6_COLUMNS = [
    ("file", "replaceable", "INTEGER"),
    ("file", "replaceable_why", "TEXT"),
    ("file", "replaceable_at", "TEXT"),
]

# v6 -> v7：走訪的「跳過了幾筆」與錯誤成因分類
#
# 為什麼一定要有這幾欄：走訪迴圈有四處會 `continue`，跳過的東西以前
# 完全沒有留下任何數字。於是真機拿 `dir /s /b /a-d 2>nul | find /c /v ""`
# 的檔數跟編目對帳時，差額出來**沒有任何欄位說得出差在哪**，只能猜
# （實測：50,000 檔的碟編目只有 45,908，差的 4,092 是 skip_extensions
# 命中的 .tmp，但當時沒有任何地方看得出來）。
#
# `cause` 是把「讀不到」的原因分類。`dir_errors: 37` 這個數字本身
# 不能告訴使用者要換線（I/O）還是要提權（權限）還是路徑太長，
# 而這三件事的處理方式完全不同。
# `skip_accounted` 是「這一趟有沒有在數」的旗標。沒有它就分不出
# 「跳過 0 筆」與「當時根本沒數」——前者對帳式成立，後者不成立，
# 而兩者在欄位裡都是 0。不要用 -1 之類的魔術值代替這一欄。
# v7 -> v8：分類訊號（使用者要求「同一裝置／同一批時間／截圖資料夾」）
#
# ★ 為什麼這幾欄要放在 file 上而不是全部塞進 file_signal：
#   `capture_time` 要做**範圍查詢**（同一小時內拍的），
#   `device_key` 要做**大量 GROUP BY**（這台裝置拍了幾張）。
#   這兩件事在 EAV 表上做要先 JOIN 再彙總，30 萬列會很慢。
#   其餘長尾訊號（形態／軟體／作者／地點／檔名家族）放 file_signal，
#   以後要加新種類不用再動 schema。
_V8_COLUMNS = [
    ("file", "capture_time", "REAL"),
    ("file", "capture_src", "TEXT"),
    ("file", "device_key", "TEXT"),
    ("file", "device_conf", "INTEGER"),
]

_V7_COLUMNS = [
    ("scan_run", "skipped_dirs", "INTEGER DEFAULT 0"),
    ("scan_run", "skipped_ext", "INTEGER DEFAULT 0"),
    ("scan_run", "skipped_reparse", "INTEGER DEFAULT 0"),
    ("scan_run", "skipped_other", "INTEGER DEFAULT 0"),
    ("scan_run", "skip_accounted", "INTEGER DEFAULT 0"),
    ("scan_error", "cause", "TEXT"),
]

# v9 -> v10：用分割表認碟、磁碟錯誤重新歸屬
_V10_COLUMNS = [
    ("disk", "table_id", "TEXT"),
    ("disk", "disk_bytes", "INTEGER"),
    ("disk", "partition_offset", "INTEGER"),
    ("disk", "health_stale", "INTEGER DEFAULT 0"),
    ("disk_health", "superseded_at", "TEXT"),
]

# v10 -> v11：「已用空間比上次掃描多／少」
_V11_COLUMNS = [
    ("disk", "scanned_used_bytes", "INTEGER"),
]

# v4 -> v5：路徑大小寫、雜湊語意、硬連結
_V5_COLUMNS = [
    ("file", "path_key", "TEXT"),
    ("file", "hash_kind", "TEXT"),
    ("file", "hash_algo", "TEXT"),
    ("file", "inode", "INTEGER"),
    ("file", "nlink", "INTEGER"),
    ("folder", "path_key", "TEXT"),
]

# v3 -> v4：拔碟／換碟防護
_V4_COLUMNS = [
    ("disk", "volume_guid", "TEXT"),
    ("disk", "disk_serial", "TEXT"),
    ("disk", "walk_status", "TEXT DEFAULT 'never'"),
    ("scan_run", "identity_ok", "INTEGER DEFAULT 1"),
    ("scan_run", "end_reason", "TEXT"),
]

# v2 -> v3：編目對帳
_V3_COLUMNS = [
    ("file", "missing_since", "TEXT"),
    ("file", "seen_run", "INTEGER"),
    ("folder", "seen_at", "TEXT"),
    ("folder", "seen_run", "INTEGER"),
    ("folder", "missing_since", "TEXT"),
    ("scan_run", "dir_errors", "INTEGER DEFAULT 0"),
    ("scan_run", "reconciled", "INTEGER DEFAULT 0"),
    ("scan_run", "gone_files", "INTEGER DEFAULT 0"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_conn: sqlite3.Connection | None = None


def connect(readonly: bool = False) -> sqlite3.Connection:
    global _conn
    if _conn is not None:
        return _conn
    ensure_dirs()
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    # FULL 而不是 NORMAL：規格 §12 要求「穩定優先於效能」「中斷不得遺失資料」。
    # NORMAL 在 WAL 下，作業系統崩潰或斷電可能丟掉最後幾次 commit；
    # FULL 每次 commit 都 fsync。代價是慢一些，但我們每 200 筆才 commit 一次，
    # 而且瓶頸本來就在外接碟的讀取，不在資料庫寫入。
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    # 探測時外部工具（ffprobe/exiftool/7z）跑得慢，寫入交易會開著好一陣子。
    # 目前是單連線單執行緒所以不會自己撞自己，但只要有第二個連線
    # （例如使用者用 DB Browser 打開 catalog.db 看資料）就會立刻
    # "database is locked"。給 5 秒讓它等而不是直接失敗。
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-40000")  # 約 40MB
    _conn = conn
    return conn


def close() -> None:
    global _conn
    if _conn is not None:
        try:
            _conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        _conn.close()
        _conn = None


def _split_schema() -> tuple[list[str], list[str]]:
    """把 schema 拆成「建表」與「建索引」兩批。

    順序很要緊：索引可能參照到 migration 才會加上去的欄位
    （例如 v5 的 ux_file_pathkey 用到 file.path_key）。
    如果照著原本的順序一次 executescript，開啟 v4 的舊資料庫時
    會在建索引那一步丟 "no such column: path_key"，
    **整個資料庫直接開不起來**。所以必須：建表 → migration → 建索引。
    """
    tables, indexes = [], []
    for stmt in SCHEMA_SQL.split(";"):
        t = stmt.strip()
        if not t:
            continue
        # 判斷是不是索引之前，要先把前面的 -- 註解行剝掉。
        # 不剝的話 "-- 說明\nCREATE INDEX ..." 會被當成建表語句，
        # 又跑回 migration 前面，等於這個修正完全沒有生效。
        body = "\n".join(
            ln for ln in t.splitlines() if not ln.lstrip().startswith("--")
        ).strip().upper()
        (indexes if body.startswith("CREATE INDEX")
         or body.startswith("CREATE UNIQUE INDEX") else tables).append(t)
    return tables, indexes


def _ro_connect(path, timeout: float = 10.0) -> sqlite3.Connection:
    """用唯讀模式打開一個資料庫檔。

    ★ URI 一定要正確跳脫。以前是 f"file:{p}?mode=ro"：安裝路徑裡只要有
      `#`（例如「備份#2」）或 `%`，SQLite 會把 `#` 之後當成片段、把 `%xx`
      解碼成別的字——`mode=ro` 被吃掉，於是它**以讀寫模式**在截斷後的路徑
      建出一個空檔案；版本號讀成 0，升級前備份與「新版編目」的檢查都被跳過，
      備份驗證全部失敗、每一份新備份產生後立刻被刪掉。
      Path.as_uri() 會把特殊字元（含中文）百分比編碼，SQLite 再解回來。
    """
    from pathlib import Path as _P
    uri = _P(str(path)).absolute().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=timeout)


# 讀不出版本號的原因：「檔案壞了」跟「這一刻打不開」要分開，
# 後者（被別的程式鎖住、在 OneDrive 雲端還沒下載、權限）不可以當成壞掉去還原。
_CORRUPT_HINTS = ("not a database", "malformed", "file is encrypted",
                  "disk image")


def probe_catalog(path) -> tuple[int | None, str | None]:
    """(schema 版本, 問題)。問題：None / 'corrupt' / 'unavailable' / 'missing'。"""
    import os as _os
    p = str(path)
    if not _os.path.isfile(p) or _os.path.getsize(p) <= 0:
        return None, "missing"
    try:
        c = _ro_connect(p)
        try:
            ver = int(c.execute("PRAGMA user_version").fetchone()[0])
            c.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            return ver, None
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        msg = str(e).lower()
        if any(h in msg for h in _CORRUPT_HINTS):
            return None, "corrupt"
        return None, "unavailable"
    except Exception:
        return None, "unavailable"


class SchemaTooNew(RuntimeError):
    """編目是更新版本的程式建的。舊程式打開它只會出事，一律拒絕。"""


def file_schema_version(path) -> int | None:
    """不建立、不修改地讀一個資料庫檔的 schema 版本。讀不到回 None。"""
    ver, _problem = probe_catalog(path)
    return ver


def init_db() -> sqlite3.Connection:
    # 0) 先確認這份編目不是「更新版本的程式」建的。
    #
    # ★ 以前不檢查：使用者把舊版解壓回來（或兩個版本並存）打開新編目，
    #   init_db 看到 user_version 比自己大就什麼都不做，照樣開始用——
    #   舊程式不認得新表，而且 verify_backup() 會因為版本號不同
    #   **把每一份新備份判成壞的並刪掉**。只能拒絕，叫使用者用新版。
    ver_on_disk = file_schema_version(DB_PATH)
    if ver_on_disk is not None and ver_on_disk > SCHEMA_VERSION:
        raise SchemaTooNew(
            f"這份編目（{DB_PATH}）是新版程式建的（schema v{ver_on_disk}），"
            f"這個版本只認得到 v{SCHEMA_VERSION}。請改用新版程式開啟；"
            "為了不弄壞編目，這個版本不會打開它。")

    # 0.5) 要升級的話，升級前先備份一份（永久保留，永遠留在本機）。
    #
    # migration 會 ALTER TABLE、回填欄位。以前升級前沒有任何備份——
    # 萬一升級邏輯有錯，錯的就是唯一的一份編目。
    if ver_on_disk is not None and 0 < ver_on_disk < SCHEMA_VERSION:
        ok, msg, _made = backup_catalog(reason=f"pre-v{SCHEMA_VERSION}",
                                        keep=True, expect_version=ver_on_disk)
        if not ok:
            log_error(None, None, str(DB_PATH), "schema-upgrade",
                      "升級前備份失敗：" + msg)

    conn = connect()
    tables, indexes = _split_schema()

    # 1) 先建表（CREATE TABLE IF NOT EXISTS，對舊資料庫是安全的 no-op）
    for stmt in tables:
        conn.execute(stmt)

    # 2) 再跑 migration 把缺的欄位補上
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    if ver < SCHEMA_VERSION:
        _migrate(conn, ver)

    # 3) 最後才建索引 —— 這時候所有欄位都在了
    for stmt in indexes:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as e:
            # 索引建不起來不該讓程式開不了。記下來，功能照常（只是慢）。
            log_error(None, None, stmt[:200], "schema-index", str(e))
        except sqlite3.IntegrityError as e:
            # 唯一索引撞到既有重複資料。migration 應該已經處理過，
            # 真的還有就記錄下來，不要讓資料庫開不起來。
            log_error(None, None, stmt[:200], "schema-unique", str(e))

    # 4) 觸發器（要在所有欄位都到位之後）
    for stmt in TRIGGERS_SQL:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as e:
            if stmt in _TRIGGER_FALLBACK:
                # 很舊的 SQLite 沒有 json_object：退回只搬 raw_json 的版本。
                # 觸發器一定要有——沒有它的話，內容換過的檔案會掛著舊雜湊。
                try:
                    conn.execute(_TRIGGER_FALLBACK[stmt])
                    log_error(None, None, "", "schema-trigger",
                              "這個 SQLite 沒有 JSON 函式，舊版本只保留 raw_json：" + str(e))
                    continue
                except sqlite3.OperationalError as e2:
                    e = e2
            log_error(None, None, stmt[:200], "schema-trigger", str(e))

    if ver < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return conn


def _migrate(conn: sqlite3.Connection, from_version: int) -> None:
    """升級舊資料庫。

    CREATE TABLE IF NOT EXISTS 只會建「不存在的表」，已存在的表不會補欄位，
    所以 v1 建好的 disk 表要在這裡手動 ALTER。已經掃過的碟不用重掃。
    """
    if from_version < 2:
        for name, coltype in _V2_DISK_COLUMNS:
            _add_column_if_missing(conn, "disk", name, coltype)
    if from_version < 3:
        for table, name, coltype in _V3_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
    if from_version < 4:
        for table, name, coltype in _V4_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
    if from_version < 5:
        for table, name, coltype in _V5_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
        _backfill_path_keys(conn)
        # 舊資料庫裡「已完成」的碟，其實沒有經過身分驗證（v0.4 才有）與
        # 零 I/O 失敗的保證，所以**不可以**直接當成可信。
        #
        # 這裡原本註解寫「降級成 incomplete」但 SQL 寫的是 'done'——
        # 註解與程式相反，而且是往危險的方向錯：第③段只吃 done，
        # 於是一批從未驗證過身分的編目被當成確認過的。
        # 兩個方向的代價不對稱（重掃一次 vs 拿錯的編目去搬資料），照註解走。
        conn.execute("UPDATE disk SET walk_status='incomplete'"
                     " WHERE scan_state='done'")
    if from_version < 6:
        for table, name, coltype in _V6_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
        # 舊資料庫的每一列都留 NULL —— 也就是一律「當成不可再生」。
        # 這是刻意的：既有編目從來沒判定過可否再生，
        # 而把沒判定的當成可再生會讓③把它們排到危險碟上。
    if from_version < 7:
        for table, name, coltype in _V7_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
        # 舊場次的 skip_accounted 留 0 = 「這一趟沒有在數」。
        # 那幾趟走訪確實跳過了東西，只是當時沒有記錄，
        # 所以對帳式對它們不成立，報表要標示出來而不是印一個錯的等式。
    if from_version < 8:
        for table, name, coltype in _V8_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
        # 舊資料庫的這幾欄留 NULL = 「還沒萃取過」。
        # **不要**拿 mtime 去填 capture_time：那會讓「同一天被複製的」
        # 看起來像「同一天拍的」。要補請跑
        # `scanner.backfill_signals()`，它會從既有的 raw_json 重新萃取，
        # **不需要重插硬碟**（raw_json 是第①段碟在線時就存下來的）。
    if from_version < 9:
        # v8 -> v9：爭議區（dispute / dispute_member）與舊版本表（file_version）
        # 都是新表，CREATE TABLE IF NOT EXISTS 在第一步就建好了，這裡沒有欄位要補。
        # 觸發器在 init_db() 最後一步建。
        #
        # ★ Windows 上走訪存下來的 nlink 以前一律是 1（st_nlink 恆為 0，
        #   `0 or 1` 變成 1），那是「確定不是硬連結」的假肯定。
        #   inode 同時是 0 的列就是那一批，改回 NULL（= 不知道）。
        conn.execute("UPDATE file SET nlink=NULL WHERE COALESCE(inode,0)=0"
                     " AND nlink=1")
        # path_key 改用逐字元摺疊（straße 與 strasse 不再是同一個鍵）
        _rekey_simple_fold(conn)
    if from_version < 10:
        for table, name, coltype in _V10_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)
        # 以前的錯誤歸屬只看 Harddisk 編號，外接碟幾乎都是 1 號，
        # 所以「有事件錯誤」的健康紀錄可能是別顆碟的。先標成要重算；
        # 重算在 health.refresh_stale()（要查事件記錄，不適合放在升級裡）。
        conn.execute("UPDATE disk SET health_stale=1 WHERE disk_id IN"
                     " (SELECT disk_id FROM disk_health"
                     "  WHERE COALESCE(win_event_errors,0)>0)")
    if from_version < 11:
        # 舊的掃描沒記過，留 NULL = 不知道，畫面就不比
        for table, name, coltype in _V11_COLUMNS:
            _add_column_if_missing(conn, table, name, coltype)


def _pathkey(rel) -> str:
    from .pathkey import key
    return key(rel)


def _rekey_simple_fold(conn: sqlite3.Connection) -> None:
    """v9：path_key 從「完整 casefold」改成「逐字元一對一摺疊」（見 pathkey.py）。

    只有名字裡有 ß、連字之類會被 casefold 展開成好幾個字的列才會變，
    所以逐列讀出來、只改那幾列。新鍵一定比舊鍵「更細」（舊鍵不同的，
    新鍵也不同），不會撞到唯一索引。
    """
    from .pathkey import needs_rekey, key
    for table, idcol in (("file", "file_id"), ("folder", "folder_id")):
        todo = []
        cur = conn.execute(f"SELECT {idcol}, rel_path, path_key FROM {table}")
        for rid, rel, pk in cur:
            if rel is None or (pk or "").endswith("#dup" + str(rid)):
                continue
            if needs_rekey(rel):
                nk = key(rel)
                if nk != pk:
                    todo.append((nk, rid))
        if todo:
            conn.executemany(f"UPDATE {table} SET path_key=? WHERE {idcol}=?", todo)


def _backfill_path_keys(conn: sqlite3.Connection) -> None:
    """把既有資料的 path_key 補上，並處理「只差大小寫」的重複列。

    唯一索引在有重複的資料上建不起來，所以要先解決衝突：
    同一個 path_key 只留最新看到的那一列，其餘標記成 missing
    （不刪除——規格 §4 說目錄是唯一的記錄）。
    """
    # ★ 一定要用 Python 的 casefold()，不可以用 SQLite 的 lower()。
    #
    # SQLite 內建的 lower() **只處理 ASCII**。走訪那邊算的是
    # scanner.path_key() = rel_path.casefold()（它的註解特別講了這件事），
    # 兩邊不一致的後果很嚴重：路徑含帶大小寫的非 ASCII 字元（Ä、É、
    # 希臘文、西里爾）的舊列，migration 算出來的 path_key 跟重掃時算的不同
    #   → ON CONFLICT(disk_id, path_key) 配不到既有列 → 改走 INSERT
    #   → 撞到表上的 UNIQUE(disk_id, rel_path) → 被當成壞列吞掉
    #   → 那一列的 seen_run 永遠不更新 → 對帳把**還在碟上**的檔案標成消失。
    # 而且每次重掃都再發生一次，這個檔案再也回不到編目。
    for table in ("file", "folder"):
        rows = conn.execute(
            f"SELECT rowid, rel_path FROM {table} WHERE path_key IS NULL"
        ).fetchall()
        if rows:
            conn.executemany(
                f"UPDATE {table} SET path_key=? WHERE rowid=?",
                [(_pathkey(rel), rid) for rid, rel in rows])

    # 找出只差大小寫的重複，保留 seen_run 最大（最近看到）的那一列
    dupes = conn.execute(
        "SELECT disk_id, path_key FROM file GROUP BY disk_id, path_key"
        " HAVING COUNT(*) > 1").fetchall()
    for disk_id, key in dupes:
        rows = conn.execute(
            "SELECT file_id FROM file WHERE disk_id=? AND path_key=?"
            " ORDER BY COALESCE(seen_run,0) DESC, file_id DESC",
            (disk_id, key)).fetchall()
        for (fid,) in rows[1:]:
            conn.execute(
                "UPDATE file SET path_key = path_key || '#dup' || file_id,"
                " missing_since = COALESCE(missing_since, datetime('now')),"
                " probe_error = '大小寫重複列，升級 schema 時併入同一路徑'"
                " WHERE file_id=?", (fid,))

    fdupes = conn.execute(
        "SELECT disk_id, path_key FROM folder GROUP BY disk_id, path_key"
        " HAVING COUNT(*) > 1").fetchall()
    for disk_id, key in fdupes:
        rows = conn.execute(
            "SELECT folder_id FROM folder WHERE disk_id=? AND path_key=?"
            " ORDER BY COALESCE(seen_run,0) DESC, folder_id DESC",
            (disk_id, key)).fetchall()
        for (gid,) in rows[1:]:
            conn.execute(
                "UPDATE folder SET path_key = path_key || '#dup' || folder_id,"
                " missing_since = COALESCE(missing_since, datetime('now'))"
                " WHERE folder_id=?", (gid,))


def _add_column_if_missing(conn: sqlite3.Connection, table: str,
                           column: str, coltype: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")


@contextmanager
def transaction():
    conn = connect()
    conn.execute("BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------- 便利函式
def q(sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return connect().execute(sql, tuple(params)).fetchall()


def q1(sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
    return connect().execute(sql, tuple(params)).fetchone()


def scalar(sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
    row = q1(sql, params)
    if row is None:
        return default
    v = row[0]
    return default if v is None else v


def execute(sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
    return connect().execute(sql, tuple(params))


def executemany(sql: str, seq: Iterable[Iterable[Any]]) -> sqlite3.Cursor:
    return connect().executemany(sql, seq)


def log_error(disk_id: int | None, run_id: int | None, path: str,
              stage: str, message: str, cause: str | None = None) -> None:
    """記一筆走訪／探測期間的意外。

    `cause` 是成因分類（見 classify_oserror）。可以不給——舊的呼叫端都沒給，
    所以這個參數放最後而且有預設值，不會動到既有行為。
    """
    try:
        execute(
            "INSERT INTO scan_error(disk_id,run_id,path,stage,message,at,cause)"
            " VALUES(?,?,?,?,?,?,?)",
            (disk_id, run_id, path, stage, str(message)[:2000], now_iso(),
             cause),
        )
    except Exception:
        pass


# ---------------------------------------------------------------- 成因分類
#
# 「有 37 個目錄讀不到」這個數字本身不能告訴使用者要做什麼。
# 權限 → 用「開始（系統管理員）」開程式；I/O → 換線換孔換外接盒，而且是碟要壞的警訊；
# 路徑太長 → 那是長路徑處理的問題；碟不在 → 重插。
# 四種的處理方式完全不同，所以分開記。
#
# Windows 的 winerror 跟 POSIX 的 errno 是兩套編號，兩套都要看：
# Python 在 Windows 上會同時填 e.errno（翻譯過的）與 e.winerror（原始的），
# 而翻譯會失真（例如 ERROR_NOT_READY 21 會變成 ENOENT），
# **所以 winerror 要先判，errno 當後備**。
CAUSE_PERMISSION = "權限"
CAUSE_IO = "IO"
CAUSE_MISSING = "不存在"
CAUSE_NOT_READY = "碟沒就緒"
CAUSE_TOO_LONG = "路徑太長"
CAUSE_LOCKED = "被鎖定"
CAUSE_OTHER = "其他"

_WINERROR_CAUSE = {
    5: CAUSE_PERMISSION,      # ERROR_ACCESS_DENIED
    1314: CAUSE_PERMISSION,   # ERROR_PRIVILEGE_NOT_HELD
    2: CAUSE_MISSING,         # ERROR_FILE_NOT_FOUND
    3: CAUSE_MISSING,         # ERROR_PATH_NOT_FOUND
    21: CAUSE_NOT_READY,      # ERROR_NOT_READY
    1167: CAUSE_NOT_READY,    # ERROR_DEVICE_NOT_CONNECTED
    23: CAUSE_IO,             # ERROR_CRC
    1117: CAUSE_IO,           # ERROR_IO_DEVICE
    1127: CAUSE_IO,           # ERROR_FLOPPY_BAD_REGISTRATION（也用於壞磁區）
    206: CAUSE_TOO_LONG,      # ERROR_FILENAME_EXCED_RANGE
    123: CAUSE_TOO_LONG,      # ERROR_INVALID_NAME
    32: CAUSE_LOCKED,         # ERROR_SHARING_VIOLATION
    33: CAUSE_LOCKED,         # ERROR_LOCK_VIOLATION
}


def classify_oserror(e: BaseException) -> str:
    """把一個 OSError 分成使用者看得懂、而且對應到不同動作的成因。"""
    win = getattr(e, "winerror", None)
    if win is not None:
        hit = _WINERROR_CAUSE.get(int(win))
        if hit:
            return hit
    import errno as _e
    no = getattr(e, "errno", None)
    if no in (_e.EACCES, _e.EPERM):
        return CAUSE_PERMISSION
    if no == _e.EIO:
        return CAUSE_IO
    if no in (_e.ENOENT, _e.ENOTDIR):
        return CAUSE_MISSING
    if no == _e.ENAMETOOLONG:
        return CAUSE_TOO_LONG
    if no in (getattr(_e, "ENODEV", None), getattr(_e, "ENXIO", None)):
        return CAUSE_NOT_READY
    return CAUSE_OTHER


def set_meta(key: str, value: str) -> None:
    execute("INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def get_meta(key: str, default: str = "") -> str:
    return scalar("SELECT value FROM meta WHERE key=?", (key,), default)


# ================================================================ 編目備份
#
# 規格 v3 §16。為什麼這是缺口而不是加分項：
#
#   規格 §4 寫「沒有備份 → 目錄是唯一的記錄」。
#   而那份記錄就是 data/catalog.db，放在系統碟上，本來**沒有任何備份**。
#   系統碟掛掉或那個檔案損壞，媒體池那幾顆不備份的碟上曾經有什麼、
#   丟了什麼、要重抓什麼，就再也查不到——§4 的要求在實務上是空的。
#
# 做法是 SQLite 的 `VACUUM INTO`：它產生一份**一致的**快照，
# 不需要停掉程式，也不會像直接複製檔案那樣抓到寫到一半的 WAL。

def _backup_cfg() -> dict:
    from .config import load_settings
    return dict(load_settings().get("backup") or {})


# ★ 備份檔名只認這個格式。
#
#   catalog_YYYYMMDD_HHMMSS[_標記].db          一般備份：外接碟上有一模一樣的一份
#                                              之後，舊的才會從本機移開
#   catalog_YYYYMMDD_HHMMSS_KEEP[_標記].db     永久保留（封存、升級、還原之前做的），
#                                              **永遠留在本機**
#
# 以前是 `startswith("catalog_") and endswith(".db")`，而清理是照檔名排序：
# 使用者自己取名的 catalog_我的備份.db 會永遠排在「最新」、佔掉保留名額；
# 更糟的是清理只看「最近 N 份」，而「清編目前那一份」正是之後最可能要用的，
# 卻會在六次掃描之後被輪替掉。
import re as _re
_BACKUP_RE = _re.compile(
    r"^catalog_(\d{8})_(\d{6})(_KEEP)?(_[A-Za-z0-9_-]{1,40})?\.db$")


def _backup_name(reason: str, keep: bool) -> str:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "".join(ch for ch in (reason or "") if ch.isascii() and
                  (ch.isalnum() or ch in "-_"))[:24]
    return (f"catalog_{stamp}{'_KEEP' if keep else ''}"
            f"{('_' + tag) if tag else ''}.db")


def backup_counts(path) -> dict | None:
    """備份裡有幾顆碟、幾筆檔案。打不開回 None。唯讀開啟。"""
    try:
        c = _ro_connect(path)
        try:
            ver = int(c.execute("PRAGMA user_version").fetchone()[0])
            n_disk = c.execute("SELECT COUNT(*) FROM disk").fetchone()[0]
            try:
                n_file = c.execute("SELECT COUNT(*) FROM file").fetchone()[0]
            except sqlite3.OperationalError:
                n_file = 0
            return {"version": ver, "disks": int(n_disk), "files": int(n_file)}
        finally:
            c.close()
    except Exception:
        return None


def verify_backup(path, expect_version: int | None = None) -> tuple[bool, str]:
    """用唯讀連線把備份打開來看一眼。

    ★ 沒有驗過的備份不算備份。一份打不開的檔案會讓人以為有救，
      真的要用的時候才發現沒有——那比知道自己沒有備份更糟。

    `expect_version`：升級前的那份備份是舊版本的，要照它自己的版本號驗。
    """
    import os as _os
    p = str(path)
    if not _os.path.isfile(p) or _os.path.getsize(p) <= 0:
        return False, "檔案不存在或是 0 位元組"
    want = SCHEMA_VERSION if expect_version is None else int(expect_version)
    try:
        # 唯讀開啟：確保不會不小心對備份寫東西（也不會建 WAL）
        c = _ro_connect(p)
        try:
            ver = c.execute("PRAGMA user_version").fetchone()[0]
            if int(ver) != want:
                return False, f"schema 版本是 {ver}，不是 {want}"
            n_disk = c.execute("SELECT COUNT(*) FROM disk").fetchone()[0]
            try:
                n_file = c.execute("SELECT COUNT(*) FROM file").fetchone()[0]
            except sqlite3.OperationalError:
                if want >= 2:
                    raise
                n_file = 0          # v1 的編目還沒有 file 表以外的東西可驗
            bad = c.execute("PRAGMA quick_check").fetchone()[0]
            if str(bad).lower() != "ok":
                return False, f"quick_check 說：{bad}"
            return True, f"碟 {n_disk} 顆 / 檔案 {n_file:,} 筆"
        finally:
            c.close()
    except Exception as e:
        return False, f"打不開：{e}"


def _catalog_mark() -> str:
    """編目內容的粗略指紋：有沒有掃描、碟、決定、健康紀錄、檔案數的變化。"""
    try:
        r = connect().execute(
            "SELECT (SELECT COALESCE(MAX(run_id),0) FROM scan_run) || ':' ||"
            " (SELECT COALESCE(MAX(health_id),0) FROM disk_health) || ':' ||"
            " (SELECT COUNT(*) FROM file) || ':' ||"
            " (SELECT COALESCE(group_concat(disk_id||'|'||nickname||'|'||"
            "   COALESCE(pool,'')||'|'||active||'|'||COALESCE(scan_state,''),"
            "   ','),'') FROM disk) || ':' ||"
            " (SELECT COALESCE(MAX(decided_at),'')||COALESCE(SUM(length(note)),0)"
            "  ||COUNT(*) FROM dispute)").fetchone()
        return str(r[0]) if r else ""
    except Exception:
        return ""


# ---------------------------------------------------------------- 第二份的位置
# ★ v0.9.2：第二份備份綁定到「你選的那個位置」，不是只認一個路徑字串。
#
#   以前設定裡只存 `E:\diskorg_編目備份` 這個路徑。外接碟拔掉、Windows 把 E:
#   給了另一顆碟，而那顆碟上剛好也有同名資料夾（以前選過它、或自己建的）——
#   備份就照樣放進去，**連舊備份的整理也把那裡當成「已經安全放到外接碟」**，
#   把本機的副本移開。使用者以為備份在 A 碟，其實在 B 碟。
#
#   現在選碟時在那個資料夾裡寫一個識別檔（隨機的識別碼），設定裡記同一個碼。
#   每次放第二份、每次整理舊備份之前都先核對：對不上 → 那裡不是你選的位置，
#   這次只放本機，也不整理。這個方法不依賴碟機代號、GUID 讀不讀得到，
#   網路磁碟也適用；而且整個資料夾被搬到別顆碟時，它跟著走（那就是你放的地方）。
SECOND_COPY_MARKER = "diskorg_第二份備份位置.json"


def read_second_copy_id(folder) -> str | None:
    """讀資料夾裡的識別檔，回傳識別碼；沒有或讀不懂回 None。"""
    import json as _json
    import os as _os
    try:
        with open(_os.path.join(str(folder), SECOND_COPY_MARKER), encoding="utf-8") as f:
            v = _json.load(f).get("diskorg_second_copy_id")
    except (OSError, ValueError, AttributeError):
        return None
    v = str(v or "").strip()
    return v if _re.fullmatch(r"[0-9a-f]{32}", v) else None


def bind_second_copy(folder) -> str:
    """把一個**已經存在**的資料夾綁成第二份備份的位置，回傳識別碼。

    已經有識別檔（之前綁過、或換電腦之後沿用同一顆碟）就沿用它的碼，
    不覆寫——那個資料夾裡的備份本來就是這個識別碼的。
    """
    import json as _json
    import os as _os
    import uuid as _uuid
    got = read_second_copy_id(folder)
    if got:
        return got
    p = _os.path.join(str(folder), SECOND_COPY_MARKER)
    if _os.path.exists(p):
        # 有這個檔案、卻讀不懂（寫到一半、被別的程式改過）。不覆蓋它，說清楚。
        raise OSError(f"那裡已經有一個讀不懂的「{SECOND_COPY_MARKER}」"
                      "（可能是之前寫到一半）。程式不動它；把它改名或移走，再選一次")
    tid = _uuid.uuid4().hex
    body = {
        "diskorg_second_copy_id": tid,
        "建立時間": now_iso(),
        "說明": ("diskorg 用這個檔案確認「這裡就是你選的第二份備份位置」。"
                 "不要刪它：刪掉的話，備份會停止放到這裡，直到你在"
                 "「其他 → 備份與還原 → 第二份備份放哪裡」重選一次。"),
    }
    # ★ v0.9.3：跟備份一樣，先寫暫存檔、fsync，才改成正式檔名——
    #   寫到一半被拔掉的話，正式檔名不會以「讀不懂」的樣子留在那裡擋住下一次
    tmp = _tmp_name_for(p)
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            _json.dump(body, f, ensure_ascii=False, indent=2)
            f.flush()
            _os.fsync(f.fileno())
        _rename_no_clobber(tmp, p)
    except FileExistsError:
        _discard_tmp(tmp)
        got = read_second_copy_id(folder)       # 同一時間別人先寫好了：沿用
        if got:
            return got
        raise
    except BaseException:
        _discard_tmp(tmp)
        raise
    return tid


def second_copy_target() -> tuple[str, str, str]:
    """設定裡的第二份位置現在能不能用。回傳 (能用的路徑或 "", 原因, 設定的路徑)。

    原因：""（可以用）／"none"（沒設）／"missing"（資料夾不在）／
          "unbound"（舊版設定，沒有識別碼）／"mismatch"（識別檔對不上）
    """
    import os as _os
    cfg = _backup_cfg()
    where = str(cfg.get("second_copy_dir") or "").strip()
    want = str(cfg.get("second_copy_id") or "").strip()
    if not where:
        return "", "none", ""
    if not _os.path.isdir(where):
        return "", "missing", where
    if not want:
        return "", "unbound", where
    if read_second_copy_id(where) != want:
        return "", "mismatch", where
    return where, "", where


_SECOND_WHY = {
    "none": "；**只有本機這一份**——系統碟掛掉就一起沒了，"
            "建議到「其他 → 備份與還原 → 第二份備份放哪裡」選一顆外接碟",
    "missing": "；第二份沒放：{w} 現在找不到（外接碟沒接上，或碟機代號換了），"
               "這次只有本機一份。代號換了的話，到「其他 → 備份與還原 → 第二份備份放哪裡」重選一次",
    "unbound": "；第二份沒放：{w} 是舊版設定的位置，這一版開始要確認"
               "「那裡是不是你選的那顆碟」——到「其他 → 備份與還原 → 第二份備份放哪裡」重選一次就好",
    "mismatch": "；第二份沒放：{w} 現在不是你選的那個位置（裡面沒有這份編目的"
                "識別檔——多半是碟機代號換給了別顆碟），這次只有本機一份。"
                "接上你選的那顆碟，或到「其他 → 備份與還原 → 第二份備份放哪裡」重選",
}


def _fsync_file(path) -> None:
    """確定檔案真的寫到碟上了（不是還在作業系統的快取裡）。**失敗就丟 OSError。**

    ★ v0.9.3：以前是 `except OSError: pass`——USB 裝置拒絕 flush（正在被拔、
      驅動出錯）時照樣回報成功，呼叫端就把一份可能還在快取裡的備份當成
      「已經落到碟上」，連整理舊備份都拿它當「外接碟上已經有一份」。
      「嘗試過」不等於「做到了」，所以一律讓呼叫端知道。
    """
    import os as _os
    with open(str(path), "r+b") as f:
        _os.fsync(f.fileno())


# 還沒改成正式檔名的暫存檔：正式檔名只認 _BACKUP_RE（結尾是 .db），
# 所以這些檔案不會出現在還原清單、也不會被整理舊備份當成備份。
_TMP_MARK = ".寫入中_"


def _tmp_name_for(dst) -> str:
    """跟正式檔名放在同一個資料夾（才能原子改名）、每次都不一樣的暫存檔名。"""
    import uuid as _uuid
    return f"{dst}{_TMP_MARK}{_uuid.uuid4().hex[:8]}"


def _discard_tmp(path) -> None:
    """丟掉程式自己的暫存檔。**只認 `_tmp_name_for()` 取的名字，其他一律不碰。**

    這些檔案從來沒有用正式檔名出現過：做到一半、驗不過、或確認不了寫到碟上。
    原本那份（本機的備份、或編目本身）都還在。
    """
    import os as _os
    p = str(path)
    if not _re.search(_re.escape(_TMP_MARK) + r"[0-9a-f]{8}$", p):
        return
    try:
        if _os.path.isfile(p):
            _os.remove(p)
    except OSError:
        pass                        # 外接碟剛好被拔：留著，它不是備份，也不會被當成備份


def _copy_bytes(src, dst) -> None:
    """複製內容（和修改時間），**不帶唯讀之類的屬性**。

    ★ v0.9.3：接下來要 fsync 這個檔案，而 Windows 要有寫入權限才能 flush。
      用 copy2 的話，來源是唯讀的（燒成光碟的備份、自己設成唯讀的檔案）
      複製出來的暫存檔也是唯讀，fsync 就一定失敗——第二份永遠放不上去、
      從那份備份還原也永遠不成功。時間戳只是方便看，設不上不影響內容。
    """
    import os as _os
    import shutil as _sh
    _sh.copyfile(str(src), str(dst))
    try:
        st = _os.stat(str(src))
        _os.utime(str(dst), ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass


def _rename_no_clobber(src, dst) -> None:
    """暫存檔改成正式檔名；目的地已經有東西就不動它（丟 FileExistsError）。

    Windows 的 os.rename 本來就不覆蓋、而且是原子的；其他平台先檢查一次
    （同一時間只會有一個 diskorg 在跑，見 lock.py）。
    """
    import os as _os
    if _os.path.exists(str(dst)):
        raise FileExistsError(f"{dst} 已經存在")
    _os.rename(str(src), str(dst))


def _same_bytes(a, b, block: int = 1024 * 1024) -> bool:
    """兩個檔案逐位元組一樣嗎？每次都真的讀（filecmp 會拿之前的結果快取）。"""
    try:
        with open(str(a), "rb") as fa, open(str(b), "rb") as fb:
            while True:
                x = fa.read(block)
                y = fb.read(block)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def _copy_verified(src, dst, expect_version=None) -> tuple[bool, str]:
    """複製一份到外接碟。回傳 (成功, 說明)。

    ★ v0.9.3：暫存檔 → fsync → 逐位元組比對＋打開來驗 → **才**改成正式檔名。
      正式檔名永遠不會以「還沒驗過」的狀態出現在外接碟上。
      以前直接 copy2 到正式檔名：外接碟在複製途中掉線，就留下一個只有前幾個
      位元組的同名檔，之後每次都說「那裡已經有同名的檔案，不覆蓋它」——
      這一份的第二份永遠補不回來，也沒有人知道那個檔案是壞的。
    ★ 正式檔名已經存在：跟來源逐位元組一樣、打得開 → 那就是它（成功）；
      不一樣 → 不動它（外接碟上的檔案程式不刪、不改、不覆蓋），說清楚。
      本機這份因此不會被當成「已經搬過去」，會一直留著。
    """
    import os as _os
    src, dst = str(src), str(dst)
    if _os.path.exists(dst):
        if _same_bytes(src, dst) and verify_backup(dst, expect_version)[0]:
            return True, "那裡已經有一模一樣的一份"
        return False, ("那裡已經有一個同名、但內容不一樣的檔案（可能是以前放到一半留下的）"
                       "，程式不動它；本機這份會一直留著")
    tmp = _tmp_name_for(dst)
    try:
        _copy_bytes(src, tmp)
        _fsync_file(tmp)                   # 確認不了真的寫到碟上 → 不算數
        if not _same_bytes(src, tmp):
            raise OSError("寫過去的內容跟本機這份不一樣")
        ok, detail = verify_backup(tmp, expect_version)
        if not ok:
            raise OSError("寫過去的那份打不開：" + detail)
        _rename_no_clobber(tmp, dst)
    except Exception as e:
        _discard_tmp(tmp)
        return False, f"放不進去（{e}）"
    return True, detail


def backup_catalog(reason: str = "", second_copy_dir: str | None = None,
                   keep: bool = False, expect_version: int | None = None,
                   skip_if_unchanged: bool = False
                   ) -> tuple[bool, str, list[str]]:
    """備份編目。回傳 (成功, 訊息, 產生的檔案路徑清單)。

    `keep=True`：永久保留，永遠留在本機（連搬到外接碟都不會）。
    封存、升級、還原這些大動作之前一律用這個。

    絕不丟例外——備份失敗不可以讓掃描起不來，但一定要把話說清楚。

    ★ 第二份的資料夾**不會自己建**。碟機代號是 Windows 隨時會重新分配的：
      外接碟今天是 E:、明天可能是 F:，而 E: 可能換成另一顆碟——
      以前的 makedirs 會在那顆「剛好掛在 E: 的別顆碟」上建資料夾、
      把編目備份放進去。資料夾由「其他 → 備份與還原 → 第二份備份放哪裡」選碟時建好；
      之後找不到它，就代表外接碟沒接上或代號換了，這次只放本機、並且說清楚。
    """
    import os as _os
    import shutil as _sh
    from .config import BACKUP_DIR, DB_PATH as _DB, ensure_dirs as _ed

    made: list[str] = []
    try:
        _ed()
    except Exception:
        pass
    if not _os.path.isfile(str(_DB)):
        return False, "還沒有編目資料庫，不用備份", made

    name = _backup_name(reason, keep)
    dest = BACKUP_DIR / name
    if _os.path.exists(str(dest)):
        # 同一秒做兩次（例如封存前 + 掃描前）：換個名字，不要蓋掉。
        # ★ 接的是底線不是減號：沒有標記的備份（catalog_日期_時間.db）接上
        #   「-2」就不符合 _BACKUP_RE，list_backups() 看不到它——
        #   檔案還在，但「還原編目」的清單裡永遠不會出現。
        stem = name[:-3]
        i = 2
        while _os.path.exists(str(BACKUP_DIR / f"{stem}_{i}.db")):
            i += 1
        name = f"{stem}_{i}.db"
        dest = BACKUP_DIR / name

    # ★ VACUUM INTO 不可以在交易中執行。走訪／探測途中呼叫的話一定要先收尾。
    try:
        if connect().in_transaction:
            return False, "目前有交易開著，這一刻不能備份（請在掃描前後做）", made
    except Exception:
        pass

    # 第二份放哪：設定裡的位置要核對過識別檔才算數（見 second_copy_target）。
    # 直接傳 second_copy_dir 進來的（測試、明確指定）照原樣用。
    if second_copy_dir is not None:
        where, why2, configured = str(second_copy_dir), "", str(second_copy_dir)
        if where.strip() and not _os.path.isdir(where):
            why2 = "missing"
        elif not where.strip():
            why2 = "none"
    else:
        where, why2, configured = second_copy_target()
    usable2 = bool(where.strip()) and not why2

    # 備份不會被自動刪掉（使用者的原則：沒有刪除），所以不要做重複的：
    # 「掃描前」那份跟上一次「掃描後」那份常常一模一樣。
    mark = _catalog_mark()
    if skip_if_unchanged and mark and mark == get_meta("backup_mark", ""):
        msg = "編目跟上一份備份一樣，這次不用再備份"
        # ★ 但上一份當時如果沒放成第二份（外接碟沒接上），現在接上了就補上。
        #   以前直接回報「不用再備份」——第二份就一直缺著，直到編目又有變化。
        last = get_meta("backup_mark_file", "")
        if last and usable2:
            src = BACKUP_DIR / last
            dst = _os.path.join(where, last)
            if src.is_file() and _os.path.exists(dst):
                # ★ v0.9.3：同名的檔案在，不代表那就是一份好的第二份
                #   （舊版在複製途中掉線，會留下一個只有前幾個位元組的同名檔）。
                #   這裡每次掃描開始都會走到，所以只比大小（殘檔一定比較小）；
                #   逐位元組比對留給「整理舊備份、要把本機這份移開」之前那一關。
                if _os.path.getsize(dst) != src.stat().st_size:
                    msg += (f"；上一份（{last}）在第二份的位置有一個同名、但內容不一樣的"
                            "檔案（可能是以前放到一半留下的）。程式不動它，"
                            "本機那份會一直留著；要讓它補上，把那個檔案改名或移走就好")
            elif src.is_file():
                ok2, d2 = _copy_verified(src, dst, expect_version)
                if ok2:
                    made.append(dst)
                    msg += f"；上一份（{last}）的第二份這次補上了：{where}"
                else:
                    msg += f"；上一份的第二份補不上：{d2}"
        elif last and why2 and why2 != "none":
            msg += _SECOND_WHY[why2].format(w=configured)
        return True, msg, made

    # 上一份（最新的）備份有幾筆——用來判斷「這份是不是突然變少了」
    prev = next((b for b in list_backups()), None)
    prev_counts = backup_counts(prev["path"]) if prev else None

    # ★ v0.9.3：先做到暫存檔，fsync、驗過，**才**改成正式檔名。
    #   以前直接 VACUUM INTO 正式檔名：做到一半斷電，備份資料夾裡就多一個
    #   打不開、卻有正式檔名的檔案——它會出現在還原清單的計算裡、佔掉
    #   「最近 N 份」的名額。現在正式檔名只會出現在驗過、確實寫到碟上的那一份。
    tmp = _tmp_name_for(dest)
    try:
        # 參數化：檔名可能含中文或空白，不要自己拼字串
        connect().execute("VACUUM INTO ?", (tmp,))
    except Exception as e:
        _discard_tmp(tmp)
        return False, f"備份失敗：{e}", made

    try:
        _fsync_file(tmp)           # 真的落到碟上，才算有這一份
    except OSError as e:
        _discard_tmp(tmp)
        return False, (f"備份寫進去了，但作業系統確認不了它真的寫到碟上（{e}），"
                       "所以這份不算數；你的編目本身沒有被動"), made
    ok, detail = verify_backup(tmp, expect_version)
    if not ok:
        # 這是程式自己剛剛做出來、而且打不開的複本——拿它還原只會失敗。
        # 留著的話，每次掃描都會多一份壞檔（每份跟整個編目一樣大）。
        # 你的編目本身（catalog.db）完全沒動。
        _discard_tmp(tmp)
        return False, (f"這次做出來的備份複本驗不過（{detail}），不能拿來還原，"
                       "所以不算數；你的編目本身沒有被動"), made
    try:
        _rename_no_clobber(tmp, dest)
    except OSError as e:
        _discard_tmp(tmp)
        return False, f"備份做好了，但改不成正式檔名（{e}），所以這份不算數", made
    made.append(str(dest))
    try:
        set_meta("backup_mark", mark)
        # 記下「這個編目狀態」對應的是哪一份——下次編目沒變、跳過備份時，
        # 如果這一份還沒有第二份，就知道要補哪一個檔案
        set_meta("backup_mark_file", dest.name)
    except Exception:
        pass

    # 第二份：放到別的地方（強烈建議是外接碟）。失敗不影響第一份。
    # ★ 不自己建資料夾、不覆蓋同名檔案（另一台電腦也可能放在這裡）：
    #   本機這份因此永遠不會被當成「已經搬過去」。
    if usable2:
        ok2, d2 = _copy_verified(dest, _os.path.join(where, name), expect_version)
        if ok2:
            made.append(_os.path.join(where, name))
            note2 = f"；第二份已放到 {where}"
        else:
            note2 = f"；第二份沒放成：{d2}"
    else:
        note2 = _SECOND_WHY.get(why2 or "none", _SECOND_WHY["none"]).format(w=configured)

    # ★ 這份比上一份少了碟或少了檔案 → 這次不整理舊備份。
    #
    # 程式裡沒有任何動作會讓 disk 或 file 表變少（消失的檔案只標記、
    # 封存只是換主人、停用只是改一欄），所以變少只有一種解釋：
    # 編目檔被防毒隔離、被 chkdsk 截斷、被誤刪之後換成了一份空的或舊的。
    # 那時候照常整理，就是**拿變少的新備份把好的舊備份一份一份擠走**。
    now_counts = backup_counts(dest)
    shrunk = bool(prev_counts and now_counts and (
        now_counts["disks"] < prev_counts["disks"]
        or now_counts["files"] < prev_counts["files"]))
    pruned = 0
    if shrunk:
        # ★ 只「這一次不搬動」不夠：下一次備份就會拿這份（少的）當比較基準，
        #   照常輪替，兩三次掃描之後完整的那幾份就被擠掉了。
        #   所以把上一份（最後一份完整的）直接改成永久保留。
        pinned_name = ""
        try:
            if prev is not None and not prev["keep"]:
                pinned_name = _os.path.basename(pin_backup(prev["path"]))
        except OSError:
            pinned_name = ""
        note3 = (f"；★ 這份比上一份少（碟 {prev_counts['disks']}→"
                 f"{now_counts['disks']}、檔案 {prev_counts['files']:,}→"
                 f"{now_counts['files']:,}），這次**不搬動**任何舊備份"
                 + (f"，並把上一份完整的改成永久保留（{pinned_name}）"
                    if pinned_name else ""))
    else:
        note3 = ""
        # 只有核對過的位置才算數；對不上就傳空字串 → 一份都不搬
        pruned = prune_backups(external_dir=where if usable2 else "")
    note3 += _space_note()
    return True, (f"已備份：{dest.name}（{detail}）"
                  + note2 + note3
                  + (f"；{pruned} 份舊的已經搬到外接碟（本機這份移開）"
                     if pruned else "")), made


def list_backups(folder=None) -> list[dict]:
    """列出備份，新到舊。只認 _BACKUP_RE 的檔名。"""
    import os as _os
    from .config import BACKUP_DIR
    base = str(folder) if folder is not None else str(BACKUP_DIR)
    out = []
    try:
        names = _os.listdir(base)
    except OSError:
        return out
    for n in names:
        m = _BACKUP_RE.match(n)
        if not m:
            continue
        p = _os.path.join(base, n)
        try:
            stt = _os.stat(p)
        except OSError:
            continue
        out.append({"name": n, "path": p, "size": stt.st_size,
                    "mtime": stt.st_mtime,
                    "stamp": m.group(1) + m.group(2),
                    "month": m.group(1)[:6],      # YYYYMM
                    "keep": bool(m.group(3))})
    # 排序靠檔名裡的時間戳，不是整個檔名（標記不同不該影響先後）
    out.sort(key=lambda r: (r["stamp"], r["name"]), reverse=True)
    return out


def _external_copy_ok(local: dict, external_dir: str) -> bool:
    """外接碟上有沒有一份跟本機這份**逐位元組相同**、而且打得開的副本。

    「搬」＝複製過去 + 確認那邊的跟這邊的一模一樣 + 才把這邊的移開。
    只比檔名和大小不夠：外接碟放久了會有壞軌、位元衰減，檔案大小不會變，
    內容卻已經不對了——那時候把本機這份移開，就只剩一份壞的。
    每份最多比一次（比過、一樣，本機這份就移開了），所以不貴。
    """
    import os as _os
    if not external_dir or not str(external_dir).strip():
        return False
    q = _os.path.join(str(external_dir), local["name"])
    try:
        if not _os.path.isfile(q) or _os.path.getsize(q) != local["size"]:
            return False
    except OSError:
        return False
    # ★ 自己逐塊讀來比，不用 filecmp：filecmp 會把「上一次比的結果」快取起來，
    #   檔案大小與時間沒變就直接回答——外接碟上的位元衰減剛好就是
    #   「大小與時間沒變、內容壞了」。
    if not _same_bytes(local["path"], q):
        return False
    # 移開本機這份之前的最後一關：外接碟那份用 SQLite 自己打開、完整檢查一次
    ver, problem = probe_catalog(q)
    if problem is not None or ver is None:
        return False
    return verify_backup(q, ver)[0]


def prune_backups(keep_recent: int | None = None, folder=None,
                  external_dir: str | None = None) -> int:
    """整理本機的舊備份。**不刪任何「唯一的一份」。**

    使用者的原則：所有動作都是移動和複製，沒有刪除。所以這裡做的是「搬」：
      * 保留規則以外的舊備份，**只有**在外接碟（backup.second_copy_dir）上
        已經有一份同名、同大小、打得開的副本時，才把本機這份移開——
        等於「移動到外接碟」的最後一步
      * 沒有外接碟的副本 → 一律留著（佔太多空間時 backup_catalog 會提醒）
      * 外接碟上的檔案，程式**永遠不碰**（可能有別台電腦的備份放在一起）

    永遠留在本機的：
      * 標了 KEEP 的（封存、升級、還原之前做的）
      * 最近 keep_recent 份
      * **每個月最新的一份**——「上個月那份」常常是「我什麼時候弄丟這批
        檔案的」唯一線索
    只看符合 _BACKUP_RE 的檔名，其他檔案一律不碰。
    回傳「搬走」的份數。
    """
    import os as _os
    keep = int(keep_recent if keep_recent is not None
               else (_backup_cfg().get("keep_recent") or 6))
    if external_dir is None:
        # 設定裡的位置要核對過識別檔才算數：對不上的地方（別顆碟剛好有同名資料夾）
        # 不可以被當成「已經安全搬過去」而把本機的副本移開
        external_dir = second_copy_target()[0]
    rows = list_backups(folder)                    # 已經是新到舊
    rotating = [r for r in rows if not r["keep"]]
    protect = {r["path"] for r in rows if r["keep"]}
    protect |= {r["path"] for r in rotating[:max(1, keep)]}
    seen_month: set[str] = set()
    for r in rotating:                             # 新到舊 → 每個月第一個就是最新的
        if r["month"] not in seen_month:
            seen_month.add(r["month"])
            protect.add(r["path"])
    n = 0
    for r in rotating:
        if r["path"] in protect:
            continue
        if not _external_copy_ok(r, external_dir):
            continue                               # 唯一的一份：不動
        try:
            _os.remove(r["path"])
            n += 1
        except OSError:
            pass
    return n


def _space_note() -> str:
    """本機備份太佔空間時提醒。程式不會自己刪，所以要讓使用者知道。"""
    import os as _os
    import shutil as _sh
    from .config import BACKUP_DIR
    try:
        total = sum(b["size"] for b in list_backups())
        free = _sh.disk_usage(str(BACKUP_DIR)).free
    except OSError:
        return ""
    gib = 1024 ** 3
    if total > 20 * gib or free < 5 * gib:
        return (f"；★ 本機的編目備份共 {total / gib:.1f} GB、這顆碟只剩 "
                f"{free / gib:.1f} GB。程式不會自己刪備份——"
                "請在設定裡指定第二份的位置（外接碟），舊的會自動搬過去；"
                "或自己把 data\\backups 裡舊的搬走")
    return ""


def pin_backup(path) -> str:
    """把一份一般備份改成永久保留（檔名加上 _KEEP）。回傳新路徑。"""
    import os as _os
    p = str(path)
    d, n = _os.path.split(p)
    m = _BACKUP_RE.match(n)
    if not m or m.group(3):
        return p
    new = f"catalog_{m.group(1)}_{m.group(2)}_KEEP{m.group(4) or ''}.db"
    q = _os.path.join(d, new)
    if _os.path.exists(q):
        return p
    _os.replace(p, q)
    return q


# ---------------------------------------------------------------- 開機檢查與還原
def startup_check() -> dict:
    """開程式時先看一眼編目檔的狀況。**不建立、不修改任何東西。**

    回傳 {"state": ..., ...}：
      ok          正常
      fresh       沒有編目也沒有備份 → 第一次使用
      lost        沒有編目（或是 0 位元組），**但有備份** → 編目不見了
      corrupt     編目檔在，但不是一個能用的資料庫（被截斷、寫壞）
      unavailable 編目檔在，但這一刻打不開（被鎖住、在雲端還沒下載、權限）
      empty       編目打得開、裡面卻一顆碟都沒有，而備份裡有東西
                  （例如被另一份空的編目蓋掉了）
      newer       編目是新版程式建的
    """
    import os as _os
    from .config import DB_PATH as _DB
    p = str(_DB)
    exists = _os.path.isfile(p)
    size = _os.path.getsize(p) if exists else 0
    backups = list_backups()
    if exists and size > 0:
        ver, problem = probe_catalog(p)
        if problem == "unavailable":
            # 不是壞掉，是「這一刻打不開」。絕對不可以走還原
            # （還原會把這份——很可能是最新、最好的一份——移開）。
            return {"state": "unavailable", "size": size}
        if problem == "corrupt":
            # ★ 檔案在、也不是 0 位元組，卻不是一個能用的資料庫：
            #   多半是 chkdsk 截斷、系統碟壞軌、被別的程式寫壞。
            #   以前會直接在 connect() 丟例外讓程式開不起來，使用者最可能的
            #   反應是把它刪掉——那之後的自動備份就會開始輪替掉好的舊備份。
            return {"state": "corrupt", "size": size, "backups": backups}
        if ver is not None and ver > SCHEMA_VERSION:
            return {"state": "newer", "version": ver}
        if backups and _looks_replaced_by_empty(p, backups):
            return {"state": "empty", "version": ver, "backups": backups}
        return {"state": "ok", "version": ver}
    if backups:
        return {"state": "lost", "exists": exists, "size": size,
                "backups": backups}
    return {"state": "fresh"}


def _looks_replaced_by_empty(path, backups) -> bool:
    """編目打得開但一顆碟都沒有，而最新的備份裡有碟 → 很可能被一份空的蓋掉了。

    程式裡沒有刪碟的功能，所以正常用不會走到這裡。使用者在這個畫面選了
    「保持空的（我是故意重新開始的）」之後，會記下 meta 'emptied_by_user'，就不再問。
    """
    try:
        c = _ro_connect(path)
        try:
            n_disk = c.execute("SELECT COUNT(*) FROM disk").fetchone()[0]
            try:
                marked = c.execute("SELECT value FROM meta WHERE"
                                   " key='emptied_by_user'").fetchone()
            except sqlite3.OperationalError:
                marked = None
        finally:
            c.close()
    except Exception:
        return False                     # 連 disk 表都沒有：交給 init_db
    if n_disk or marked:
        return False
    for b in backups[:3]:
        cnt = backup_counts(b["path"])
        if cnt and cnt["disks"] > 0:
            return True
    return False


def keep_aside(reason: str) -> list[str]:
    """把現在的編目（連同 -wal / -shm）**移到備份資料夾**，標成永久保留。

    還原之前、或編目不見了但 WAL 還在時用。移過去而不是刪：
      * 壞掉的那份，之後可能有辦法救
      * 「打不開」有時候只是一時的，那一份可能才是最新的
      * 孤立的 -wal 裡可能有最後幾分鐘的寫入；讓新的空編目接手的話，
        SQLite 會把它清掉
    回傳搬過去的檔案路徑。
    """
    import os as _os
    from .config import BACKUP_DIR, DB_PATH as _DB
    _os.makedirs(str(BACKUP_DIR), exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "".join(ch for ch in reason if ch.isascii() and
                  (ch.isalnum() or ch in "-_"))[:24] or "aside"
    base = BACKUP_DIR / f"catalog_{stamp}_KEEP_{tag}.db"
    i = 2
    while _os.path.exists(str(base)):
        base = BACKUP_DIR / f"catalog_{stamp}_KEEP_{tag}-{i}.db"
        i += 1
    # ★ 全有或全無（v0.9.2）。三個檔案是一組：catalog.db 沒有它的 -wal，
    #   最後幾分鐘的寫入就不見了；-wal 單獨留在原處，下一份編目會把它套錯檔案。
    #   以前是一個一個移，第二個（-wal 被防毒或別的程式鎖住）失敗時，
    #   catalog.db 已經移走、-wal/-shm 還在原處——一組被拆成兩半。
    #   現在任何一個移不動，就把已經移過去的搬回原位，再把錯誤往外丟。
    moved: list[tuple[str, str]] = []
    try:
        for suffix in ("", "-wal", "-shm"):
            cur = str(_DB) + suffix
            if _os.path.exists(cur):
                dest = str(base) + suffix
                _os.replace(cur, dest)
                moved.append((cur, dest))
    except OSError:
        for cur, dest in reversed(moved):
            try:
                if not _os.path.exists(cur):
                    _os.replace(dest, cur)
            except OSError:
                pass
        raise
    return [dest for _cur, dest in moved]


def restore_backup(path) -> tuple[bool, str]:
    """把一份備份放回成現在的編目。

    ★ 現在的編目（如果有）**不刪**：連同 -wal / -shm 一起移到備份資料夾，
      標成永久保留（留著舊的 WAL 的話，SQLite 會把它套用到還原回來的檔案上，
      等於還原到一半）。移過去的那份會出現在備份清單裡，之後也還原得回來。
    ★ 先複製到暫存檔、驗過，再一次換上去。複製到一半失敗（系統碟滿了）時，
      原本的編目會搬回來，不會留下一份半截的編目。
    """
    import os as _os
    from .config import DB_PATH as _DB
    ver, problem = probe_catalog(path)
    if ver is None:
        return False, "這份備份打不開"
    if ver > SCHEMA_VERSION:
        return False, f"這份備份是新版程式做的（v{ver}），這個版本不能用"
    ok, detail = verify_backup(path, ver)
    if not ok:
        return False, "這份備份驗不過：" + detail
    close()
    tmp = str(_DB) + ".restoring"
    try:
        if _os.path.exists(tmp):
            _os.remove(tmp)
        _copy_bytes(path, tmp)             # 從唯讀的備份還原，換上去的編目也要寫得進去
        # 換上去之前確定它真的寫到碟上了（v0.9.3）：換上去之後才斷電的話，
        # 正式的 catalog.db 會是一份還沒落地的檔案
        _fsync_file(tmp)
        ok2, d2 = verify_backup(tmp, ver)
        if not ok2:
            raise OSError("複製過來的檔案驗不過：" + d2)
    except Exception as e:
        try:
            if _os.path.exists(tmp):
                _os.remove(tmp)
        except OSError:
            pass
        return False, f"還原失敗，現在的編目沒有動：{e}"
    try:
        moved = keep_aside("before-restore")
    except Exception as e:
        try:
            _os.remove(tmp)
        except OSError:
            pass
        return False, f"現在的編目移不開，所以沒有還原：{e}"
    try:
        _os.replace(tmp, str(_DB))
    except Exception as e:
        # 換不上去 → 把原本的搬回來
        for m in moved:
            suffix = next((x for x in ("-wal", "-shm") if m.endswith(".db" + x)), "")
            try:
                _os.replace(m, str(_DB) + suffix)
            except OSError:
                pass
        return False, f"還原失敗，原本的編目已經搬回去：{e}"
    return True, (f"已還原（{detail}）"
                  + (f"；原本的編目移到備份資料夾（永久保留）："
                     f"{_os.path.basename(moved[0])}" if moved else ""))
