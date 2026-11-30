"""媒体文件元数据写入模块 — 向缺少拍摄时间的文件安全原子补写日期。

支持:
  - JPEG:    piexif 写入 DateTimeOriginal / DateTimeDigitized（同目录临时文件原子替换）
  - MP4/MOV: ffmpeg -map 0 -movflags use_metadata_tags -codec copy（本地转 UTC Z，同目录临时文件原子替换）
  - PNG:     Pillow PngInfo tEXt Creation Time（保留 icc_profile/exif/dpi/transparency，同目录临时文件原子替换）

安全策略:
  - 已有合法拍摄日期的文件绝不覆盖；
  - 解析/探测失败时返回错误状态，绝不当作“无日期”强行覆写；
  - 写回前检测 st_nlink > 1（硬链接）并输出明确告警；
  - 外部 ffmpeg/ffprobe 子进程支持中断即刻终止。
"""

import enum
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Optional, Tuple

from hashing import atomic_replace_file, to_long_path
from interrupt import is_interrupted

logger = logging.getLogger(__name__)

_IS_WIN = platform.system() == "Windows"

EXIF_EXTENSIONS = {".jpg", ".jpeg"}  # piexif 仅支持 JPEG，明确移除 .tif/.tiff
VIDEO_EXTENSIONS = {".mp4", ".mov"}
PNG_EXTENSIONS = {".png"}

_YEAR_PREFIX_RE = re.compile(r"^\s*(\d{4})[-:](\d{2})[-:](\d{2})")
_INVALID_YEARS = {0, 1904}


class MetaWriteStatus(enum.Enum):
    WRITTEN = "written"
    SKIPPED_EXISTS = "skipped_exists"
    UNSUPPORTED = "unsupported"
    ERROR = "error"


def _warn_if_hardlinked(filepath: str) -> None:
    """原地原子替换会断开 NTFS 硬链接，写回前检测并输出明确告警。"""
    try:
        st = os.stat(to_long_path(filepath))
        if st.st_nlink > 1:
            logger.warning(
                "检测到文件存在硬链接 (st_nlink=%d)，原子写回元数据将断开原硬链接: %s",
                st.st_nlink, filepath,
            )
    except OSError:
        pass


def _is_valid_creation_time_str(raw: str) -> bool:
    """校验日期字符串是否包含合法有效年份（过滤 0000-00-00 / 1904-01-01 等零值，绝不误杀 .000000Z）。"""
    if not raw or not isinstance(raw, str):
        return False
    m = _YEAR_PREFIX_RE.match(raw)
    if not m:
        return False
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year in _INVALID_YEARS or year < 1970 or year > 2100:
        return False
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    return True


def _run_subprocess(cmd, timeout: int = 120) -> Tuple[int, str, str]:
    """安全执行子进程：支持超时强杀与 is_interrupted() 中断响应。"""
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if _IS_WIN:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = si
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(cmd, **kwargs)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if is_interrupted():
                proc.kill()
                try:
                    proc.communicate(timeout=3)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                return -2, "", "interrupted"

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.debug("子进程超时 (%ds)，正在终止: %s", timeout, cmd[0])
                proc.kill()
                try:
                    proc.communicate(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                return -1, "", "timeout"

            try:
                stdout_b, stderr_b = proc.communicate(timeout=min(0.5, remaining))
                stdout = stdout_b.decode("utf-8", errors="replace") if stdout_b else ""
                stderr = stderr_b.decode("utf-8", errors="replace") if stderr_b else ""
                return proc.returncode, stdout, stderr
            except subprocess.TimeoutExpired:
                continue
    except Exception as e:
        try:
            proc.kill()
        except OSError:
            pass
        return -1, "", str(e)


_ffmpeg_path: Optional[str] = None
_ffmpeg_checked = False
_ffmpeg_lock = threading.Lock()


def _get_ffmpeg_path() -> Optional[str]:
    global _ffmpeg_path, _ffmpeg_checked
    if _ffmpeg_checked:
        return _ffmpeg_path
    with _ffmpeg_lock:
        if _ffmpeg_checked:
            return _ffmpeg_path
        try:
            import static_ffmpeg
            static_ffmpeg.add_paths()
        except (ImportError, Exception):
            pass
        _ffmpeg_path = shutil.which("ffmpeg")
        if _ffmpeg_path:
            logger.debug("ffmpeg 路径: %s", _ffmpeg_path)
        _ffmpeg_checked = True
    return _ffmpeg_path


def _local_dt_to_utc_iso(dt: datetime) -> str:
    """将本地 naive（或 aware）datetime 准确转换为 UTC ISO 8601 字符串（带 Z 后缀）。"""
    if dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        dt_aware = dt.replace(tzinfo=local_tz)
    else:
        dt_aware = dt
    utc_dt = dt_aware.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _probe_creation_time_state(filepath: str) -> Tuple[str, Optional[str]]:
    """用 ffprobe 探测视频是否已有合法拍摄时间。

    返回 (state, value):
      - ("exists", ct_str): 已有合法拍摄日期（format/QuickTime/streams 任一有效）
      - ("missing", None):  明确探测成功且无有效拍摄日期
      - ("error", reason):  ffprobe 不可用、失败、超时或输出不可解析（绝不可覆写！）
    """
    from exif_reader import _get_ffprobe_path
    ffprobe = _get_ffprobe_path()
    if not ffprobe:
        return "error", "ffprobe 不可用"

    abs_path = os.path.abspath(filepath)
    cmd = [
        ffprobe, "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        abs_path,
    ]
    rc, stdout, stderr = _run_subprocess(cmd, timeout=20)
    if rc != 0 or not stdout:
        return "error", stderr or f"ffprobe exit={rc}"

    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, ValueError) as e:
        return "error", f"ffprobe JSON 解析失败: {e}"

    fmt_tags = data.get("format", {}).get("tags", {}) or {}
    # 大小写不敏感查找常见拍摄时间字段
    lower_fmt = {k.lower(): v for k, v in fmt_tags.items() if isinstance(v, str)}
    for key in ("com.apple.quicktime.creationdate", "creation_time"):
        val = lower_fmt.get(key, "")
        if _is_valid_creation_time_str(val):
            return "exists", val

    for stream in data.get("streams", []) or []:
        s_tags = stream.get("tags", {}) or {}
        lower_s = {k.lower(): v for k, v in s_tags.items() if isinstance(v, str)}
        for key in ("com.apple.quicktime.creationdate", "creation_time"):
            val = lower_s.get(key, "")
            if _is_valid_creation_time_str(val):
                return "exists", val

    return "missing", None


def _probe_creation_time(filepath: str) -> Optional[str]:
    """兼容辅助函数：存在合法日期时返回日期字符串，否则返回 None。"""
    state, val = _probe_creation_time_state(filepath)
    return val if state == "exists" else None


def write_exif_datetime_status(filepath: str, dt: datetime) -> Tuple[MetaWriteStatus, str]:
    """向 JPEG 原子写入 DateTimeOriginal / DateTimeDigitized。"""
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in EXIF_EXTENSIONS:
        return MetaWriteStatus.UNSUPPORTED, f"不支持的 EXIF 格式: {ext}"

    try:
        import piexif
    except ImportError:
        return MetaWriteStatus.ERROR, "piexif 未安装"

    long_fp = to_long_path(filepath)
    try:
        with open(long_fp, "rb") as f:
            data = f.read()
    except OSError as e:
        return MetaWriteStatus.ERROR, f"读取文件失败: {e}"

    try:
        exif_dict = piexif.load(data)
    except Exception as e:
        # 红线：piexif.load 失败绝不新建空 EXIF 抹除原图参数
        return MetaWriteStatus.ERROR, f"EXIF 解析失败，拒绝覆写: {e}"

    existing = exif_dict.get("Exif", {}).get(piexif.ExifIFD.DateTimeOriginal)
    if existing:
        val = existing.decode("utf-8", errors="ignore").strip() if isinstance(existing, bytes) else str(existing).strip()
        if _is_valid_creation_time_str(val):
            return MetaWriteStatus.SKIPPED_EXISTS, "已有拍摄日期"

    _warn_if_hardlinked(filepath)

    dt_str = dt.strftime("%Y:%m:%d %H:%M:%S").encode("ascii")
    exif_dict.setdefault("Exif", {})[piexif.ExifIFD.DateTimeOriginal] = dt_str
    if not exif_dict["Exif"].get(piexif.ExifIFD.DateTimeDigitized):
        exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = dt_str

    try:
        import io as _io
        exif_bytes = piexif.dump(exif_dict)
        out_buf = _io.BytesIO()
        piexif.insert(exif_bytes, data, out_buf)
        new_data = out_buf.getvalue()
    except Exception as e:
        return MetaWriteStatus.ERROR, f"EXIF 序列化失败: {e}"

    if not new_data:
        return MetaWriteStatus.ERROR, "生成的 JPEG 数据为空"

    dest_dir = os.path.dirname(os.path.abspath(filepath))
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".po_exif_", suffix=ext, dir=dest_dir)
        with os.fdopen(fd, "wb") as f:
            f.write(new_data)
            f.flush()
            os.fsync(f.fileno())
        atomic_replace_file(tmp_path, filepath)
        tmp_path = None
        return MetaWriteStatus.WRITTEN, ""
    except Exception as e:
        return MetaWriteStatus.ERROR, f"写入失败: {e}"
    finally:
        if tmp_path and os.path.exists(to_long_path(tmp_path)):
            try:
                os.remove(to_long_path(tmp_path))
            except OSError:
                pass


def write_video_creation_time_status(filepath: str, dt: datetime) -> Tuple[MetaWriteStatus, str]:
    """向 MP4/MOV 原子写入 UTC creation_time，保留全部流与 QuickTime 标签。"""
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in VIDEO_EXTENSIONS:
        return MetaWriteStatus.UNSUPPORTED, f"不支持的视频格式: {ext}"

    ffmpeg = _get_ffmpeg_path()
    if not ffmpeg:
        return MetaWriteStatus.ERROR, "ffmpeg 不可用"

    state, detail = _probe_creation_time_state(filepath)
    if state == "exists":
        return MetaWriteStatus.SKIPPED_EXISTS, f"已有日期: {detail}"
    if state == "error":
        return MetaWriteStatus.ERROR, f"ffprobe 探测失败，拒绝覆写: {detail}"

    _warn_if_hardlinked(filepath)

    iso_utc = _local_dt_to_utc_iso(dt)
    abs_path = os.path.abspath(filepath)
    dest_dir = os.path.dirname(abs_path)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".po_vid_", suffix=ext, dir=dest_dir)
        os.close(fd)
        cmd = [
            ffmpeg, "-y", "-i", abs_path,
            "-map", "0",
            "-codec", "copy",
            "-map_metadata", "0",
            "-movflags", "use_metadata_tags",
            "-metadata", f"creation_time={iso_utc}",
            tmp_path,
        ]
        rc, _, stderr = _run_subprocess(cmd, timeout=90)
        if rc != 0:
            msg = "用户中断" if rc == -2 else ("超时" if stderr == "timeout" else (stderr[-200:] if stderr else f"exit={rc}"))
            return MetaWriteStatus.ERROR, f"ffmpeg 写入失败: {msg}"

        if not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) == 0:
            return MetaWriteStatus.ERROR, "ffmpeg 输出文件为空"

        atomic_replace_file(tmp_path, abs_path)
        tmp_path = None
        return MetaWriteStatus.WRITTEN, ""
    except Exception as e:
        return MetaWriteStatus.ERROR, f"ffmpeg 写入异常: {e}"
    finally:
        if tmp_path and os.path.exists(to_long_path(tmp_path)):
            try:
                os.remove(to_long_path(tmp_path))
            except OSError:
                pass


