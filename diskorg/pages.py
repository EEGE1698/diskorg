"""三層選單：每一頁最多三項、0 返回、Q 離開（清單挑選不算）。動作都在 app.py。"""
from __future__ import annotations

from . import arrive, disks, nav, ui

Item = nav.Item

# 功能在哪裡。畫面上提到位置一律從這裡拿，選單搬家時提示才不會指錯地方。
WHERE = {
    "disk": "已建檔的硬碟 → 選這顆",
    "scan": "已建檔的硬碟 → 選這顆 → 更新掃描",
    "add": "新增硬碟",
    "status": "已建檔的硬碟 → 全部硬碟 → 編目總覽",
    "backup2": "其他 → 備份與還原 → 第二份備份放哪裡",
    "restore": "其他 → 備份與還原 → 還原",
    "health": "其他 → 紀錄 → 全部健檢",
    "disputes": "其他 → 紀錄 → 重複與風險清單 → 爭議區",
    "env": "其他 → 設定 → 外部工具",
    "advanced": "其他 → 設定 → 進階",
}


def _app():
    from . import app
    return app


def _menu(title, items, **kw):
    """點了會再打開一頁的項目。"""
    return lambda: nav.run(title, items, **kw)


# ---------------------------------------------------------------- 已建檔的硬碟
def disks_page() -> None:
    app = _app()
    while True:
        rows = disks.list_disks(active_only=False)
        rows.sort(key=lambda d: d["scan_state"] == "archived")      # 封存的舊清單排最後
        if not rows:
            ui.info("還沒有建檔的硬碟。接上硬碟就會自動辨識，或到「新增硬碟」。")
            ui.pause()
            return
        online, unsure = app._online_maps(force=True)
        app._online_warn()
        labels = []
        for d in rows:
            did = d["disk_id"]
            where = ("接著" if did in online else "無法確定" if did in unsure else "沒接上")
            when = arrive.scan_date(d["scan_completed_at"])
            state = "尚未掃描" if d["scan_state"] in (None, "never") else (
                f"上次掃描 {when}" if when else app.scanner.state_label(d["scan_state"]))
            if d["scan_state"] == "archived":
                where, state = "", "封存的舊清單"
            labels.append(f"{ui.pad(ui.clip(ui.printable(d['nickname']), 20), 20)} "
                          f"{ui.pad(where, 8)} {state}" + ("" if d["active"] else "  已停用"))
        n = nav.pick("已建檔的硬碟 —— 選一顆，或選最後一項看全部", labels + ["全部硬碟"])
        if n is None:
            return
        if n > len(rows):
            all_disks_page()
        else:
            disk_page(rows[n - 1]["disk_id"])


def disk_page(disk_id: int) -> None:
    def status():
        d = disks.get_disk(disk_id)
        st = disks.disk_stats(disk_id)
        when = arrive.scan_date(d["scan_completed_at"])
        lines = [f"容量 {ui.fmt_size(d['capacity_bytes'])}，已編目 {st['files']:,} 個檔案"
                 + (f"，上次掃描 {when}" if when else "")]
        if not d["active"]:
            lines.append("已停用")
        elif d["scan_state"] not in (None, "never", "done"):
            lines.append(f"上次的狀態：{_app().scanner.state_label(d['scan_state'])}")
        return lines

    nav.run(disks.get_disk(disk_id)["nickname"], [
        Item("彙整匯出", lambda: disk_export_page(disk_id)),
        Item("更新掃描", lambda: disk_scan_page(disk_id)),
        Item("硬碟資料", lambda: disk_data_page(disk_id), "名稱與備註、健檢、停用"),
    ], status=status)


def disk_export_page(disk_id: int) -> None:
    app = _app()
    nav.run(f"{disks.get_disk(disk_id)['nickname']} → 彙整匯出", [
        Item("單顆清單檔", lambda: app._export_list(disk_id), "JSONL，編目壞了可以靠它重建"),
        Item("CSV", lambda: app._export_csv(disk_id), "只有這顆，用試算表打開"),
        Item("開啟匯出資料夾", app._open_exports),
    ])


