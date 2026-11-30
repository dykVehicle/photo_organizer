"""时间匹配核心逻辑 — organizer.py 和 fix_timestamps.py 的共享模块。

优先级:
  1. EXIF DateTimeOriginal（存在且非重置值 → 直接信任）
  2. EXIF DateTimeDigitized（存在且非重置值 → 直接信任）
  3. 视频 creation_time（存在且非重置值 → 直接信任）
  4. 回退: 收集其他候选(mtime, ctime, 文件名日期, Image DateTime) 取最小合理值
"""

import ctypes as _ctypes
import logging
import os
from datetime import datetime, timedelta
from typing import Dict, Optional

from classifier import DeviceType
from exif_reader import PhotoInfo, _parse_date_from_filename
from hashing import to_long_path

logger = logging.getLogger(__name__)

MIN_REASONABLE_YEAR = 1993


def _max_reasonable_date() -> datetime:
    """动态计算时间上限，避免跨日长任务因导入期冻结常量导致误过滤。"""
    return datetime.now() + timedelta(days=1)


# 兼容旧外部引用
MAX_REASONABLE_DATE = _max_reasonable_date()

CAMERA_RESET_DATES = frozenset({
    datetime(2000, 1, 1, 0, 0, 0),
    datetime(2001, 1, 1, 0, 0, 0),
    datetime(2002, 1, 1, 0, 0, 0),
})


def is_likely_reset_date(dt: datetime, fname_date: Optional[datetime] = None) -> bool:
    """检测是否为相机/手机日期重置产生的虚假日期。
    精确匹配常见重置日期，或 1月1-2日且与文件名日期差异超过2年。
    """
    if dt in CAMERA_RESET_DATES:
        return True
    if dt.month == 1 and dt.day <= 2 and fname_date:
        if abs(dt.year - fname_date.year) > 2:
            return True
    return False


def is_reasonable_date(dt: datetime) -> bool:
    return dt.year >= MIN_REASONABLE_YEAR and dt <= _max_reasonable_date()


def parse_extra_dt(extra: Optional[Dict], key: str) -> Optional[datetime]:
    """从 info.extra dict 中解析 ISO 格式的日期字符串或直接返回 datetime"""
    if not extra:
        return None
    val = extra.get(key)
    if not val:
        return None
    if isinstance(val, datetime):
        return val
    try:
        return datetime.fromisoformat(val)
    except (ValueError, TypeError):
        return None


def _select_best_time(
    candidates: Dict[str, Optional[datetime]],
    device_type: DeviceType,
    fname_date: Optional[datetime] = None,
) -> Optional[datetime]:
    """核心决策函数：从候选 dict 中按优先级选取最佳时间。"""
    min_year = 2000 if device_type != DeviceType.UNKNOWN else MIN_REASONABLE_YEAR
    max_dt = _max_reasonable_date()

    def _is_valid(dt: Optional[datetime]) -> bool:
        return (dt is not None
                and dt.year >= min_year and dt <= max_dt
                and not is_likely_reset_date(dt, fname_date))

    for trust_key in ("exif_original", "exif_digitized", "video_creation"):
        dt = candidates.get(trust_key)
        if _is_valid(dt):
            return dt

    fallback = [
        d for k, d in candidates.items()
        if d and k not in ("exif_original", "exif_digitized", "video_creation")
        and _is_valid(d)
    ]
    return min(fallback) if fallback else None


def get_true_shooting_time(info: PhotoInfo, device_type: DeviceType) -> Optional[datetime]:
    """从 PhotoInfo（含缓存的 extra 字段）获取真实拍摄时间。"""
    fname_date = _parse_date_from_filename(os.path.basename(info.filepath))
    extra = info.extra if info.extra else {}

    candidates: Dict[str, Optional[datetime]] = {
        "exif_original": parse_extra_dt(extra, "_exif_original"),
        "exif_digitized": parse_extra_dt(extra, "_exif_digitized"),
        "video_creation": parse_extra_dt(extra, "_video_creation"),
        "exif_datetime": parse_extra_dt(extra, "_exif_datetime"),
        "filename": fname_date,
    }
    if info.file_modified:
        candidates["mtime"] = info.file_modified
    try:
        candidates["ctime"] = datetime.fromtimestamp(os.stat(to_long_path(info.filepath)).st_ctime)
    except OSError:
        pass

    return _select_best_time(candidates, device_type, fname_date)


