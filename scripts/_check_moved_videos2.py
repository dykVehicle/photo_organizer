"""用 photo_organizer 自带的 ffprobe/MP4解析 检查被移动的视频是否真的缺 creation_time"""
import os, sys
sys.path.insert(0, r"d:\Cursor\photo_organizer")

from exif_reader import _get_ffprobe_path, _read_video_ffprobe, _read_mp4_box_metadata

VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".mts", ".m4v"}
root = r"H:\All_相册_20260311_无拍摄时间"

ffprobe = _get_ffprobe_path()
print(f"ffprobe path: {ffprobe}")

videos = []
for dirpath, dirs, files in os.walk(root):
    for f in files:
        if os.path.splitext(f)[1].lower() in VIDEO_EXTS:
            videos.append(os.path.join(dirpath, f))

print(f"视频文件总数: {len(videos)}")

has_date = []
no_date = []

for i, vp in enumerate(videos):
    meta = _read_video_ffprobe(vp)
    ct = meta.get("creation_time")

    if not ct:
        meta2 = _read_mp4_box_metadata(vp)
        ct = meta2.get("creation_time") if meta2 else None

    if ct:
        has_date.append((vp, str(ct)))
    else:
        no_date.append(vp)

    if (i + 1) % 200 == 0:
        print(f"  进度: {i+1}/{len(videos)}, 有日期: {len(has_date)}, 无日期: {len(no_date)}")

print(f"\n结果:")
print(f"  实际有 creation_time（被误移）: {len(has_date)}")
print(f"  确实无 creation_time: {len(no_date)}")

if has_date:
    print(f"\n被误移的视频示例:")
    for vp, ct in has_date[:15]:
        rel = vp[len(root)+1:]
        print(f"  {ct:25s}  {rel}")

out = r"d:\Cursor\photo_organizer\temp_output\_wrongly_moved_videos.txt"
with open(out, "w", encoding="utf-8") as f:
    f.write(f"# 被误移的视频（实际有 creation_time）: {len(has_date)}\n")
    for vp, ct in has_date:
        f.write(f"{ct}\t{vp}\n")
    f.write(f"\n# 确实无 creation_time: {len(no_date)}\n")
    for vp in no_date:
        f.write(f"{vp}\n")
print(f"\n详细列表已保存: {out}")
