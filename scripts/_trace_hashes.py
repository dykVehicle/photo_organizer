import csv, json

report = r'H:\All_相册_20260311\整理报告_20260313_000453.csv'

target_hashes = set()
with open(r'd:\Cursor\_iphone6_2019q2.txt', 'r', encoding='utf-8') as f:
    for line in f:
        line = line.strip()
        if not line or line.startswith('Total'):
            continue
        try:
            obj = json.loads(line)
            if obj.get('hash'):
                target_hashes.add(obj['hash'])
        except:
            pass

print(f"Tracking {len(target_hashes)} hashes")

with open(report, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    cols = reader.fieldnames

    results = []
    for row in reader:
        h = row.get(cols[11], '')
        if h in target_hashes:
            results.append({
                'status': row.get(cols[10], ''),
                'source': row.get(cols[1], ''),
                'destination': row.get(cols[2], ''),
                'hash': h,
                'dup_of': row.get(cols[12], ''),
                'info': row.get(cols[13], '') if len(cols) > 13 else '',
            })

with open(r'd:\Cursor\_hash_trace.txt', 'w', encoding='utf-8') as f:
    for r in results:
        f.write(json.dumps(r, ensure_ascii=False) + '\n')
    f.write(f'\nTotal occurrences: {len(results)} (unique hashes tracked: {len(target_hashes)})\n')

print(f'Found {len(results)} occurrences across report')
