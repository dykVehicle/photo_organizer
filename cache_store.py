"""统一原子 JSON 缓存存储（兼容 H 盘历史缓存格式）。

核心设计：
1. 原子落盘：同目录唯一临时文件 + UTF-8 + fsync + os.replace，异常自动清理临时文件。
2. 增量合并：落盘前重读磁盘最新缓存并与内存更新合并，局部扫描绝不清空同盘其他目录缓存。
3. 严格校验：统一规范化路径 key，要求 size 与 mtime 严格一致（不再允许 mtime/ctime 交叉误命中）。
4. 平滑兼容：无损读取历史 version=2 无 algo 字段的哈希缓存、旧浮点 NSFW 缓存与旧 meta_cache。
"""

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

from hashing import FAST_HASH_ALGO, detect_hash_algo, normalize_path, to_long_path

logger = logging.getLogger(__name__)

HASH_CACHE_VERSION = 3
META_CACHE_VERSION = 1


def atomic_write_json(path: str, data: Any) -> None:
    """原子写入 JSON 文件（UTF-8，唯一临时文件 + fsync + os.replace）。"""
    long_path = to_long_path(path)
    parent = os.path.dirname(long_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    token = f"{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}"
    tmp_path = f"{long_path}.tmp.{token}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, long_path)
    except BaseException:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def load_json_safe(path: str, default: Any = None) -> Any:
    """安全读取 UTF-8 JSON，文件不存在或损坏时返回 default。"""
    long_path = to_long_path(path)
    if not os.path.isfile(long_path):
        return {} if default is None else default
    try:
        with open(long_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning("读取缓存失败，将忽略旧文件 (%s): %s", path, e)
        return {} if default is None else default


def stat_matches_strict(entry: dict, size: int, mtime: float) -> bool:
    """严格比对文件 size 与 mtime，杜绝等长修改文件后因 ctime 未变而永久脏命中。"""
    if not isinstance(entry, dict):
        return False
    if entry.get("size") != size:
        return False
    cached_mtime = entry.get("mtime")
    if cached_mtime is None:
        return False
    return abs(float(cached_mtime) - float(mtime)) < 0.01


def _upgrade_hash_entry(raw_entry: dict) -> Optional[dict]:
    """平滑兼容旧版 version=2 哈希条目，自动补齐 algo 字段。"""
    if not isinstance(raw_entry, dict):
        return None
    h = raw_entry.get("hash")
    if not isinstance(h, str) or not h:
        return None
    algo = raw_entry.get("algo") or detect_hash_algo(h)
    if not algo:
        return None
    upgraded = dict(raw_entry)
    upgraded["algo"] = algo
    return upgraded


def load_hash_cache(cache_path: str) -> Dict[str, dict]:
    """加载哈希缓存，兼容旧版 version=2（无 algo）与新版 version=3。

    返回字典的 key 为规范化路径（同时保留原始路径映射到规范化 key，避免重复计算）。
    """
    data = load_json_safe(cache_path, default={})
    if not isinstance(data, dict):
        return {}
    ver = data.get("version")
    if ver not in (2, HASH_CACHE_VERSION):
        return {}
    raw_entries = data.get("entries", {})
    if not isinstance(raw_entries, dict):
        return {}

    result: Dict[str, dict] = {}
    for fp, entry in raw_entries.items():
        upgraded = _upgrade_hash_entry(entry)
        if not upgraded:
            continue
        # 仅保留与当前运行环境算法一致的条目，避免 xxhash 与 md5 混用
        if upgraded.get("algo") != FAST_HASH_ALGO:
            continue
        norm_key = normalize_path(fp)
        result[norm_key] = upgraded
    return result


def save_hash_cache_merged(
    cache_path: str,
    updates: Dict[str, dict],
    removals: Optional[set] = None,
) -> None:
    """增量合并保存哈希缓存：保留同盘其他目录历史条目，不因局部扫描清空整盘缓存。"""
    existing = load_hash_cache(cache_path)
    if removals:
        for rm_fp in removals:
            existing.pop(normalize_path(rm_fp), None)
    for fp, entry in updates.items():
        upgraded = _upgrade_hash_entry(entry)
        if upgraded and upgraded.get("algo") == FAST_HASH_ALGO:
            existing[normalize_path(fp)] = upgraded

    payload = {
        "version": HASH_CACHE_VERSION,
        "algo": FAST_HASH_ALGO,
        "entries": existing,
    }
    atomic_write_json(cache_path, payload)


def lookup_hash_entry(
    cache_entries: Dict[str, dict],
    filepath: str,
    size: int,
    mtime: float,
) -> Optional[str]:
    """按规范化路径与严格 size+mtime 查找缓存哈希，未命中返回 None。"""
    entry = cache_entries.get(normalize_path(filepath))
    if not entry:
        return None
    if entry.get("algo") != FAST_HASH_ALGO:
        return None
    if stat_matches_strict(entry, size, mtime):
        return entry.get("hash")
    return None


def make_hash_entry(
    file_hash: str,
    size: int,
    mtime: float,
    ctime: float = 0.0,
    algo: str = FAST_HASH_ALGO,
) -> dict:
    entry = {
        "hash": file_hash,
        "algo": algo,
        "size": size,
        "mtime": mtime,
    }
    if ctime:
        entry["ctime"] = ctime
    return entry


def load_meta_cache_entries(cache_path: str) -> Dict[str, dict]:
    """加载元数据缓存，兼容旧版原始路径 key，统一映射为规范化路径 key。"""
    data = load_json_safe(cache_path, default={})
    if not isinstance(data, dict) or data.get("version") != META_CACHE_VERSION:
        return {}
    raw_entries = data.get("entries", {})
    if not isinstance(raw_entries, dict):
        return {}
    return {normalize_path(k): v for k, v in raw_entries.items() if isinstance(v, dict)}


def save_meta_cache_merged(
    cache_path: str,
    updates: Dict[str, dict],
    removals: Optional[set] = None,
) -> None:
    """增量合并保存元数据缓存，局部扫描不覆盖清空整盘缓存。"""
    existing = load_meta_cache_entries(cache_path)
    if removals:
        for rm_fp in removals:
            existing.pop(normalize_path(rm_fp), None)
    for fp, entry in updates.items():
        if isinstance(entry, dict):
            existing[normalize_path(fp)] = entry
    payload = {
        "version": META_CACHE_VERSION,
        "entries": existing,
    }
    atomic_write_json(cache_path, payload)


class ThrottledJsonCache:
    """带增量合并、脏标记与时间/数量节流的通用 JSON 缓存管理器。"""

    def __init__(
        self,
        cache_path: str,
        save_interval_sec: float = 20.0,
        save_interval_count: int = 500,
    ):
        self.cache_path = cache_path
        self.save_interval_sec = save_interval_sec
        self.save_interval_count = save_interval_count
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = {}
        self._dirty_count = 0
        self._last_save = time.monotonic()

    def load(self, loader_fn=None) -> Dict[str, Any]:
        with self._lock:
            if loader_fn is not None:
                self._data = loader_fn(self.cache_path)
            else:
                raw = load_json_safe(self.cache_path, default={})
                self._data = raw if isinstance(raw, dict) else {}
            self._dirty_count = 0
            self._last_save = time.monotonic()
            return self._data

    @property
    def data(self) -> Dict[str, Any]:
        return self._data

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value
            self._dirty_count += 1

    def maybe_flush(self, saver_fn=None) -> bool:
        with self._lock:
            if self._dirty_count == 0:
                return False
            now = time.monotonic()
            if (
                self._dirty_count < self.save_interval_count
                and (now - self._last_save) < self.save_interval_sec
            ):
                return False
            snapshot = dict(self._data)
            self._dirty_count = 0
            self._last_save = now
        self._write_snapshot(snapshot, saver_fn)
        return True

    def flush(self, saver_fn=None) -> bool:
        with self._lock:
            if self._dirty_count == 0:
                return False
            snapshot = dict(self._data)
            self._dirty_count = 0
            self._last_save = time.monotonic()
        self._write_snapshot(snapshot, saver_fn)
        return True

    def _write_snapshot(self, snapshot: Dict[str, Any], saver_fn=None) -> None:
        if not self.cache_path:
            return
        if saver_fn is not None:
            saver_fn(self.cache_path, snapshot)
        else:
            atomic_write_json(self.cache_path, snapshot)
