"""审计 All_7 文档图片：检查误检率 — 对所有设备子目录随机采样并重新打分"""
import sys, io, os, csv, random
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from doc_detector import DocumentDetector

ROOT7 = r'H:\All_相册_20260311\All_7_文档图片'
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.heic', '.heif'}
OUT_CSV = os.path.join(os.path.dirname(__file__), '_audit_all7.csv')
SAMPLE_PER_DEVICE = 10

det = DocumentDetector()

all_samples = []
for root, dirs, files in os.walk(ROOT7):
    imgs = [os.path.join(root, f) for f in files
            if os.path.splitext(f)[1].lower() in IMAGE_EXTS]
    if imgs:
        rel = os.path.relpath(root, ROOT7)
        sampled = random.sample(imgs, min(SAMPLE_PER_DEVICE, len(imgs)))
        for fp in sampled:
            all_samples.append((fp, rel, len(imgs)))

print(f"All_7 审计: 总共 {len(all_samples)} 个样本")

rows = []
for i, (fp, rel_dir, dir_total) in enumerate(all_samples):
    try:
        r = det.predict_detail(fp)
        score = r['ensemble']
        sa = r['score_a']
        probs = r['doctype_probs']
        sorted_p = sorted(probs.items(), key=lambda x: -x[1])
        top1 = f"{sorted_p[0][0]}={sorted_p[0][1]:.3f}"
        top2 = f"{sorted_p[1][0]}={sorted_p[1][1]:.3f}"

        p_paper = probs.get('document_handwritten', 0) + probs.get('document_printed', 0)
        p_screen = probs.get('screenshot', 0)
        p_ambig = probs.get('chart', 0) + probs.get('diagram', 0)
        p_photo = probs.get('photo', 0)
        p_map = probs.get('map', 0)
        if sa >= 0.5 or p_paper >= 0.5:
            tier = 'T1'
        elif p_screen >= 0.5:
            tier = 'T2'
        elif p_ambig >= 0.75 and p_map < 0.15 and p_photo < 0.15:
            tier = 'T3'
        elif sa >= 0.15 and max(0.0, (p_paper + p_screen + p_ambig) - max(0, p_photo - 0.1) * 3) >= 0.35:
            tier = 'T4'
        elif sa >= 0.15 and (p_paper >= 0.15 or p_screen >= 0.15):
            tier = 'T5'
        else:
            tier = 'default'

        is_fp = score >= 0.5 and p_photo > 0.5
        flag = 'FP?' if is_fp else ('LOW' if score < 0.5 else 'OK')
    except Exception as e:
        score = -1; sa = -1; top1 = ''; top2 = ''; tier = f'err:{e}'; flag = 'ERR'

    rows.append({
        'filepath': fp,
        'filename': os.path.basename(fp),
        'rel_dir': rel_dir,
        'dir_total': dir_total,
        'score_a': f'{sa:.4f}' if sa >= 0 else str(sa),
        'ensemble': f'{score:.4f}' if score >= 0 else str(score),
        'top1': top1,
        'top2': top2,
        'tier': tier,
        'flag': flag,
    })
    if (i+1) % 50 == 0:
        print(f"  进度: {i+1}/{len(all_samples)}")

with open(OUT_CSV, 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys())
    w.writeheader()
    w.writerows(rows)

below_thresh = sum(1 for r in rows if r['flag'] == 'LOW')
fp_suspect = sum(1 for r in rows if r['flag'] == 'FP?')
err = sum(1 for r in rows if r['flag'] == 'ERR')
ok = sum(1 for r in rows if r['flag'] == 'OK')

print(f"\n=== All_7 审计结果 ===")
print(f"  总样本: {len(rows)}")
print(f"  OK (score>=0.5 且非 photo 主导): {ok}")
print(f"  FP? (score>=0.5 但 photo 主导): {fp_suspect}")
print(f"  LOW (score<0.5, 不应在 All_7): {below_thresh}")
print(f"  ERR: {err}")

tier_counts = {}
for r in rows:
    t = r['tier']
    tier_counts[t] = tier_counts.get(t, 0) + 1
print(f"\n  Tier 分布: {tier_counts}")
print(f"\n审计报告: {OUT_CSV}")
