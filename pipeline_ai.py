"""AI 检测统一流水线与共享读图/HEIC/显存管理模块。

职责：
  1. 统一注册 pillow-heif（主进程与 ProcessPoolExecutor 子进程通用），彻底消除 HEIC 漏检；
  2. 提供安全的 Pillow RGB / OpenCV BGR 读图函数（自动关闭文件句柄、支持中文路径与 HEIC 转 BGR）；
  3. 统一共享 NVIDIA CUDA DLL 路径初始化；
  4. 编排 NSFW 两阶段检测与文档双模型检测，杜绝阶段 1 假高分毒化与异常写 0.0，
     兼容 H 盘历史缓存并在阶段结束自动 close() 释放 ONNX Session 与显存。
"""

import gc
import logging
import os
import site
import sys
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from tqdm import tqdm

import config
from cache_store import atomic_write_json, load_json_safe
from hashing import to_long_path
from interrupt import is_interrupted

logger = logging.getLogger(__name__)

_heif_registered = False
_heif_lock = threading.Lock()
_nvidia_dll_added = False
_nvidia_dll_lock = threading.Lock()


def register_heif_once() -> bool:
    """线程安全地注册 pillow-heif 解码器（在主进程与子进程中均可幂等调用）。"""
    global _heif_registered
    if _heif_registered:
        return True
    with _heif_lock:
        if _heif_registered:
            return True
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
            _heif_registered = True
            return True
        except Exception:
            return False


def add_nvidia_dll_paths() -> None:
    """Windows 下将 pip 安装的 nvidia/*/bin 目录加入 DLL 搜索路径。"""
    global _nvidia_dll_added
    if _nvidia_dll_added or sys.platform != "win32":
        return
    with _nvidia_dll_lock:
        if _nvidia_dll_added:
            return
        try:
            for sp in site.getsitepackages():
                nv_root = os.path.join(sp, "nvidia")
                if not os.path.isdir(nv_root):
                    continue
                for pkg in os.listdir(nv_root):
                    dll_dir = os.path.join(nv_root, pkg, "bin")
                    if os.path.isdir(dll_dir):
                        try:
                            os.add_dll_directory(dll_dir)
                        except OSError:
                            pass
                        if dll_dir not in os.environ.get("PATH", ""):
                            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
        except Exception:
            pass
        _nvidia_dll_added = True


def open_pil_rgb(filepath: str, draft_size: Optional[Tuple[int, int]] = None) -> Optional[Image.Image]:
    """安全打开图片并转为 RGB，确保原文件句柄立即关闭（自动支持 HEIC/HEIF）。"""
    register_heif_once()
    ext = os.path.splitext(filepath)[1].lower()
    try:
        with Image.open(to_long_path(filepath)) as img:
            if draft_size and ext in (".jpg", ".jpeg") and hasattr(img, "draft"):
                img.draft("RGB", draft_size)
            img.load()
            return img.convert("RGB")
    except Exception as e:
        logger.debug("Pillow 打开图片失败 %s: %s", filepath, e)
        return None


def read_bgr_image(filepath: str) -> Optional[np.ndarray]:
    """读取图片为 OpenCV BGR uint8 ndarray，支持中文路径与 HEIC/HEIF 自动转换。"""
    ext = os.path.splitext(filepath)[1].lower()
    if ext in (".heic", ".heif"):
        pil_img = open_pil_rgb(filepath)
        if pil_img is None:
            return None
        try:
            rgb = np.array(pil_img, dtype=np.uint8)
            return rgb[:, :, ::-1].copy()  # RGB -> BGR
        finally:
            pil_img.close()

    try:
        import cv2
        with open(to_long_path(filepath), "rb") as f:
            data = np.frombuffer(f.read(), np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is not None:
            return img
    except Exception:
        pass

    # OpenCV 解码失败时兜底走 Pillow
    pil_img = open_pil_rgb(filepath)
    if pil_img is None:
        return None
    try:
        rgb = np.array(pil_img, dtype=np.uint8)
        return rgb[:, :, ::-1].copy()
    finally:
        pil_img.close()


def _parse_nsfw_cached_score(val) -> Optional[float]:
    """兼容 H 盘旧版浮点分与新版带 stage 字段的条目。
    - 旧版 float/int 视作历史已完成分，直接复用；
    - 新版 dict 仅当 stage == "final" 时复用，杜绝阶段 1 粗筛分被当作最终分。
    """
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict) and val.get("stage") == "final" and isinstance(val.get("score"), (int, float)):
        return float(val["score"])
    return None


def _get_ai_cache_dir(output_root: str = "") -> str:
    ref = output_root or config.REPORT_DIR or config.DEST_CAMERA
    if not ref:
        return ""
    drv = os.path.splitdrive(os.path.abspath(ref))[0]
    if drv:
        return os.path.join(drv + os.sep, ".photo_organizer")
    return os.path.join(ref, ".photo_organizer")


