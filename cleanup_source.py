"""清理源盘重复文件脚本。

两种模式：
  模式 1（哈希比对，推荐）：指定目标目录 + 源目录，两级哈希比对找重复
  模式 2（溯源记录）：指定目标目录，从 filelist.txt 读取源路径匹配

安全机制（四重门禁）：
  1. 默认试运行预览模式，不实际删除或移动任何文件，不修改源/目标目录。
  2. 严格禁止源目录与目标目录相同或父子重叠，拒绝任何指向同一物理文件（含硬链接）的删除。
  3. 遵守 config.REUSE_PROTECTED_DIRS 保护目录规则（不再硬编码盘符）。
  4. 快哈希命中后必须实时确认目标文件存在并通过 full_file_hash 全文件二次校验，才允许删除或移入隔离目录。
"""

import argparse
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Dict, List, Optional, Tuple

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from tqdm import tqdm
    _HAS_TQDM = True
except ImportError:
    _HAS_TQDM = False

import config
from cache_store import (
    load_hash_cache,
    lookup_hash_entry,
    make_hash_entry,
    save_hash_cache_merged,
)
from hashing import (
    fast_hash,
    files_identical_full,
    is_same_physical_file,
    is_subpath,
    normalize_path,
    paths_overlap,
    safe_move_no_overwrite,
    to_long_path,
)

CACHE_DIR = ".photo_organizer"
HASH_CACHE_FILENAME = "hash_cache.json"
SRC_HASH_CACHE_FILENAME = "src_hash_cache.json"


def _human_size(size) -> str:
    size = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(size) < 1024:
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def _is_protected(filepath: str, protected_dirs: Optional[List[str]] = None) -> bool:
    dirs = protected_dirs if protected_dirs is not None else list(config.REUSE_PROTECTED_DIRS)
    return any(is_subpath(filepath, d) for d in dirs if d)


def _get_cache_for_drive(drive_letter: str, is_target: bool = False) -> str:
    if not drive_letter:
        return ""
    cache_dir = os.path.join(drive_letter + os.sep, CACHE_DIR)
    fname = HASH_CACHE_FILENAME if is_target else SRC_HASH_CACHE_FILENAME
    return os.path.join(cache_dir, fname)


def _hash_with_cache(filepath: str, cache_entries: dict) -> Tuple[Optional[str], int, float, float, bool]:
    """返回 (hash, size, mtime, ctime, cache_hit)。"""
    long_fp = to_long_path(filepath)
    try:
        st = os.stat(long_fp)
        fsize = st.st_size
        mtime = st.st_mtime
        ctime = st.st_ctime
    except OSError:
        return None, 0, 0.0, 0.0, False

    cached_hash = lookup_hash_entry(cache_entries, filepath, fsize, mtime)
    if cached_hash:
        return cached_hash, fsize, mtime, ctime, True

    try:
        h, _ = fast_hash(filepath, fsize)
        return h, fsize, mtime, ctime, False
    except OSError:
        return None, fsize, mtime, ctime, False


def _scan_media_files(directory: str) -> List[str]:
    """扫描目录下所有媒体文件，排除系统排除目录、缓存目录及人物硬链接相册。"""
    excluded = {d.lower() for d in config.EXCLUDED_DIRS}
    excluded.add(CACHE_DIR.lower())
    if config.DEST_FACE_ALBUM_NAME:
        excluded.add(config.DEST_FACE_ALBUM_NAME.lower())

    files: List[str] = []
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if d.lower() not in excluded]
        for f in filenames:
            if os.path.splitext(f)[1].lower() in config.MEDIA_EXTENSIONS:
                files.append(os.path.join(dirpath, f))
    return files


