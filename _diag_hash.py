"""诊断：比较 NSFW 缓存键和当前文件哈希"""
import sys, io, json
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

nsfw_path = r'H:\.photo_organizer\nsfw_score_cache.json'
src_path = r'H:\.photo_organizer\src_hash_cache.json'

with open(nsfw_path, 'r') as f:
    nsfw_data = json.load(f)
nsfw_keys = {k for k in nsfw_data if not k.startswith('_')}

with open(src_path, 'r') as f:
    src_data = json.load(f)
src_entries = src_data.get('entries', {})
src_hashes = {e.get('hash', '') for e in src_entries.values() if e.get('hash')}

print(f'NSFW cache keys: {len(nsfw_keys)}')
print(f'Src hash cache unique hashes: {len(src_hashes)}')
print(f'NSFW key sample: {list(nsfw_keys)[:3]}')
print(f'Src hash sample: {list(src_hashes)[:3]}')
print(f'NSFW key lengths: {set(len(k) for k in list(nsfw_keys)[:100])}')
print(f'Src hash lengths: {set(len(k) for k in list(src_hashes)[:100])}')

overlap = nsfw_keys & src_hashes
print(f'\nOverlap: {len(overlap)} / {len(nsfw_keys)}')

if not overlap:
    nsfw_list = sorted(nsfw_keys)[:5]
    src_list = sorted(src_hashes)[:5]
    print(f'\nFirst 5 NSFW keys: {nsfw_list}')
    print(f'First 5 Src hashes: {src_list}')
