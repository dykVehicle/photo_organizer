"""检查被移到 '无拍摄时间' 目录的视频是否真的缺少 creation_time"""
import os, subprocess, json

VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".mts", ".m4v"}
root = r"H:\All_相册_20260311_无拍摄时间"

videos = []
for dirpath, dirs, files in os.walk(root):
    for f in files:
        if os.path.splitext(f)[1].lower() in VIDEO_EXTS:
            videos.append(os.path.join(dirpath, f))

print(f"无拍摄时间目录中共有 {len(videos)} 个视频文件")

has_date = []
no_date = []
errors = []

for i, vp in enumerate(videos):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", vp],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            meta = json.loads(result.stdout)
            tags = meta.get("format", {}).get("tags", {})
            ct = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time") or tags.get("date")
            if ct and ct.strip() and not ct.startswith("0000"):
                has_date.append((vp, ct))
            else:
                no_date.append(vp)
        else:
            no_date.append(vp)
    except Exception as e:
        errors.append((vp, str(e)))

    if (i + 1) % 100 == 0:
        print(f"  进度: {i+1}/{len(videos)}")

print(f"\n结果:")
print(f"  实际有 creation_time（被误移）: {len(has_date)}")
print(f"  确实无 creation_time: {len(no_date)}")
print(f"  检测出错: {len(errors)}")

if has_date:
    print(f"\n被误移的视频（有 creation_time）:")
    for vp, ct in has_date[:20]:
        rel = vp[len(root)+1:]
        print(f"  {ct}  {rel}")

out = r"d:\Cursor\photo_organizer\temp_output\_wrongly_moved_videos.txt"
with open(out, "w", encoding="utf-8") as f:
    f.write(f"# 被误移的视频（实际有 creation_time）: {len(has_date)}\n")
    for vp, ct in has_date:
        f.write(f"{ct}\t{vp}\n")
    f.write(f"\n# 确实无 creation_time: {len(no_date)}\n")
    for vp in no_date:
        f.write(f"{vp}\n")
print(f"\n详细列表已保存: {out}")
