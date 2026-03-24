import csv, json

report = r'H:\All_相册_20260311\整理报告_20260313_000453.csv'
out = r'd:\Cursor\_iphone6_2019q2.txt'

with open(report, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    cols = reader.fieldnames
    print("Columns:", [c for c in cols])

    results = []
    for row in reader:
        src = row.get(cols[1], '')
        if 'Apple iPhone 6' in src and '2019-Q2' in src:
            results.append({
                'status': row.get(cols[10], ''),
                'source': row.get(cols[1], ''),
                'destination': row.get(cols[2], ''),
                'hash': row.get(cols[11], ''),
                'dup_of': row.get(cols[12], ''),
            })

with open(out, 'w', encoding='utf-8') as f:
    for r in results:
        f.write(json.dumps(r, ensure_ascii=False) + '\n')
    f.write(f'\nTotal: {len(results)}\n')

print(f'Written {len(results)} records to {out}')