def get_true_shooting_time_from_candidates(
    candidates: Dict[str, Optional[datetime]],
    device_type: DeviceType,
) -> Optional[datetime]:
    """从候选 dict（缓存/fresh read 获取）获取真实拍摄时间。"""
    fname_date = candidates.get("filename")
    return _select_best_time(candidates, device_type, fname_date)


def build_quarter_str(dt: datetime) -> str:
    """生成 '年-季度' 字符串，如 '2021-Q1-M1-2-3'"""
    q = (dt.month - 1) // 3 + 1
    m_start = (q - 1) * 3 + 1
    m_end = q * 3
    months = "-".join(str(m) for m in range(m_start, m_end + 1))
    return f"{dt.year}-Q{q}-M{months}"


def get_exif_fill_time(info: PhotoInfo) -> Optional[datetime]:
    """用于 EXIF 填充场景的时间选择：文件名日期 > ctime > None（绝不用普通 mtime）。"""
    max_dt = _max_reasonable_date()
    fname_date = _parse_date_from_filename(os.path.basename(info.filepath))
    if (fname_date and fname_date.year >= MIN_REASONABLE_YEAR
            and fname_date <= max_dt
            and not is_likely_reset_date(fname_date)):
        return fname_date
    try:
        ctime = datetime.fromtimestamp(os.stat(to_long_path(info.filepath)).st_ctime)
        if (ctime.year >= MIN_REASONABLE_YEAR
                and ctime <= max_dt
                and not is_likely_reset_date(ctime)):
            return ctime
    except OSError:
        pass
    return None


if os.name == "nt":
    import ctypes.wintypes as _wintypes

    _kernel32 = _ctypes.WinDLL("kernel32", use_last_error=True)

    _CreateFileW = _kernel32.CreateFileW
    _CreateFileW.argtypes = [
        _wintypes.LPCWSTR,
        _wintypes.DWORD,
        _wintypes.DWORD,
        _ctypes.c_void_p,
        _wintypes.DWORD,
        _wintypes.DWORD,
        _wintypes.HANDLE,
    ]
    _CreateFileW.restype = _wintypes.HANDLE

    _SetFileTime = _kernel32.SetFileTime
    _SetFileTime.argtypes = [
        _wintypes.HANDLE,
        _ctypes.POINTER(_wintypes.FILETIME),
        _ctypes.POINTER(_wintypes.FILETIME),
        _ctypes.POINTER(_wintypes.FILETIME),
    ]
    _SetFileTime.restype = _wintypes.BOOL

    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [_wintypes.HANDLE]
    _CloseHandle.restype = _wintypes.BOOL

    _INVALID_HANDLE_VALUE = _wintypes.HANDLE(-1).value
    _FILE_WRITE_ATTRIBUTES = 0x00000100
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000

    def _datetime_to_filetime(dt: datetime) -> "_wintypes.FILETIME":
        """将 datetime 转换为 Windows FILETIME (100ns intervals since 1601-01-01 UTC)"""
        epoch_diff = 116444736000000000
        ts = int(dt.timestamp() * 10_000_000) + epoch_diff
        ft = _wintypes.FILETIME()
        ft.dwLowDateTime = ts & 0xFFFFFFFF
        ft.dwHighDateTime = (ts >> 32) & 0xFFFFFFFF
        return ft


def set_file_times(filepath: str, dt: datetime) -> None:
    """设置文件的 mtime 和 Windows ctime（创建时间），不修改 atime。"""
    long_fp = to_long_path(filepath)
    ts = dt.timestamp()
    cur_atime = os.stat(long_fp).st_atime
    os.utime(long_fp, (cur_atime, ts))
    if os.name == "nt":
        handle = _CreateFileW(
            long_fp,
            _FILE_WRITE_ATTRIBUTES,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            err = _ctypes.get_last_error()
            logger.warning("CreateFileW 设置创建时间失败 (err=%d): %s", err, filepath)
            return
        try:
            ft = _datetime_to_filetime(dt)
            ok = _SetFileTime(handle, _ctypes.byref(ft), None, None)
            if not ok:
                err = _ctypes.get_last_error()
                logger.warning("SetFileTime 设置创建时间失败 (err=%d): %s", err, filepath)
        finally:
            _CloseHandle(handle)
