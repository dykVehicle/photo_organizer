"""找出不在缓存中的文件，直接读取 EXIF 判断是否缺拍摄日期，缺则移动"""
import json, os, sys, time

DRY_RUN = "--apply" not in sys.argv

src_root = r"H:\All_相册_20260311"
dst_root = r"H:\All_相册_20260311_无拍摄时间"
cache_path = r"H:\.photo_organizer\meta_cache.json"

IMAGE_EXTS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".mts", ".m4v"}
ALL_MEDIA = IMAGE_EXTS | VIDEO_EXTS

print(f"{'DRY RUN' if DRY_RUN else 'APPLYING'} — 查找不在缓存中且缺拍摄日期的文件")
print(f"加载缓存...")
t0 = time.time()
with open(cache_path, "r", encoding="utf-8") as f:
    entries = json.load(f).get("entries", {})

cached_set = set(os.path.normcase(fp) for fp in entries)
print(f"缓存条目: {len(cached_set)}, 加载耗时: {time.time()-t0:.1f}s")

try:
    import exifread
except ImportError:
    print("ERROR: exifread not installed")
    sys.exit(1)

def has_exif_date(filepath):
    ext = os.path.splitext(filepath)[1].lower()
    if ext in VIDEO_EXTS:
        return False  # 无法快速判断视频，视为缺日期
    try:
        with open(filepath, 'rb') as f:
            tags = exifread.process_file(f, stop_tag='EXIF DateTimeDigitized', details=False)
        for key in ('EXIF DateTimeOriginal', 'EXIF DateTimeDigitized'):
            val = tags.get(key)
            if val and str(val).strip() and str(val) != '0000:00:00 00:00:00':
                return True
        return False
    except Exception:
        return False

print(f"\n扫描磁盘文件...")
not_in_cache = []
total_scanned = 0

for root, dirs, files in os.walk(src_root):
    for fname in files:
        ext = os.path.splitext(fname)[1].lower()
        if ext not in ALL_MEDIA:
            continue
        fp = os.path.join(root, fname)
        if os.path.normcase(fp) not in cached_set:
            not_in_cache.append(fp)
    total_scanned += len(files)

print(f"磁盘总文件数: ~{total_scanned}")
print(f"不在缓存中的媒体文件: {len(not_in_cache)}")

to_move = []
has_date_count = 0
print(f"\n检测 EXIF 日期...")
for i, fp in enumerate(not_in_cache):
    if has_exif_date(fp):
        has_date_count += 1
    else:
        to_move.append(fp)
    if (i + 1) % 500 == 0:
        print(f"  检测进度: {i+1}/{len(not_in_cache)}")

print(f"\n不在缓存中的文件:")
print(f"  有拍摄日期: {has_date_count}")
print(f"  缺拍摄日期(待移动): {len(to_move)}")

if DRY_RUN:
    print(f"\n[DRY RUN] 示例:")
    for fp in sorted(to_move)[:10]:
        rel = fp[len(src_root)+1:]
        print(f"  {rel}")
    print(f"\n使用 --apply 执行实际移动")
else:
    moved = 0
    errors = 0
    for fp in to_move:
        rel = fp[len(src_root)+1:]
        dst = os.path.join(dst_root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.rename(fp, dst)
            moved += 1
        except Exception as e:
            print(f"  ERROR: {fp}: {e}")
            errors += 1
    print(f"\n移动完成: 成功 {moved}, 错误 {errors}")
