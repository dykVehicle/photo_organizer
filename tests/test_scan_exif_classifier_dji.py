"""阶段 2a 自动化验收测试：scanner / exif_reader / classifier / --devices / DJI 全链路。"""

import os
from datetime import datetime
from pathlib import Path

import piexif
from PIL import Image

import classifier
import config
import exif_reader
import organizer
import scanner
from classifier import DeviceType
from exif_reader import PhotoInfo
from interrupt import reset_interrupted


def _make_jpeg_with_full_exif(path: Path) -> None:
    """生成含完整 EXIF（Make/Model/DateTimeOriginal/宽/高/Lens/GPS）的真实 JPEG。"""
    img = Image.new("RGB", (640, 480), (100, 120, 140))
    exif_dict = {
        "0th": {
            piexif.ImageIFD.Make: b"Canon",
            piexif.ImageIFD.Model: b"Canon EOS RP",
        },
        "Exif": {
            piexif.ExifIFD.DateTimeOriginal: b"2024:06:15 10:20:30",
            piexif.ExifIFD.DateTimeDigitized: b"2024:06:15 10:20:30",
            piexif.ExifIFD.PixelXDimension: 640,
            piexif.ExifIFD.PixelYDimension: 480,
            piexif.ExifIFD.LensModel: b"RF24-105mm F4 L IS USM",
        },
        "GPS": {
            piexif.GPSIFD.GPSLatitudeRef: b"N",
            piexif.GPSIFD.GPSLatitude: ((31, 1), (13, 1), (48, 1)),
            piexif.GPSIFD.GPSLongitudeRef: b"E",
            piexif.GPSIFD.GPSLongitude: ((121, 1), (28, 1), (12, 1)),
        },
        "1st": {},
    }
    exif_bytes = piexif.dump(exif_dict)
    img.save(path, "JPEG", exif=exif_bytes)


def test_scanner_single_level_dir_no_duplicate_and_overlap_dedup(tmp_path):
    """单层无子目录文件夹绝不返回重复路径；父子重叠 scan_dirs 自动去重。"""
    reset_interrupted()
    flat = tmp_path / "flat_only"
    flat.mkdir()
    (flat / "a.jpg").write_bytes(b"123")
    (flat / "b.jpg").write_bytes(b"456")

    found_flat = scanner.scan_all_drives(custom_dirs=[str(flat)], max_workers=2)
    assert len(found_flat) == 2
    assert len({os.path.normcase(p) for p in found_flat}) == 2

    nested = tmp_path / "parent"
    child = nested / "child"
    child.mkdir(parents=True)
    (nested / "p.jpg").write_bytes(b"1")
    (child / "c.jpg").write_bytes(b"2")

    found_overlap = scanner.scan_all_drives(custom_dirs=[str(nested), str(child)], max_workers=2)
    assert len(found_overlap) == 2


def test_exif_reader_full_fields_gps_regex_and_no_exif_cache_sentinel(tmp_path, monkeypatch):
    """验证移除 stop_tag 后能读出 width/height/lens/gps，无 EXIF 规则推断与哨兵缓存命中。"""
    reset_interrupted()
    rich_jpg = tmp_path / "rich.jpg"
    _make_jpeg_with_full_exif(rich_jpg)

    info = exif_reader.read_photo_info(str(rich_jpg))
    assert info.make == "Canon"
    assert info.model == "Canon EOS RP"
    assert info.width == 640
    assert info.height == 480
    assert "RF24-105" in info.extra.get("lens", "")
    assert info.extra.get("gps", "").startswith("31.23")
    assert "121.47" in info.extra.get("gps", "")

    # 无 EXIF 图片：通过 config.FILENAME_DEVICE_RULES 推断设备，并写入 _exif_checked 哨兵
    no_exif = tmp_path / "SDC12345.jpg"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(no_exif, "JPEG")
    info2 = exif_reader.read_photo_info(str(no_exif))
    assert info2.make == "Samsung"
    assert info2.model == "PL170"
    assert info2.extra.get("_exif_checked") is True

    # 文件名正则：支持大小写无关 + 不误判版本号/短数字
    dt_lower = exif_reader._parse_date_from_filename("img_20230501_120000.jpg")
    assert dt_lower == datetime(2023, 5, 1, 12, 0, 0)
    assert exif_reader._parse_date_from_filename("qq_1234567890.jpg") is None  # 2009年纯数字不应误判

    # 验证无 EXIF 哨兵二次运行缓存 100% 命中（mock read_photo_info 计数）
    cache_root = tmp_path / "out_cache"
    cache_root.mkdir()
    monkeypatch.setattr(config, "REPORT_DIR", str(cache_root))
    monkeypatch.setattr(config, "DEST_CAMERA", str(cache_root / "cam"))
    # 首次读取写入缓存
    res1 = exif_reader.read_photo_infos_parallel([str(no_exif)], max_workers=2, dry_run=False)
    assert len(res1) == 1 and res1[0].make == "Samsung"
    # 二次读取应完全走缓存，不调用 read_photo_info
    calls = []
    monkeypatch.setattr(exif_reader, "read_photo_info", lambda fp: calls.append(fp))
    res2 = exif_reader.read_photo_infos_parallel([str(no_exif)], max_workers=2, dry_run=True)
    assert len(calls) == 0
    assert res2[0].make == "Samsung"


