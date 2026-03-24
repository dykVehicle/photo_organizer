"""将被误移的视频（实际有 creation_time）移回原目录"""
import os

src_root = r"H:\All_相册_20260311_无拍摄时间"
dst_root = r"H:\All_相册_20260311"
list_file = r"d:\Cursor\photo_organizer\temp_output\_wrongly_moved_videos.txt"

to_restore = []
with open(list_file, "r", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line.startswith("#") or not line:
            if "确实无" in line:
                break
            continue
        parts = line.split("\t", 1)
        if len(parts) == 2:
            to_restore.append(parts[1])

print(f"待恢复视频: {len(to_restore)}")

moved = 0
errors = 0
not_found = 0
for fp in to_restore:
    if not os.path.exists(fp):
        not_found += 1
        continue

    rel = fp[len(src_root)+1:]
    dst = os.path.join(dst_root, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.rename(fp, dst)
        moved += 1
    except Exception as e:
        print(f"  ERROR: {e}")
        errors += 1

print(f"恢复完成: 成功 {moved}, 不存在 {not_found}, 错误 {errors}")