def run_nsfw_detection(
    items: list,
    detector,
    max_workers: int = 8,
    dry_run: bool = False,
    output_root: str = "",
) -> None:
    """阶段 1.5：两阶段 NSFW 检测（严格防止阶段 1 粗筛假高分毒化与异常写 0.0）。"""
    from nsfw_detector import _preprocess_single, _RAW_EXTENSIONS

    cache_dir = _get_ai_cache_dir(output_root)
    cache_path = os.path.join(cache_dir, "nsfw_score_cache.json") if cache_dir else ""
    raw_cache = load_json_safe(cache_path, default={}) if cache_path else {}
    score_cache: Dict[str, object] = raw_cache if isinstance(raw_cache, dict) else {}

    candidates = [item for item in items if item and item.needs_copy]
    if not candidates:
        return

    images_to_run = []
    videos_to_run = []
    cache_hits = 0
    nsfw_found = 0

    for item in candidates:
        fhash = item.file_hash
        cached_score = _parse_nsfw_cached_score(score_cache.get(fhash)) if fhash else None
        if cached_score is not None:
            item.nsfw_score = cached_score
            item.is_nsfw = cached_score >= detector.threshold
            item.record.extra_info["nsfw_score"] = f"{cached_score:.3f}"
            item.record.extra_info["nsfw_cache_hit"] = "1"
            if item.is_nsfw:
                nsfw_found += 1
            cache_hits += 1
            continue

        item.record.extra_info["nsfw_cache_hit"] = "0"
        if item.info.media_type == "video":
            videos_to_run.append(item)
        else:
            ext = os.path.splitext(item.info.filepath)[1].lower()
            if ext not in _RAW_EXTENSIONS:
                images_to_run.append(item)

    logger.info(
        "NSFW 检测: 候选 %d, 缓存命中 %d, 待检图片 %d, 待检视频 %d",
        len(candidates), cache_hits, len(images_to_run), len(videos_to_run),
    )

    coarse_threshold = getattr(detector, "COARSE_THRESHOLD", 0.3)
    cache_dirty = False
    suspect_images = []

    try:
        # 阶段 1：Falconsai 粗筛
        if images_to_run and not is_interrupted():
            batch_size = 32
            with tqdm(total=len(images_to_run), desc="NSFW粗筛", unit="张") as pbar:
                for start in range(0, len(images_to_run), batch_size):
                    if is_interrupted():
                        break
                    chunk = images_to_run[start:start + batch_size]
                    valid_items = []
                    tensors = []
                    for it in chunk:
                        arr = _preprocess_single(it.info.filepath)
                        if arr is not None:
                            valid_items.append(it)
                            tensors.append(arr)
                        # 读图失败绝不写 0.0 入缓存
                    if tensors:
                        try:
                            batch_arr = np.stack(tensors, axis=0)
                            scores = detector.run_batch_inference(batch_arr)
                        except Exception as e:
                            logger.warning("NSFW 粗筛批推理失败，跳过本批缓存写入: %s", e)
                            pbar.update(len(chunk))
                            continue
                        for it, sc in zip(valid_items, scores):
                            if sc < coarse_threshold:
                                # 已排除阴性：可安全落盘最终分
                                it.nsfw_score = float(sc)
                                it.is_nsfw = False
                                it.record.extra_info["nsfw_score"] = f"{sc:.3f}"
                                if it.file_hash:
                                    score_cache[it.file_hash] = round(float(sc), 4)
                                    cache_dirty = True
                            else:
                                # 可疑高分：绝不提前写入缓存，送入阶段 2 NudeNet 精检
                                suspect_images.append(it)
                    pbar.update(len(chunk))

        # 阶段 2：NudeNet 精检
        if suspect_images and not is_interrupted():
            with tqdm(total=len(suspect_images), desc="NSFW精检", unit="张") as pbar:
                for it in suspect_images:
                    if is_interrupted():
                        break
                    try:
                        sc = detector.nudenet_check_image(it.info.filepath)
                    except Exception as e:
                        logger.warning("NudeNet 精检异常（不写入缓存）%s: %s", it.info.filepath, e)
                        pbar.update(1)
                        continue
                    if sc is None:
                        pbar.update(1)
                        continue
                    it.nsfw_score = float(sc)
                    it.is_nsfw = sc >= detector.threshold
                    it.record.extra_info["nsfw_score"] = f"{sc:.3f}"
                    if it.is_nsfw:
                        nsfw_found += 1
                    if it.file_hash:
                        score_cache[it.file_hash] = round(float(sc), 4)
                        cache_dirty = True
                    pbar.update(1)

        # 视频检测
        if videos_to_run and not is_interrupted():
            with tqdm(total=len(videos_to_run), desc="NSFW视频", unit="个") as pbar:
                for it in videos_to_run:
                    if is_interrupted():
                        break
                    try:
                        sc = detector.predict_video(it.info.filepath)
                    except Exception as e:
                        logger.warning("NSFW 视频检测异常（不写入缓存）%s: %s", it.info.filepath, e)
                        pbar.update(1)
                        continue
                    if sc is None:
                        pbar.update(1)
                        continue
                    it.nsfw_score = float(sc)
                    it.is_nsfw = sc >= detector.threshold
                    it.record.extra_info["nsfw_score"] = f"{sc:.3f}"
                    if it.is_nsfw:
                        nsfw_found += 1
                    if it.file_hash:
                        score_cache[it.file_hash] = round(float(sc), 4)
                        cache_dirty = True
                    pbar.update(1)
    finally:
        if cache_dirty and cache_path and not dry_run:
            try:
                atomic_write_json(cache_path, score_cache)
            except OSError as e:
                logger.warning("保存 NSFW 缓存失败: %s", e)
        if hasattr(detector, "close"):
            detector.close()
        gc.collect()

    logger.info("NSFW 检测完成: 检出 %d 个 NSFW 文件", nsfw_found)


