import csv

report = r'H:\All_相册_20260314\整理报告_20260314_140812.csv'
with open(report, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    cols = reader.fieldnames
    found = 0
    for row in reader:
        src = row.get(cols[1], '')
        dst = row.get(cols[2], '')
        if 'Apple iPhone 6' in dst or 'Apple iPhone 6' in src:
            status = row.get(cols[10], '')
            print(f"status={status}")
            print(f"  src: {src}")
            print(f"  dst: {dst}")
            print()
            found += 1
            if found >= 10:
                break
    print(f"Found {found} Apple iPhone 6 related entries")
