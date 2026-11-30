"""磁盘扫描模块：二级展开 + 多线程并行扫描（照片+视频）"""

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from typing import List, Optional, Set, Tuple

from tqdm import tqdm

from config import (
    DEFAULT_WORKERS,
    EXCLUDED_DIRS,
    MEDIA_EXTENSIONS,
    VIDEO_EXTENSIONS,
    get_all_drives,
    get_excluded_drive_letters,
)
from hashing import is_subpath, normalize_path
from interrupt import is_interrupted

logger = logging.getLogger(__name__)


def _interruptible_as_completed(futures, timeout_per_poll=1.0):
    pending = set(futures)
    while pending:
        if is_interrupted():
            for f in pending:
                f.cancel()
            return
        done, pending = wait(pending, timeout=timeout_per_poll, return_when=FIRST_COMPLETED)
        yield from done


class _ScanStats:
    """线程安全的扫描统计（支持按目录批量聚合更新，降低多线程锁竞争）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self.dirs_scanned = 0
        self.dirs_skipped_rule = 0
        self.dirs_skipped_perm = 0
        self.photo_count = 0
        self.video_count = 0

    def add_batch(self, dirs: int = 0, skipped_rule: int = 0,
                  skipped_perm: int = 0, photos: int = 0, videos: int = 0) -> None:
        with self._lock:
            self.dirs_scanned += dirs
            self.dirs_skipped_rule += skipped_rule
            self.dirs_skipped_perm += skipped_perm
            self.photo_count += photos
            self.video_count += videos

    def add_skipped_perm(self) -> None:
        with self._lock:
            self.dirs_skipped_perm += 1

    def summary(self) -> str:
        total = self.photo_count + self.video_count
        return (
            f"扫描统计: {self.dirs_scanned} 个目录, "
            f"跳过 {self.dirs_skipped_rule}(排除规则) + {self.dirs_skipped_perm}(权限), "
            f"发现 {total} 个媒体文件 (照片 {self.photo_count}, 视频 {self.video_count})"
        )


def _should_skip_dir(
    dirname: str,
    no_exclude: bool = False,
    include_hidden: bool = False,
) -> bool:
    if no_exclude:
        return False
    lower = dirname.lower()
    if lower in EXCLUDED_DIRS:
        return True
    if not include_hidden and lower[0:1] in (".", "$"):
        return True
    return False


def _dedup_roots(roots: List[str]) -> List[str]:
    """规范化并去除重复/父子重叠的扫描根目录（保留更上层目录，防止同文件被扫多次）。"""
    valid: List[str] = []
    for r in roots:
        if os.path.exists(r):
            valid.append(os.path.abspath(r))
        else:
            logger.warning("目录不存在，跳过: %s", r)

    # 按规范化路径长度升序排序，父目录自然排在子目录前面
    valid.sort(key=lambda p: len(normalize_path(p)))
    deduped: List[str] = []
    for p in valid:
        if any(is_subpath(p, parent) for parent in deduped):
            logger.info("扫描目录已包含在上级目录中，自动去重跳过: %s", p)
            continue
        deduped.append(p)
    return deduped


def _scan_root_files(
    root: str,
    no_exclude: bool = False,
    include_hidden: bool = False,
    stats: Optional[_ScanStats] = None,
) -> Tuple[List[str], List[str]]:
    """扫描根目录直属文件（不递归），同时返回一级子目录列表。"""
    root_media: List[str] = []
    subdirs: List[str] = []
    skipped_rule = 0
    photos = 0
    videos = 0
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if is_interrupted():
                    break
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if not _should_skip_dir(entry.name, no_exclude, include_hidden):
                            subdirs.append(entry.path)
                        else:
                            skipped_rule += 1
                    elif entry.is_file(follow_symlinks=False):
                        ext = os.path.splitext(entry.name)[1].lower()
                        if ext in MEDIA_EXTENSIONS:
                            root_media.append(entry.path)
                            if ext in VIDEO_EXTENSIONS:
                                videos += 1
                            else:
                                photos += 1
                except PermissionError:
                    if stats:
                        stats.add_skipped_perm()
                except OSError:
                    pass
    except PermissionError:
        if stats:
            stats.add_skipped_perm()
    except OSError:
        pass

    if stats:
        stats.add_batch(dirs=1, skipped_rule=skipped_rule, photos=photos, videos=videos)
    return root_media, subdirs


def scan_directory(
    root: str,
    pbar: Optional[tqdm] = None,
    lock: Optional[threading.Lock] = None,
    stats: Optional[_ScanStats] = None,
    no_exclude: bool = False,
    include_hidden: bool = False,
) -> List[str]:
    """递归扫描单个目录，返回所有媒体文件的绝对路径列表。线程安全。"""
    media_files: List[str] = []

    def _on_walk_error(err: OSError) -> None:
        if stats and isinstance(err, PermissionError):
            stats.add_skipped_perm()

    try:
        for dirpath, dirnames, filenames in os.walk(
            root, topdown=True, onerror=_on_walk_error, followlinks=False
        ):
            if is_interrupted():
                break

            orig_count = len(dirnames)
            dirnames[:] = [
                d for d in dirnames
                if not _should_skip_dir(d, no_exclude, include_hidden)
            ]
            skipped_rule = orig_count - len(dirnames)

            dir_photos = 0
            dir_videos = 0
            for fname in filenames:
                ext = os.path.splitext(fname)[1].lower()
                if ext in MEDIA_EXTENSIONS:
                    media_files.append(os.path.join(dirpath, fname))
                    if ext in VIDEO_EXTENSIONS:
                        dir_videos += 1
                    else:
                        dir_photos += 1

            dir_total = dir_photos + dir_videos
            if stats:
                stats.add_batch(
                    dirs=1, skipped_rule=skipped_rule,
                    photos=dir_photos, videos=dir_videos,
                )
            if pbar is not None and dir_total > 0:
                display = dirpath[-60:] if len(dirpath) > 60 else dirpath
                if lock:
                    with lock:
                        pbar.update(dir_total)
                        pbar.set_postfix_str(display, refresh=False)
                else:
                    pbar.update(dir_total)
                    pbar.set_postfix_str(display, refresh=False)
    except PermissionError:
        if stats:
            stats.add_skipped_perm()
    return media_files


def scan_all_drives(
    custom_dirs: Optional[List[str]] = None,
    exclude_drives: Optional[Set[str]] = None,
    max_workers: int = DEFAULT_WORKERS,
    no_exclude: bool = False,
    include_hidden: bool = False,
) -> List[str]:
    """二级展开 + 多线程并行扫描（照片+视频），自动去重重叠目录且不重复扫描单层目录。"""
    excluded_letters = get_excluded_drive_letters()
    if exclude_drives:
        excluded_letters |= exclude_drives

    if custom_dirs:
        roots = custom_dirs
    else:
        all_drives = get_all_drives()
        roots = [d for d in all_drives if d[0].upper() not in excluded_letters]

    valid_roots = _dedup_roots(roots)

    logger.info("将扫描以下根目录: %s", valid_roots)
    logger.info("排除的盘符: %s", excluded_letters)
    if no_exclude:
        logger.info("已禁用目录排除规则（--no-exclude）")
    if include_hidden:
        logger.info("包含隐藏目录（--include-hidden）")

    if not valid_roots:
        return []

    stats = _ScanStats()
    all_media: List[str] = []
    scan_tasks: List[str] = []

    for root in valid_roots:
        if is_interrupted():
            break
        root_media, subdirs = _scan_root_files(root, no_exclude, include_hidden, stats=stats)
        all_media.extend(root_media)
        # 修复单层目录双倍扫描 Bug：直属文件已由 _scan_root_files 收集，仅将一级子目录加入并行递归队列
        if subdirs:
            scan_tasks.extend(subdirs)

    logger.info(
        "二级展开后共 %d 个子目录任务（根目录直属文件 %d 个）",
        len(scan_tasks), len(all_media),
    )

    if not scan_tasks or is_interrupted():
        logger.info(stats.summary())
        logger.info("扫描完成，共发现 %d 个媒体文件", len(all_media))
        return all_media

    workers = min(len(scan_tasks), max_workers)
    logger.info("使用 %d 线程并行扫描...", workers)

    lock = threading.Lock()
    with tqdm(desc="扫描文件", unit="个", initial=len(all_media), dynamic_ncols=True) as pbar:
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            futures = {
                pool.submit(
                    scan_directory, task, pbar, lock, stats,
                    no_exclude, include_hidden,
                ): task
                for task in scan_tasks
            }
            for future in _interruptible_as_completed(futures):
                task = futures[future]
                try:
                    found = future.result()
                    all_media.extend(found)
                except Exception as e:
                    logger.error("扫描出错 %s: %s", task, e)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    logger.info(stats.summary())
    logger.info("扫描完成，共发现 %d 个媒体文件", len(all_media))
    return all_media
