"""縮圖／影片聯絡表。

規格 §1 ①：抽縮圖存到本機，②階段本地 VLM 看縮圖產簡述，
按下分配前影像不出本機（§12 隱私）。所以縮圖一律存在 data/thumbs。

圖片走 Pillow；影片走 ffmpeg 抽數張再拼成聯絡表。
"""
from __future__ import annotations

import os
import tempfile

from .. import tools
from ..config import THUMB_DIR, load_settings, long_path

# Pillow 預設 89MP 就丟 DecompressionBombError（防惡意圖片的 DoS 保護）。
# 這支程式讀的是使用者自己的照片碟，沒有攻擊者；而掃描器會把「縮圖失敗」
# 當成探測不完整標成 partial，於是一張大圖（全景照、掃描的老照片、
# 大張 TIFF）會讓這顆碟**永遠**回不到「已完成」，每次補探測都再失敗一次。
# 拉高到 500MP：正常照片都過得去，真正誇張的仍然擋得住。
_PIXEL_LIMIT = 500_000_000
try:
    from PIL import Image as _Img
    if (_Img.MAX_IMAGE_PIXELS or 0) < _PIXEL_LIMIT:
        _Img.MAX_IMAGE_PIXELS = _PIXEL_LIMIT
except Exception:
    pass

# 超過上限的圖片回這個，呼叫端要當成「刻意跳過」而不是「失敗」——
# 失敗會一直重試，跳過不會。
SKIP = "skip"


def thumb_path_for(disk_id: int, file_id: int) -> str:
    sub = THUMB_DIR / str(disk_id) / f"{file_id // 1000:04d}"
    sub.mkdir(parents=True, exist_ok=True)
    return str(sub / f"{file_id}.jpg")


def rel_thumb(abs_path: str) -> str:
    try:
        return os.path.relpath(abs_path, THUMB_DIR).replace("\\", "/")
    except Exception:
        return abs_path


# ---------------------------------------------------------------- 圖片
def image_thumb(src: str, dst: str) -> bool:
    if not tools.have_pillow():
        return False
    try:
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            pass

        cfg = load_settings()["thumbs"]
        edge = int(cfg.get("max_edge", 512))
        quality = int(cfg.get("jpeg_quality", 78))

        with Image.open(long_path(src)) as im:
            # draft() 讓 JPEG 直接以 1/2、1/4、1/8 解碼，大圖省下大量記憶體與時間。
            # 不是 JPEG 的格式會自己忽略這個呼叫。
            try:
                im.draft("RGB", (edge, edge))
            except Exception:
                pass
            im = ImageOps.exif_transpose(im)
            im.thumbnail((edge, edge))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.save(long_path(dst), "JPEG", quality=quality, optimize=True)
        return True
    except Exception as e:
        # 大到連拉高後的上限都擋不住 → 這張本來就不該做縮圖，
        # 回 SKIP 讓呼叫端別把它當成「待修復的失敗」而無限重試。
        if type(e).__name__ in ("DecompressionBombError", "DecompressionBombWarning"):
            return SKIP
        return False


# ---------------------------------------------------------------- 影片
def video_thumb(src: str, dst: str, duration_sec: float | None) -> bool:
    exe = tools.find("ffmpeg")
    if not exe:
        return False
    cfg = load_settings()["thumbs"]
    frames = max(1, int(cfg.get("video_frames", 4)))
    edge = int(cfg.get("max_edge", 512))
    quality = int(cfg.get("jpeg_quality", 78))

    # 沒有時長就只抓一張（開頭稍後一點，避開黑畫面）
    if not duration_sec or duration_sec <= 2:
        stamps = [1.0]
    else:
        # 平均分佈，避開頭尾片頭片尾
        stamps = [duration_sec * (i + 1) / (frames + 1) for i in range(frames)]

    tmpdir = tempfile.mkdtemp(prefix="dothumb_")
    shots: list[str] = []
    try:
        for i, ts in enumerate(stamps):
            out = os.path.join(tmpdir, f"{i}.jpg")
            code, _o, _e = tools.run(
                [exe, "-hide_banner", "-loglevel", "error",
                 "-ss", f"{max(0.0, ts):.2f}", "-i", long_path(src),
                 "-frames:v", "1",
                 "-vf", f"scale='min({edge},iw)':-2",
                 "-q:v", "4", "-y", out],
                timeout=60)
            if code == 0 and os.path.isfile(out) and os.path.getsize(out) > 0:
                shots.append(out)

        if not shots:
            return False
        if len(shots) == 1 or not tools.have_pillow():
            _copy(shots[0], dst)
            return True
        return _tile(shots, dst, edge, quality)
    except Exception:
        return False
    finally:
        _rmtree(tmpdir)


def _tile(shots: list[str], dst: str, edge: int, quality: int) -> bool:
    """把數張抽出來的影格拼成聯絡表。

    每張圖都用 with 開啟後立刻複製成記憶體影像再關檔。
    舊寫法是 `Image.open(p).convert("RGB")` —— 那個 open 出來的物件
    當場就沒有人持有了，底層檔案 handle 要等垃圾回收才關；
    中途丟例外的話前面幾張也一起懸著。CPython 的參考計數通常會馬上收掉，
    但這種寫法不該留著，而且會噴 ResourceWarning。
    """
    ims = []
    sheet = None
    try:
        from PIL import Image
        for p in shots:
            with Image.open(p) as src:
                ims.append(src.convert("RGB"))   # convert 會產生新影像，來源當場關檔
        if not ims:
            return False
        n = len(ims)
        cols = 2 if n <= 4 else 3
        rows = (n + cols - 1) // cols
        cw = max(i.width for i in ims)
        ch = max(i.height for i in ims)
        gap = 4
        sheet = Image.new("RGB",
                          (cols * cw + (cols - 1) * gap,
                           rows * ch + (rows - 1) * gap),
                          (16, 16, 16))
        for idx, im in enumerate(ims):
            r, c = divmod(idx, cols)
            sheet.paste(im, (c * (cw + gap), r * (ch + gap)))
        sheet.thumbnail((edge * 2, edge * 2))
        sheet.save(long_path(dst), "JPEG", quality=quality, optimize=True)
        return True
    except Exception:
        return False
    finally:
        # 不管成功失敗，開過的影像一律收乾淨
        for im in ims:
            try:
                im.close()
            except Exception:
                pass
        if sheet is not None:
            try:
                sheet.close()
            except Exception:
                pass


def _copy(src: str, dst: str) -> None:
    import shutil
    shutil.copyfile(src, long_path(dst))


def _rmtree(p: str) -> None:
    import shutil
    try:
        shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass
