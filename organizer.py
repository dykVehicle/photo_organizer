"""文件整理模块：复制、去重、目录管理、设备过滤（三阶段并行优化）"""

import json
import logging
import os
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set

try:
    import xxhash
    _USE_XXHASH = True
except ImportError:
    import hashlib
    _USE_XXHASH = False

from tqdm import tqdm

import config
from cache_store import (
    atomic_write_json,
    load_hash_cache as _cs_load_hash_cache,
    lookup_hash_entry as _cs_lookup_hash_entry,
    make_hash_entry as _cs_make_hash_entry,
    save_hash_cache_merged as _cs_save_hash_cache_merged,
)
from classifier import DeviceType, classify_device, is_target_device
from exif_reader import PhotoInfo, _parse_date_from_filename
from hashing import (
    FAST_HASH_ALGO,
    file_fast_hash as _file_fast_hash,
    files_identical_full,
    is_same_physical_file,
    is_subpath,
    normalize_path,
    safe_copy_no_overwrite,
    safe_move_no_overwrite,
    same_drive as _same_drive,
    to_long_path,
)
from interrupt import is_interrupted

logger = logging.getLogger(__name__)

BUF_SIZE = 1024 * 1024
CACHE_DIR = ".photo_organizer"
HASH_CACHE_FILENAME = "hash_cache.json"
SRC_HASH_CACHE_FILENAME = "src_hash_cache.json"
_HASH_CACHE_VERSION = 3


def _get_target_label_set() -> frozenset:
    """动态读取 TARGET_DEVICE_LABELS，避免导入期冻结。"""
    return frozenset(l.lower() for l in config.TARGET_DEVICE_LABELS) if config.TARGET_DEVICE_LABELS else frozenset()


def _time_match(entry: dict, mtime: float, ctime: float = 0.0) -> bool:
    """严格比对 mtime（避免等长改写后仅因 ctime 未变导致永久脏命中）。"""
    cached_mtime = entry.get("mtime", 0.0)
    if cached_mtime <= 0 or mtime <= 0:
        return False
    return abs(mtime - cached_mtime) < 0.01


def _get_backup_cache_dir(output_root: str = "", create: bool = True):
    """获取目标盘上的统一备份缓存目录"""
    ref = output_root or config.REPORT_DIR or config.DEST_CAMERA
    if not ref:
        return None
    drv = os.path.splitdrive(os.path.abspath(ref))[0]
    if not drv:
        return None
    d = os.path.join(drv + os.sep, CACHE_DIR)
    if not create:
        return d
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except OSError:
        return None


def _load_hash_cache(cache_path: str) -> Dict[str, dict]:
    """加载哈希缓存（兼容旧版 version=2 与新版 version=3）。"""
    return _cs_load_hash_cache(cache_path)


def _save_hash_cache(cache_path: str, entries: Dict[str, dict]) -> None:
    """增量合并原子保存哈希缓存到磁盘。"""
    try:
        _cs_save_hash_cache_merged(cache_path, entries)
        logger.info(f"哈希缓存已保存: {len(entries)} 条更新 → {cache_path}")
    except OSError as e:
        logger.warning(f"保存哈希缓存失败: {e}")


def _interruptible_as_completed(futures, timeout_per_poll=1.0):
    """
    可中断的 as_completed 替代：每隔 timeout_per_poll 秒检查一次中断标志。
    解决 Windows 上 as_completed 阻塞导致 Ctrl+C 无法中断的问题。
    """
    pending = set(futures)
    while pending:
        if is_interrupted():
            for f in pending:
                f.cancel()
            return
        done, pending = wait(pending, timeout=timeout_per_poll, return_when=FIRST_COMPLETED)
        yield from done
COPY_BUF = 4 * 1024 * 1024  # 4 MB — 复制文件缓冲
MAX_COPY_WORKERS = 8        # 复制阶段最大并发（减少 HDD 磁头跳转）


@dataclass
class CopyRecord:
    """单条复制记录"""
    source: str
    destination: str
    device_type: str
    media_type: str          # "photo" | "video"
    make: str
    model: str
    date_taken: str
    has_exif_date: bool
    file_size: int
    # ok / skipped_dup / skipped_exists / skipped_filtered /
    # skipped_not_target / skipped_no_device / error / dry_run
    status: str = "ok"
    error_msg: str = ""
    file_hash: str = ""
    dup_of: str = ""         # 重复时记录原始文件路径
    extra_info: Dict = field(default_factory=dict)  # 拍摄参数等额外信息


@dataclass
class OrganizeResult:
    """整理结果汇总"""
    records: List[CopyRecord] = field(default_factory=list)
    total_found: int = 0
    copied: int = 0
    skipped_dup: int = 0
    skipped_exists: int = 0
    skipped_filtered: int = 0
    skipped_not_target: int = 0
    skipped_no_device: int = 0
    nsfw_count: int = 0
    document_count: int = 0
    errors: int = 0


def _get_dest_root(device_type: DeviceType, is_target: bool = True) -> str:
    if is_target or not config.DEST_CAMERA_OTHER:
        mapping = {
            DeviceType.CAMERA: config.DEST_CAMERA,
            DeviceType.PHONE: config.DEST_PHONE,
            DeviceType.UNKNOWN: config.DEST_UNKNOWN,
        }
    else:
        mapping = {
            DeviceType.CAMERA: config.DEST_CAMERA_OTHER,
            DeviceType.PHONE: config.DEST_PHONE_OTHER,
            DeviceType.UNKNOWN: config.DEST_UNKNOWN,
        }
    return mapping[device_type]


def _get_quarter(month: int) -> int:
    return (month - 1) // 3 + 1


def _quarter_label(month: int) -> str:
    q = _get_quarter(month)
    m_start = (q - 1) * 3 + 1
    m_end = q * 3
    months = "-".join(str(m) for m in range(m_start, m_end + 1))
    return f"Q{q}-M{months}"


def _sanitize_folder_name(name: str) -> str:
    name = name.strip()
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', '_', name)
    name = re.sub(r'\s+', ' ', name)
    name = name.strip('. ')
    return name or "未知型号"


def _build_device_label(info: PhotoInfo) -> str:
    inferred_dji = (info.extra or {}).get("_dji_inferred_label")
    if inferred_dji:
        return inferred_dji

    make = info.make.strip() if info.make else ""
    model = info.model.strip() if info.model else ""
    make_lower = make.lower()

    # 1. Make 规范化（如 "NIKON CORPORATION" → "Nikon"）
    normalized = config.MAKE_NORMALIZE.get(make_lower)
    if normalized:
        make = normalized
        make_lower = make.lower()

    # 2. 去除 model 中重复的 make 前缀（如 Nikon "NIKON D70s" → "D70s"）
    model_lower = model.lower()
    if make_lower and model_lower.startswith(make_lower):
        model = model[len(make_lower):].strip()
        model_lower = model.lower()

    # 3. Model 别名规范化（合并变体，如 "mione_plus" → "MiOne"）
    alias = config.MODEL_ALIASES.get(model_lower)
    if alias:
        model = alias
        model_lower = model.lower()

    exact_label = config.EXACT_DEVICE_LABELS.get(f"{make_lower} {model_lower}".strip())
    marketing = None

    if not make and not model:
        label = "未知型号"
    else:
        # 4. 按品牌查找营销名
        if exact_label:
            label = exact_label
            marketing = "__done__"
        elif "dji" in make_lower:
            merged = config.DJI_MODEL_NAMES.get(model_lower)
            if not merged:
                writing_app = (info.extra.get("writing_application") or "").lower()
                for app_key, name in config.DJI_APP_NAMES.items():
                    if app_key in writing_app:
                        merged = name
                        break
            if merged:
                label = merged
                marketing = "__done__"
        elif any(kw in make_lower for kw in ("xiaomi", "redmi", "poco")):
            marketing = config.XIAOMI_MODEL_NAMES.get(model_lower)
            if not marketing:
                code = config._XIAOMI_NAME_TO_CODE.get(f"{make_lower} {model_lower}".strip())
                if code:
                    label = _sanitize_folder_name(f"{make} {model} {code}")
                    marketing = "__done__"
            if marketing != "__done__":
                pass
        elif "huawei" in make_lower:
            marketing = config.HUAWEI_MODEL_NAMES.get(model_lower)
        elif "samsung" in make_lower:
            marketing = config.SAMSUNG_MODEL_NAMES.get(model_lower)

        # 5. 构建标签
        if marketing == "__done__":
            pass
        elif marketing and model:
            if marketing.lower().startswith(make_lower):
                label = _sanitize_folder_name(f"{marketing} {model}")
            else:
                label = _sanitize_folder_name(f"{make} {marketing} {model}")
        elif make and model:
            label = _sanitize_folder_name(f"{make} {model}")
        else:
            label = _sanitize_folder_name(make or model)

    # 6. 源目录后缀（区分同型号不同手机）
    for src_dir, suffix in config.SOURCE_DEVICE_SUFFIX.items():
        if os.path.normcase(info.filepath).startswith(os.path.normcase(src_dir) + os.sep):
            label = f"{label} ({suffix})"
            break
    else:
        # 7. 从输出目录的设备文件夹名继承后缀（防止 wz 等自定义后缀丢失，零硬编码目录前缀）
        from routing import RuntimePaths, get_top_subdir_under_output
        _paths = RuntimePaths.from_config()
        if _paths.output_root:
            _top = get_top_subdir_under_output(info.filepath, _paths.output_root)
            if _top and _top.lower() in _paths.classified_top_dir_names():
                _rel_parts = os.path.relpath(
                    os.path.abspath(info.filepath), os.path.abspath(_paths.output_root)
                ).split(os.sep)
                if len(_rel_parts) >= 3:
                    _existing = _rel_parts[1]
                    _m = re.match(r'^(.+?)\s*\((\w+)\)$', _existing)
                    if _m and _m.group(1).strip().lower() == label.lower():
                        label = _existing

    return label


from time_utils import (
    get_true_shooting_time as _get_true_shooting_time,
    set_file_times as _set_file_times,
    is_reasonable_date as _is_reasonable_date,
)


def _get_effective_date(info: PhotoInfo, device_type: DeviceType):
    true_dt = _get_true_shooting_time(info, device_type)
    if true_dt:
        return true_dt, True
    return None, False


def _build_dest_path(device_type: DeviceType, info: PhotoInfo, is_target: bool = True) -> str:
    root = _get_dest_root(device_type, is_target)
    filename = os.path.basename(info.filepath)
    effective_date, is_exif = _get_effective_date(info, device_type)

    if device_type in (DeviceType.CAMERA, DeviceType.PHONE):
        device_label = _build_device_label(info)
        if effective_date:
            date_folder = f"{effective_date.year}-{_quarter_label(effective_date.month)}"
            return os.path.join(root, device_label, date_folder, filename)
        else:
            return os.path.join(root, device_label, config.NO_EXIF_DATE_FOLDER, filename)
    else:
        if effective_date:
            date_folder = f"{effective_date.year}-{_quarter_label(effective_date.month)}"
            if not is_exif:
                date_folder += "_按修改时间"
            return os.path.join(root, date_folder, filename)
        else:
            return os.path.join(root, config.NO_EXIF_DATE_FOLDER, filename)


def _resolve_conflict(dest_path: str, assigned: Optional[Set[str]] = None) -> str:
    """路径去冲突：同时检查磁盘已有文件和本批次已分配的目标路径。"""
    norm = os.path.normcase(dest_path)
    if not os.path.exists(dest_path) and (assigned is None or norm not in assigned):
        return dest_path
    base, ext = os.path.splitext(dest_path)
    counter = 1
    while True:
        new_path = f"{base}_po{counter}{ext}"
        norm_new = os.path.normcase(new_path)
        if not os.path.exists(new_path) and (assigned is None or norm_new not in assigned):
            return new_path
        counter += 1


HASH_SAMPLE_SIZE = 16 * 1024  # 16 KB（从 64KB 减少，单次 SMB 读取即可完成）


def should_filter_small_image(info: PhotoInfo) -> bool:
    if info.media_type == "video":
        return False
    if info.file_size > 0 and info.file_size < config.MIN_FILE_SIZE_BYTES:
        return True
    if config.MIN_IMAGE_DIMENSION > 0 and info.width > 0 and info.height > 0:
        if info.width < config.MIN_IMAGE_DIMENSION and info.height < config.MIN_IMAGE_DIMENSION:
            return True
    return False


def copy_photo(
    info: PhotoInfo,
    device_type: DeviceType,
    seen_hashes: Set[str],
    dry_run: bool = False,
) -> CopyRecord:
    dest_path = _build_dest_path(device_type, info)
    effective_date, _ = _get_effective_date(info, device_type)
    date_str = effective_date.strftime("%Y-%m-%d %H:%M:%S") if effective_date else ""

    record = CopyRecord(
        source=info.filepath,
        destination=dest_path,
        device_type=device_type.value,
        media_type=info.media_type,
        make=info.make,
        model=info.model,
        date_taken=date_str,
        has_exif_date=info.has_exif_date,
        file_size=info.file_size,
    )

    if device_type == DeviceType.UNKNOWN and should_filter_small_image(info):
        record.status = "skipped_filtered"
        return record

    try:
        file_hash = _file_fast_hash(info.filepath, info.file_size)
    except Exception as e:
        record.status = "error"
        record.error_msg = f"计算哈希失败: {e}"
        return record

    if file_hash in seen_hashes:
        record.status = "skipped_dup"
        return record

    seen_hashes.add(file_hash)

    dest_path = _resolve_conflict(dest_path)
    record.destination = dest_path

    if dry_run:
        record.status = "dry_run"
        return record

    try:
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        shutil.copy2(info.filepath, dest_path)
        record.status = "ok"
    except Exception as e:
        record.status = "error"
        record.error_msg = str(e)

    return record


# ── 三阶段并行处理（带设备过滤） ──


def _is_screenshot(filepath: str) -> bool:
    """通过文件名关键词判断是否为截图"""
    filename = os.path.basename(filepath).lower()
    return any(kw in filename for kw in config.SCREENSHOT_KEYWORDS)


@dataclass
class _PreparedItem:
    info: PhotoInfo
    device_type: DeviceType
    record: CopyRecord
    file_hash: Optional[str] = None
    needs_copy: bool = True
    is_target: bool = True
    is_screenshot: bool = False
    is_dji: bool = False
    _file_mtime: float = 0.0
    _file_ctime: float = 0.0
    nsfw_score: float = -1.0  # -1 表示未检测
    document_score: float = -1.0  # -1 表示未检测


def _make_record(info: PhotoInfo, device_type: DeviceType, is_target: bool = True) -> CopyRecord:
    effective_date, _ = _get_effective_date(info, device_type)
    date_str = effective_date.strftime("%Y-%m-%d %H:%M:%S") if effective_date else ""
    dest_path = _build_dest_path(device_type, info, is_target) if device_type != DeviceType.UNKNOWN or info.has_exif_date or info.file_modified else ""

    note = ""
    device_source = info.extra.get("device_source", "")
    if device_source:
        note = device_source
    elif device_type == DeviceType.UNKNOWN:
        if info.media_type == "video" and not info.make:
            note = "无法识别视频设备信息"
        elif not info.make:
            note = "无EXIF设备信息"
    elif not info.has_exif_date and not info.date_taken:
        note = "无EXIF日期，使用文件修改时间" if info.file_modified else "无任何日期信息"

    return CopyRecord(
        source=info.filepath,
        destination=dest_path,
        device_type=device_type.value,
        media_type=info.media_type,
        make=info.make,
        model=info.model,
        date_taken=date_str,
        has_exif_date=info.has_exif_date,
        file_size=info.file_size,
        error_msg=note,
        extra_info={k: v for k, v in info.extra.items() if v and k != "device_source"},
    )


def _prepare_one(
    info: PhotoInfo,
    target_devices: Optional[Set[str]],
    copy_all: bool,
    copy_unknown: bool,
    copy_unknown_photo: bool = False,
    copy_unknown_video: bool = False,
    src_hash_entries: Optional[Dict[str, dict]] = None,
    explicit_devices: bool = False,
) -> _PreparedItem:
    """阶段 1：分类 + 设备过滤 + 小图过滤 + 计算哈希（带源盘缓存）"""
    if is_interrupted():
        device_type = classify_device(info)
        record = _make_record(info, device_type)
        return _PreparedItem(info=info, device_type=device_type, record=record, needs_copy=False)

    # 先通过 writing_application 补全 DJI 品牌，再进行设备分类
    is_dji = "dji" in (info.make or "").lower()
    if not is_dji:
        writing_app = ((info.extra or {}).get("writing_application") or "").lower()
        if writing_app.startswith("dji"):
            is_dji = True
            if not info.make:
                info.make = "DJI"

    device_type = classify_device(info)

    # 截图检测（截图文件走独立目录，绕过设备过滤）
    screenshot = _is_screenshot(info.filepath)

    # 判断是否为目标设备（优先级：CLI显式 --devices > config.TARGET_DEVICE_LABELS > 默认品牌规则）
    target_label_set = _get_target_label_set()
    if device_type == DeviceType.UNKNOWN:
        is_target = False
    elif explicit_devices and target_devices:
        is_target = is_target_device(info, target_devices)
    elif target_label_set:
        label = _build_device_label(info)
        is_target = label.lower() in target_label_set
    else:
        is_target = is_target_device(info, target_devices) if target_devices else True

    record = _make_record(info, device_type, is_target)
    item = _PreparedItem(info=info, device_type=device_type, record=record,
                         is_target=is_target, is_screenshot=screenshot, is_dji=is_dji)

    # 文件已在输出目录的已分类文件夹中 → 跳过设备过滤，后续路由会保留原位（数据驱动，零硬编码）
    from routing import RuntimePaths, is_in_classified_dir
    _src_already_classified = is_in_classified_dir(info.filepath, RuntimePaths.from_config())

    # ── 设备过滤（截图和 DJI 不受设备过滤影响，已分类文件跳过） ──
    if not screenshot and not is_dji and not _src_already_classified:
        if device_type == DeviceType.UNKNOWN:
            should_copy_unknown = (
                copy_unknown
                or (copy_unknown_photo and info.media_type == "photo")
                or (copy_unknown_video and info.media_type == "video")
            )
            if not should_copy_unknown:
                if info.make:
                    record.status = "skipped_not_target"
                else:
                    record.status = "skipped_no_device"
                item.needs_copy = False
                return item
        elif not copy_all:
            if not is_target:
                record.status = "skipped_not_target"
                item.needs_copy = False
                return item

    # ── 小图过滤（已分类文件夹中的文件跳过） ──
    if (not _src_already_classified
            and device_type == DeviceType.UNKNOWN and should_filter_small_image(info)):
        record.status = "skipped_filtered"
        item.needs_copy = False
        return item

    # ── 计算哈希（带源盘缓存，复用 PhotoInfo 已有的 size/mtime 避免额外 stat） ──
    try:
        file_mtime = info.file_modified.timestamp() if info.file_modified else None
        try:
            _st = os.stat(info.filepath)
            file_ctime = _st.st_ctime
            if file_mtime is None:
                file_mtime = _st.st_mtime
        except OSError:
            file_ctime = 0.0
        if src_hash_entries and file_mtime is not None:
            cached_hash = _cs_lookup_hash_entry(
                src_hash_entries, info.filepath, info.file_size, file_mtime
            )
            if cached_hash:
                item.file_hash = cached_hash
                item._file_mtime = file_mtime
                item._file_ctime = file_ctime
                return item
        item.file_hash = _file_fast_hash(info.filepath, info.file_size)
        if file_mtime is None:
            file_mtime = os.stat(info.filepath).st_mtime
        item._file_mtime = file_mtime
        item._file_ctime = file_ctime
    except Exception as e:
        record.status = "error"
        record.error_msg = f"计算哈希失败: {e}"
        item.needs_copy = False

    return item


def _fast_copy(src: str, dst: str) -> str:
    """非覆盖安全复制（兼容旧调用签名），返回警告或空字符串。"""
    _, warning = safe_copy_no_overwrite(
        src, os.path.dirname(dst), os.path.basename(dst),
        is_interrupted_fn=is_interrupted,
    )
    return warning or ""


def _scan_dirs_for_reuse(
    scan_roots: List[str],
    output_root: str = "",
    max_workers: int = 8,
    dry_run: bool = False,
) -> Dict[str, str]:
    """仅扫描显式限定的目录列表（output_root 与 --reuse-dirs），建立 fast_hash → filepath 索引。

    安全红线：
    - 绝不扫描目标盘上未指定的无关目录。
    - 自动跳过排除目录、缓存目录、人物硬链接相册与保护目录（复用时不扫描非允许目录）。
    - 绝不产生或执行静默删重列表。
    - dry_run 模式下不写任何缓存文件。
    """
    from config import MEDIA_EXTENSIONS, EXCLUDED_DIRS
    hash_index: Dict[str, str] = {}
    all_files: List[str] = []

    excluded_lower = {d.lower() for d in EXCLUDED_DIRS}
    excluded_lower.add(CACHE_DIR.lower())
    if config.DEST_FACE_ALBUM_NAME:
        excluded_lower.add(config.DEST_FACE_ALBUM_NAME.lower())

    valid_roots: List[str] = []
    seen_roots: Set[str] = set()
    for r in scan_roots:
        if not r or not os.path.isdir(r):
            continue
        nr = normalize_path(r)
        if nr not in seen_roots:
            seen_roots.add(nr)
            valid_roots.append(r)

    if not valid_roots:
        return hash_index

    logger.info(f"扫描限定复用目录 ({len(valid_roots)} 个) 建立哈希索引...")
    for root_dir in valid_roots:
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d.lower() not in excluded_lower]
            for fn in files:
                if os.path.splitext(fn)[1].lower() in MEDIA_EXTENSIONS:
                    all_files.append(os.path.join(root, fn))

    if not all_files:
        return hash_index

    # 按盘符加载缓存
    caches_by_drive: Dict[str, Dict[str, dict]] = {}
    cache_paths_by_drive: Dict[str, str] = {}
    updates_by_drive: Dict[str, Dict[str, dict]] = {}
    for fp in all_files:
        drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
        if drv and drv not in caches_by_drive:
            cp = os.path.join(drv + os.sep, CACHE_DIR, HASH_CACHE_FILENAME)
            cache_paths_by_drive[drv] = cp
            caches_by_drive[drv] = _load_hash_cache(cp)
            updates_by_drive[drv] = {}

    def _in_output(path: str) -> bool:
        return bool(output_root) and is_subpath(path, output_root)

    to_hash: List[str] = []
    cache_hits = 0
    for fp in all_files:
        if is_interrupted():
            break
        drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
        cached_entries = caches_by_drive.get(drv, {})
        try:
            st = os.stat(to_long_path(fp))
            h = _cs_lookup_hash_entry(cached_entries, fp, st.st_size, st.st_mtime)
            if h:
                if h not in hash_index or (_in_output(fp) and not _in_output(hash_index[h])):
                    hash_index[h] = fp
                cache_hits += 1
                continue
        except OSError:
            continue
        to_hash.append(fp)

    if cache_hits:
        logger.info(f"复用哈希缓存命中 {cache_hits}/{len(all_files)} 个文件，需计算: {len(to_hash)} 个")

    if to_hash and not is_interrupted():
        def _hash_one(fp: str):
            if is_interrupted():
                return fp, None, 0.0, 0.0, 0
            try:
                st = os.stat(to_long_path(fp))
                h = _file_fast_hash(fp, st.st_size)
                return fp, h, st.st_mtime, st.st_ctime, st.st_size
            except Exception:
                return fp, None, 0.0, 0.0, 0

        with tqdm(total=len(to_hash), desc="索引限定目录", unit="个") as pbar:
            pool = ThreadPoolExecutor(max_workers=max_workers)
            try:
                futs = {pool.submit(_hash_one, fp): fp for fp in to_hash}
                for fut in _interruptible_as_completed(futs):
                    fp, h, mtime, ctime, size = fut.result()
                    if h:
                        if h not in hash_index or (_in_output(fp) and not _in_output(hash_index[h])):
                            hash_index[h] = fp
                        drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
                        if drv in updates_by_drive:
                            updates_by_drive[drv][fp] = _cs_make_hash_entry(h, size, mtime, ctime)
                    pbar.update(1)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

    if not dry_run and not is_interrupted():
        for drv, updates in updates_by_drive.items():
            if updates and drv in cache_paths_by_drive:
                _save_hash_cache(cache_paths_by_drive[drv], updates)

    logger.info(f"限定目录哈希索引完成: {len(hash_index)} 个唯一文件")
    return hash_index


def _append_note(record: CopyRecord, msg: str):
    """向备注追加信息，不覆盖已有内容"""
    if record.error_msg:
        record.error_msg += "; " + msg
    else:
        record.error_msg = msg


_JUNK_FILES = {"filelist.txt", "thumbs.db", "desktop.ini", ".ds_store"}


def _cleanup_empty_dirs(root: str, log: logging.Logger) -> None:
    """自底向上仅删除 root 内部的空文件夹（跳过 .photo_organizer 与保护目录）。"""
    if not root or not os.path.isdir(root):
        return
    removed = 0
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        if is_interrupted():
            break
        if normalize_path(dirpath) == normalize_path(root):
            continue
        if os.path.basename(dirpath) == CACHE_DIR:
            continue
        if any(is_subpath(dirpath, d) for d in config.REUSE_PROTECTED_DIRS if d):
            continue
        try:
            entries = os.listdir(dirpath)
            if not entries or {e.lower() for e in entries} <= _JUNK_FILES:
                for e in entries:
                    os.remove(os.path.join(dirpath, e))
                os.rmdir(dirpath)
                removed += 1
        except OSError:
            pass
    if removed:
        log.info(f"清理输出目录空文件夹: {removed} 个")


_reuse_lock = threading.Lock()




def _fill_time_info(item: _PreparedItem) -> None:
    """计算真实拍摄时间并存入 record.extra_info（供报告使用）。"""
    true_dt = _get_true_shooting_time(item.info, item.device_type)
    if true_dt:
        from time_utils import parse_extra_dt, build_quarter_str
        extra = item.info.extra or {}
        item.record.extra_info["_true_dt"] = true_dt.strftime("%Y-%m-%d %H:%M:%S")
        item.record.extra_info["_exif_original"] = str(parse_extra_dt(extra, "_exif_original") or "")
        item.record.extra_info["_exif_digitized"] = str(parse_extra_dt(extra, "_exif_digitized") or "")
        item.record.extra_info["_exif_datetime"] = str(parse_extra_dt(extra, "_exif_datetime") or "")
        item.record.extra_info["_video_creation"] = str(parse_extra_dt(extra, "_video_creation") or "")
        item.record.extra_info["_target_quarter"] = build_quarter_str(true_dt)


