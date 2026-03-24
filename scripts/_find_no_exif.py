"""扫描 meta_cache.json，找出 H:\All_相册_20260311 中缺少 EXIF 拍摄日期的文件"""
import json, os, sys, time
from collections import Counter, defaultdict

t0 = time.time()

cache_path = r"H:\.photo_organizer\meta_cache.json"
target_root = os.path.normcase(r"H:\All_相册_20260311") + os.sep

IMAGE_EXTS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".mts", ".m4v"}

print(f"Loading cache: {cache_path}")
with open(cache_path, "r", encoding="utf-8") as f:
    data = json.load(f)

entries = data.get("entries", {})
print(f"Cache version: {data.get('version')}, total entries: {len(entries)}")

in_target = 0
missing_photo = []
missing_video = []
has_date_photo = 0
has_date_video = 0
skipped_ext = 0
ext_counter = Counter()
missing_by_device = defaultdict(int)
missing_by_folder = defaultdict(int)

for fp, entry in entries.items():
    fp_norm = os.path.normcase(fp)
    if not fp_norm.startswith(target_root):
        continue
    in_target += 1

    ext = os.path.splitext(fp)[1].lower()
    info = entry.get("info", {})
    extra = info.get("extra", {})

    exif_orig = extra.get("_exif_original")
    exif_digi = extra.get("_exif_digitized")
    video_cre = extra.get("_video_creation")

    has_trusted_date = bool(exif_orig or exif_digi or video_cre)

    if ext in IMAGE_EXTS:
        if has_trusted_date:
            has_date_photo += 1
        else:
            missing_photo.append(fp)
            parts = fp.replace(target_root.replace(os.sep, "\\"), "").split("\\")
            if len(parts) >= 2:
                device_folder = parts[0] + "\\" + parts[1]
                missing_by_device[device_folder] += 1
            if len(parts) >= 3:
                quarter_folder = "\\".join(parts[:3])
                missing_by_folder[quarter_folder] += 1
    elif ext in VIDEO_EXTS:
        if has_trusted_date:
            has_date_video += 1
        else:
            missing_video.append(fp)
            parts = fp.replace(target_root.replace(os.sep, "\\"), "").split("\\")
            if len(parts) >= 2:
                device_folder = parts[0] + "\\" + parts[1]
                missing_by_device[device_folder] += 1
    else:
        skipped_ext += 1
        ext_counter[ext] += 1

elapsed = time.time() - t0

print(f"\n{'='*70}")
print(f"  缺少 EXIF 拍摄日期统计 (目录: H:\\All_相册_20260311)")
print(f"{'='*70}")
print(f"  缓存中目标目录文件总数: {in_target}")
print(f"  照片(有日期):           {has_date_photo}")
print(f"  照片(缺日期):           {len(missing_photo)}")
print(f"  视频(有日期):           {has_date_video}")
print(f"  视频(缺日期):           {len(missing_video)}")
print(f"  其他扩展名(跳过):       {skipped_ext}")
print(f"  耗时:                   {elapsed:.1f}s")

if missing_photo or missing_video:
    print(f"\n{'='*70}")
    print(f"  按设备分类统计 (缺日期)")
    print(f"{'='*70}")
    for dev, cnt in sorted(missing_by_device.items(), key=lambda x: -x[1]):
        print(f"  {cnt:5d}  {dev}")

out_path = r"d:\Cursor\_no_exif_date_files.txt"
with open(out_path, "w", encoding="utf-8") as f:
    f.write("# 缺少 EXIF 拍摄日期的文件列表\n")
    f.write(f"# 照片: {len(missing_photo)}, 视频: {len(missing_video)}\n\n")

    f.write("## 照片 (缺少 DateTimeOriginal / DateTimeDigitized)\n")
    for fp in sorted(missing_photo):
        f.write(fp + "\n")

    f.write(f"\n## 视频 (缺少 video creation_time)\n")
    for fp in sorted(missing_video):
        f.write(fp + "\n")

    f.write(f"\n## 按季度文件夹统计\n")
    for folder, cnt in sorted(missing_by_folder.items(), key=lambda x: -x[1])[:50]:
        f.write(f"  {cnt:5d}  {folder}\n")

print(f"\n详细列表已保存: {out_path}")