def test_classifier_and_explicit_devices_priority():
    """验证 None 安全、Samsung PL170 跨品类相机、Sony 型号分类、自定义 target_brands 不泄漏默认型号。"""
    assert classifier.classify_device(PhotoInfo(filepath="a.jpg", make="", model="")) == DeviceType.UNKNOWN
    assert classifier.classify_device(PhotoInfo(filepath="a.jpg", make="Samsung", model="PL170")) == DeviceType.CAMERA
    assert classifier.classify_device(PhotoInfo(filepath="a.jpg", make="Sony", model="ILCE-7M4")) == DeviceType.CAMERA
    assert classifier.classify_device(PhotoInfo(filepath="a.jpg", make="Sony", model="Xperia 1 V")) == DeviceType.PHONE
    assert classifier.classify_device(PhotoInfo(filepath="a.jpg", make="Sony", model="XQ-CT72")) == DeviceType.PHONE

    # 显式传入 {"canon"} 时，CoreLogic SAMSUNG（DEFAULT_TARGET_MODELS）绝不能泄漏命中
    cl = PhotoInfo(filepath="b.jpg", make="CoreLogic", model="SAMSUNG")
    assert classifier.is_target_device(cl, target_brands={"canon"}) is False
    assert classifier.is_target_device(cl, target_brands=None) is True


def test_dji_writing_app_folder_inference_and_companion_idempotency(tmp_path):
    """验证 DJI writing_application 分类、同目录标签回填、伴随文件忽略大小写与二次运行幂等。"""
    reset_interrupted()
    src = tmp_path / "dji_src"
    out = tmp_path / "dji_out"
    src.mkdir()
    out.mkdir()

    # 配置输出路径
    config.REPORT_DIR = str(out)
    config.DEST_CAMERA = str(out / config.DEST_TARGET_CAMERA_NAME)
    config.DEST_PHONE = str(out / config.DEST_TARGET_PHONE_NAME)
    config.DEST_DJI = str(out / config.DEST_DJI_COPYALL_NAME)
    config.DEST_UNKNOWN = str(out / config.DEST_OTHER_UNKNOWN_NAME)
    config.DEST_CAMERA_OTHER = str(out / config.DEST_OTHER_CAMERA_NAME)
    config.DEST_PHONE_OTHER = str(out / config.DEST_OTHER_PHONE_NAME)
    config.DEST_NSFW = str(out / config.DEST_NSFW_NAME)
    config.DEST_DOCUMENT = str(out / config.DEST_DOCUMENT_NAME)
    config.DEST_SCREENSHOT = str(out / config.DEST_OTHER_UNKNOWN_NAME / config.DEST_SCREENSHOT_SUBDIR)

    vid = src / "DJI_0001.MP4"
    vid.write_bytes(b"VIDEO_BYTES_DJI_0001" * 100)
    srt = src / "dji_0001.srt"  # 故意小写，测试忽略大小写伴随匹配
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nGPS\n", encoding="utf-8")

    inferred_pic = src / "DJI_0002.JPG"
    Image.new("RGB", (64, 64), (20, 40, 60)).save(inferred_pic, "JPEG")

    info_vid = PhotoInfo(
        filepath=str(vid),
        media_type="video",
        make="",
        model="",
        date_taken=datetime(2024, 5, 1, 12, 0, 0),
        has_exif_date=True,
        file_modified=datetime(2024, 5, 1, 12, 0, 0),
        file_size=vid.stat().st_size,
        extra={"writing_application": "DJI Flip"},
    )
    info_inferred = PhotoInfo(
        filepath=str(inferred_pic),
        media_type="photo",
        make="",
        model="",
        date_taken=datetime(2024, 5, 1, 12, 5, 0),
        has_exif_date=True,
        file_modified=datetime(2024, 5, 1, 12, 5, 0),
        file_size=inferred_pic.stat().st_size,
        extra={},
    )

    # 首次整理
    res1 = organizer.copy_photos_parallel(
        [info_vid, info_inferred],
        max_workers=2,
        dry_run=False,
        copy_all=False,
        output_root=str(out),
    )
    # 两个媒体 + 1 个 .srt 伴随文件均复制成功，且均归入 DJI_FLIP_FC8582
    ok_recs = [r for r in res1.records if r.status == "ok"]
    assert len(ok_recs) == 3
    for r in ok_recs:
        assert "DJI_FLIP_FC8582" in r.destination

    # 二次重复运行：必须 100% 幂等，不产生 _po1 伴随文件增殖
    res2 = organizer.copy_photos_parallel(
        [info_vid, info_inferred],
        max_workers=2,
        dry_run=False,
        copy_all=False,
        output_root=str(out),
    )
    assert res2.copied == 0
    all_srt = list(out.rglob("*.srt"))
    assert len(all_srt) == 1
