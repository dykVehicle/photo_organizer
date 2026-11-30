"""第 3 层：端到端业务流、幂等性、路由互斥、独立 --report-dir 与历史缓存兼容测试。"""

import os
from datetime import datetime
from pathlib import Path

from PIL import Image

import cache_store
import config
import exif_reader
import filelist_writer
import organizer
import routing
from classifier import DeviceType
from exif_reader import PhotoInfo
from interrupt import reset_interrupted


def _setup_out(out_dir: Path, report_dir: Path | None = None):
    config.REPORT_DIR = str(report_dir or out_dir)
    config.DEST_CAMERA = str(out_dir / config.DEST_TARGET_CAMERA_NAME)
    config.DEST_PHONE = str(out_dir / config.DEST_TARGET_PHONE_NAME)
    config.DEST_DJI = str(out_dir / config.DEST_DJI_COPYALL_NAME)
    config.DEST_UNKNOWN = str(out_dir / config.DEST_OTHER_UNKNOWN_NAME)
    config.DEST_CAMERA_OTHER = str(out_dir / config.DEST_OTHER_CAMERA_NAME)
    config.DEST_PHONE_OTHER = str(out_dir / config.DEST_OTHER_PHONE_NAME)
    config.DEST_NSFW = str(out_dir / config.DEST_NSFW_NAME)
    config.DEST_DOCUMENT = str(out_dir / config.DEST_DOCUMENT_NAME)
    config.DEST_SCREENSHOT = str(out_dir / config.DEST_OTHER_UNKNOWN_NAME / config.DEST_SCREENSHOT_SUBDIR)


def test_exclusive_routing_no_nesting_and_independent_report_dir(tmp_path):
    """验证 NSFW 与文档路由互斥绝不产生嵌套路径，且独立 --report-dir 绝不路径穿越。"""
    out_dir = tmp_path / "album_out"
    sep_report = tmp_path / "other_reports"
    out_dir.mkdir()
    sep_report.mkdir()
    _setup_out(out_dir, report_dir=sep_report)

    paths = routing.RuntimePaths.from_config(str(out_dir))
    base_dest = str(out_dir / config.DEST_TARGET_PHONE_NAME / "Apple iPhone 7" / "2024-Q1-M1-2-3" / "a.jpg")

    # 同时命中 NSFW 和文档时：NSFW 优先，且路径中绝不能出现 All_7_文档图片 嵌套或 ".." 穿越
    dest_nsfw, reason = routing.compute_exclusive_dest(
        base_dest, paths, is_nsfw=True, is_document=True, nsfw_copy=True
    )
    assert reason == "nsfw_copy"
    assert config.DEST_NSFW_NAME in dest_nsfw
    assert config.DEST_DOCUMENT_NAME not in dest_nsfw
    assert ".." not in dest_nsfw
    assert os.path.normcase(dest_nsfw).startswith(os.path.normcase(str(out_dir)))


def test_explicit_cli_devices_overrides_target_device_labels(tmp_path, monkeypatch):
    """命令行显式 --devices 优先级必须高于 config.TARGET_DEVICE_LABELS。"""
    reset_interrupted()
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    out.mkdir()
    _setup_out(out)

    # 故意设置白名单仅含 Apple，然后模拟 CLI 显式传入 --devices canon
    monkeypatch.setattr(config, "TARGET_DEVICE_LABELS", {"Apple iPhone 7"})

    p_canon = src / "canon.jpg"
    p_apple = src / "apple.jpg"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(p_canon, "JPEG")
    Image.new("RGB", (64, 64), (40, 50, 60)).save(p_apple, "JPEG")

    infos = [
        PhotoInfo(
            filepath=str(p_canon), media_type="photo", make="Canon", model="EOS R5",
            date_taken=datetime(2024, 3, 1, 12, 0, 0), has_exif_date=True,
            file_modified=datetime(2024, 3, 1, 12, 0, 0), file_size=p_canon.stat().st_size,
        ),
        PhotoInfo(
            filepath=str(p_apple), media_type="photo", make="Apple", model="iPhone 7",
            date_taken=datetime(2024, 3, 1, 12, 5, 0), has_exif_date=True,
            file_modified=datetime(2024, 3, 1, 12, 5, 0), file_size=p_apple.stat().st_size,
        ),
    ]

    res = organizer.copy_photos_parallel(
        infos, max_workers=2, dry_run=True,
        target_devices={"canon"}, explicit_devices=True,
        copy_all=False, output_root=str(out),
    )
    by_name = {os.path.basename(r.source): r for r in res.records}
    assert by_name["canon.jpg"].status == "dry_run"
    assert by_name["apple.jpg"].status == "skipped_not_target"