def _build_target_hash_index(
    target_dir: str,
    workers: int = 8,
    save_cache: bool = True,
) -> Dict[str, List[str]]:
    """扫描目标目录，建立 fast_hash -> [filepath, ...] 索引（支持多候选防快哈希碰撞误漏）。"""
    print(f"扫描目标目录: {target_dir}")
    files = _scan_media_files(target_dir)
    print(f"  目标文件数: {len(files)}")

    drv = os.path.splitdrive(os.path.abspath(target_dir))[0].upper()
    cache_path = _get_cache_for_drive(drv, is_target=True) if drv else ""
    cache_entries = load_hash_cache(cache_path) if cache_path else {}

    hash_index: Dict[str, List[str]] = defaultdict(list)
    updated_entries: Dict[str, dict] = {}
    cache_hits = 0
    computed = 0
    errors = 0

    def _process(fp: str):
        h, sz, mtime, ctime, hit = _hash_with_cache(fp, cache_entries)
        return fp, h, sz, mtime, ctime, hit

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_process, fp) for fp in files]
        iterator = as_completed(futures)
        if _HAS_TQDM:
            iterator = tqdm(iterator, total=len(files), desc="目标哈希", unit="个")
        for fut in iterator:
            fp, h, sz, mtime, ctime, hit = fut.result()
            if h:
                hash_index[h].append(fp)
                if hit:
                    cache_hits += 1
                else:
                    computed += 1
                    updated_entries[fp] = make_hash_entry(h, sz, mtime, ctime)
            else:
                errors += 1

    if save_cache and cache_path and updated_entries:
        save_hash_cache_merged(cache_path, updated_entries)

    print(f"  唯一哈希数: {len(hash_index)}, 缓存命中: {cache_hits}, 新计算: {computed}, 错误: {errors}")
    return hash_index


def _remove_or_quarantine(
    src_fp: str,
    quarantine_dir: Optional[str] = None,
) -> Tuple[str, str]:
    """执行删除或非覆盖移入隔离目录，返回 (动作标签, 目标或空串)。"""
    if quarantine_dir:
        final_q, _ = safe_move_no_overwrite(src_fp, quarantine_dir, os.path.basename(src_fp))
        return "已隔离", final_q
    os.remove(to_long_path(src_fp))
    return "已删除", ""


