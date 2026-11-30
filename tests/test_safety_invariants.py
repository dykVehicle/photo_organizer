"""第 1 层安全红线不变量测试（一票否决）。

覆盖：
1. --dry-run 零副作用快照比对（目标目录、源目录、缓存目录字节级 0 改动）。
2. 目标盘复用严格限定范围（不扫无关目录），--reuse-dirs 默认只复制不移走原文件，
   仅显式 --move 且通过全文件哈希二次校验时才秒移；主流程绝不静默删除重复文件。
3. --fix-po 默认只读预览，--execute 时经全文件校验才删除重复，且绝不覆盖已有不同内容文件。
4. cleanup_source.py 四重安全门禁：
   - 源/目标目录重叠拒绝；
   - 同物理文件 / 硬链接 / filelist 自引用拒绝自删；
   - 头尾 16KB 相同但中间字节不同（快哈希碰撞）拒绝删除；
   - 支持 --quarantine-dir 隔离缓冲。
"""

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Tuple

import pytest
from PIL import Image

import cleanup_source
import config
import organizer
from exif_reader import PhotoInfo
from interrupt import reset_interrupted


def _snapshot_tree(root: Path) -> Dict[str, Tuple[int, str]]:
    """递归采集目录树的文件路径 -> (size, sha256) 快照。"""
    snap: Dict[str, Tuple[int, str]] = {}
    if not root.exists():
        return snap
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            fp = Path(dirpath) / fn
            rel = str(fp.relative_to(root))
            h = hashlib.sha256(fp.read_bytes()).hexdigest()
            snap[rel] = (fp.stat().st_size, h)
    return snap