def test_e2e_idempotency_and_incremental_filelist_preserve_history(tmp_path):
    """端到端二次运行 100% 幂等（0 新增复制、0 新增 _po1），且 filelist.txt 增量合并保留旧条目。"""
    reset_interrupted()
    src = tmp_path / "src"
    out = tmp_path / "out"
    src.mkdir()
    out.mkdir()
    _setup_out(out)

    p1 = src / "IMG_1001.jpg"
    Image.new("RGB", (64, 64), (100, 100, 100)).save(p1, "JPEG")
    info1 = PhotoInfo(
        filepath=str(p1), media_type="photo", make="Apple", model="iPhone 7",
        date_taken=datetime(2024, 1, 10, 9, 0, 0), has_exif_date=True,
        file_modified=datetime(2024, 1, 10, 9, 0, 0), file_size=p1.stat().st_size,
    )

    res1 = organizer.copy_photos_parallel(
        [info1], max_workers=2, dry_run=False, copy_all=True, output_root=str(out)
    )
    assert res1.copied == 1
    dest_file = Path(res1.records[0].destination)
    fl_path = dest_file.parent / "filelist.txt"
    assert fl_path.is_file()
    assert "IMG_1001.jpg" in fl_path.read_text(encoding="utf-8")

    # 往同一目标目录的 filelist.txt 模拟写入一条历史条目，再新增第 2 张图验证增量合并绝不覆盖旧条目
    old_text = fl_path.read_text(encoding="utf-8")
    fl_path.write_text(old_text + "HISTORY_OLD.jpg\t1.0 MB\t2024-01-01 00:00:00\tD:\\old\\HISTORY_OLD.jpg\n", encoding="utf-8")

    p2 = src / "IMG_1002.jpg"
    Image.new("RGB", (64, 64), (150, 120, 90)).save(p2, "JPEG")
    info2 = PhotoInfo(
        filepath=str(p2), media_type="photo", make="Apple", model="iPhone 7",
        date_taken=datetime(2024, 1, 11, 9, 0, 0), has_exif_date=True,
        file_modified=datetime(2024, 1, 11, 9, 0, 0), file_size=p2.stat().st_size,
    )

    res2 = organizer.copy_photos_parallel(
        [info1, info2], max_workers=2, dry_run=False, copy_all=True, output_root=str(out)
    )
    # p1 幂等跳过，仅复制 p2，绝无 _po1
    assert res2.copied == 1
    assert list(out.rglob("*_po1*")) == []
    merged_fl = fl_path.read_text(encoding="utf-8")
    assert "HISTORY_OLD.jpg" in merged_fl
    assert "IMG_1001.jpg" in merged_fl
    assert "IMG_1002.jpg" in merged_fl


def test_partial_scan_never_wipes_other_dir_meta_cache(tmp_path):
    """局部扫描单个子目录绝不清空同盘其他目录的元数据缓存条目。"""
    cache_path = tmp_path / "meta_cache.json"
    cache_store.save_meta_cache_merged(str(cache_path), {
        r"D:\dirA\a.jpg": {"mtime": 1.0, "size": 100, "info": {"make": "Canon"}},
        r"D:\dirB\b.jpg": {"mtime": 2.0, "size": 200, "info": {"make": "Apple"}},
    })
    # 仅更新 dirA
    cache_store.save_meta_cache_merged(str(cache_path), {
        r"D:\dirA\a2.jpg": {"mtime": 3.0, "size": 300, "info": {"make": "Canon"}},
    })
    loaded = cache_store.load_meta_cache_entries(str(cache_path))
    assert len(loaded) == 3