def write_png_datetime_status(filepath: str, dt: datetime) -> Tuple[MetaWriteStatus, str]:
    """向 PNG 原子写入 tEXt Creation Time，保留 icc_profile / exif / dpi / transparency。"""
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in PNG_EXTENSIONS:
        return MetaWriteStatus.UNSUPPORTED, f"不支持的 PNG 格式: {ext}"

    try:
        from PIL import Image, PngImagePlugin
    except ImportError:
        return MetaWriteStatus.ERROR, "Pillow 未安装"

    long_fp = to_long_path(filepath)
    try:
        with Image.open(long_fp) as img:
            existing_info = dict(img.info or {})
            if existing_info.get("Creation Time"):
                return MetaWriteStatus.SKIPPED_EXISTS, "已有 Creation Time"
            img.load()
            img_copy = img.copy()
    except Exception as e:
        return MetaWriteStatus.ERROR, f"无法打开 PNG: {e}"

    _warn_if_hardlinked(filepath)

    meta = PngImagePlugin.PngInfo()
    for k, v in existing_info.items():
        if isinstance(v, str):
            meta.add_text(k, v)
    meta.add_text("Creation Time", dt.strftime("%Y:%m:%d %H:%M:%S"))

    save_kwargs = {"pnginfo": meta}
    for preserve_key in ("icc_profile", "exif", "dpi", "transparency", "gamma"):
        if preserve_key in existing_info and existing_info[preserve_key] is not None:
            save_kwargs[preserve_key] = existing_info[preserve_key]

    dest_dir = os.path.dirname(os.path.abspath(filepath))
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".po_png_", suffix=".png", dir=dest_dir)
        os.close(fd)
        img_copy.save(to_long_path(tmp_path), format="PNG", **save_kwargs)
        if not os.path.isfile(to_long_path(tmp_path)) or os.path.getsize(to_long_path(tmp_path)) == 0:
            return MetaWriteStatus.ERROR, "生成的 PNG 为空"
        atomic_replace_file(tmp_path, filepath)
        tmp_path = None
        return MetaWriteStatus.WRITTEN, ""
    except Exception as e:
        return MetaWriteStatus.ERROR, f"PNG 写入失败: {e}"
    finally:
        img_copy.close()
        if tmp_path and os.path.exists(to_long_path(tmp_path)):
            try:
                os.remove(to_long_path(tmp_path))
            except OSError:
                pass


def write_media_datetime_status(filepath: str, dt: datetime) -> Tuple[MetaWriteStatus, str]:
    """返回精确状态枚举的统一元数据写入入口。"""
    ext = os.path.splitext(filepath)[1].lower()
    if ext in EXIF_EXTENSIONS:
        return write_exif_datetime_status(filepath, dt)
    if ext in VIDEO_EXTENSIONS:
        return write_video_creation_time_status(filepath, dt)
    if ext in PNG_EXTENSIONS:
        return write_png_datetime_status(filepath, dt)
    return MetaWriteStatus.UNSUPPORTED, f"不支持的扩展名: {ext}"


def write_exif_datetime(filepath: str, dt: datetime) -> bool:
    status, msg = write_exif_datetime_status(filepath, dt)
    if status == MetaWriteStatus.ERROR:
        raise RuntimeError(msg)
    return status == MetaWriteStatus.WRITTEN


def write_video_creation_time(filepath: str, dt: datetime) -> bool:
    status, msg = write_video_creation_time_status(filepath, dt)
    if status == MetaWriteStatus.ERROR:
        raise RuntimeError(msg)
    return status == MetaWriteStatus.WRITTEN


def write_png_datetime(filepath: str, dt: datetime) -> bool:
    status, msg = write_png_datetime_status(filepath, dt)
    if status == MetaWriteStatus.ERROR:
        raise RuntimeError(msg)
    return status == MetaWriteStatus.WRITTEN


def write_media_datetime(filepath: str, dt: datetime) -> bool:
    """向后兼容入口：WRITTEN 返回 True，SKIPPED/UNSUPPORTED 返回 False，ERROR 抛 RuntimeError（防止调用方错误缓存）。"""
    status, msg = write_media_datetime_status(filepath, dt)
    if status == MetaWriteStatus.ERROR:
        raise RuntimeError(msg)
    return status == MetaWriteStatus.WRITTEN


def can_write_meta(filepath: str) -> bool:
    """检查文件是否属于可写入元数据的类型。"""
    ext = os.path.splitext(filepath)[1].lower()
    return ext in EXIF_EXTENSIONS | VIDEO_EXTENSIONS | PNG_EXTENSIONS