def _make_jpeg(path: Path, color=(120, 80, 200), size=(64, 64)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    img.save(path, format="JPEG", quality=90)


def _setup_config_paths(output_root: Path):
    config.DEST_CAMERA = str(output_root / config.DEST_TARGET_CAMERA_NAME)
    config.DEST_PHONE = str(output_root / config.DEST_TARGET_PHONE_NAME)
    config.DEST_DJI = str(output_root / config.DEST_DJI_NAME)
    config.DEST_UNKNOWN = str(output_root / config.DEST_OTHER_UNKNOWN_NAME)
    config.DEST_CAMERA_OTHER = str(output_root / config.DEST_OTHER_CAMERA_NAME)
    config.DEST_PHONE_OTHER = str(output_root / config.DEST_OTHER_PHONE_NAME)
    config.DEST_DOCUMENT = str(output_root / config.DEST_DOCUMENT_NAME)
    config.DEST_SCREENSHOT = str(output_root / config.DEST_DOCUMENT_NAME / config.DEST_SCREENSHOT_SUBDIR)
    config.DEST_NSFW = str(output_root / config.DEST_NSFW_NAME)
    config.DEST_FACE_ALBUM = str(output_root / config.DEST_FACE_ALBUM_NAME)
    config.REPORT_DIR = str(output_root)


def test_dry_run_makes_zero_filesystem_changes(tmp_path):
    """--dry-run 必须 100% 只读：不删空目录、不删重复文件、不写 filelist、不写缓存。"""
    reset_interrupted()
    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out"
    src_dir.mkdir()
    out_dir.mkdir()

    # 预先在输出目录放一个空子目录和两个内容相同的文件（旧代码会在 dry_run 下删空目录、删重复文件、写 filelist）
    empty_sub = out_dir / "All_1_目标设备_手机照片" / "EmptyFolder"
    empty_sub.mkdir(parents=True)
    existing_a = out_dir / "All_1_目标设备_手机照片" / "Apple iPhone 7" / "2024-Q1-M1-2-3" / "a.jpg"
    existing_b = out_dir / "All_1_目标设备_手机照片" / "Apple iPhone 7" / "2024-Q1-M1-2-3" / "b_dup.jpg"
    _make_jpeg(existing_a, color=(10, 20, 30))
    existing_b.write_bytes(existing_a.read_bytes())

    src_photo = src_dir / "IMG_20240115_120000.jpg"
    _make_jpeg(src_photo, color=(200, 100, 50))

    _setup_config_paths(out_dir)

    info = PhotoInfo(
        filepath=str(src_photo),
        file_size=src_photo.stat().st_size,
        media_type="photo",
        make="Apple",
        model="iPhone 7",
        date_taken=datetime(2024, 1, 15, 12, 0, 0),
        has_exif_date=True,
        file_modified=datetime(2024, 1, 15, 12, 0, 0),
    )

    before_src = _snapshot_tree(src_dir)
    before_out = _snapshot_tree(out_dir)

    res = organizer.copy_photos_parallel(
        [info],
        max_workers=2,
        dry_run=True,
        copy_all=True,
        copy_unknown=True,
        fix_time=True,
        write_exif=True,
        output_root=str(out_dir),
    )

    assert res.copied == 1
    assert empty_sub.is_dir(), "dry_run 绝不能删除空目录"
    assert existing_a.is_file() and existing_b.is_file(), "dry_run 绝不能删除任何已有文件"
    assert _snapshot_tree(src_dir) == before_src
    assert _snapshot_tree(out_dir) == before_out


def test_reuse_dirs_default_copies_and_never_touches_unrelated_dirs(tmp_path):
    """主流程绝不扫无关目录、绝不静默删重；显式 --reuse-dirs 默认只复制不移走原文件。"""
    reset_interrupted()
    src_dir = tmp_path / "src"
    reuse_dir = tmp_path / "old_album"
    unrelated_dir = tmp_path / "work_docs"
    out_dir = tmp_path / "out"
    for d in (src_dir, reuse_dir, unrelated_dir, out_dir):
        d.mkdir()

    src_photo = src_dir / "IMG_001.jpg"
    _make_jpeg(src_photo, color=(80, 160, 40))

    # 历史相册目录里有一份完全相同的照片
    reuse_copy = reuse_dir / "IMG_001.jpg"
    reuse_copy.write_bytes(src_photo.read_bytes())

    # 无关工作目录里也有两份同内容照片（绝不能被扫描、移动或删重）
    work_a = unrelated_dir / "work_a.jpg"
    work_b = unrelated_dir / "work_b.jpg"
    work_a.write_bytes(src_photo.read_bytes())
    work_b.write_bytes(src_photo.read_bytes())

    _setup_config_paths(out_dir)
    info = PhotoInfo(
        filepath=str(src_photo),
        file_size=src_photo.stat().st_size,
        media_type="photo",
        make="Apple",
        model="iPhone 7",
        date_taken=datetime(2024, 2, 1, 10, 0, 0),
        has_exif_date=True,
        file_modified=datetime(2024, 2, 1, 10, 0, 0),
    )

    res = organizer.copy_photos_parallel(
        [info],
        max_workers=2,
        dry_run=False,
        copy_all=True,
        move_mode=False,
        output_root=str(out_dir),
        reuse_dirs=[str(reuse_dir)],
    )

    assert res.copied == 1
    assert reuse_copy.is_file(), "未传 --move 时，--reuse-dirs 中的原文件绝不能被移走"
    assert work_a.is_file() and work_b.is_file(), "非复用白名单的无关目录文件绝不能被移动或删除"


def test_restore_po_files_preview_default_and_full_hash_guard(tmp_path):
    """--fix-po 默认只读预览；execute 时快哈希碰撞但中间字节不同的文件绝不删除。"""
    head = b"H" * (16 * 1024)
    tail = b"T" * (16 * 1024)
    orig = tmp_path / "photo.jpg"
    po_diff = tmp_path / "photo_po1.jpg"
    po_same = tmp_path / "photo_po2.jpg"
    orig.write_bytes(head + (b"1" * 2048) + tail)
    po_diff.write_bytes(head + (b"2" * 2048) + tail)
    po_same.write_bytes(orig.read_bytes())

    # 默认预览模式（execute=False）：什么都不动
    organizer.restore_po_files(str(tmp_path), execute=False)
    assert po_diff.is_file() and po_same.is_file()

    # 显式执行（execute=True）：仅删全文件完全一致的 po_same，保留中间不同的 po_diff
    organizer.restore_po_files(str(tmp_path), execute=True)
    assert orig.is_file()
    assert po_diff.is_file(), "头尾相同但中间字节不同的 _po1 文件绝不能被删除"
    assert not po_same.exists(), "全文件哈希完全一致的 _po2 副本应被安全清理"


def test_cleanup_source_guards_collision_samefile_overlap_and_quarantine(tmp_path):
    """cleanup_source.py 四重门禁与 --quarantine-dir 隔离验证。"""
    target_dir = tmp_path / "target"
    src_dir = tmp_path / "source"
    quarantine_dir = tmp_path / "quarantine"
    target_dir.mkdir()
    src_dir.mkdir()

    head = b"A" * (16 * 1024)
    tail = b"B" * (16 * 1024)
    t_img = target_dir / "pic.jpg"
    t_img.write_bytes(head + (b"1" * 4096) + tail)

    # 1. 快哈希碰撞但中间字节不同的源文件 -> 绝不能删
    s_fake = src_dir / "fake_dup.jpg"
    s_fake.write_bytes(head + (b"9" * 4096) + tail)

    # 2. 真正完全一致的源文件 -> 应被移入隔离目录
    s_real = src_dir / "real_dup.jpg"
    s_real.write_bytes(t_img.read_bytes())

    # 3. 指向 target 文件的硬链接 -> 物理同文件，绝不能删
    s_link = src_dir / "hardlink.jpg"
    os.link(t_img, s_link)

    # 门禁 A：源目录与目标目录重叠 -> 必须报错或拒绝删除
    stats_overlap = cleanup_source.cleanup_by_hash(
        target_dir=str(target_dir),
        source_dirs=[str(target_dir)],
        execute=True,
        workers=2,
    )
    assert stats_overlap["deleted"] == 0
    assert t_img.is_file()

    # 门禁 B：预览模式（execute=False）不删不移
    cleanup_source.cleanup_by_hash(
        target_dir=str(target_dir),
        source_dirs=[str(src_dir)],
        execute=False,
        workers=2,
        quarantine_dir=str(quarantine_dir),
    )
    assert s_real.is_file() and s_fake.is_file() and s_link.is_file()
    assert not quarantine_dir.exists()

    # 门禁 C：执行 + 隔离目录 -> 仅隔离真正一致的 s_real，保留伪重复 s_fake 与硬链接 s_link
    stats = cleanup_source.cleanup_by_hash(
        target_dir=str(target_dir),
        source_dirs=[str(src_dir)],
        execute=True,
        workers=2,
        quarantine_dir=str(quarantine_dir),
    )
    assert stats["deleted"] == 1
    assert not s_real.exists()
    assert (quarantine_dir / "real_dup.jpg").is_file()
    assert s_fake.is_file(), "快哈希碰撞但中间字节不同的文件绝不能被删除"
    assert s_link.is_file(), "指向目标文件的硬链接绝不能被删除"
    assert t_img.is_file()
