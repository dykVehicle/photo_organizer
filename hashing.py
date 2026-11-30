"""哈希计算、路径安全与非覆盖文件落地原语。

提供全项目共享的基础安全能力：
1. 两级哈希：fast_hash（首尾 16KB 采样）+ full_file_hash（全文件流式校验），显式区分算法。
2. 路径安全：规范化、子路径/目录重叠判定、物理同文件判定、Windows 长路径前缀。
3. 非覆盖落地：safe_copy_no_overwrite / safe_move_no_overwrite，通过同目录临时文件 +
   不覆盖 os.rename（遇 FileExistsError 自动递增 _poN 后缀），从系统调用层杜绝静默覆盖。
"""

import hashlib
import os
import shutil
import struct
import threading
import uuid
from typing import Callable, Optional, Tuple

try:
    import xxhash
    FAST_HASH_ALGO = "xxh3_64"
    FULL_HASH_ALGO = "xxh3_64"
except ImportError:
    xxhash = None
    FAST_HASH_ALGO = "md5"
    FULL_HASH_ALGO = "sha256"

SAMPLE_BYTES = 16 * 1024
COPY_CHUNK_BYTES = 4 * 1024 * 1024
FULL_HASH_CHUNK_BYTES = 1024 * 1024


def normalize_path(path: str) -> str:
    """规范化绝对路径并统一大小写（Windows 下大小写不敏感）。"""
    if not path:
        return ""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def to_long_path(path: str) -> str:
    """Windows 下超长路径（>= 240 字符）自动附加 \\\\?\\ 前缀。"""
    if os.name != "nt" or not path:
        return path
    abs_path = os.path.abspath(path)
    if abs_path.startswith("\\\\?\\"):
        return abs_path
    if len(abs_path) < 240:
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path[2:]
    return "\\\\?\\" + abs_path


def is_subpath(path: str, parent_dir: str) -> bool:
    """判断 path 是否位于 parent_dir 内部（含相等），无尾部斜杠拼接漏洞。"""
    if not path or not parent_dir:
        return False
    norm_p = normalize_path(path)
    norm_d = normalize_path(parent_dir)
    if norm_p == norm_d:
        return True
    prefix = norm_d if norm_d.endswith(os.sep) else norm_d + os.sep
    return norm_p.startswith(prefix)


def paths_overlap(dir_a: str, dir_b: str) -> bool:
    """判断两个目录是否相同或存在父子包含关系。"""
    return is_subpath(dir_a, dir_b) or is_subpath(dir_b, dir_a)


def is_same_physical_file(path_a: str, path_b: str) -> bool:
    """安全判断两个路径是否指向同一物理文件（含硬链接/符号链接/不同大小写）。"""
    if not path_a or not path_b:
        return False
    try:
        return os.path.samefile(path_a, path_b)
    except OSError:
        return normalize_path(path_a) == normalize_path(path_b)


def same_drive(path_a: str, path_b: str) -> bool:
    """判断两个路径是否位于同一逻辑盘符。"""
    drv_a = os.path.splitdrive(os.path.abspath(path_a))[0].upper()
    drv_b = os.path.splitdrive(os.path.abspath(path_b))[0].upper()
    return bool(drv_a) and drv_a == drv_b


def detect_hash_algo(hash_hex: str) -> str:
    """根据十六进制摘要长度推断历史缓存哈希算法。"""
    if not isinstance(hash_hex, str):
        return ""
    length = len(hash_hex)
    if length == 16:
        return "xxh3_64"
    if length == 32:
        return "md5"
    if length == 64:
        return "sha256"
    return ""


def fast_hash(filepath: str, file_size: Optional[int] = None) -> Tuple[str, str]:
    """计算快速采样哈希（文件大小 + 头 16KB + 尾 16KB），返回 (hex_digest, algo)。"""
    long_fp = to_long_path(filepath)
    if file_size is None:
        file_size = os.path.getsize(long_fp)

    h = xxhash.xxh3_64() if xxhash is not None else hashlib.md5()
    h.update(struct.pack("<Q", file_size))
    with open(long_fp, "rb") as f:
        h.update(f.read(SAMPLE_BYTES))
        if file_size > SAMPLE_BYTES * 2:
            f.seek(-SAMPLE_BYTES, os.SEEK_END)
            h.update(f.read(SAMPLE_BYTES))
    return h.hexdigest(), FAST_HASH_ALGO


def file_fast_hash(filepath: str, file_size: Optional[int] = None) -> str:
    """兼容旧签名，仅返回快速采样哈希字符串。"""
    digest, _ = fast_hash(filepath, file_size)
    return digest


def full_file_hash(
    filepath: str,
    chunk_size: int = FULL_HASH_CHUNK_BYTES,
    is_interrupted_fn: Optional[Callable[[], bool]] = None,
) -> Tuple[str, str]:
    """流式计算全文件哈希，用于所有删除/覆盖/跨源移动前的二次确认。"""
    long_fp = to_long_path(filepath)
    h = xxhash.xxh3_64() if xxhash is not None else hashlib.sha256()
    with open(long_fp, "rb") as f:
        while True:
            if is_interrupted_fn and is_interrupted_fn():
                raise InterruptedError("计算全文件哈希时被中断")
            buf = f.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest(), FULL_HASH_ALGO


