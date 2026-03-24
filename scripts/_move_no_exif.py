"""将缺少 EXIF 拍摄日期的文件移动到独立目录，保持原目录结构"""
import json, os, sys, shutil, time
from collections import Counter

DRY_RUN = "--apply" not in sys.argv

src_root = r"H:\All_相册_20260311"
dst_root = r"H:\All_相册_20260311_无拍摄时间"
cache_path = r"H:\.photo_organizer\meta_cache.json"

IMAGE_EXTS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".mts", ".m4v"}
ALL_MEDIA = IMAGE_EXTS | VIDEO_EXTS

src_prefix = os.path.normcase(src_root) + os.sep

print(f"{'DRY RUN' if DRY_RUN else 'APPLYING'} - 移动缺少拍摄日期的文件")
print(f"  源目录: {src_root}")
print(f"  目标目录: {dst_root}")
print(f"  加载缓存: {cache_path}")

t0 = time.time()
with open(cache_path, "r", encoding="utf-8") as f:
    entries = json.load(f).get("entries", {})
print(f"  缓存条目: {len(entries)}, 加载耗时: {time.time()-t0:.1f}s")

to_move = []
skipped_has_date = 0
skipped_ext = 0
skipped_not_exist = 0

for fp, entry in entries.items():
    if not os.path.normcase(fp).startswith(src_prefix):
        continue

    ext = os.path.splitext(fp)[1].lower()
    if ext not in ALL_MEDIA:
        skipped_ext += 1
        continue

    extra = entry.get("info", {}).get("extra", {})
    has_date = bool(
        extra.get("_exif_original")
        or extra.get("_exif_digitized")
        or extra.get("_video_creation")
    )

    if has_date:
        skipped_has_date += 1
        continue

    to_move.append(fp)

print(f"\n  有拍摄日期(保留): {skipped_has_date}")
print(f"  非媒体文件(跳过): {skipped_ext}")
print(f"  缺拍摄日期(待移动): {len(to_move)}")

if DRY_RUN:
    print(f"\n  [DRY RUN] 不执行移动。使用 --apply 参数执行实际移动。")

    ext_counter = Counter()
    for fp in to_move:
        ext_counter[os.path.splitext(fp)[1].lower()] += 1
    print(f"\n  待移动文件扩展名分布:")
    for ext, cnt in ext_counter.most_common():
        print(f"    {ext:8s} {cnt:>6d}")

    print(f"\n  示例(前10个):")
    for fp in sorted(to_move)[:10]:
        rel = fp[len(src_root)+1:]
        print(f"    {rel}")
        print(f"      -> {os.path.join(dst_root, rel)}")
else:
    moved = 0
    errors = 0
    created_dirs = set()
    t1 = time.time()

    for fp in to_move:
        rel = fp[len(src_root)+1:]
        dst = os.path.join(dst_root, rel)
        dst_dir = os.path.dirname(dst)

        if dst_dir not in created_dirs:
            os.makedirs(dst_dir, exist_ok=True)
            created_dirs.add(dst_dir)

        try:
            if not os.path.exists(fp):
                skipped_not_exist += 1
                continue
            os.rename(fp, dst)
            moved += 1
        except Exception as e:
            try:
                shutil.move(fp, dst)
                moved += 1
            except Exception as e2:
                print(f"  ERROR: {fp} -> {e2}")
                errors += 1

        if moved % 2000 == 0 and moved > 0:
            elapsed = time.time() - t1
            print(f"  进度: {moved}/{len(to_move)} ({elapsed:.1f}s)")

    elapsed = time.time() - t1
    print(f"\n  移动完成:")
    print(f"    成功移动: {moved}")
    print(f"    文件不存在: {skipped_not_exist}")
    print(f"    错误: {errors}")
    print(f"    创建目录数: {len(created_dirs)}")
    print(f"    耗时: {elapsed:.1f}s")
