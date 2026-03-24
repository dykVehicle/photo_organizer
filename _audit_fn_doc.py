"""审计 All_1 文档漏检：从多个设备随机抽样，查看有多少文档被漏在 All_1"""
import sys, io, os, csv, random
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from doc_detector import DocumentDetector

ROOT1 = r'H:\All_相册_20260311\All_1_目标设备_手机照片'
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.heic', '.heif'}
OUT_CSV = os.path.join(os.path.dirname(__file__), '_audit_fn_doc.csv')
SAMPLE_PER_DEVICE_QUARTER = 5

det = DocumentDetector()

all_samples = []
devices = [d for d in os.listdir(ROOT1) if os.path.isdir(os.path.join(ROOT1, d))]
for device in devices:
    dev_dir = os.path.join(ROOT1, device)
    quarters = [q for q in os.listdir(dev_dir) if os.path.isdir(os.path.join(dev_dir, q))]
    for q in quarters:
        q_dir = os.path.join(dev_dir, q)
        imgs = [os.path.join(q_dir, f) for f in os.listdir(q_dir)
                if os.path.splitext(f)[1].lower() in IMAGE_EXTS]
        if imgs:
            sampled = random.sample(imgs, min(SAMPLE_PER_DEVICE_QUARTER, len(imgs)))
            for fp in sampled:
                all_samples.append((fp, device, q, len(imgs)))

print(f"All_1 漏检审计: 总共 {len(all_samples)} 个样本 (from {len(devices)} devices)")

rows = []
for i, (fp, device, quarter, dir_total) in enumerate(all_samples):
    try:
        r = det.predict_detail(fp)
        score = r['ensemble']
        sa = r['score_a']
        probs = r['doctype_probs']
        sorted_p = sorted(probs.items(), key=lambda x: -x[1])
        top1 = f"{sorted_p[0][0]}={sorted_p[0][1]:.3f}"
        top2 = f"{sorted_p[1][0]}={sorted_p[1][1]:.3f}"

        is_fn = score >= 0.5
        flag = 'FN' if is_fn else 'OK'
    except Exception as e:
        score = -1; sa = -1; top1 = ''; top2 = ''; flag = 'ERR'

    rows.append({
        'filepath': fp,
        'filename': os.path.basename(fp),
        'device': device,
        'quarter': quarter,
        'dir_total': dir_total,
        'score_a': f'{sa:.4f}' if sa >= 0 else str(sa),
        'ensemble': f'{score:.4f}' if score >= 0 else str(score),
        'top1': top1,
        'top2': top2,
        'flag': flag,
    })
    if (i+1) % 100 == 0:
        print(f"  进度: {i+1}/{len(all_samples)}")

with open(OUT_CSV, 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys())
    w.writeheader()
    w.writerows(rows)

fn_count = sum(1 for r in rows if r['flag'] == 'FN')
ok_count = sum(1 for r in rows if r['flag'] == 'OK')
err_count = sum(1 for r in rows if r['flag'] == 'ERR')

print(f"\n=== All_1 文档漏检审计结果 ===")
print(f"  总样本: {len(rows)}")
print(f"  OK (score<0.5, 正确留在 All_1): {ok_count}")
print(f"  FN (score>=0.5, 应移到 All_7): {fn_count}")
print(f"  ERR: {err_count}")

fn_by_device = {}
for r in rows:
    if r['flag'] == 'FN':
        d = r['device']
        fn_by_device[d] = fn_by_device.get(d, 0) + 1
if fn_by_device:
    print(f"\n  漏检设备分布:")
    for d, c in sorted(fn_by_device.items(), key=lambda x: -x[1]):
        print(f"    {d}: {c}")

print(f"\n审计报告: {OUT_CSV}")
