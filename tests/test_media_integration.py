"""第 2 层：真实媒体格式与外部工具集成测试（阶段 1c 验收）。"""

import hashlib
import logging
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import piexif
import pytest
from PIL import Image

import exif_reader
import meta_writer
import time_utils
from meta_writer import MetaWriteStatus


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _make_real_mp4(path: Path, creation_time: str = "", extra_audio: bool = False) -> None:
    """使用系统 ffmpeg 现场生成极小真实 MP4（0.2s）。"""
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.2",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
    ]
    if extra_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono"]
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0"]
    else:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    cmd += ["-t", "0.2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    if creation_time:
        cmd += ["-metadata", f"creation_time={creation_time}"]
    cmd += ["-movflags", "use_metadata_tags", "-metadata", "com.apple.quicktime.make=Apple", str(path)]
    subprocess.run(cmd, check=True, timeout=30)


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要系统安装 ffmpeg/ffprobe")
def test_video_existing_000000Z_never_overwritten(tmp_path):
    """已有 .000000Z 拍摄时间的视频必须 100% 跳过不覆写（修复 '0000' not in ct 灾难 Bug）。"""
    vid = tmp_path / "existing.mp4"
    _make_real_mp4(vid, creation_time="2023-08-15T10:20:30.000000Z")
    before_hash = _sha256(vid)

    status, _ = meta_writer.write_video_creation_time_status(str(vid), datetime(2020, 1, 2, 3, 4, 5))
    assert status == MetaWriteStatus.SKIPPED_EXISTS
    assert _sha256(vid) == before_hash


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要系统安装 ffmpeg/ffprobe")
def test_video_write_utc_no_timezone_drift_and_preserves_all_streams(tmp_path):
    """补写视频 creation_time 后经 exif_reader 读回，时间误差=0秒，且多音轨和 QuickTime 标签完整留存。"""
    vid = tmp_path / "no_date_multistream.mp4"
    _make_real_mp4(vid, creation_time="", extra_audio=True)

    target_dt = datetime(2023, 5, 20, 14, 35, 10)
    status, msg = meta_writer.write_video_creation_time_status(str(vid), target_dt)
    assert status == MetaWriteStatus.WRITTEN, msg

    # 读回验证时间误差严格等于 0 秒（彻底证明无 +8 小时漂移）
    info = exif_reader.read_photo_info(str(vid))
    assert info.date_taken is not None
    assert abs((info.date_taken - target_dt).total_seconds()) == 0

    # 用 ffprobe 验证 1 视频流 + 2 音频流 + QuickTime make 完整留存
    out = subprocess.check_output(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(vid)],
        text=True,
    )
    import json
    probe = json.loads(out)
    assert len(probe["streams"]) == 3
    tags = {k.lower(): v for k, v in probe["format"].get("tags", {}).items()}
    assert tags.get("com.apple.quicktime.make") == "Apple"


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要系统安装 ffmpeg/ffprobe")
def test_video_ffprobe_failure_refuses_to_overwrite(tmp_path, monkeypatch):
    """ffprobe 失败时绝不能当作无日期强行覆写原视频。"""
    vid = tmp_path / "sample.mp4"
    _make_real_mp4(vid, creation_time="2023-08-15T10:20:30.000000Z")
    before_hash = _sha256(vid)

    monkeypatch.setattr(meta_writer, "_probe_creation_time_state", lambda fp: ("error", "simulated failure"))
    status, _ = meta_writer.write_video_creation_time_status(str(vid), datetime(2022, 1, 1, 12, 0, 0))
    assert status == MetaWriteStatus.ERROR
    assert _sha256(vid) == before_hash


def test_jpeg_and_png_atomic_write_and_tiff_unsupported(tmp_path, caplog):
    """JPEG 原子写入/跳过/畸形拒绝，TIFF 不支持，PNG 保留 DPI，硬链接告警。"""
    # 1. 无日期 JPEG 原子写入
    jpg = tmp_path / "no_date.jpg"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(jpg, "JPEG")
    dt = datetime(2022, 7, 1, 8, 30, 0)
    status, msg = meta_writer.write_exif_datetime_status(str(jpg), dt)
    assert status == MetaWriteStatus.WRITTEN, msg
    exif_dict = piexif.load(str(jpg))
    assert exif_dict["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2022:07:01 08:30:00"

    # 2. 已有日期 JPEG 跳过不覆盖
    before = _sha256(jpg)
    status2, _ = meta_writer.write_exif_datetime_status(str(jpg), datetime(2019, 1, 1, 0, 0, 0))
    assert status2 == MetaWriteStatus.SKIPPED_EXISTS
    assert _sha256(jpg) == before

    # 3. 畸形文件（piexif.load 失败）必须返回 ERROR 且原文件字节不变
    bad_jpg = tmp_path / "corrupt.jpg"
    bad_jpg.write_bytes(b"NOT_A_VALID_JPEG_DATA")
    bad_before = _sha256(bad_jpg)
    status_bad, _ = meta_writer.write_exif_datetime_status(str(bad_jpg), dt)
    assert status_bad == MetaWriteStatus.ERROR
    assert _sha256(bad_jpg) == bad_before

    # 4. TIFF 明确不支持
    tif = tmp_path / "img.tiff"
    tif.write_bytes(b"II*\x00")
    assert not meta_writer.can_write_meta(str(tif))
    status_tif, _ = meta_writer.write_media_datetime_status(str(tif), dt)
    assert status_tif == MetaWriteStatus.UNSUPPORTED

    # 5. PNG 原子写入且保留 DPI
    png = tmp_path / "pic.png"
    Image.new("RGB", (32, 32), (100, 150, 200)).save(png, "PNG", dpi=(300, 300))
    status_png, msg_png = meta_writer.write_png_datetime_status(str(png), dt)
    assert status_png == MetaWriteStatus.WRITTEN, msg_png
    with Image.open(png) as im:
        assert im.info.get("Creation Time") == "2022:07:01 08:30:00"
        assert im.info.get("dpi") is not None

    # 6. 硬链接 st_nlink > 1 写回时输出明确告警
    hl_src = tmp_path / "hl_src.jpg"
    hl_link = tmp_path / "hl_link.jpg"
    Image.new("RGB", (32, 32), (50, 50, 50)).save(hl_src, "JPEG")
    os.link(hl_src, hl_link)
    with caplog.at_level(logging.WARNING, logger="meta_writer"):
        status_hl, _ = meta_writer.write_exif_datetime_status(str(hl_src), dt)
    assert status_hl == MetaWriteStatus.WRITTEN
    assert any("硬链接" in r.message for r in caplog.records)


def test_windows_set_file_times_sets_mtime_and_ctime(tmp_path):
    """验证 64 位 Windows SetFileTime 正确设置 mtime 与 ctime（误差 <= 2s）。"""
    f = tmp_path / "timed.jpg"
    Image.new("RGB", (16, 16), (1, 2, 3)).save(f, "JPEG")
    target = datetime(2021, 11, 11, 11, 11, 11)

    time_utils.set_file_times(str(f), target)
    st = os.stat(f)
    assert abs(st.st_mtime - target.timestamp()) <= 2.0
    if os.name == "nt":
        assert abs(st.st_ctime - target.timestamp()) <= 2.0