def cleanup_by_hash(
    target_dir: str,
    source_dirs: List[str],
    execute: bool = False,
    workers: int = 8,
    quarantine_dir: Optional[str] = None,
    protected_dirs: Optional[List[str]] = None,
) -> dict:
    """模式 1：两级哈希比对清理（快哈希初筛 + 全文件哈希二次校验 + 四重门禁）。"""
    stats = {
        "total": 0,
        "cache_hits": 0,
        "matched": 0,
        "full_verified": 0,
        "collision_rejected": 0,
        "samefile_skipped": 0,
        "protected_skipped": 0,
        "unique": 0,
        "deleted": 0,
        "freed_bytes": 0,
        "error": 0,
    }

    if not os.path.isdir(target_dir):
        print(f"[ERROR] 目标目录不存在: {target_dir}")
        return stats

    mode = ("执行隔离" if quarantine_dir else "执行删除") if execute else "试运行(dry-run)"
    print(f"=== 源文件清理 - 哈希比对模式 [{mode}] ===")
    print(f"目标目录: {target_dir}")

    # 门禁 1：拒绝源目录与目标目录重叠或包含，也拒绝与隔离目录重叠
    valid_sources: List[str] = []
    for d in source_dirs:
        if not os.path.isdir(d):
            print(f"  [WARN] 源目录不存在，跳过: {d}")
            continue
        if paths_overlap(d, target_dir):
            print(f"  [BLOCK] 源目录与目标目录重叠，已拒绝清理: {d}")
            continue
        if quarantine_dir and paths_overlap(d, quarantine_dir):
            print(f"  [BLOCK] 源目录与隔离目录重叠，已拒绝清理: {d}")
            continue
        if _is_protected(d, protected_dirs):
            print(f"  [BLOCK] 源目录位于保护目录内，已跳过: {d}")
            continue
        valid_sources.append(d)

    if not valid_sources:
        print("[ERROR] 没有合法且不重叠的源目录可清理，退出。")
        return stats

    hash_index = _build_target_hash_index(target_dir, workers=workers, save_cache=execute)
    if not hash_index:
        print("目标目录无媒体文件，退出。")
        return stats

    all_src_files: List[str] = []
    for d in valid_sources:
        files = _scan_media_files(d)
        all_src_files.extend(files)
    stats["total"] = len(all_src_files)

    if not all_src_files:
        print("源目录无媒体文件，退出。")
        return stats

    # 按盘符加载源盘缓存
    src_caches: Dict[str, dict] = {}
    src_cache_paths: Dict[str, str] = {}
    src_updates: Dict[str, Dict[str, dict]] = defaultdict(dict)
    for fp in all_src_files:
        drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
        if drv and drv not in src_caches:
            cp = _get_cache_for_drive(drv, is_target=False)
            src_cache_paths[drv] = cp
            src_caches[drv] = load_hash_cache(cp) if cp else {}

    dir_groups: Dict[str, List[Tuple[str, int, str]]] = defaultdict(list)

    def _check_one(fp: str):
        if _is_protected(fp, protected_dirs):
            return ("protected", fp, 0, None, None, 0.0, 0.0, False)
        drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
        cache = src_caches.get(drv, {})
        h, sz, mtime, ctime, hit = _hash_with_cache(fp, cache)
        if not h:
            return ("error", fp, sz, None, None, mtime, ctime, hit)
        candidates = hash_index.get(h)
        if not candidates:
            return ("unique", fp, sz, h, None, mtime, ctime, hit)

        # 门禁 2 & 4：快哈希命中后，实时校验非同物理文件 + 全文件哈希完全一致
        saw_samefile = False
        for target_fp in candidates:
            if not os.path.isfile(to_long_path(target_fp)):
                continue
            if is_same_physical_file(fp, target_fp):
                saw_samefile = True
                continue
            if files_identical_full(fp, target_fp):
                return ("verified", fp, sz, h, target_fp, mtime, ctime, hit)

        if saw_samefile:
            return ("samefile", fp, sz, h, None, mtime, ctime, hit)
        return ("collision", fp, sz, h, None, mtime, ctime, hit)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_check_one, fp) for fp in all_src_files]
        iterator = as_completed(futures)
        if _HAS_TQDM:
            iterator = tqdm(iterator, total=len(all_src_files), desc="比对源文件", unit="个")
        for fut in iterator:
            status, fp, sz, h, target_fp, mtime, ctime, hit = fut.result()
            if hit:
                stats["cache_hits"] += 1
            elif h:
                drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
                if drv:
                    src_updates[drv][fp] = make_hash_entry(h, sz, mtime, ctime)

            if status == "protected":
                stats["protected_skipped"] += 1
            elif status == "verified":
                stats["matched"] += 1
                stats["full_verified"] += 1
                dir_groups[os.path.dirname(fp)].append((fp, sz, target_fp))
            elif status == "samefile":
                stats["samefile_skipped"] += 1
            elif status == "collision":
                stats["matched"] += 1
                stats["collision_rejected"] += 1
            elif status == "unique":
                stats["unique"] += 1
            else:
                stats["error"] += 1

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_files_written: List[str] = []

    for sub_dir, matches in sorted(dir_groups.items()):
        log_lines = [
            f"# 源文件清理日志 (两级全文件校验) - {mode}",
            f"# 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"# 源目录: {sub_dir}",
            f"# 全文件验证通过数: {len(matches)}",
            "#",
            "# 格式: 状态 | 源文件 | 大小 | 目标文件",
            "#" + "-" * 80,
        ]
        dir_deleted = 0
        dir_freed = 0
        for src_fp, src_size, target_fp in sorted(matches, key=lambda x: x[0]):
            if execute:
                try:
                    # 最终执行前再次确认非同物理文件且目标存在
                    if is_same_physical_file(src_fp, target_fp) or not os.path.isfile(to_long_path(target_fp)):
                        stats["samefile_skipped"] += 1
                        continue
                    action, q_dest = _remove_or_quarantine(src_fp, quarantine_dir)
                    stats["deleted"] += 1
                    stats["freed_bytes"] += src_size
                    dir_deleted += 1
                    dir_freed += src_size
                    extra = f" -> {q_dest}" if q_dest else ""
                    log_lines.append(f"{action}{extra} | {src_fp} | {_human_size(src_size)} | {target_fp}")
                except Exception as e:
                    stats["error"] += 1
                    log_lines.append(f"失败({e}) | {src_fp} | {_human_size(src_size)} | {target_fp}")
            else:
                stats["deleted"] += 1
                stats["freed_bytes"] += src_size
                dir_deleted += 1
                dir_freed += src_size
                log_lines.append(f"可清理(dry-run) | {src_fp} | {_human_size(src_size)} | {target_fp}")

        if execute and matches:
            log_lines.append("#" + "-" * 80)
            log_lines.append(f"# 小计: 已处理 {dir_deleted} 个文件, 释放 {_human_size(dir_freed)}")
            log_path = os.path.join(sub_dir, f"_cleanup_log_{timestamp}.txt")
            try:
                with open(log_path, "w", encoding="utf-8") as f:
                    f.write("\n".join(log_lines) + "\n")
                log_files_written.append(log_path)
            except OSError as e:
                print(f"  [WARN] 无法写入日志到 {sub_dir}: {e}")

    if execute:
        for drv, updates in src_updates.items():
            cp = src_cache_paths.get(drv)
            if cp and updates:
                save_hash_cache_merged(cp, updates)

    print()
    print("=" * 60)
    print(f"{'执行' if execute else '试运行'}结果汇总 (两级哈希比对模式):")
    print(f"  源文件总数:       {stats['total']}")
    print(f"  缓存命中:         {stats['cache_hits']}")
    print(f"  全文件验证通过:   {stats['full_verified']}")
    print(f"  快哈希碰撞拦截:   {stats['collision_rejected']}")
    print(f"  同物理文件跳过:   {stats['samefile_skipped']}")
    print(f"  保护目录跳过:     {stats['protected_skipped']}")
    print(f"  无匹配(独有):     {stats['unique']}")
    print(f"  处理文件数:       {stats['deleted']}")
    print(f"  释放空间:         {_human_size(stats['freed_bytes'])}")
    print(f"  错误:             {stats['error']}")
    print("=" * 60)
    return stats


