import csv
from collections import Counter

report = r'H:\All_相册_20260314\整理报告_20260314_140812.csv'
with open(report, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    cols = reader.fieldnames

    src_roots = Counter()
    from_20260311 = 0
    from_20260311_iphone = []
    for row in reader:
        src = row.get(cols[1], '')
        parts = src.split('\\')
        if len(parts) >= 2:
            root = parts[0] + '\\' + parts[1] if len(parts) > 1 else parts[0]
            src_roots[root] += 1
        if 'All_相册_20260311' in src or '20260311' in src:
            from_20260311 += 1
            if 'Apple iPhone 6' in src or 'iPhone' in src:
                dst = row.get(cols[2], '')
                from_20260311_iphone.append((src, dst))

    print("Source root directories:")
    for root, cnt in src_roots.most_common():
        print(f"  {root}: {cnt}")

    print(f"\nRows from All_相册_20260311: {from_20260311}")
    if from_20260311_iphone:
        print(f"iPhone entries from 20260311: {len(from_20260311_iphone)}")
        for s, d in from_20260311_iphone[:5]:
            print(f"  {s} -> {d}")
