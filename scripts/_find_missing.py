import json, os

with open(r'd:\Cursor\_iphone6_2019q2.txt', 'r', encoding='utf-8') as f:
    hashes = set()
    filenames = {}
    for line in f:
        line = line.strip()
        if not line or line.startswith('Total'):
            continue
        obj = json.loads(line)
        h = obj['hash']
        hashes.add(h)
        fname = os.path.basename(obj['source'])
        filenames[h] = fname

print(f"Searching for {len(hashes)} file hashes across all reports...")

nsfw_dir = r"H:\All_相册_20260311\All_999_NSFW"
doc_dir = r"H:\All_相册_20260311\All_7_文档图片"

for search_dir in [nsfw_dir, doc_dir]:
    if not os.path.exists(search_dir):
        print(f"{search_dir} does not exist")
        continue
    print(f"\nSearching in {search_dir}...")
    found = 0
    for root, dirs, files in os.walk(search_dir):
        for f in files:
            for h, fname in filenames.items():
                if f == fname or f.startswith(os.path.splitext(fname)[0]):
                    fp = os.path.join(root, f)
                    print(f"  FOUND: {fp} (looking for hash {h}, filename {fname})")
                    found += 1
    if found == 0:
        print(f"  No matching files found")

nsfw_cache = r"H:\All_相册_20260311\nsfw_score_cache.json"
if os.path.exists(nsfw_cache):
    print(f"\nChecking NSFW cache...")
    with open(nsfw_cache, 'r', encoding='utf-8') as f:
        cache = json.load(f)
    for h, fname in filenames.items():
        for key, val in cache.items():
            if fname.lower() in key.lower():
                print(f"  NSFW cache hit: {key} -> {val}")
                break
