"""媒体文件元数据写入模块 — 向缺少拍摄时间的文件写入日期。

支持:
  - JPEG/TIFF: piexif 写入 DateTimeOriginal / DateTimeDigitized
  - MP4/MOV:   ffmpeg -metadata creation_time (codec copy, 不重编码)
  - PNG:       Pillow PngInfo tEXt chunk

安全策略: 已有拍摄日期的文件不覆盖。
"""

import logging
import os
import platform
import shutil
import subprocess
import tempfile
from datetime import datetime
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

_IS_WIN = platform.system() == "Windows"

EXIF_EXTENSIONS = {".jpg", ".jpeg", ".tif", ".tiff"}
VIDEO_EXTENSIONS = {".mp4", ".mov"}
PNG_EXTENSIONS = {".png"}

def _run_subprocess(cmd, timeout: int = 120) -> Tuple[int, str, str]:
    """安全执行子进程，确保超时后不会无限阻塞。

    Python subprocess.run 在 timeout 触发后会 kill + communicate() 但第二次
    communicate 没有 timeout，可能在慢速磁盘 I/O 时无限阻塞。
    """
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if _IS_WIN:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = si
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        stdout_b, stderr_b = proc.communicate(timeout=timeout)
        stdout = stdout_b.decode("utf-8", errors="replace") if stdout_b else ""
        stderr = stderr_b.decode("utf-8", errors="replace") if stderr_b else ""
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        logger.debug("子进程超时 (%ds)，正在终止: %s", timeout, cmd[0])
        proc.kill()
        try:
            proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        return -1, "", "timeout"
    except Exception as e:
        try:
            proc.kill()
        except OSError:
            pass
        return -1, "", str(e)


_ffmpeg_path: Optional[str] = None
_ffmpeg_checked = False


def _get_ffmpeg_path() -> Optional[str]:
    global _ffmpeg_path, _ffmpeg_checked
    if _ffmpeg_checked:
        return _ffmpeg_path
    _ffmpeg_checked = True
    try:
        import static_ffmpeg
        static_ffmpeg.add_paths()
    except (ImportError, Exception):
        pass
    _ffmpeg_path = shutil.which("ffmpeg")
    if _ffmpeg_path:
        logger.debug("ffmpeg 路径: %s", _ffmpeg_path)
    return _ffmpeg_path


def write_exif_datetime(filepath: str, dt: datetime) -> bool:
    """向 JPEG/TIFF 写入 DateTimeOriginal。已有则跳过，返回是否实际写入。

    优化：文件只读一次到内存，piexif 操作全在内存中完成，最后写回一次。
    避免 piexif.load(path) + piexif.insert(path) 两次读取整个文件。
    """
    try:
        import piexif
    except ImportError:
        logger.warning("piexif 未安装，跳过 EXIF 写入")
        return False

    try:
        with open(filepath, "rb") as f:
            data = f.read()
    except Exception:
        return False

    try:
        exif_dict = piexif.load(data)
    except Exception:
        exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}

    existing = exif_dict.get("Exif", {}).get(piexif.ExifIFD.DateTimeOriginal)
    if existing:
        val = existing.decode("utf-8", errors="ignore").strip() if isinstance(existing, bytes) else str(existing).strip()
        if val and val != "0000:00:00 00:00:00":
            return False

    dt_str = dt.strftime("%Y:%m:%d %H:%M:%S").encode()
    exif_dict.setdefault("Exif", {})[piexif.ExifIFD.DateTimeOriginal] = dt_str
    if not exif_dict["Exif"].get(piexif.ExifIFD.DateTimeDigitized):
        exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = dt_str
    exif_bytes = piexif.dump(exif_dict)
    new_data = piexif.insert(exif_bytes, data)
    with open(filepath, "wb") as f:
        f.write(new_data)
    return True


def write_video_creation_time(filepath: str, dt: datetime) -> bool:
    """向 MP4/MOV 写入 creation_time。已有则跳过，返回是否实际写入。

    使用 ffmpeg -codec copy 重封装，不重编码。
    """
    ffmpeg = _get_ffmpeg_path()
    if not ffmpeg:
        logger.warning("ffmpeg 不可用，跳过视频元数据写入: %s", filepath)
        return False

    existing_ct = _probe_creation_time(filepath)
    if existing_ct:
        return False

    iso_str = dt.strftime("%Y-%m-%dT%H:%M:%S")
    fd, tmp_path = tempfile.mkstemp(suffix=os.path.splitext(filepath)[1])
    os.close(fd)
    try:
        cmd = [
            ffmpeg, "-y", "-i", filepath,
            "-metadata", f"creation_time={iso_str}",
            "-codec", "copy",
            "-map_metadata", "0",
            tmp_path,
        ]
        rc, _, stderr = _run_subprocess(cmd, timeout=90)
        if rc != 0:
            msg = "超时" if stderr == "timeout" else (stderr[-200:] if stderr else "")
            logger.warning("ffmpeg 写入失败 (%s): %s", filepath, msg)
            return False

        shutil.move(tmp_path, filepath)
        return True
    except Exception as e:
        logger.warning("ffmpeg 写入异常 (%s): %s", filepath, e)
        return False
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _probe_creation_time(filepath: str) -> Optional[str]:
    """用 ffprobe 检查视频是否已有 creation_time。"""
    from exif_reader import _get_ffprobe_path
    ffprobe = _get_ffprobe_path()
    if not ffprobe:
        return None
    try:
        cmd = [
            ffprobe, "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            filepath,
        ]
        rc, stdout, _ = _run_subprocess(cmd, timeout=15)
        if rc == 0 and stdout:
            import json
            data = json.loads(stdout)
            ct = data.get("format", {}).get("tags", {}).get("creation_time", "")
            if ct and "0000" not in ct:
                return ct
    except Exception:
        pass
    return None


def write_png_datetime(filepath: str, dt: datetime) -> bool:
    """向 PNG 写入 tEXt Creation Time 块。已有则跳过，返回是否实际写入。"""
    try:
        from PIL import Image, PngImagePlugin
    except ImportError:
        logger.warning("Pillow 未安装，跳过 PNG 写入")
        return False

    try:
        img = Image.open(filepath)
    except Exception as e:
        logger.warning("无法打开 PNG (%s): %s", filepath, e)
        return False

    existing_info = img.info or {}
    if existing_info.get("Creation Time"):
        img.close()
        return False

    meta = PngImagePlugin.PngInfo()
    for k, v in existing_info.items():
        if isinstance(v, str):
            meta.add_text(k, v)
    meta.add_text("Creation Time", dt.strftime("%Y:%m:%d %H:%M:%S"))

    try:
        img.save(filepath, pnginfo=meta)
        img.close()
        return True
    except Exception as e:
        logger.warning("PNG 写入失败 (%s): %s", filepath, e)
        img.close()
        return False


def write_media_datetime(filepath: str, dt: datetime) -> bool:
    """统一入口：根据文件扩展名调用对应的写入函数。返回是否实际写入。"""
    ext = os.path.splitext(filepath)[1].lower()
    if ext in EXIF_EXTENSIONS:
        return write_exif_datetime(filepath, dt)
    if ext in VIDEO_EXTENSIONS:
        return write_video_creation_time(filepath, dt)
    if ext in PNG_EXTENSIONS:
        return write_png_datetime(filepath, dt)
    return False


def can_write_meta(filepath: str) -> bool:
    """检查文件是否属于可写入元数据的类型。"""
    ext = os.path.splitext(filepath)[1].lower()
    return ext in EXIF_EXTENSIONS | VIDEO_EXTENSIONS | PNG_EXTENSIONS
