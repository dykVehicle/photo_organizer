"""检查 Canon 550D 2019-Q3 中哪些文件缺 EXIF 日期"""
import json, os

cache_path = r"H:\.photo_organizer\meta_cache.json"
target_dir = os.path.normcase(r"H:\All_相册_20260311\All_2_目标设备_相机照片\Canon EOS 550D\2019-Q3-M7-8-9") + os.sep

with open(cache_path, "r", encoding="utf-8") as f:
    entries = json.load(f).get("entries", {})

found = 0
missing = 0
for fp, entry in entries.items():
    if not os.path.normcase(fp).startswith(target_dir):
        continue
    found += 1
    extra = entry.get("info", {}).get("extra", {})
    exif_orig = extra.get("_exif_original")
    exif_digi = extra.get("_exif_digitized")
    video_cre = extra.get("_video_creation")
    has_date = bool(exif_orig or exif_digi or video_cre)

    if not has_date:
        missing += 1
        fname = os.path.basename(fp)
        # 看看有哪些时间源
        exif_dt = extra.get("_exif_datetime")
        print(f"  缺日期: {fname}  exif_datetime={exif_dt}  exif_orig={exif_orig}  exif_digi={exif_digi}  video={video_cre}")

print(f"\n缓存中该目录文件数: {found}")
print(f"缺少拍摄日期: {missing}")
print(f"有拍摄日期: {found - missing}")

# 对比磁盘上实际文件数
IMAGE_EXTS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp"}
disk_dir = r"H:\All_相册_20260311\All_2_目标设备_相机照片\Canon EOS 550D\2019-Q3-M7-8-9"
disk_files = [f for f in os.listdir(disk_dir) if os.path.splitext(f)[1].lower() in (IMAGE_EXTS | VIDEO_EXTS)]
print(f"\n磁盘上实际媒体文件数: {len(disk_files)}")

# 找出磁盘上有但缓存中没有的文件
cached_names = set()
for fp in entries:
    if os.path.normcase(fp).startswith(target_dir):
        cached_names.add(os.path.basename(fp).lower())

not_in_cache = [f for f in disk_files if f.lower() not in cached_names]
if not_in_cache:
    print(f"\n磁盘上有但缓存中没有的文件 ({len(not_in_cache)}):")
    for f in sorted(not_in_cache)[:20]:
        print(f"  {f}")