def _parse_filelist(filelist_path: str, protected_dirs: Optional[List[str]] = None):
    """解析 filelist.txt，返回 [(dest_path, source_path)] 列表。"""
    pairs = []
    dest_dir = os.path.dirname(filelist_path)
    try:
        with open(filelist_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or line.startswith("-") or line.startswith("Filename"):
                    continue
                parts = [p.strip() for p in line.split(" | ")]
                if len(parts) < 8:
                    continue
                dest_filename = parts[0]
                source_path = " | ".join(parts[7:]).strip()
                if not source_path or _is_protected(source_path, protected_dirs):
                    continue
                dest_path = os.path.join(dest_dir, dest_filename)
                pairs.append((dest_path, source_path))
    except (OSError, UnicodeDecodeError) as e:
        print(f"  [WARN] 无法读取 {filelist_path}: {e}")
    return pairs


def _collect_pairs(target_dirs: List[str], protected_dirs: Optional[List[str]] = None):
    all_pairs = []
    for target_dir in target_dirs:
        if not os.path.isdir(target_dir):
            print(f"[ERROR] 目标目录不存在: {target_dir}")
            continue
        for dirpath, _, filenames in os.walk(target_dir):
            if "filelist.txt" in filenames:
                all_pairs.extend(_parse_filelist(os.path.join(dirpath, "filelist.txt"), protected_dirs))
    return all_pairs


def cleanup_by_filelist(
    target_dirs: List[str],
    execute: bool = False,
    workers: int = 8,
    quarantine_dir: Optional[str] = None,
    protected_dirs: Optional[List[str]] = None,
) -> dict:
    """模式 2：基于 filelist.txt 溯源记录清理（含同文件防自删与全文件哈希二次校验）。"""
    mode = ("执行隔离" if quarantine_dir else "执行删除") if execute else "试运行(dry-run)"
    print(f"=== 源文件清理 - 溯源记录模式 [{mode}] ===")
    pairs = _collect_pairs(target_dirs, protected_dirs)
    stats = {
        "total": len(pairs),
        "verified": 0,
        "deleted": 0,
        "src_missing": 0,
        "dest_missing": 0,
        "samefile_skipped": 0,
        "hash_mismatch": 0,
        "error": 0,
        "freed_bytes": 0,
    }
    if not pairs:
        print("未找到任何可清理的溯源记录，退出。")
        return stats

    source_dir_groups = defaultdict(list)
    for dest_path, source_path in pairs:
        source_dir_groups[os.path.dirname(source_path)].append((dest_path, source_path))

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for src_dir, dir_pairs in sorted(source_dir_groups.items()):
        log_lines = [
            f"# 源文件清理日志 (溯源记录/全文件校验) - {mode}",
            f"# 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"# 源目录: {src_dir}",
            "#" + "-" * 80,
        ]
        for dest_path, source_path in sorted(dir_pairs, key=lambda x: x[1]):
            if not os.path.isfile(to_long_path(source_path)):
                stats["src_missing"] += 1
                continue
            if not os.path.isfile(to_long_path(dest_path)):
                stats["dest_missing"] += 1
                continue
            # 防止 _backfill_filelists 自引用或硬链接自删
            if is_same_physical_file(source_path, dest_path):
                stats["samefile_skipped"] += 1
                continue
            if any(is_subpath(source_path, td) for td in target_dirs):
                stats["samefile_skipped"] += 1
                continue
            try:
                src_size = os.path.getsize(to_long_path(source_path))
                if not files_identical_full(source_path, dest_path):
                    stats["hash_mismatch"] += 1
                    continue
                stats["verified"] += 1
                if execute:
                    action, q_dest = _remove_or_quarantine(source_path, quarantine_dir)
                    stats["deleted"] += 1
                    stats["freed_bytes"] += src_size
                    extra = f" -> {q_dest}" if q_dest else ""
                    log_lines.append(f"{action}{extra} | {source_path} | {_human_size(src_size)} | {dest_path}")
                else:
                    stats["deleted"] += 1
                    stats["freed_bytes"] += src_size
                    log_lines.append(f"可清理(dry-run) | {source_path} | {_human_size(src_size)} | {dest_path}")
            except Exception as e:
                stats["error"] += 1
                log_lines.append(f"错误({e}) | {source_path} | - | {dest_path}")

        if execute and dir_pairs and os.path.isdir(src_dir):
            log_path = os.path.join(src_dir, f"_cleanup_log_{timestamp}.txt")
            try:
                with open(log_path, "w", encoding="utf-8") as f:
                    f.write("\n".join(log_lines) + "\n")
            except OSError:
                pass

    return stats


def main():
    p = argparse.ArgumentParser(
        description="清理源盘中已整理到目标目录的重复文件（默认预览，全文件二次校验）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("target_dirs", nargs="*", default=[], help="[模式 2] 目标目录路径")
    p.add_argument("--target-dir", default=None, help="[模式 1] 目标目录")
    p.add_argument("--source-dirs", nargs="+", default=None, help="[模式 1] 源目录列表")
    p.add_argument("--execute", action="store_true", help="真正执行删除或隔离（默认为只读预览）")
    p.add_argument(
        "--quarantine-dir", default=None,
        help="可选：配合 --execute 使用，将验证通过的重复源文件移入隔离目录而非直接删除",
    )
    p.add_argument("--workers", type=int, default=8, help="并行线程数（默认 8）")

    args = p.parse_args()
    if args.target_dir and args.source_dirs:
        cleanup_by_hash(
            args.target_dir,
            args.source_dirs,
            execute=args.execute,
            workers=args.workers,
            quarantine_dir=args.quarantine_dir,
        )
    elif args.target_dirs:
        cleanup_by_filelist(
            args.target_dirs,
            execute=args.execute,
            workers=args.workers,
            quarantine_dir=args.quarantine_dir,
        )
    else:
        p.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
