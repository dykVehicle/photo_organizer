"""时间匹配核心逻辑 — organizer.py 和 fix_timestamps.py 的共享模块。

优先级:
  1. EXIF DateTimeOriginal（存在且非重置值 → 直接信任）
  2. EXIF DateTimeDigitized（存在且非重置值 → 直接信任）
  3. 视频 creation_time（存在且非重置值 → 直接信任）
  4. 回退: 收集其他候选(mtime, ctime, 文件名日期, Image DateTime) 取最小合理值
"""

import ctypes as _ctypes
import os
from datetime import datetime, timedelta
from typing import Dict, Optional

from exif_reader import PhotoInfo, _parse_date_from_filename
from classifier import DeviceType

MIN_REASONABLE_YEAR = 1993
MAX_REASONABLE_DATE = datetime.now() + timedelta(days=1)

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
    return dt.year >= MIN_REASONABLE_YEAR and dt <= MAX_REASONABLE_DATE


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
    """核心决策函数：从候选 dict 中按优先级选取最佳时间。

    candidates 的 key 约定:
      exif_original, exif_digitized, video_creation (直接信任源)
      exif_datetime, mtime, ctime, filename (回退候选)
    """
    min_year = 2000 if device_type != DeviceType.UNKNOWN else MIN_REASONABLE_YEAR

    def _is_valid(dt: Optional[datetime]) -> bool:
        return (dt is not None
                and dt.year >= min_year and dt <= MAX_REASONABLE_DATE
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
    """从 PhotoInfo（含缓存的 extra 字段）获取真实拍摄时间。
    供 organizer.py 使用。
    """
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
        candidates["ctime"] = datetime.fromtimestamp(os.stat(info.filepath).st_ctime)
    except OSError:
        pass

    return _select_best_time(candidates, device_type, fname_date)


def get_true_shooting_time_from_candidates(
    candidates: Dict[str, Optional[datetime]],
    device_type: DeviceType,
) -> Optional[datetime]:
    """从候选 dict（缓存/fresh read 获取）获取真实拍摄时间。
    供 fix_timestamps.py 使用。
    """
    fname_date = candidates.get("filename")
    return _select_best_time(candidates, device_type, fname_date)


def build_quarter_str(dt: datetime) -> str:
    """生成 '年-季度' 字符串，如 '2021-Q1-M1-2-3'"""
    q = (dt.month - 1) // 3 + 1
    m_start = (q - 1) * 3 + 1
    m_end = q * 3
    months = "-".join(str(m) for m in range(m_start, m_end + 1))
    return f"{dt.year}-Q{q}-M{months}"


def _datetime_to_filetime(dt: datetime) -> '_ctypes.wintypes.FILETIME':
    """将 datetime 转换为 Windows FILETIME (100ns intervals since 1601-01-01 UTC)"""
    import ctypes.wintypes
    epoch_diff = 116444736000000000
    ts = int(dt.timestamp() * 10_000_000) + epoch_diff
    ft = ctypes.wintypes.FILETIME()
    ft.dwLowDateTime = ts & 0xFFFFFFFF
    ft.dwHighDateTime = (ts >> 32) & 0xFFFFFFFF
    return ft


def get_exif_fill_time(info: PhotoInfo) -> Optional[datetime]:
    """用于 EXIF 填充场景的时间选择：文件名日期 > ctime > None（不用 mtime）。"""
    fname_date = _parse_date_from_filename(os.path.basename(info.filepath))
    if (fname_date and fname_date.year >= MIN_REASONABLE_YEAR
            and fname_date <= MAX_REASONABLE_DATE
            and not is_likely_reset_date(fname_date)):
        return fname_date
    try:
        ctime = datetime.fromtimestamp(os.stat(info.filepath).st_ctime)
        if (ctime.year >= MIN_REASONABLE_YEAR
                and ctime <= MAX_REASONABLE_DATE
                and not is_likely_reset_date(ctime)):
            return ctime
    except OSError:
        pass
    return None


def set_file_times(filepath: str, dt: datetime) -> None:
    """设置文件的 mtime 和 Windows ctime（创建时间），不修改 atime"""
    ts = dt.timestamp()
    cur_atime = os.stat(filepath).st_atime
    os.utime(filepath, (cur_atime, ts))
    if os.name == "nt":
        try:
            kernel32 = _ctypes.windll.kernel32
            GENERIC_WRITE = 0x40000000
            OPEN_EXISTING = 3
            FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
            handle = kernel32.CreateFileW(
                filepath, GENERIC_WRITE, 0, None, OPEN_EXISTING,
                FILE_FLAG_BACKUP_SEMANTICS, None,
            )
            if handle == -1 or handle == _ctypes.c_void_p(-1).value:
                return
            try:
                ft = _datetime_to_filetime(dt)
                kernel32.SetFileTime(handle, _ctypes.byref(ft), None, None)
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            pass