def _do_copy(item: _PreparedItem, reuse_index: Optional[Dict[str, str]] = None,
             fix_time: bool = False, move_mode: bool = False,
             write_exif: bool = False) -> None:
    """阶段 3：非覆盖复制/移动文件，并按「先采集时间 -> 落地 -> 先写元数据 -> 后修时间戳」执行。"""
    if is_interrupted():
        item.record.status = "error"
        item.record.error_msg = "用户中断"
        return

    dest = item.record.destination
    src = item.info.filepath
    dest_dir = os.path.dirname(dest)
    dest_name = os.path.basename(dest)

    # 必须在移动/复制前采集源路径时间信息（防止 move 后旧 src 路径消失导致 stat 失败）
    _fill_time_info(item)
    fill_dt = None
    if write_exif:
        from time_utils import get_exif_fill_time as _get_fill
        fill_dt = _get_fill(item.info)

    # 复用索引命中：默认仅非覆盖复制；仅当显式 move_mode=True、非保护目录且全文件校验一致时才同盘秒移
    nsfw_dest = bool(config.DEST_NSFW) and is_subpath(dest, config.DEST_NSFW)
    reused = False
    if reuse_index and item.file_hash and not nsfw_dest:
        existing = None
        with _reuse_lock:
            existing = reuse_index.pop(item.file_hash, None)
        if existing and os.path.isfile(to_long_path(existing)) and _same_drive(existing, dest):
            protected = any(is_subpath(existing, d) for d in config.REUSE_PROTECTED_DIRS if d)
            try:
                if move_mode and not protected and files_identical_full(src, existing, is_interrupted_fn=is_interrupted):
                    final_dest, warn = safe_move_no_overwrite(
                        existing, dest_dir, dest_name, is_interrupted_fn=is_interrupted,
                    )
                    item.record.destination = final_dest
                    dest = final_dest
                    item.record.status = "ok"
                    _append_note(item.record, f"同盘移动自: {existing}")
                    if warn:
                        _append_note(item.record, warn)
                else:
                    final_dest, warn = safe_copy_no_overwrite(
                        existing, dest_dir, dest_name, is_interrupted_fn=is_interrupted,
                    )
                    item.record.destination = final_dest
                    dest = final_dest
                    item.record.status = "ok"
                    tag = "同盘复制自(保护目录)" if protected else "同盘复制自(复用目录)"
                    _append_note(item.record, f"{tag}: {existing}")
                    if warn:
                        _append_note(item.record, warn)
                reused = True
            except InterruptedError:
                item.record.status = "error"
                item.record.error_msg = "用户中断"
                return
            except Exception:
                reused = False

    if not reused:
        try:
            src_protected = any(is_subpath(src, d) for d in config.REUSE_PROTECTED_DIRS if d)
            if move_mode and _same_drive(src, dest) and not src_protected:
                final_dest, warn = safe_move_no_overwrite(
                    src, dest_dir, dest_name, is_interrupted_fn=is_interrupted,
                )
                item.record.destination = final_dest
                dest = final_dest
                item.record.status = "ok"
                _append_note(item.record, "同盘移动自: " + src)
                if warn:
                    _append_note(item.record, warn)
            else:
                final_dest, warn = safe_copy_no_overwrite(
                    src, dest_dir, dest_name, is_interrupted_fn=is_interrupted,
                )
                item.record.destination = final_dest
                dest = final_dest
                item.record.status = "ok"
                if src_protected and move_mode:
                    _append_note(item.record, "同盘复制(保护目录)")
                elif _same_drive(src, dest):
                    _append_note(item.record, "同盘复制")
                if warn:
                    _append_note(item.record, warn)
        except InterruptedError:
            item.record.status = "error"
            item.record.error_msg = "用户中断"
            return
        except Exception as e:
            item.record.status = "error"
            item.record.error_msg = str(e)

    if item.record.status == "ok":
        # 严格先写元数据，再修文件时间戳（防止写元数据覆盖掉刚修好的 mtime/ctime）
        if write_exif:
            from meta_writer import write_media_datetime, can_write_meta
            if can_write_meta(dest):
                if fill_dt:
                    try:
                        written = write_media_datetime(dest, fill_dt)
                        if written:
                            item.record.extra_info["_meta_written"] = f"已写入: {fill_dt:%Y-%m-%d %H:%M:%S}"
                            _append_note(item.record, f"写入元数据: {fill_dt:%Y-%m-%d %H:%M:%S}")
                        else:
                            item.record.extra_info["_meta_written"] = "已有日期,跳过"
                    except Exception as e:
                        item.record.extra_info["_meta_written"] = f"写入失败: {e}"
                        _append_note(item.record, f"元数据写入失败: {e}")
                else:
                    item.record.extra_info["_meta_written"] = "无可用时间"
            else:
                item.record.extra_info["_meta_written"] = "不支持的格式"

        if fix_time and item.record.extra_info.get("_true_dt"):
            from time_utils import set_file_times as _set_ft
            try:
                true_dt = datetime.strptime(item.record.extra_info["_true_dt"], "%Y-%m-%d %H:%M:%S")
                _set_ft(dest, true_dt)
            except OSError as e:
                _append_note(item.record, f"设置时间失败: {e}")


def _build_nsfw_dest(item: _PreparedItem) -> str:
    """为 NSFW 文件构建目标路径: All_7_NSFW/{原始分类路径}，保留设备/时间目录结构"""
    original_dest = item.record.destination
    output_root = config.REPORT_DIR
    try:
        rel = os.path.relpath(original_dest, output_root)
    except ValueError:
        rel = os.path.basename(original_dest)
    return os.path.join(config.DEST_NSFW, rel)


def _build_screenshot_dest(item: _PreparedItem) -> str:
    """为截图文件构建目标路径: All_8_截图/{设备名/日期/文件名}，保留设备/时间目录结构"""
    info = item.info
    filename = os.path.basename(info.filepath)
    device_type = item.device_type
    effective_date, _ = _get_effective_date(info, device_type)

    if device_type in (DeviceType.CAMERA, DeviceType.PHONE):
        device_label = _build_device_label(info)
        if effective_date:
            date_folder = f"{effective_date.year}-{_quarter_label(effective_date.month)}"
            return os.path.join(config.DEST_SCREENSHOT, device_label, date_folder, filename)
        else:
            return os.path.join(config.DEST_SCREENSHOT, device_label, config.NO_EXIF_DATE_FOLDER, filename)
    else:
        if effective_date:
            date_folder = f"{effective_date.year}-{_quarter_label(effective_date.month)}"
            return os.path.join(config.DEST_SCREENSHOT, date_folder, filename)
        else:
            return os.path.join(config.DEST_SCREENSHOT, config.NO_EXIF_DATE_FOLDER, filename)


def _build_document_dest(item: _PreparedItem) -> str:
    """为文档图片构建目标路径: All_7_文档图片/{原始分类相对路径}"""
    original_dest = item.record.destination
    output_root = config.REPORT_DIR
    try:
        rel = os.path.relpath(original_dest, output_root)
    except ValueError:
        rel = os.path.basename(original_dest)
    return os.path.join(config.DEST_DOCUMENT, rel)


def _build_dji_dest_path(item: _PreparedItem) -> str:
    """为 DJI 文件构建目标路径: All_3_DJI_大疆/{设备名}/{日期}/{文件名}"""
    info = item.info
    filename = os.path.basename(info.filepath)
    device_label = _build_device_label(info)
    effective_date, _ = _get_effective_date(info, item.device_type)

    if effective_date:
        date_folder = f"{effective_date.year}-{_quarter_label(effective_date.month)}"
        return os.path.join(config.DEST_DJI, device_label, date_folder, filename)
    else:
        return os.path.join(config.DEST_DJI, device_label, config.NO_EXIF_DATE_FOLDER, filename)


# NSFW 与文档检测流水线已迁移至 pipeline_ai.py


