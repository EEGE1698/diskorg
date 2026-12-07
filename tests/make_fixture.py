"""產生測試用的假硬碟內容，用來驗證掃描器（開發用，不會給使用者跑）。"""
import os
import shutil
import subprocess
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402

ROOT = sys.argv[1] if len(sys.argv) > 1 else _bootstrap.fixture_path("testdisk")

# ★ 這支會先把目標資料夾**整個清空**再重建。
#   以前它對任何給它的路徑都照做（rmtree + ignore_errors），而 README 有提到它。
#   打錯一個參數（py tests\make_fixture.py D:\照片）就是整個資料夾消失。
#   所以只准在測試沙盒裡動手。
if not _bootstrap.inside_sandbox(ROOT):
    raise SystemExit(f"拒絕：make_fixture.py 只會在測試沙盒裡建假碟"
                     f"（{_bootstrap.SANDBOX}），不會碰 {ROOT}")


def sh(cmd):
    """跑外部工具（ffmpeg／exiftool／7z）。沒裝就跳過這一個檔案，不可以整個崩掉。

    ★ 以前 check=False 以為就不會失敗，但工具根本不存在時 subprocess.run 丟的是
      FileNotFoundError——假碟建到「影片」那一層就停了，後面的「照片」「文件」
      全部沒有，而 ensure_fixture() 只看資料夾是不是空的，於是 smoke.py 走訪 0 筆、
      smoke2.py 找不到「文件」。兩份外部審查都在沒裝 ffmpeg 的環境撞到這個。
    """
    try:
        subprocess.run(cmd, check=False, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  （{cmd[0]} 不能用，跳過：{type(e).__name__}）")


def mk(p):
    os.makedirs(p, exist_ok=True)
    return p


# 先拿掉「建完了」的記號（沙盒裡的檔案），再清空重建：建到一半崩掉的話，
# 記號不在，ensure_fixture() 下次就會重建，不會拿半套的去跑
if os.path.exists(_bootstrap.fixture_marker(ROOT)):
    os.remove(_bootstrap.fixture_marker(ROOT))
shutil.rmtree(ROOT, ignore_errors=True)
mk(ROOT)

# --- 影片（含音軌與字幕軌）
vdir = mk(f"{ROOT}/影片/電影")
sh(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=6",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
    f"{vdir}/電影範例_1080p.mp4"])
sh(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3",
    "-c:v", "libx264", "-preset", "ultrafast",
    f"{ROOT}/影片/短片 亂碼檔名 ¥†ø.mkv"])

# --- 照片（有 EXIF / 無 EXIF）
pdir = mk(f"{ROOT}/照片/2024/03")
from PIL import Image
img = Image.new("RGB", (1200, 800), (120, 160, 200))
img.save(f"{pdir}/DSC_0001.jpg", quality=90)
img.save(f"{ROOT}/照片/網路抓的圖.png")
# 用 exiftool 寫入相機資訊，模擬「自己拍的」
sh(["exiftool", "-overwrite_original",
    "-Make=NIKON CORPORATION", "-Model=NIKON D750",
    "-LensModel=24-70mm f/2.8", "-DateTimeOriginal=2024:03:15 14:22:01",
    "-GPSLatitude=25.033", "-GPSLatitudeRef=N",
    "-GPSLongitude=121.565", "-GPSLongitudeRef=E",
    f"{pdir}/DSC_0001.jpg"])

# --- 文件（OOXML 內嵌作者）
ddir = mk(f"{ROOT}/文件/報告")
docx = f"{ddir}/年度報告.docx"
with zipfile.ZipFile(docx, "w") as z:
    z.writestr("[Content_Types].xml",
               '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
               'package/2006/content-types"/>')
    z.writestr("docProps/core.xml",
               '<?xml version="1.0"?><cp:coreProperties '
               'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
               'xmlns:dc="http://purl.org/dc/elements/1.1/">'
               '<dc:title>年度報告</dc:title><dc:creator>王小明</dc:creator>'
               '<cp:lastModifiedBy>王小明</cp:lastModifiedBy>'
               '<dcterms:created xmlns:dcterms="http://purl.org/dc/terms/">'
               '2024-01-05T09:00:00Z</dcterms:created></cp:coreProperties>')
    z.writestr("docProps/app.xml",
               '<?xml version="1.0"?><Properties xmlns="http://schemas.openxmlformats.org/'
               'officeDocument/2006/extended-properties">'
               '<Application>Microsoft Word</Application><Company>某某公司</Company>'
               '<Pages>12</Pages></Properties>')
    z.writestr("word/document.xml", "<document/>")

with open(f"{ddir}/筆記.txt", "w", encoding="utf-8") as f:
    f.write("測試文字檔\n" * 200)

# --- 壓縮檔：一顆碟存壓縮檔，另一處存解壓資料夾（測 §7 的情境）
srcdir = mk(f"{ROOT}/解壓後的資料夾/相簿2023")
for i in range(5):
    with open(f"{srcdir}/pic_{i}.txt", "w", encoding="utf-8") as f:
        f.write(f"content-{i}\n" * (i + 1) * 10)

adir = mk(f"{ROOT}/壓縮檔")
with zipfile.ZipFile(f"{adir}/相簿2023.zip", "w") as z:
    for i in range(5):
        z.write(f"{srcdir}/pic_{i}.txt", f"相簿2023/pic_{i}.txt")
sh(["7z", "a", "-y", f"{adir}/相簿2023.7z", f"{srcdir}/."])

# --- 重複檔案（跨資料夾）
mk(f"{ROOT}/備份區")
shutil.copyfile(f"{ddir}/筆記.txt", f"{ROOT}/備份區/筆記 - 複製.txt")
if os.path.exists(f"{vdir}/電影範例_1080p.mp4"):          # 沒有 ffmpeg 就沒有這支
    shutil.copyfile(f"{vdir}/電影範例_1080p.mp4", f"{ROOT}/備份區/電影範例_1080p.mp4")

# --- 專案資料夾
projdir = mk(f"{ROOT}/專案/婚禮剪輯")
open(f"{projdir}/婚禮.prproj", "wb").write(b"\x00" * 4096)
open(f"{projdir}/素材說明.txt", "w").write("素材")

# --- 深路徑 + 中文
deep = ROOT
for part in ["很深的資料夾", "第二層目錄名稱有點長", "第三層目錄名稱也有點長",
             "第四層", "第五層"]:
    deep = mk(os.path.join(deep, part))
open(os.path.join(deep, "深處的檔案.txt"), "w").write("deep")

# --- 應該被跳過的
mk(f"{ROOT}/$RECYCLE.BIN/S-1-5-21")
open(f"{ROOT}/$RECYCLE.BIN/S-1-5-21/垃圾.txt", "w").write("x")
open(f"{ROOT}/pagefile.sys", "wb").write(b"\x00" * 1024)

# --- 空檔案 / 零長度
open(f"{ROOT}/文件/空檔案.txt", "w").close()

# ★ 最後才寫「建完了」的記號。ensure_fixture() 只認這個檔案：
#   中途崩掉的半套假碟不會被當成可以用。記號放在假碟**旁邊**，
#   不放在裡面——放裡面的話它會被當成假碟上的一個檔案編目進去。
with open(_bootstrap.fixture_marker(ROOT), "w", encoding="utf-8") as f:
    f.write(_bootstrap.FIXTURE_VERSION)

print("fixture ready:", ROOT)
for r, d, fs in os.walk(ROOT):
    for f in fs:
        p = os.path.join(r, f)
        print(f"  {os.path.getsize(p):>10,}  {os.path.relpath(p, ROOT)}")