def run_document_detection(
    items: list,
    detector,
    max_workers: int = 8,
    dry_run: bool = False,
    output_root: str = "",
) -> None:
    """阶段 1.6：文档图片双模型检测（兼容旧 2 元组缓存，异常绝不写 (0.0, 0.0)，阶段结束释放显存）。"""
    from doc_detector import CACHE_MODEL_VERSION, _RAW_EXTENSIONS, fuse_score, preprocess_single

    cache_dir = _get_ai_cache_dir(output_root)
    cache_path = os.path.join(cache_dir, "document_score_cache.json") if cache_dir else ""
    raw_cache = load_json_safe(cache_path, default={}) if cache_path else {}

    score_cache: Dict[str, list] = {}
    if isinstance(raw_cache, dict):
        if raw_cache.get("_model") == CACHE_MODEL_VERSION and isinstance(raw_cache.get("scores"), dict):
            score_cache = dict(raw_cache["scores"])
        elif "_model" not in raw_cache:
            # 兼容旧版平铺 dict
            score_cache = {k: v for k, v in raw_cache.items() if isinstance(v, (list, tuple)) and len(v) == 2}

    candidates = [
        item for item in items
        if item and item.needs_copy and not getattr(item, "is_nsfw", False) and not item.is_screenshot
        and item.info.media_type == "photo"
        and os.path.splitext(item.info.filepath)[1].lower() not in _RAW_EXTENSIONS
    ]
    if not candidates:
        return

    to_run = []
    cache_hits = 0
    doc_found = 0

    for item in candidates:
        fhash = item.file_hash
        cached = score_cache.get(fhash) if fhash else None
        if isinstance(cached, (list, tuple)) and len(cached) == 2:
            sa, sb = float(cached[0]), float(cached[1])
            fused = fuse_score(sa, sb)
            item.document_score = fused
            item.is_document = fused >= detector.threshold
            item.record.extra_info["document_score"] = f"{fused:.3f}"
            item.record.extra_info["doc_cache_hit"] = "1"
            if item.is_document:
                doc_found += 1
            cache_hits += 1
        else:
            item.record.extra_info["doc_cache_hit"] = "0"
            to_run.append(item)

    logger.info("文档检测 [%s]: 候选 %d, 缓存命中 %d, 待检 %d", CACHE_MODEL_VERSION, len(candidates), cache_hits, len(to_run))

    cache_dirty = False
    try:
        if to_run and not is_interrupted():
            batch_size = 32
            with tqdm(total=len(to_run), desc="文档检测", unit="张") as pbar:
                for start in range(0, len(to_run), batch_size):
                    if is_interrupted():
                        break
                    chunk = to_run[start:start + batch_size]
                    valid_items = []
                    tensors_a = []
                    tensors_b = []
                    for it in chunk:
                        prep = preprocess_single(it.info.filepath)
                        if prep is not None:
                            valid_items.append(it)
                            tensors_a.append(prep[0])
                            tensors_b.append(prep[1])
                    if valid_items:
                        try:
                            batch_a = np.stack(tensors_a, axis=0)
                            batch_b = np.stack(tensors_b, axis=0)
                            pairs = detector.run_batch_inference(batch_a, batch_b)
                        except Exception as e:
                            logger.warning("文档检测批推理失败（不写入缓存）: %s", e)
                            pbar.update(len(chunk))
                            continue
                        for it, (sa, sb) in zip(valid_items, pairs):
                            fused = fuse_score(float(sa), float(sb))
                            it.document_score = fused
                            it.is_document = fused >= detector.threshold
                            it.record.extra_info["document_score"] = f"{fused:.3f}"
                            if it.is_document:
                                doc_found += 1
                            if it.file_hash:
                                score_cache[it.file_hash] = [round(float(sa), 4), round(float(sb), 4)]
                                cache_dirty = True
                    pbar.update(len(chunk))
    finally:
        if cache_dirty and cache_path and not dry_run:
            try:
                atomic_write_json(cache_path, {"_model": CACHE_MODEL_VERSION, "scores": score_cache})
            except OSError as e:
                logger.warning("保存文档缓存失败: %s", e)
        if hasattr(detector, "close"):
            detector.close()
        gc.collect()

    logger.info("文档检测完成 [%s]: 检出 %d 个文档图片", CACHE_MODEL_VERSION, doc_found)