def copy_photos_parallel(
    photo_infos: List[PhotoInfo],
    max_workers: int = 8,
    dry_run: bool = False,
    target_devices: Optional[Set[str]] = None,
    copy_all: bool = False,
    copy_unknown: bool = False,
    copy_unknown_photo: bool = False,
    copy_unknown_video: bool = False,
    nsfw_detector=None,
    nsfw_copy: bool = False,
    doc_detector=None,
    fix_time: bool = False,
    move_mode: bool = False,
    write_exif: bool = False,
    output_root: Optional[str] = None,
    reuse_dirs: Optional[List[str]] = None,
    explicit_devices: bool = False,
) -> OrganizeResult:
    """
    多阶段并行整理：
      1.   并行：分类 + 设备过滤 + 小图过滤 + 计算哈希
      1.5  NSFW batch 检测（GPU 加速，仅 --nsfw 时）
      1.6  文档图片 batch 检测（仅 --document 时）
      2.   串行：去重 + 路径冲突解决 + 文档/NSFW/截图路由
      3.   并行：非覆盖复制/移动文件 + 元数据写入 + 时间戳修复
    """
    total = len(photo_infos)
    resolved_output_root = output_root or (
        os.path.dirname(config.DEST_CAMERA) if config.DEST_CAMERA else config.REPORT_DIR
    )

    # ── 加载源盘哈希缓存（dry_run 只读不建目录、不写盘） ──
    src_hash_entries: Dict[str, dict] = {}
    src_cache_paths: Dict[str, str] = {}
    paths_by_drive: Dict[str, list] = {}
    for info in photo_infos:
        drv = os.path.splitdrive(os.path.abspath(info.filepath))[0].upper()
        if drv:
            paths_by_drive.setdefault(drv, []).append(os.path.dirname(info.filepath))

    backup_dir = _get_backup_cache_dir(resolved_output_root, create=not dry_run)
    backup_src_path = os.path.join(backup_dir, SRC_HASH_CACHE_FILENAME) if backup_dir else None
    backup_src_entries = _load_hash_cache(backup_src_path) if (backup_src_path and os.path.isfile(backup_src_path)) else {}
    if backup_src_entries:
        logger.info(f"目标盘源哈希备份缓存: {len(backup_src_entries)} 条")

    for drv, hint_paths in paths_by_drive.items():
        cache_dir = None
        root_dir = os.path.join(drv + os.sep, CACHE_DIR)
        if dry_run:
            if os.path.isdir(root_dir):
                cache_dir = root_dir
            else:
                for hp in sorted(set(hint_paths), key=len)[:5]:
                    fallback = os.path.join(hp, CACHE_DIR)
                    if os.path.isdir(fallback):
                        cache_dir = fallback
                        break
        else:
            try:
                os.makedirs(root_dir, exist_ok=True)
                cache_dir = root_dir
            except OSError:
                for hp in sorted(set(hint_paths), key=len)[:5]:
                    fallback = os.path.join(hp, CACHE_DIR)
                    try:
                        os.makedirs(fallback, exist_ok=True)
                        cache_dir = fallback
                        break
                    except OSError:
                        continue
        if cache_dir:
            cp = os.path.join(cache_dir, SRC_HASH_CACHE_FILENAME)
            src_cache_paths[drv] = cp
            src_hash_entries.update(_load_hash_cache(cp))

        if backup_src_entries:
            drv_prefix = drv.upper()
            for k, v in backup_src_entries.items():
                if os.path.splitdrive(k)[0].upper() == drv_prefix and k not in src_hash_entries:
                    src_hash_entries[k] = v

    if src_hash_entries:
        logger.info(f"已加载源盘哈希缓存: {len(src_hash_entries)} 条")

    # ── 阶段 1：并行哈希 + 分类 + 过滤（按路径排序提交以减少 HDD 寻道） ──
    items: List[Optional[_PreparedItem]] = [None] * total
    idx_map = {id(info): i for i, info in enumerate(photo_infos)}
    sorted_infos = sorted(photo_infos, key=lambda x: x.filepath)

    with tqdm(total=total, desc="哈希+分类", unit="个") as pbar:
        pool = ThreadPoolExecutor(max_workers=max_workers)
        try:
            futures = {
                pool.submit(_prepare_one, info, target_devices, copy_all, copy_unknown,
                            copy_unknown_photo, copy_unknown_video,
                            src_hash_entries, explicit_devices): info
                for info in sorted_infos
            }
            for future in _interruptible_as_completed(futures):
                info = futures[future]
                try:
                    item = future.result()
                except Exception as e:
                    item = _PreparedItem(
                        info=info,
                        device_type=DeviceType.UNKNOWN,
                        record=CopyRecord(
                            source=info.filepath, destination="",
                            device_type="unknown", media_type=info.media_type,
                            make="", model="",
                            date_taken="", has_exif_date=False,
                            file_size=0, status="error", error_msg=str(e),
                        ),
                        needs_copy=False,
                    )
                items[idx_map[id(info)]] = item
                pbar.update(1)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # ── 保存源盘哈希缓存 + 同步到目标盘备份（dry_run 下绝不写盘） ──
    if not dry_run:
        all_src_entries: Dict[str, dict] = {}
        valid_by_drive: Dict[str, Dict[str, dict]] = {drv: {} for drv in paths_by_drive}
        for item in items:
            if item and item.file_hash and item._file_mtime:
                fp = item.info.filepath
                drv = os.path.splitdrive(os.path.abspath(fp))[0].upper()
                if drv not in valid_by_drive:
                    continue
                valid_by_drive[drv][fp] = _cs_make_hash_entry(
                    item.file_hash, item.info.file_size, item._file_mtime, item._file_ctime
                )
        for drv, entries in valid_by_drive.items():
            if entries and drv in src_cache_paths:
                _save_hash_cache(src_cache_paths[drv], entries)
            all_src_entries.update(entries)

        if backup_src_path and all_src_entries:
            _save_hash_cache(backup_src_path, all_src_entries)

    # 填充未完成的条目（中断时部分 items 可能仍为 None）
    for i, item in enumerate(items):
        if item is None:
            info = photo_infos[i]
            items[i] = _PreparedItem(
                info=info,
                device_type=DeviceType.UNKNOWN,
                record=CopyRecord(
                    source=info.filepath, destination="",
                    device_type="unknown", media_type=info.media_type,
                    make="", model="",
                    date_taken="", has_exif_date=False,
                    file_size=0, status="error", error_msg="用户中断",
                ),
                needs_copy=False,
            )

    # ── 阶段 1.2：DJI 同文件夹推断（未识别文件继承同目录下 DJI 设备标签） ──
    if not is_interrupted():
        dji_folder_map: Dict[str, tuple] = {}  # {源目录: (DJI设备标签, model)}
        for item in items:
            if item and item.is_dji and item.info.make:
                src_dir = os.path.dirname(item.info.filepath)
                if src_dir not in dji_folder_map:
                    dji_folder_map[src_dir] = (_build_device_label(item.info), item.info.model or "")

        if dji_folder_map:
            inferred_count = 0
            need_hash: List[_PreparedItem] = []
            for item in items:
                if item is None or item.is_dji or item.is_screenshot:
                    continue
                if not item.needs_copy and item.record.status in ("skipped_no_device", "skipped_not_target"):
                    src_dir = os.path.dirname(item.info.filepath)
                    dji_entry = dji_folder_map.get(src_dir)
                    if dji_entry:
                        dji_label, dji_model = dji_entry
                        item.is_dji = True
                        item.needs_copy = True
                        item.device_type = DeviceType.CAMERA
                        item.record.status = ""
                        item.record.device_type = DeviceType.CAMERA.value
                        if not item.info.make:
                            item.info.make = "DJI"
                        if not item.info.model:
                            item.info.model = dji_model or dji_label
                        item.info.extra = dict(item.info.extra or {})
                        item.info.extra["_dji_inferred_label"] = dji_label
                        item.record.make = item.info.make
                        item.record.model = item.info.model
                        inferred_count += 1
                        if not item.file_hash:
                            need_hash.append(item)

            if need_hash:
                for item in need_hash:
                    try:
                        item.file_hash = _file_fast_hash(item.info.filepath, item.info.file_size)
                        _st = os.stat(item.info.filepath)
                        item._file_mtime = _st.st_mtime
                        item._file_ctime = _st.st_ctime
                    except Exception as e:
                        item.record.status = "error"
                        item.record.error_msg = f"DJI推断补算哈希失败: {e}"
                        item.needs_copy = False

            if inferred_count:
                logger.info(f"DJI 同文件夹推断: {inferred_count} 个未识别文件继承 DJI 设备标签")

    # ── 阶段 1.5：NSFW batch 检测（委托 pipeline_ai，防止阶段1毒化并自动释放显存） ──
    if nsfw_detector and not is_interrupted():
        from pipeline_ai import run_nsfw_detection
        run_nsfw_detection(items, nsfw_detector, max_workers, dry_run=dry_run, output_root=resolved_output_root)

    # ── 阶段 1.6：文档图片 batch 检测（委托 pipeline_ai，异常不缓存并自动释放显存） ──
    if doc_detector and not is_interrupted():
        from pipeline_ai import run_document_detection
        run_document_detection(items, doc_detector, max_workers, dry_run=dry_run, output_root=resolved_output_root)

    # ── 阶段 2-0：仅扫描当前输出目录 + 显式 --reuse-dirs 建立哈希索引 ──
    scan_roots_for_reuse: List[str] = []
    if resolved_output_root:
        scan_roots_for_reuse.append(resolved_output_root)
    if reuse_dirs:
        scan_roots_for_reuse.extend(reuse_dirs)
    reuse_index: Optional[Dict[str, str]] = None
    if scan_roots_for_reuse and not is_interrupted():
        reuse_index = _scan_dirs_for_reuse(
            scan_roots_for_reuse,
            output_root=resolved_output_root,
            max_workers=max_workers,
            dry_run=dry_run,
        )

    # ── 阶段 2：串行去重 + 冲突解决 ──
    seen_hashes: Dict[str, str] = {}  # hash → 首个文件路径
    _inplace_fix_time: List[_PreparedItem] = []  # 已就位但需修复时间的文件
    _inplace_write_meta: List[_PreparedItem] = []  # 已就位且需写入元数据的文件
    if reuse_index:
        in_output = 0
        for h, fp in reuse_index.items():
            if resolved_output_root and is_subpath(fp, resolved_output_root):
                seen_hashes[h] = fp
                in_output += 1
        if in_output:
            logger.info(f"输出目录已有 {in_output} 个唯一文件，重复源文件将自动跳过")
        outside = len(reuse_index) - in_output
        if outside:
            logger.info(f"显式复用目录中有 {outside} 个文件可用于同盘复用（默认只复制）")

    from routing import (
        RuntimePaths,
        compute_exclusive_dest,
        is_in_classified_dir,
        is_in_frozen_dir,
        resolve_conflict_o1,
    )
    paths = RuntimePaths.from_config(resolved_output_root)

    assigned_dests: Set[str] = set()  # 本批次已分配的目标路径（normcase）
    conflict_counters: Dict[str, int] = {}
    to_copy: List[_PreparedItem] = []
    dji_accepted: List[_PreparedItem] = []  # 通过去重的 DJI 项（含 dry_run）

    nsfw_prefix = (os.path.normcase(paths.dest_nsfw) + os.sep) if paths.dest_nsfw else ""
    _unknown_norm = (os.path.normcase(paths.dest_unknown) + os.sep) if paths.dest_unknown else ""

    for item in items:
        if is_interrupted():
            break
        if not item.needs_copy:
            continue

        item.record.file_hash = item.file_hash

        # 数据驱动判断已分类目录与冻结目录（零硬编码前缀）
        _src_in_device_folder = is_in_classified_dir(item.info.filepath, paths)
        _src_frozen = is_in_frozen_dir(item.info.filepath, paths) and (
            (bool(paths.dest_nsfw) and is_subpath(item.info.filepath, paths.dest_nsfw))
            or (bool(paths.dest_document) and is_subpath(item.info.filepath, paths.dest_document))
        )

        is_nsfw = bool(nsfw_detector and item.nsfw_score >= nsfw_detector.threshold)
        is_doc = bool(
            not item.is_screenshot and not item.is_dji
            and item.device_type != DeviceType.CAMERA
            and item.document_score >= 0
            and doc_detector and item.document_score >= doc_detector.threshold
            and paths.dest_document
        )
        if item.nsfw_score >= 0:
            item.record.extra_info["nsfw_score"] = f"{item.nsfw_score:.3f}"
        if item.document_score >= 0:
            item.record.extra_info["document_score"] = f"{item.document_score:.3f}"

        if _src_frozen:
            item.record.destination = item.info.filepath
            item.record.extra_info["route_reason"] = "frozen"
        else:
            # 先按基础类型计算基准路径，再由互斥路由决策（彻底杜绝 NSFW\文档 嵌套与 --report-dir 路径穿越）
            if item.is_screenshot and paths.dest_screenshot:
                base_dest = _build_screenshot_dest(item)
            elif item.is_dji and paths.dest_dji:
                base_dest = _build_dji_dest_path(item)
            else:
                base_dest = item.record.destination

            final_dest, route_reason = compute_exclusive_dest(
                base_dest=base_dest,
                paths=paths,
                is_nsfw=(is_nsfw and nsfw_copy),
                is_document=is_doc,
                is_screenshot=item.is_screenshot,
                is_dji=item.is_dji,
                nsfw_copy=nsfw_copy,
            )
            item.record.destination = final_dest
            item.record.extra_info["route_reason"] = route_reason

        # 防降级：已在设备文件夹的文件不被分到未识别设备目录
        if _src_in_device_folder and _unknown_norm:
            _dst_nc = os.path.normcase(item.record.destination)
            if _dst_nc.startswith(_unknown_norm):
                item.record.destination = item.info.filepath

        # 目标 == 源（文件已在正确位置）→ 标记为已就位，注册哈希防止重复
        if os.path.normcase(item.record.destination) == os.path.normcase(item.info.filepath):
            if item.file_hash not in seen_hashes:
                seen_hashes[item.file_hash] = item.info.filepath
            item.record.status = "ok"
            item.needs_copy = False
            _fill_time_info(item)
            if fix_time and item.record.extra_info.get("_true_dt"):
                _inplace_fix_time.append(item)
            if write_exif:
                _inplace_write_meta.append(item)
            if item.is_dji:
                dji_accepted.append(item)
            continue

        _is_self_move = False
        if item.file_hash in seen_hashes:
            existing = seen_hashes[item.file_hash]
            _is_self_move = os.path.normcase(existing) == os.path.normcase(item.info.filepath)
            if _is_self_move:
                pass
            elif is_nsfw and nsfw_copy and nsfw_prefix and not os.path.normcase(existing).startswith(nsfw_prefix):
                pass
            else:
                item.record.status = "skipped_dup"
                item.record.dup_of = existing
                item.needs_copy = False
                continue

        seen_hashes[item.file_hash] = item.record.destination if ((is_nsfw and nsfw_copy) or _is_self_move) else item.info.filepath

        resolved = resolve_conflict_o1(item.record.destination, assigned_dests, conflict_counters)
        item.record.destination = resolved
        assigned_dests.add(os.path.normcase(resolved))

        if item.is_dji:
            dji_accepted.append(item)

        _fill_time_info(item)

        if dry_run:
            item.record.status = "dry_run"
            item.needs_copy = False
            continue

        to_copy.append(item)

    # ── 阶段 2.5：DJI 伴随文件发现（.SRT 等非媒体同名文件随行复制，忽略大小写+跟随主文件改名+幂等去重） ──
    companion_items: List[_PreparedItem] = []
    seen_companions: Set[str] = set()
    dir_entries_cache: Dict[str, List[str]] = {}
    for item in dji_accepted:
        if is_interrupted():
            break
        src_path = item.info.filepath
        stem_lower = os.path.splitext(os.path.basename(src_path))[0].lower()
        dest_stem = os.path.splitext(os.path.basename(item.record.destination))[0]
        src_dir = os.path.dirname(src_path)
        dest_dir = os.path.dirname(item.record.destination)
        try:
            if src_dir not in dir_entries_cache:
                dir_entries_cache[src_dir] = os.listdir(src_dir)
            for fname in dir_entries_cache[src_dir]:
                fstem, fext = os.path.splitext(fname)
                if fstem.lower() != stem_lower:
                    continue
                if fext.lower() in config.MEDIA_EXTENSIONS:
                    continue
                comp_src = os.path.join(src_dir, fname)
                if not os.path.isfile(comp_src):
                    continue
                nc = normalize_path(comp_src)
                if nc in seen_companions:
                    continue
                seen_companions.add(nc)
                # 伴随文件跟随主视频的冲突改名（例如主视频变为 DJI_0001_po1.MP4，则伴随文件为 DJI_0001_po1.SRT）
                comp_target_name = dest_stem + fext
                comp_dest = os.path.join(dest_dir, comp_target_name)
                if normalize_path(comp_dest) == nc:
                    continue

                try:
                    comp_stat = os.stat(to_long_path(comp_src))
                    comp_size = comp_stat.st_size
                    comp_mtime = datetime.fromtimestamp(comp_stat.st_mtime)
                except OSError:
                    comp_size = 0
                    comp_mtime = None

                # 若目标位已存在同名同内容伴随文件 → 幂等跳过，不增殖 _po1
                if os.path.isfile(to_long_path(comp_dest)) and files_identical_full(comp_src, comp_dest):
                    comp_info = PhotoInfo(
                        filepath=comp_src, media_type="companion",
                        file_size=comp_size, file_modified=comp_mtime,
                    )
                    comp_record = CopyRecord(
                        source=comp_src, destination=comp_dest,
                        device_type="dji_companion", media_type="companion",
                        make=item.info.make or "DJI", model=item.info.model or "",
                        date_taken="", has_exif_date=False,
                        file_size=comp_size, status="skipped_exists",
                    )
                    companion_items.append(_PreparedItem(
                        info=comp_info, device_type=item.device_type,
                        record=comp_record, needs_copy=False, is_dji=True,
                    ))
                    continue

                comp_dest = _resolve_conflict(comp_dest, assigned_dests)
                assigned_dests.add(os.path.normcase(comp_dest))
                comp_info = PhotoInfo(
                    filepath=comp_src, media_type="companion",
                    file_size=comp_size, file_modified=comp_mtime,
                )
                comp_record = CopyRecord(
                    source=comp_src, destination=comp_dest,
                    device_type="dji_companion", media_type="companion",
                    make=item.info.make or "DJI", model=item.info.model or "",
                    date_taken="", has_exif_date=False,
                    file_size=comp_size, status="",
                )
                comp_item = _PreparedItem(
                    info=comp_info, device_type=item.device_type,
                    record=comp_record, is_dji=True,
                )
                if dry_run:
                    comp_record.status = "dry_run"
                    comp_item.needs_copy = False
                companion_items.append(comp_item)
        except OSError:
            pass

    if companion_items:
        logger.info(f"DJI 伴随文件: {len(companion_items)} 个（.SRT 等随行复制）")
        to_copy.extend([c for c in companion_items if c.needs_copy])

    # ── 阶段 3：并行复制 ──
    if to_copy:
        # 3-0) 统计同盘复用
        if reuse_index:
            reuse_count = sum(1 for item in to_copy if item.file_hash and item.file_hash in reuse_index)
            if reuse_count:
                logger.info(f"可同盘复用: {reuse_count}/{len(to_copy)} 个文件（秒移，无需跨盘复制）")
            else:
                logger.info("目标盘无可复用文件，将全部跨盘复制")
                reuse_index = None

        # 3-1) 预建所有目标目录（消除逐文件 makedirs 开销）
        dest_dirs = {os.path.dirname(item.record.destination) for item in to_copy}
        for d in dest_dirs:
            os.makedirs(d, exist_ok=True)

        # 3-2) 按源路径排序 → 顺序读取，减少 HDD 磁头跳转
        to_copy.sort(key=lambda item: item.info.filepath)

        # 3-3) 并行复制（限制线程数减轻磁盘争用）
        copy_workers = min(max_workers, MAX_COPY_WORKERS)
        write_bytes = 0
        moved_count = 0
        write_count = 0
        import time as _time
        t_copy_start = _time.time()
        with tqdm(total=len(to_copy), desc=f"复制文件({copy_workers}线程)", unit="个",
                  bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}] {postfix}") as pbar:
            pool = ThreadPoolExecutor(max_workers=copy_workers)
            try:
                futures = {pool.submit(_do_copy, item, reuse_index, fix_time, move_mode, write_exif): item for item in to_copy}
                for future in _interruptible_as_completed(futures):
                    item = futures[future]
                    try:
                        future.result()
                    except Exception:
                        pass
                    note = item.record.error_msg or ""
                    is_rename = "同盘移动自:" in note
                    if is_rename:
                        moved_count += 1
                        tag = "移"
                    else:
                        write_bytes += item.info.file_size
                        write_count += 1
                        tag = "写"
                    elapsed = _time.time() - t_copy_start
                    fname = os.path.basename(item.info.filepath)
                    if len(fname) > 50:
                        name, ext = os.path.splitext(fname)
                        fname = name[:46 - len(ext)] + "..." + ext
                    if write_bytes > 0 and elapsed > 0:
                        mb_s = (write_bytes / 1048576) / elapsed
                        pbar.set_postfix_str(f"{mb_s:.1f}MB/s 移{moved_count}写{write_count} [{tag}]{fname}")
                    else:
                        done = pbar.n + 1
                        rate = done / elapsed if elapsed > 0 else 0
                        pbar.set_postfix_str(f"{rate:.0f}个/s 移{moved_count}写{write_count} [{tag}]{fname}")
                    pbar.update(1)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        if moved_count or write_count:
            elapsed_total = _time.time() - t_copy_start
            parts = []
            if moved_count:
                parts.append(f"同盘移动: {moved_count} 个")
            if write_count:
                write_mb = write_bytes / 1048576
                write_speed = write_mb / elapsed_total if elapsed_total > 0 else 0
                parts.append(f"写入复制: {write_count} 个 ({write_mb:.0f}MB, {write_speed:.1f}MB/s)")
            logger.info(", ".join(parts))

    # ── 已就位文件元数据写入（必须先于时间修复，防止写元数据覆盖 mtime/ctime） ──
    if _inplace_write_meta and not is_interrupted():
        from meta_writer import write_media_datetime, can_write_meta
        from time_utils import get_exif_fill_time as _get_fill
        import time as _time_mod
        import json as _json_mod

        _ew_ok, _ew_skip, _ew_err, _ew_no_time, _ew_cached = 0, 0, 0, 0, 0
        _ew_total_all = len(_inplace_write_meta)

        _dest_drv = os.path.splitdrive(os.path.abspath(resolved_output_root or config.DEST_CAMERA or config.REPORT_DIR))[0]
        _mw_cache_dir = os.path.join(_dest_drv + os.sep, CACHE_DIR) if _dest_drv else (
            os.path.join(config.REPORT_DIR, CACHE_DIR) if config.REPORT_DIR else "")
        _mw_cache_path = os.path.join(_mw_cache_dir, "meta_write_cache.json") if _mw_cache_dir else ""
        _mw_cache: dict = {}
        if _mw_cache_path and os.path.isfile(_mw_cache_path):
            try:
                with open(_mw_cache_path, "r", encoding="utf-8") as _f:
                    _mw_cache = _json_mod.load(_f)
            except Exception:
                pass

        _ew_pending: list = []
        for item in _inplace_write_meta:
            if is_interrupted():
                break
            fp = item.info.filepath
            if not can_write_meta(fp):
                _ew_skip += 1
                item.record.extra_info["_meta_written"] = "不支持的格式"
                continue
            fp_key = normalize_path(fp)
            try:
                _cur_sz = os.path.getsize(to_long_path(fp))
            except OSError:
                _cur_sz = 0
            if fp_key in _mw_cache and _mw_cache[fp_key] == _cur_sz:
                _ew_cached += 1
                item.record.extra_info["_meta_written"] = "已处理(缓存)"
                continue
            fill_dt = _get_fill(item.info)
            if not fill_dt:
                _ew_no_time += 1
                item.record.extra_info["_meta_written"] = "无可用时间"
                if not dry_run:
                    _mw_cache[fp_key] = _cur_sz
                continue
            if dry_run:
                _ew_ok += 1
                item.record.extra_info["_meta_written"] = f"将写入: {fill_dt:%Y-%m-%d %H:%M:%S}"
                continue
            _ew_pending.append((item, fp, fill_dt, fp_key))

        _ew_pending.sort(key=lambda x: x[1])
        _ew_need = len(_ew_pending)

        if dry_run:
            logger.info(f"元数据写入(dry-run): {_ew_ok} 待写入, {_ew_skip} 跳过, "
                        f"{_ew_no_time} 无可用时间, 0 失败 "
                        f"(共 {_ew_total_all} 个, 缓存跳过 {_ew_cached})")
        elif _ew_need > 0 and not is_interrupted():
            logger.info(f"元数据写入: {_ew_need} 个待处理, "
                        f"{_ew_cached} 缓存跳过, {_ew_skip} 不支持, {_ew_no_time} 无时间 "
                        f"(共 {_ew_total_all} 个)")

            _meta_workers = min(6, max(2, os.cpu_count() or 4))
            _ew_start = _time_mod.time()
            _ew_done = 0

            def _meta_write_task(fp_and_dt):
                _fp, _dt = fp_and_dt
                if is_interrupted():
                    return False, InterruptedError("用户中断")
                try:
                    return write_media_datetime(_fp, _dt), None
                except Exception as _e:
                    return False, _e

            _mw_pool = ThreadPoolExecutor(max_workers=_meta_workers)
            try:
                _mw_futures = {
                    _mw_pool.submit(_meta_write_task, (fp, fill_dt)): (item, fp, fill_dt, fp_key)
                    for item, fp, fill_dt, fp_key in _ew_pending
                }
                _ew_save_interval = max(1, min(500, _ew_need // 10))
                for _fut in _interruptible_as_completed(_mw_futures):
                    _item, _fp, _fill_dt, _fp_key = _mw_futures[_fut]
                    try:
                        _written, _exc = _fut.result()
                    except Exception as _e:
                        _written, _exc = False, _e
                    if _exc:
                        _ew_err += 1
                        _item.record.extra_info["_meta_written"] = f"写入失败: {_exc}"
                        _append_note(_item.record, f"元数据写入失败: {_exc}")
                        # 写入失败绝不缓存，确保后续重跑可重试
                    else:
                        try:
                            _new_sz = os.path.getsize(to_long_path(_fp))
                        except OSError:
                            _new_sz = 0
                        if _written:
                            _ew_ok += 1
                            _item.record.extra_info["_meta_written"] = f"已写入: {_fill_dt:%Y-%m-%d %H:%M:%S}"
                            _append_note(_item.record, f"写入元数据: {_fill_dt:%Y-%m-%d %H:%M:%S}")
                        else:
                            _ew_skip += 1
                            _item.record.extra_info["_meta_written"] = "已有日期,跳过"
                        _mw_cache[_fp_key] = _new_sz
                    _ew_done += 1
                    if _ew_done % max(1, _ew_need // 20) == 0 or _ew_done == _ew_need:
                        _elapsed = _time_mod.time() - _ew_start
                        _rate = _ew_done / _elapsed if _elapsed > 0 else 0
                        logger.info(f"元数据写入进度: {_ew_done}/{_ew_need} "
                                    f"({_ew_done * 100 // _ew_need}%, "
                                    f"{_rate:.1f}个/s, 已耗时 {_elapsed:.0f}s)")
                    if _mw_cache_path and _ew_done % _ew_save_interval == 0:
                        try:
                            atomic_write_json(_mw_cache_path, _mw_cache)
                        except OSError:
                            pass
            finally:
                _mw_pool.shutdown(wait=False, cancel_futures=True)

            logger.info(f"元数据写入(执行): {_ew_ok} 成功, {_ew_skip} 跳过, "
                        f"{_ew_no_time} 无可用时间, {_ew_err} 失败 "
                        f"(共 {_ew_total_all} 个, 缓存跳过 {_ew_cached})")
        else:
            logger.info(f"元数据写入: 无需处理 ({_ew_cached} 缓存跳过, "
                        f"{_ew_skip} 不支持, {_ew_no_time} 无时间, 共 {_ew_total_all} 个)")

        # ── 保存元数据写入缓存（dry_run 下绝不写盘） ──
        if not dry_run and _mw_cache_path and _mw_cache:
            try:
                atomic_write_json(_mw_cache_path, _mw_cache)
                logger.info(f"元数据写入缓存已保存: {len(_mw_cache)} 条 → {_mw_cache_path}")
            except OSError:
                pass

    # ── 已就位文件时间修复（放在元数据写入之后，确保 mtime/ctime 最终精确等于拍摄时间） ──
    if _inplace_fix_time and not dry_run and not is_interrupted():
        from time_utils import set_file_times as _set_ft
        _ft_ok = 0
        _ft_err = 0
        for item in _inplace_fix_time:
            if is_interrupted():
                break
            try:
                true_dt = datetime.strptime(item.record.extra_info["_true_dt"], "%Y-%m-%d %H:%M:%S")
                _set_ft(item.info.filepath, true_dt)
                _ft_ok += 1
            except Exception as e:
                _ft_err += 1
                _append_note(item.record, f"设置时间失败: {e}")
        logger.info(f"已就位文件时间修复: {_ft_ok} 成功, {_ft_err} 失败 (共 {len(_inplace_fix_time)} 个)")

    # ── 汇总结果 ──
    nsfw_root = os.path.normcase(config.DEST_NSFW + os.sep) if config.DEST_NSFW else ""
    doc_root = os.path.normcase(config.DEST_DOCUMENT + os.sep) if config.DEST_DOCUMENT else ""
    result = OrganizeResult(total_found=total)
    result.records = [item.record for item in items if item is not None]
    if companion_items:
        result.records.extend(c.record for c in companion_items)
    for record in result.records:
        if record.status in ("ok", "dry_run"):
            result.copied += 1
            norm_dest = os.path.normcase(record.destination)
            if nsfw_root and norm_dest.startswith(nsfw_root):
                result.nsfw_count += 1
            elif record.extra_info.get("nsfw_score"):
                result.nsfw_count += 1
            if doc_root and norm_dest.startswith(doc_root):
                result.document_count += 1
        elif record.status == "skipped_dup":
            result.skipped_dup += 1
        elif record.status == "skipped_exists":
            result.skipped_exists += 1
        elif record.status == "skipped_filtered":
            result.skipped_filtered += 1
        elif record.status == "skipped_not_target":
            result.skipped_not_target += 1
        elif record.status == "skipped_no_device":
            result.skipped_no_device += 1
        elif record.status == "error":
            result.errors += 1

    # ── 仅在非 dry_run 且未中断时增量写 filelist 并清理输出目录空文件夹 ──
    if not dry_run and not is_interrupted():
        from filelist_writer import backfill_filelists, write_filelists
        write_filelists(result.records)
        backfill_filelists(paths.all_dest_roots())

        # 仅清理当前输出目录内部的空文件夹，绝不越界扫描整个磁盘
        if resolved_output_root and os.path.isdir(resolved_output_root):
            _cleanup_empty_dirs(resolved_output_root, logger)

    return result


def _human_size(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(size) < 1024:
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def _fmt_fraction(val: str) -> str:
    """格式化 EXIF 分数值，如 '1424131/5000000' → '1/4' 或 '8/5' → '1.6'"""
    if not val or "/" not in val:
        return val
    try:
        num, den = val.split("/", 1)
        n, d = float(num), float(den)
        if d == 0:
            return val
        result = n / d
        if result < 1:
            simplified_den = round(1 / result)
            return f"1/{simplified_den}"
        if result == int(result):
            return str(int(result))
        return f"{result:.1f}"
    except (ValueError, ZeroDivisionError):
        return val


def _str_width(s: str) -> int:
    """字符串在等宽字体中的显示宽度（East Asian 全角/宽字符按 2 列计算）"""
    import unicodedata
    w = 0
    for ch in s:
        w += 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
    return w


def _pad(s: str, width: int) -> str:
    """用空格将字符串填充到指定显示宽度"""
    return s + " " * max(0, width - _str_width(s))


_FILELIST_COLS_CN = ("文件名", "拍摄时间", "大小", "设备", "参数", "镜头", "GPS", "原始路径")
_FILELIST_COLS_EN = ("Filename", "Date", "Size", "Device", "Params", "Lens", "GPS", "Source")
_COL_SEP = " | "


def _write_filelist_file(filepath: str, dest_dir: str, rows: list, suffix: str = "") -> None:
    """将行数据写入 filelist.txt，用 | 分隔列并自动对齐宽度。
    表头使用 ASCII 英文列名保证严格对齐，中文列名写在注释行。"""
    cols = _FILELIST_COLS_EN
    col_widths = [len(c) for c in cols]
    for row in rows:
        for i, val in enumerate(row):
            col_widths[i] = max(col_widths[i], _str_width(val))

    def _fmt_line(values):
        parts = []
        for i, v in enumerate(values):
            parts.append(v if i == len(values) - 1 else _pad(v, col_widths[i]))
        return _COL_SEP.join(parts)

    sep_line = "-+-".join("-" * col_widths[i] for i in range(len(cols)))

    cn_header = _COL_SEP.join(f"{cn}({en})" for cn, en in zip(_FILELIST_COLS_CN, _FILELIST_COLS_EN))

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"# 文件列表 — 共 {len(rows)} 个文件{suffix}\n")
        f.write(f"# 目标目录: {dest_dir}\n")
        f.write(f"# 列: {cn_header}\n")
        f.write("#\n")
        f.write(_fmt_line(cols) + "\n")
        f.write(sep_line + "\n")
        for row in rows:
            f.write(_fmt_line(row) + "\n")


# filelist 写入与补全逻辑已迁移至 filelist_writer.py


# ── 修复 _po 后缀文件 ──

_PO_SUFFIX_RE = re.compile(r"_po(\d+)(\.[^.]+)$", re.IGNORECASE)


def restore_po_files(output_root: str, execute: bool = False) -> dict:
    """扫描输出目录，将 _poN 后缀的文件恢复为原始文件名。

    安全红线：
    - 默认 execute=False 为只读预览，不改名不删除；
    - 仅当目标原始文件名不存在时才非覆盖重命名；
    - 删除重复 _poN 前必须通过全文件哈希二次校验（files_identical_full）且排除同物理文件。
    """
    stats = {"renamed": 0, "deleted_dup": 0, "skipped": 0, "execute": execute}
    if not os.path.isdir(output_root):
        logger.error(f"目录不存在: {output_root}")
        return stats

    mode = "执行模式" if execute else "预览模式（加 --execute 才会实际执行）"
    logger.info(f"开始扫描 _po 后缀文件 [{mode}]: {output_root}")

    for dirpath, _dirs, files in os.walk(output_root):
        if is_interrupted():
            break
        for fn in files:
            m = _PO_SUFFIX_RE.search(fn)
            if not m:
                continue

            po_path = os.path.join(dirpath, fn)
            original_name = _PO_SUFFIX_RE.sub(r"\2", fn)
            original_path = os.path.join(dirpath, original_name)

            if not os.path.exists(to_long_path(original_path)):
                if execute:
                    try:
                        # Windows 上 os.rename 对已存在目标会抛 FileExistsError，不会静默覆盖
                        os.rename(to_long_path(po_path), to_long_path(original_path))
                        stats["renamed"] += 1
                    except OSError as e:
                        logger.warning(f"重命名失败: {fn} → {original_name}: {e}")
                        stats["skipped"] += 1
                else:
                    stats["renamed"] += 1
            else:
                try:
                    if is_same_physical_file(po_path, original_path):
                        logger.warning(f"跳过同物理文件: {po_path}")
                        stats["skipped"] += 1
                        continue
                    po_size = os.path.getsize(to_long_path(po_path))
                    orig_size = os.path.getsize(to_long_path(original_path))
                    if po_size == orig_size:
                        po_hash = _file_fast_hash(po_path, po_size)
                        orig_hash = _file_fast_hash(original_path, orig_size)
                        if po_hash == orig_hash and files_identical_full(po_path, original_path):
                            if execute:
                                os.remove(to_long_path(po_path))
                            stats["deleted_dup"] += 1
                            continue
                except OSError:
                    pass
                stats["skipped"] += 1

    action_label = "完成" if execute else "预览"
    logger.info(
        f"修复 _po 后缀文件{action_label}: "
        f"重命名恢复 {stats['renamed']} 个, 删除重复 {stats['deleted_dup']} 个, 跳过 {stats['skipped']} 个"
    )
    return stats
