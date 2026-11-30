"""运维工具：从哈希缓存与已整理目录恢复缺失备份文件（参数化、默认预览、非覆盖复制）。

用法:
  python tools/restore_backup.py --backup-dir <目标恢复目录> --source-dir <来源目录> --cache-path <hash_cache.json>
  python tools/restore_backup.py --backup-dir ... --source-dir ... --cache-path ... --execute
"""

import argparse
import os
import sys
from collections import defaultdict
from datetime import datetime

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

# 允许直接从 tools/ 运行时导入项目根目录共享模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cache_store import load_hash_cache
from config import MEDIA_EXTENSIONS
from hashing import file_fast_hash, is_subpath, safe_copy_no_overwrite, to_long_path


def _human_size(size: int) -> str:
    val = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(val) < 1024:
            return f"{val:.0f}{unit}" if unit == "B" else f"{val:.1f}{unit}"
        val /= 1024
    return f"{val:.1f}TB"


def parse_args():
    p = argparse.ArgumentParser(description="从哈希缓存与已整理目录安全恢复缺失的备份文件")
    p.add_argument("--backup-dir", required=True, help="需要恢复文件的目标备份目录")
    p.add_argument("--source-dir", required=True, help="包含完整媒体文件的来源目录")
    p.add_argument("--cache-path", required=True, help="hash_cache.json 路径")
    p.add_argument("--execute", action="store_true", default=False, help="真正执行非覆盖复制恢复（默认仅预览）")
    return p.parse_args()


def main():
    args = parse_args()
    dry_run = not args.execute
    mode = "执行恢复" if not dry_run else "试运行(dry-run)"
    print(f"=== 恢复备份目录 [{mode}] ===")
    print(f"备份目录: {args.backup_dir}")
    print(f"来源目录: {args.source_dir}")
    print(f"缓存路径: {args.cache_path}\n")

    entries = load_hash_cache(args.cache_path)
    backup_files = {}
    for _norm_key, entry in entries.items():
        fp = entry.get("path") or _norm_key
        h = entry.get("hash")
        if not h:
            continue
        if is_subpath(fp, args.backup_dir):
            backup_files[fp] = {"hash": h, "size": int(entry.get("size", 0))}

    print(f"  备份目录原始记录: {len(backup_files)} 个文件")

    to_restore = {}
    already_exists = 0
    for fp, info in backup_files.items():
        if os.path.isfile(to_long_path(fp)):
            already_exists += 1
        else:
            to_restore[fp] = info

    print(f"  已存在(无需恢复): {already_exists}")
    print(f"  需要恢复: {len(to_restore)}")
    if not to_restore:
        print("\n所有文件已存在，无需恢复。")
        return

    need_by_size = defaultdict(list)
    for fp, info in to_restore.items():
        need_by_size[info["size"]].append((fp, info["hash"]))

    target_hashes = {info["hash"] for info in to_restore.values() if info["hash"]}
    hash_to_source = {}
    scanned = 0

    for dirpath, _dirs, filenames in os.walk(args.source_dir):
        for fn in filenames:
            if os.path.splitext(fn)[1].lower() not in MEDIA_EXTENSIONS:
                continue
            fp = os.path.join(dirpath, fn)
            scanned += 1
            try:
                sz = os.path.getsize(to_long_path(fp))
            except OSError:
                continue
            if sz not in need_by_size:
                continue
            try:
                h = file_fast_hash(fp, sz)
            except OSError:
                continue
            if h in target_hashes and h not in hash_to_source:
                hash_to_source[h] = fp
            if len(hash_to_source) == len(target_hashes):
                break
        if len(hash_to_source) == len(target_hashes):
            break

    print(f"  扫描完成: {scanned} 个文件, 匹配 {len(hash_to_source)}/{len(target_hashes)} 个哈希")

    stats = {"restored": 0, "no_source": 0, "error": 0, "total_bytes": 0}
    log_lines = [
        f"# 恢复日志 - {mode}",
        f"# 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"# 备份目录: {args.backup_dir}",
        f"# 来源目录: {args.source_dir}",
    ]

    for backup_path, info in sorted(to_restore.items()):
        h = info["hash"] or ""
        source = hash_to_source.get(h)
        if not source:
            stats["no_source"] += 1
            log_lines.append(f"无来源(hash={h[:12]}) | {backup_path} | {_human_size(info['size'])} | -")
            continue

        if dry_run:
            stats["restored"] += 1
            stats["total_bytes"] += info["size"]
            log_lines.append(f"可恢复(dry-run) | {backup_path} | {_human_size(info['size'])} | {source}")
        else:
            try:
                final_dest, _ = safe_copy_no_overwrite(
                    source, os.path.dirname(backup_path), os.path.basename(backup_path)
                )
                stats["restored"] += 1
                stats["total_bytes"] += info["size"]
                log_lines.append(f"已恢复 | {final_dest} | {_human_size(info['size'])} | {source}")
            except Exception as e:
                stats["error"] += 1
                log_lines.append(f"错误({e}) | {backup_path} | - | {source}")

    if not dry_run:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(args.backup_dir, f"_restore_log_{timestamp}.txt")
        os.makedirs(args.backup_dir, exist_ok=True)
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(log_lines) + "\n")
        print(f"  日志: {log_path}")

    print("=" * 60)
    print(f"{mode}结果: 恢复={stats['restored']}, 无来源={stats['no_source']}, 错误={stats['error']}, "
          f"数据量={_human_size(stats['total_bytes'])}")
    print("=" * 60)


if __name__ == "__main__":
    main()
