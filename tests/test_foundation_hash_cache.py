"""阶段 1a 基础测试：验证两级哈希、非覆盖文件落地原语、路径安全与原子兼容 JSON 缓存。"""

import hashlib
import json
import os
import time

import pytest

import cache_store
import hashing
from interrupt import reset_interrupted, set_interrupted


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def test_two_level_hash_catches_middle_byte_difference(tmp_path):
    """头尾 16KB 完全相同但中间字节不同的文件：快哈希碰撞，全文件哈希必须能区分。"""
    head = b"A" * (16 * 1024)
    tail = b"Z" * (16 * 1024)
    f1 = tmp_path / "img1.bin"
    f2 = tmp_path / "img2.bin"
    f1.write_bytes(head + (b"1" * 4096) + tail)
    f2.write_bytes(head + (b"2" * 4096) + tail)

    h1, algo1 = hashing.fast_hash(str(f1))
    h2, algo2 = hashing.fast_hash(str(f2))
    assert algo1 == algo2 == hashing.FAST_HASH_ALGO
    assert h1 == h2  # 证明采样哈希确实会碰撞

    assert hashing.files_identical_full(str(f1), str(f2)) is False

    f3 = tmp_path / "img1_copy.bin"
    f3.write_bytes(f1.read_bytes())
    assert hashing.files_identical_full(str(f1), str(f3)) is True


def test_safe_copy_no_overwrite_never_clobbers_existing(tmp_path):
    """目标位置已有同名不同内容文件时，safe_copy_no_overwrite 绝不覆盖，自动生成 _po1。"""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    existing = dst_dir / "IMG_0001.jpg"
    existing.write_bytes(b"ORIGINAL_TARGET_PHOTO")
    existing_sha = _sha256(str(existing))

    src = src_dir / "IMG_0001.jpg"
    src.write_bytes(b"NEW_DIFFERENT_PHOTO")

    final_dest, _ = hashing.safe_copy_no_overwrite(str(src), str(dst_dir), "IMG_0001.jpg")
    assert os.path.basename(final_dest) == "IMG_0001_po1.jpg"
    assert _sha256(str(existing)) == existing_sha
    assert (dst_dir / "IMG_0001_po1.jpg").read_bytes() == b"NEW_DIFFERENT_PHOTO"


def test_safe_copy_interrupted_cleans_temp_file(tmp_path):
    """复制中途被中断时，绝不残留临时文件或半成品目标文件。"""
    src = tmp_path / "big.bin"
    src.write_bytes(b"X" * 1024)
    dst_dir = tmp_path / "dst"
    dst_dir.mkdir()

    set_interrupted()
    try:
        with pytest.raises(InterruptedError):
            hashing.safe_copy_no_overwrite(
                str(src), str(dst_dir), "big.bin",
                is_interrupted_fn=lambda: True,
            )
    finally:
        reset_interrupted()

    assert list(dst_dir.iterdir()) == []


def test_safe_move_no_overwrite_never_clobbers_existing(tmp_path):
    """同盘安全移动目标已有文件时，绝不覆盖，自动递增 _po1。"""
    src = tmp_path / "a.jpg"
    src.write_bytes(b"SRC_CONTENT")
    dst_dir = tmp_path / "out"
    dst_dir.mkdir()
    existing = dst_dir / "a.jpg"
    existing.write_bytes(b"EXISTING_KEEP")

    final_dest, _ = hashing.safe_move_no_overwrite(str(src), str(dst_dir), "a.jpg")
    assert os.path.basename(final_dest) == "a_po1.jpg"
    assert existing.read_bytes() == b"EXISTING_KEEP"
    assert (dst_dir / "a_po1.jpg").read_bytes() == b"SRC_CONTENT"
    assert not src.exists()


def test_path_subpath_and_overlap_trailing_slash(tmp_path):
    """尾部斜杠与相似前缀目录名不会触发误判。"""
    dir_a = tmp_path / "All_999_NSFW"
    dir_b = tmp_path / "All_999_NSFW_Backup"
    dir_a.mkdir()
    dir_b.mkdir()
    f_in_a = dir_a / "x.jpg"
    f_in_b = dir_b / "x.jpg"

    assert hashing.is_subpath(str(f_in_a), str(dir_a) + os.sep) is True
    assert hashing.is_subpath(str(f_in_b), str(dir_a)) is False
    assert hashing.paths_overlap(str(dir_a), str(dir_b)) is False
    assert hashing.paths_overlap(str(tmp_path), str(dir_a)) is True


def test_hash_cache_v2_backward_compat_and_incremental_merge(tmp_path):
    """兼容读取旧版 version=2 无 algo 字段缓存，并验证局部保存不会清空同盘其他目录条目。"""
    cache_file = tmp_path / "hash_cache.json"
    sample_a = tmp_path / "dir_a" / "a.jpg"
    sample_b = tmp_path / "dir_b" / "b.jpg"
    sample_a.parent.mkdir()
    sample_b.parent.mkdir()
    sample_a.write_bytes(b"photo_a_bytes")
    sample_b.write_bytes(b"photo_b_bytes")

    ha, _ = hashing.fast_hash(str(sample_a))
    st_a = os.stat(sample_a)
    # 写入旧版 version=2（无 algo 字段）
    old_v2 = {
        "version": 2,
        "entries": {
            str(sample_a): {"hash": ha, "size": st_a.st_size, "mtime": st_a.st_mtime},
        },
    }
    cache_file.write_text(json.dumps(old_v2), encoding="utf-8")

    loaded = cache_store.load_hash_cache(str(cache_file))
    assert cache_store.lookup_hash_entry(loaded, str(sample_a), st_a.st_size, st_a.st_mtime) == ha

    # 局部扫描仅更新 dir_b，不得清空 dir_a
    hb, _ = hashing.fast_hash(str(sample_b))
    st_b = os.stat(sample_b)
    cache_store.save_hash_cache_merged(
        str(cache_file),
        {str(sample_b): cache_store.make_hash_entry(hb, st_b.st_size, st_b.st_mtime)},
    )

    reloaded = cache_store.load_hash_cache(str(cache_file))
    assert cache_store.lookup_hash_entry(reloaded, str(sample_a), st_a.st_size, st_a.st_mtime) == ha
    assert cache_store.lookup_hash_entry(reloaded, str(sample_b), st_b.st_size, st_b.st_mtime) == hb


def test_strict_stat_match_invalidates_same_size_mtime_change(tmp_path):
    """等长修改文件（mtime 变更但 size 与 ctime 不变）必须使缓存失效，避免脏命中。"""
    fp = tmp_path / "same_size.jpg"
    fp.write_bytes(b"1234567890")
    st1 = os.stat(fp)
    h1, _ = hashing.fast_hash(str(fp))
    entry = cache_store.make_hash_entry(h1, st1.st_size, st1.st_mtime, st1.st_ctime)

    # 模拟 10 秒后等长覆盖写入（mtime 改变，size 相同）
    fp.write_bytes(b"0987654321")
    new_mtime = st1.st_mtime + 10.0
    os.utime(fp, (new_mtime, new_mtime))
    st2 = os.stat(fp)
    assert st2.st_size == st1.st_size
    assert cache_store.stat_matches_strict(entry, st2.st_size, st2.st_mtime) is False
