"""验证 dry-run 结果：检查路由变更、文档/NSFW 分布"""
import sys, io, csv, os
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

CSV_PATH = r'H:\All_相册_20260311\整理报告_20260319_020910.csv'

encodings = ['utf-8-sig', 'utf-8', 'gbk', 'gb18030']
rows = None
for enc in encodings:
    try:
        with open(CSV_PATH, 'r', encoding=enc) as f:
            reader = csv.reader(f)
            header = next(reader)
            rows = list(reader)
        break
    except (UnicodeDecodeError, UnicodeError):
        continue

if rows is None:
    print("无法读取CSV文件")
    sys.exit(1)

# Find column indices
col_map = {}
for i, h in enumerate(header):
    h = h.strip()
    if h == '原始路径': col_map['src'] = i
    elif h == '目标路径': col_map['dst'] = i
    elif h == '状态': col_map['status'] = i
    elif h == '文档分数': col_map['doc_score'] = i
    elif h == 'NSFW分数': col_map['nsfw_score'] = i
    elif h == '路由原因': col_map['route'] = i
    elif h == '文档缓存命中': col_map['doc_cache'] = i
    elif h == 'NSFW缓存命中': col_map['nsfw_cache'] = i

print(f"列映射: {col_map}")
print(f"总行数: {len(rows)}")

# Count by route_reason
route_counts = {}
for row in rows:
    if col_map.get('route') and col_map['route'] < len(row):
        reason = row[col_map['route']].strip() or 'unknown'
    else:
        reason = 'no_col'
    route_counts[reason] = route_counts.get(reason, 0) + 1

print(f"\n路由原因分布:")
for r, c in sorted(route_counts.items(), key=lambda x: -x[1]):
    print(f"  {r}: {c}")

# Count moves (src != dst)
moves = 0
nsfw_moves = 0
doc_moves = 0
nsfw_unfrozen = 0
for row in rows:
    src = row[col_map.get('src', 1)].strip() if col_map.get('src') is not None else ''
    dst = row[col_map.get('dst', 2)].strip() if col_map.get('dst') is not None else ''
    route = row[col_map.get('route', -1)].strip() if col_map.get('route') is not None and col_map['route'] < len(row) else ''

    if src and dst and os.path.normcase(src) != os.path.normcase(dst):
        moves += 1
        if 'All_999' in dst:
            nsfw_moves += 1
        if 'All_7' in dst:
            doc_moves += 1
    if route == 'nsfw_unfrozen':
        nsfw_unfrozen += 1

print(f"\n文件移动统计:")
print(f"  总移动: {moves}")
print(f"  移到 All_999 (NSFW): {nsfw_moves}")
print(f"  移到 All_7 (文档): {doc_moves}")
print(f"  NSFW 解冻: {nsfw_unfrozen}")

# Doc score distribution for route=document
if col_map.get('doc_score'):
    doc_scores = []
    for row in rows:
        route = row[col_map.get('route', -1)].strip() if col_map.get('route') is not None and col_map['route'] < len(row) else ''
        if route == 'document':
            try:
                doc_scores.append(float(row[col_map['doc_score']]))
            except (ValueError, IndexError):
                pass
    if doc_scores:
        doc_scores.sort()
        print(f"\n文档路由分数统计:")
        print(f"  数量: {len(doc_scores)}")
        print(f"  最小: {min(doc_scores):.4f}")
        print(f"  最大: {max(doc_scores):.4f}")
        print(f"  中位: {doc_scores[len(doc_scores)//2]:.4f}")

# Files currently in All_7 that are being moved OUT
doc_out = 0
for row in rows:
    src = row[col_map.get('src', 1)].strip()
    dst = row[col_map.get('dst', 2)].strip()
    if 'All_7' in src and 'All_7' not in dst:
        doc_out += 1
print(f"\n从 All_7 移出的文件: {doc_out}")

# Files currently in All_999 being moved OUT
nsfw_out = 0
for row in rows:
    src = row[col_map.get('src', 1)].strip()
    dst = row[col_map.get('dst', 2)].strip()
    if 'All_999' in src and 'All_999' not in dst:
        nsfw_out += 1
print(f"从 All_999 移出的文件: {nsfw_out}")