def files_identical_full(
    path_a: str,
    path_b: str,
    is_interrupted_fn: Optional[Callable[[], bool]] = None,
) -> bool:
    """校验两个文件是否存在、大小一致且全文件内容哈希完全一致。"""
    try:
        long_a = to_long_path(path_a)
        long_b = to_long_path(path_b)
        if not (os.path.isfile(long_a) and os.path.isfile(long_b)):
            return False
        if os.path.getsize(long_a) != os.path.getsize(long_b):
            return False
        ha, algo_a = full_file_hash(long_a, is_interrupted_fn=is_interrupted_fn)
        hb, algo_b = full_file_hash(long_b, is_interrupted_fn=is_interrupted_fn)
        return algo_a == algo_b and ha == hb
    except OSError:
        return False


def _candidate_path(dest_dir: str, filename: str, counter: int) -> str:
    if counter == 0:
        return os.path.join(dest_dir, filename)
    stem, ext = os.path.splitext(filename)
    return os.path.join(dest_dir, f"{stem}_po{counter}{ext}")


def _make_temp_path(dest_dir: str, prefix: str = ".po_tmp") -> str:
    token = f"{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}"
    return os.path.join(dest_dir, f"{prefix}_{token}")


def _rename_no_overwrite(src_path: str, dest_dir: str, filename: str) -> str:
    """使用不覆盖语义将 src_path 重命名到 dest_dir/filename，遇冲突自动递增 _poN。

    在 Windows 上 os.rename 目标已存在会直接抛出 FileExistsError；
    在 POSIX 上为保证同样不覆盖，先使用 os.link + os.unlink（目标存在直接抛 FileExistsError）。
    """
    counter = 0
    while True:
        candidate = _candidate_path(dest_dir, filename, counter)
        long_src = to_long_path(src_path)
        long_dst = to_long_path(candidate)
        if os.name == "nt":
            try:
                os.rename(long_src, long_dst)
                return candidate
            except FileExistsError:
                counter += 1
        else:
            try:
                os.link(long_src, long_dst)
                os.unlink(long_src)
                return candidate
            except FileExistsError:
                counter += 1


def safe_copy_no_overwrite(
    src: str,
    dest_dir: str,
    filename: str,
    is_interrupted_fn: Optional[Callable[[], bool]] = None,
) -> Tuple[str, Optional[str]]:
    """安全复制文件到 dest_dir/filename，绝不覆盖已有文件、绝不残留半成品。

    返回 (final_dest_path, warning_or_none)。
    """
    os.makedirs(to_long_path(dest_dir), exist_ok=True)
    initial_dest = os.path.join(dest_dir, filename)
    if os.path.exists(to_long_path(initial_dest)) and is_same_physical_file(src, initial_dest):
        return initial_dest, None

    tmp_path = _make_temp_path(dest_dir)
    long_src = to_long_path(src)
    long_tmp = to_long_path(tmp_path)
    warning: Optional[str] = None
    try:
        with open(long_src, "rb") as fsrc, open(long_tmp, "wb") as fdst:
            while True:
                if is_interrupted_fn and is_interrupted_fn():
                    raise InterruptedError("复制文件时被用户中断")
                buf = fsrc.read(COPY_CHUNK_BYTES)
                if not buf:
                    break
                fdst.write(buf)
            fdst.flush()

        try:
            shutil.copystat(long_src, long_tmp)
        except OSError as e:
            warning = f"保留文件时间戳失败: {e}"

        final_dest = _rename_no_overwrite(tmp_path, dest_dir, filename)
        return final_dest, warning
    except BaseException:
        if os.path.exists(long_tmp):
            try:
                os.remove(long_tmp)
            except OSError:
                pass
        raise


def safe_move_no_overwrite(
    src: str,
    dest_dir: str,
    filename: str,
    is_interrupted_fn: Optional[Callable[[], bool]] = None,
) -> Tuple[str, Optional[str]]:
    """安全移动文件到 dest_dir/filename，绝不覆盖已有文件。

    - 同盘：直接使用不覆盖 os.rename，遇冲突自动递增 _poN。
    - 跨盘：先非覆盖复制，再做全文件哈希二次校验，确认完全一致后才删除源文件。
    """
    os.makedirs(to_long_path(dest_dir), exist_ok=True)
    initial_dest = os.path.join(dest_dir, filename)
    if os.path.exists(to_long_path(initial_dest)) and is_same_physical_file(src, initial_dest):
        return initial_dest, None

    if same_drive(src, dest_dir):
        final_dest = _rename_no_overwrite(src, dest_dir, filename)
        return final_dest, None

    final_dest, warning = safe_copy_no_overwrite(
        src, dest_dir, filename, is_interrupted_fn=is_interrupted_fn,
    )
    if not files_identical_full(src, final_dest, is_interrupted_fn=is_interrupted_fn):
        try:
            os.remove(to_long_path(final_dest))
        except OSError:
            pass
        raise IOError(f"跨盘移动后全文件校验不一致，已保留源文件: {src}")

    os.remove(to_long_path(src))
    return final_dest, warning


def atomic_replace_file(tmp_path: str, target_path: str) -> None:
    """仅用于原地更新同一文件（如补写元数据）：校验临时文件非空后原子替换。"""
    long_tmp = to_long_path(tmp_path)
    long_target = to_long_path(target_path)
    if not os.path.isfile(long_tmp) or os.path.getsize(long_tmp) == 0:
        raise IOError(f"临时文件无效或为空，拒绝替换目标文件: {target_path}")
    os.replace(long_tmp, long_target)