def _online(disk_id: int):
    """這顆現在接在哪。沒接上、停用、或無法確定是不是它，就說明原因並回 None。"""
    known, _unknown, suspect = disks.match_online()
    for d, v in known:
        if d["disk_id"] == disk_id:
            if d["active"]:
                return d, v
            ui.warn("這顆已停用。要掃描請先到「硬碟資料」重新啟用。")
            ui.pause()
            return None
    why = next((w for d, _v, w in suspect if d["disk_id"] == disk_id), "")
    if why:
        ui.warn(f"接著的硬碟像這顆，但無法確定，所以不能掃：{why}")
        ui.info("回首頁把它拔掉再接上，辨識時可以選「是同一顆」或「是新的硬碟」。")
    else:
        ui.warn("這顆現在沒接上，請先接上硬碟。")
    ui.pause()
    return None


def disk_scan_page(disk_id: int) -> None:
    app = _app()
    if _online(disk_id) is None:
        return

    def do(fn):
        def go():
            # 停在選單的時候可能換了一顆：真的要做之前再確認一次
            found = _online(disk_id)
            if found is not None:
                fn(*found)
        return go

    nav.run(f"{disks.get_disk(disk_id)['nickname']} → 更新掃描", [
        Item("更新變動", do(app._scan_then_next), "只補新增、有變動、上次沒掃完的"),
        Item("完整重掃", do(lambda d, v: app._after_scan(disk_id, v, app._full_rescan(d, v))),
             "舊清單先封存，不會刪"),
        Item("其他掃描方式", _menu("其他掃描方式", [
            Item("分段掃描", _menu("分段掃描", [
                Item("只走訪目錄", do(lambda d, v: app._scan_mode(d, v, "walk")),
                     "快，先知道有多少檔案"),
                Item("只補探測", do(lambda d, v: app._scan_mode(d, v, "probe")),
                     "走訪過的檔案繼續讀內容"),
            ])),
            Item("測速", do(app._speed_test), "只讀 20 個檔案，估要多久"),
            Item("重新讀取內容", do(lambda d, _v: app._reprobe(d)),
                 "裝了新工具，或想確認內容沒被換過"),
        ])),
    ])


def disk_data_page(disk_id: int) -> None:
    app = _app()

    def items():
        d = disks.get_disk(disk_id)
        return [
            Item("名稱與備註", _menu("名稱與備註", [
                Item("名稱", lambda: app._edit_name(disk_id)),
                Item("備註", lambda: app._edit_notes(disk_id)),
                Item("分類與型式", _menu("分類與型式", [
                    Item("歸哪一池", lambda: app._edit_pool(disk_id)),
                    Item("碟片型式", lambda: app._edit_media(disk_id)),
                    Item("是不是隨身碟", lambda: app._edit_portable(disk_id)),
                ])),
            ], status=status)),
            Item("健檢", _menu("健檢", [
                Item("現在健檢", lambda: app._health_check_one(disk_id)),
                Item("歷史紀錄", lambda: app._health_history(disk_id)),
                Item("讀不出來的檔案", lambda: app._health_read_errors(disk_id)),
            ]), app.hverdict.label(d["health_verdict"])),
            Item("停用" if d["active"] else "重新啟用", lambda: app._toggle_disk(disk_id)),
        ]

    def status():
        d = disks.get_disk(disk_id)
        return [f"名稱 {d['nickname']}　備註 {d['notes'] or '（無）'}",
                f"分類 {disks.POOLS.get(d['pool'], d['pool'])}　碟片型式 {d['media_type']}　"
                f"隨身碟 {'是' if d['is_portable'] else '否'}",
                f"檔案系統 {d['filesystem'] or '未知'}　容量 {ui.fmt_size(d['capacity_bytes'])}"]

    nav.run("硬碟資料", items, status=status)


def all_disks_page() -> None:
    app = _app()

    def overview():
        app._refresh_capacity()
        app._show_disk_table()
        app.menu_status()

    nav.run("全部硬碟", [
        Item("彙整匯出", _menu("全部硬碟 → 彙整匯出", [
            Item("HTML 總覽報表", app._export_html, "用瀏覽器看"),
            Item("CSV", app._export_csv, "硬碟、檔案、資料夾、壓縮檔清單"),
            Item("開啟匯出資料夾", app._open_exports),
        ])),
        Item("更新掃描", app._scan_all, "依序掃所有接著的"),
        Item("編目總覽", overview, "容量、檔案類型、不完整的硬碟"),
    ])


