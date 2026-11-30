"""目标目录 filelist.txt 增量合并原子写入与历史补全模块。"""

import logging
import os
import tempfile
from collections import defaultdict
from datetime import datetime
from typing import Dict, Iterable, List, Set

import config
from hashing import atomic_replace_file, to_long_path
from interrupt import is_interrupted

logger = logging.getLogger(__name__)

_HEADER_PREFIXES = ("#", "==", "文件名")


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} TB"


def _atomic_write_text(path: str, content: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".po_fl_", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        atomic_replace_file(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(to_long_path(tmp_path)):
            try:
                os.remove(to_long_path(tmp_path))
            except OSError:
                pass


def _parse_existing_filelist(fl_path: str) -> Dict[str, str]:
    """读取已存在的 filelist.txt，返回 {filename_lower: raw_line} 以便增量合并。"""
    existing: Dict[str, str] = {}
    if not os.path.isfile(to_long_path(fl_path)):
        return existing
    try:
        with open(to_long_path(fl_path), "r", encoding="utf-8") as f:
            for line in f:
                s = line.rstrip("\r\n")
                if not s or s.startswith(_HEADER_PREFIXES):
                    continue
                parts = s.split("\t")
                if parts and parts[0].strip():
                    existing[parts[0].strip().lower()] = s
    except OSError:
        pass
    return existing


def write_filelists(records: Iterable) -> int:
    """按目标文件夹增量合并原子写入 filelist.txt（不覆盖销毁目录已有旧记录）。"""
    dir_records: Dict[str, List] = defaultdict(list)
    for rec in records:
        if rec.status == "ok" and rec.destination:
            dir_records[os.path.dirname(rec.destination)].append(rec)

    written = 0
    for dest_dir, recs in dir_records.items():
        if is_interrupted():
            break
        if not os.path.isdir(to_long_path(dest_dir)):
            continue
        fl_path = os.path.join(dest_dir, "filelist.txt")
        merged = _parse_existing_filelist(fl_path)

        for r in recs:
            fname = os.path.basename(r.destination)
            size_str = _human_size(r.file_size) if r.file_size else "-"
            dt_str = r.date_taken or "-"
            line = f"{fname}\t{size_str}\t{dt_str}\t{r.source}"
            merged[fname.lower()] = line

        sorted_lines = [merged[k] for k in sorted(merged.keys())]
        header = [
            f"# 目录: {dest_dir}",
            f"# 更新时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  文件数: {len(sorted_lines)}",
            "文件名\t大小\t拍摄时间\t原始路径",
        ]
        try:
            _atomic_write_text(fl_path, "\n".join(header + sorted_lines) + "\n")
            written += 1
        except OSError as e:
            logger.warning("写入 filelist.txt 失败 (%s): %s", fl_path, e)

    if written:
        logger.info("已增量更新 %d 个目录的 filelist.txt", written)
    return written


def backfill_filelists(dest_roots: Set[str]) -> int:
    """为缺失 filelist.txt 的历史目标文件夹补全清单（自动去重根路径，覆盖 DJI，支持中断）。"""
    # 过滤空路径并去重（去除子目录被父目录包含的重复遍历，如 DEST_SCREENSHOT 位于 DEST_UNKNOWN 内）
    valid = sorted({os.path.abspath(r) for r in dest_roots if r and os.path.isdir(r)}, key=len)
    deduped: List[str] = []
    for r in valid:
        r_nc = os.path.normcase(r)
        if any(r_nc == os.path.normcase(p) or r_nc.startswith(os.path.normcase(p) + os.sep) for p in deduped):
            continue
        deduped.append(r)

    created = 0
    for root in deduped:
        if is_interrupted():
            break
        for dirpath, _dirnames, filenames in os.walk(root):
            if is_interrupted():
                break
            if "filelist.txt" in filenames:
                continue
            media = sorted(
                fn for fn in filenames
                if os.path.splitext(fn)[1].lower() in config.MEDIA_EXTENSIONS
            )
            if not media:
                continue
            lines = [
                f"# 目录: {dirpath}",
                f"# 补全时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  文件数: {len(media)}",
                "文件名\t大小\t拍摄时间\t原始路径",
            ]
            for fn in media:
                fp = os.path.join(dirpath, fn)
                try:
                    sz = _human_size(os.path.getsize(to_long_path(fp)))
                except OSError:
                    sz = "-"
                lines.append(f"{fn}\t{sz}\t-\t-")
            try:
                _atomic_write_text(os.path.join(dirpath, "filelist.txt"), "\n".join(lines) + "\n")
                created += 1
            except OSError:
                pass

    if created:
        logger.info("补全历史目录 filelist.txt: %d 个", created)
    return created
