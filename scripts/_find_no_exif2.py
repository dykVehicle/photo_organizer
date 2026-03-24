"""按设备详细统计缺少 EXIF 日期的文件"""
import json, os
from collections import defaultdict, Counter

cache_path = r"H:\.photo_organizer\meta_cache.json"
target_root = r"H:\All_相册_20260311"
target_prefix = os.path.normcase(target_root) + os.sep

IMAGE_EXTS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".mts", ".m4v"}
WRITABLE_EXTS = {".jpg", ".jpeg", ".tif", ".tiff"}

with open(cache_path, "r", encoding="utf-8") as f:
    entries = json.load(f).get("entries", {})

device_stats = defaultdict(lambda: {"has_date": 0, "missing": 0, "missing_writable": 0, "missing_video": 0})
missing_ext_counter = Counter()

for fp, entry in entries.items():
    if not os.path.normcase(fp).startswith(target_prefix):
        continue

    rel = fp[len(target_root) + 1:]
    parts = rel.split("\\")
    ext = os.path.splitext(fp)[1].lower()

    if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
        continue

    # device key: "All_X_xxx\DeviceName" or "All_X_xxx" for flat folders
    if len(parts) >= 2:
        device_key = parts[0] + "\\" + parts[1]
    else:
        device_key = parts[0]

    extra = entry.get("info", {}).get("extra", {})
    has_date = bool(extra.get("_exif_original") or extra.get("_exif_digitized") or extra.get("_video_creation"))

    if has_date:
        device_stats[device_key]["has_date"] += 1
    else:
        device_stats[device_key]["missing"] += 1
        missing_ext_counter[ext] += 1
        if ext in WRITABLE_EXTS:
            device_stats[device_key]["missing_writable"] += 1
        if ext in VIDEO_EXTS:
            device_stats[device_key]["missing_video"] += 1

out = r"d:\Cursor\_no_exif_summary.txt"
with open(out, "w", encoding="utf-8") as f:
    f.write("=" * 90 + "\n")
    f.write("  缺少 EXIF 拍摄日期的文件统计 (H:\\All_相册_20260311)\n")
    f.write("=" * 90 + "\n\n")

    total_missing = sum(v["missing"] for v in device_stats.values())
    total_has = sum(v["has_date"] for v in device_stats.values())
    total_writable = sum(v["missing_writable"] for v in device_stats.values())
    total_video = sum(v["missing_video"] for v in device_stats.values())

    f.write(f"  有拍摄日期:     {total_has:>6d}\n")
    f.write(f"  缺拍摄日期:     {total_missing:>6d}  (其中 JPEG/TIFF 可写入: {total_writable}, 视频: {total_video})\n")
    f.write(f"  缺日期占比:     {total_missing/(total_has+total_missing)*100:.1f}%\n\n")

    f.write(f"  缺日期文件扩展名分布:\n")
    for ext, cnt in missing_ext_counter.most_common():
        f.write(f"    {ext:8s}  {cnt:>6d}\n")

    f.write(f"\n{'='*90}\n")
    f.write(f"  {'设备文件夹':<55s} {'有日期':>6s} {'缺日期':>6s} {'可写入':>6s} {'缺日期%':>7s}\n")
    f.write(f"  {'-'*55} {'-'*6} {'-'*6} {'-'*6} {'-'*7}\n")

    for dev in sorted(device_stats.keys()):
        s = device_stats[dev]
        total = s["has_date"] + s["missing"]
        pct = s["missing"] / total * 100 if total > 0 else 0
        if s["missing"] > 0:
            f.write(f"  {dev:<55s} {s['has_date']:>6d} {s['missing']:>6d} {s['missing_writable']:>6d} {pct:>6.1f}%\n")

print(f"Summary written to {out}")
