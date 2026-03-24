import csv

report = r'H:\All_相册_20260314\整理报告_20260314_140812.csv'
with open(report, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    cols = reader.fieldnames
    print("Columns:", cols)

    scan_dirs = set()
    status_counts = {}
    total = 0
    for row in reader:
        src = row.get(cols[1], '')
        status = row.get(cols[10], '')
        status_counts[status] = status_counts.get(status, 0) + 1
        total += 1

        parts = src.split('\\')
        if len(parts) >= 2:
            scan_dirs.add('\\'.join(parts[:3]))

    print(f"\nTotal rows: {total}")
    print(f"\nStatus distribution:")
    for s, c in sorted(status_counts.items(), key=lambda x: -x[1]):
        print(f"  {s}: {c}")
    print(f"\nSource directories (top-level):")
    for d in sorted(scan_dirs):
        print(f"  {d}")
