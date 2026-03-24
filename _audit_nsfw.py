"""审计 All_999 NSFW：检查误检率 — 对所有文件重新打分"""
import sys, io, os, csv, random
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from nsfw_detector import NsfwDetector

ROOT999 = r'H:\All_相册_20260311\All_999_NSFW'
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.heic', '.heif'}
VIDEO_EXTS = {'.mp4', '.mov', '.avi', '.mkv', '.3gp'}
OUT_CSV = os.path.join(os.path.dirname(__file__), '_audit_nsfw.csv')

det = NsfwDetector()

all_files = []
for root, dirs, files in os.walk(ROOT999):
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        if ext in IMAGE_EXTS | VIDEO_EXTS:
            fp = os.path.join(root, f)
            rel = os.path.relpath(root, ROOT999)
            all_files.append((fp, rel, ext in VIDEO_EXTS))

print(f"All_999 审计: 总共 {len(all_files)} 个文件")

rows = []
for i, (fp, rel_dir, is_video) in enumerate(all_files):
    try:
        if is_video:
            score = det.predict_video(fp, max_frames=3)
        else:
            score = det.predict_image(fp)
        flag = 'FP?' if score < 0.5 else 'OK'
    except Exception as e:
        score = -1
        flag = f'ERR:{e}'

    rows.append({
        'filepath': fp,
        'filename': os.path.basename(fp),
        'rel_dir': rel_dir,
        'is_video': is_video,
        'nsfw_score': f'{score:.4f}',
        'flag': flag,
    })
    if (i+1) % 20 == 0:
        print(f"  进度: {i+1}/{len(all_files)}")

with open(OUT_CSV, 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys())
    w.writeheader()
    w.writerows(rows)

below_thresh = sum(1 for r in rows if r['flag'] == 'FP?')
ok = sum(1 for r in rows if r['flag'] == 'OK')
err = sum(1 for r in rows if r['flag'].startswith('ERR'))

print(f"\n=== All_999 NSFW 审计结果 ===")
print(f"  总文件: {len(rows)}")
print(f"  OK (score>=0.5, 确实 NSFW): {ok}")
print(f"  FP? (score<0.5, 可能误检): {below_thresh}")
print(f"  ERR: {err}")
print(f"\n审计报告: {OUT_CSV}")