# ---------------------------------------------------------------- 新增硬碟
def _pick_new():
    """挑一顆接著但還沒建檔的。"""
    _known, unknown, suspect = disks.match_online()
    for d, v, _why in suspect:
        ui.info(f"{v.mount} 像「{d['nickname']}」但無法確定，回首頁辨識時再選。")
    if not unknown:
        ui.info("沒有還沒建檔的硬碟。")
        ui.pause()
        return None
    n = nav.pick("要新增哪一顆？", [
        v.describe() + ("  ※這是系統碟（電腦本身）" if disks.is_system_volume(v) else
                        "  ※不是實體硬碟，掃描可能會把雲端檔案都抓下來"
                        if v.extra.get("disk_number") is None else "") for v in unknown])
    if n is None:
        return None
    v = unknown[n - 1]
    if disks.is_system_volume(v) or v.extra.get("disk_number") is None:
        ui.warn("這是系統碟（電腦本身）。" if disks.is_system_volume(v) else
                "這不是實體硬碟（可能是雲端或網路磁碟機），掃描會讀取每一個檔案，"
                "雲端檔案會因此全部下載。")
        if not ui.ask_yes_no("還是要新增它嗎？", default=False):
            return None
    return v


def add_page() -> None:
    app = _app()

    def add_and_scan():
        v = _pick_new()
        if v is None or not app._still_same(v):
            return
        d = app._quick_register(v)
        if d is not None and app._still_same(v):
            app._scan_then_next(d, v)

    nav.run("新增硬碟", [
        Item("新增並掃描", add_and_scan),
        Item("僅建檔，稍後掃描", _menu("僅建檔", [
            Item("現在接著的", app._detect_and_register),
            Item("現在沒接上的", app._manual_add, "先把名字和容量記下來"),
        ])),
        Item("接回原有建檔", app._rebind, "格式化過、或先手動建檔的"),
    ])


# ---------------------------------------------------------------- 其他
def other_page() -> None:
    app = _app()

    def health_overview():
        app._show_health_overview()
        app._health_explain()

    nav.run("其他", [
        Item("備份與還原", _menu("備份與還原", [
            Item("立即備份", app._do_backup),
            Item("還原", app._do_restore, "現在這份會先移到備份資料夾"),
            Item("第二份備份放哪裡", app._choose_second_copy),
        ])),
        Item("紀錄", _menu("紀錄", [
            Item("健康與錯誤紀錄", _menu("健康與錯誤紀錄", [
                Item("健檢總覽與數字說明", health_overview),
                Item("Windows 磁碟錯誤", app._health_events),
                Item("讀不出來的檔案", app._health_read_errors),
            ])),
            Item("全部健檢", app._health_check_all, "現在接著的每一顆"),
            Item("重複與風險清單", _menu("重複與風險清單", [
                Item("爭議區", app.menu_disputes, "重複、有疑慮、要你決定的"),
                Item("風險盤點", app._health_risk, "重要資料有沒有放在建議備份的碟上"),
            ])),
        ]), "健康與錯誤、重複與風險"),
        Item("設定", _menu("設定", [
            Item("整理規則", app.menu_rules),
            Item("外部工具", app.menu_env, "檢查和安裝"),
            Item("進階", _menu("進階", [
                Item("掃描讀取的內容", _menu("掃描讀取的內容", [
                    Item("縮圖開關", app._set_thumb),
                    Item("縮圖尺寸", app._set_thumb_size),
                    Item("各項探測開關", app._set_probes),
                ])),
                Item("存檔與線索", _menu("存檔與線索", [
                    Item("每幾筆存檔一次", app._set_commit),
                    Item("重新萃取分類線索", app._do_resignal, "程式更新後用，不必重接硬碟"),
                ])),
                Item("設定檔", _menu("設定檔", [
                    Item("用記事本編輯", lambda: app._open_editor(app.SETTINGS_PATH)),
                    Item("還原預設值", app._reset_settings),
                ])),
            ], status=lambda: app._settings_table() or ())),
        ]), "整理規則、外部工具、進階"),
    ])
