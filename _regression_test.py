"""回归测试：验证 fuse_score photo veto 修复后的文档检测准确率

使用缓存中的原始模型输出重新计算 fuse_score，不需要 GPU。
"""
import sys, io, os, json, csv
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from doc_detector import fuse_score, CACHE_MODEL_VERSION

CACHE_PATH = r'H:\.photo_organizer\document_score_cache.json'

print(f"加载文档缓存: {CACHE_PATH}")
with open(CACHE_PATH, 'r', encoding='utf-8') as f:
    data = json.load(f)

model_ver = data.get('_model', '?')
scores = {k: v for k, v in data.items() if not k.startswith('_')}
print(f"缓存版本: {model_ver}, 条目数: {len(scores)}")

v4_count = 0
v2_count = 0
other_count = 0
old_above = 0
new_above = 0
changed_count = 0
big_change = []

for h, cached in scores.items():
    if isinstance(cached, (list, tuple)) and len(cached) == 8:
        v4_count += 1
        sa = cached[0]
        probs_b = cached[1:]

        new_fused = fuse_score(sa, probs_b)

        p_photo = probs_b[5]
        p_paper = probs_b[2] + probs_b[3]
        p_screen = probs_b[6]

        # 模拟旧的 fuse_score (没有 photo veto)
        p_ambig = probs_b[0] + probs_b[1]
        p_map = probs_b[4]
        p_doc_broad = p_paper + p_screen + p_ambig
        photo_penalty = max(0.0, p_photo - 0.1) * 3.0
        p_doc_eff = max(0.0, p_doc_broad - photo_penalty)

        if sa >= 0.5 or p_paper >= 0.5:
            old_fused = max(sa, p_paper)
        elif p_screen >= 0.5:
            old_fused = p_screen
        elif p_ambig >= 0.75 and p_map < 0.15 and p_photo < 0.15:
            old_fused = p_ambig * 0.85
        elif sa >= 0.15 and p_doc_eff >= 0.35:
            old_fused = max(sa, p_doc_eff) + 0.1
        elif sa >= 0.15 and (p_paper >= 0.15 or p_screen >= 0.15):
            old_fused = max(sa, p_paper, p_screen)
        else:
            old_fused = max(sa, p_paper) * 0.3

        if old_fused >= 0.5:
            old_above += 1
        if new_fused >= 0.5:
            new_above += 1

        if (old_fused >= 0.5) != (new_fused >= 0.5):
            changed_count += 1
            big_change.append({
                'hash': h[:12],
                'old': f'{old_fused:.4f}',
                'new': f'{new_fused:.4f}',
                'sa': f'{sa:.4f}',
                'photo': f'{p_photo:.4f}',
                'paper': f'{p_paper:.4f}',
                'screen': f'{p_screen:.4f}',
                'direction': 'doc→non-doc' if old_fused >= 0.5 else 'non-doc→doc',
            })
    elif isinstance(cached, (list, tuple)) and len(cached) == 2:
        v2_count += 1
    else:
        other_count += 1

print(f"\n=== 回归结果 ===")
print(f"  v4 (8值) 条目: {v4_count}")
print(f"  v2 (2值) 条目: {v2_count}")
print(f"  其他: {other_count}")
print(f"\n  旧 fuse_score 文档检出: {old_above}")
print(f"  新 fuse_score 文档检出: {new_above}")
print(f"  差异 (翻转): {changed_count}")
print(f"    减少: {sum(1 for c in big_change if c['direction'] == 'doc→non-doc')}")
print(f"    增加: {sum(1 for c in big_change if c['direction'] == 'non-doc→doc')}")

if big_change:
    OUT = os.path.join(os.path.dirname(__file__), '_regression_changes.csv')
    with open(OUT, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=big_change[0].keys())
        w.writeheader()
        w.writerows(big_change)
    print(f"\n  翻转详情已保存: {OUT}")

    print(f"\n  前 20 个翻转样本:")
    doc_to_non = [c for c in big_change if c['direction'] == 'doc→non-doc']
    non_to_doc = [c for c in big_change if c['direction'] == 'non-doc→doc']
    print(f"\n  doc→non-doc (减少误检):")
    for c in doc_to_non[:10]:
        print(f"    {c['hash']}  old={c['old']}  new={c['new']}  sa={c['sa']}  photo={c['photo']}  paper={c['paper']}")
    if non_to_doc:
        print(f"\n  non-doc→doc (新增检出):")
        for c in non_to_doc[:10]:
            print(f"    {c['hash']}  old={c['old']}  new={c['new']}  sa={c['sa']}  photo={c['photo']}  paper={c['paper']}")
