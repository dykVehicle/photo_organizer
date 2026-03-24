"""在整个 H:\All_相册_20260311 中搜索丢失文件的文件名"""
import json, os

with open(r'd:\Cursor\_iphone6_2019q2.txt', 'r', encoding='utf-8') as f:
    target_names = set()
    for line in f:
        line = line.strip()
        if not line or line.startswith('Total'):
            continue
        obj = json.loads(line)
        fname = os.path.basename(obj['source'])
        target_names.add(fname.lower())

print(f"Searching for {len(target_names)} filenames in H:\\All_相册_20260311...")

root_dir = r"H:\All_相册_20260311"
found = 0
for root, dirs, files in os.walk(root_dir):
    for f in files:
        if f.lower() in target_names:
            fp = os.path.join(root, f)
            sz = os.path.getsize(fp)
            print(f"  FOUND: {fp}  ({sz:,} bytes)")
            found += 1

print(f"\nTotal found: {found} out of {len(target_names)} searched")
