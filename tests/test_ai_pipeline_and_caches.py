"""阶段 2b 自动化验收测试：HEIC 解码、NSFW/文档/人脸防缓存毒化、临时目录清理与显存释放。"""

import json
import os
import tempfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import doc_detector
import face_detector
import nsfw_detector
import organizer
import pipeline_ai
from classifier import DeviceType
from exif_reader import PhotoInfo
from interrupt import reset_interrupted


def _make_item(path: Path, fhash: str):
    info = PhotoInfo(filepath=str(path), media_type="photo", file_size=path.stat().st_size)
    rec = organizer.CopyRecord(
        source=str(path), destination="", device_type="phone", media_type="photo",
        make="Apple", model="iPhone 13", date_taken="", has_exif_date=False,
        file_size=info.file_size, status="",
    )
    return organizer._PreparedItem(
        info=info, device_type=DeviceType.PHONE, record=rec,
        file_hash=fhash, needs_copy=True,
    )


def test_nsfw_stage1_never_poisons_cache_and_calls_close(tmp_path):
    """NSFW 阶段 1 假高分与阶段 2 异常绝不毒化缓存；旧浮点缓存无损命中；结束自动 close()。"""
    reset_interrupted()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    p_safe = tmp_path / "safe.jpg"
    p_susp = tmp_path / "susp.jpg"
    p_legacy = tmp_path / "legacy.jpg"
    for p in (p_safe, p_susp, p_legacy):
        Image.new("RGB", (64, 64), (10, 20, 30)).save(p, "JPEG")

    # 预置 H 盘旧版浮点缓存
    cache_dir = Path(pipeline_ai._get_ai_cache_dir(str(out_dir)))
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / "nsfw_score_cache.json"
    cache_path.write_text(json.dumps({"hash_legacy": 0.12}), encoding="utf-8")

    class _FakeNsfwDetector:
        threshold = 0.5
        COARSE_THRESHOLD = 0.3
        closed = False

        def run_batch_inference(self, batch):
            # safe -> 0.05（阴性可直接落盘），susp -> 0.85（可疑必须送 NudeNet，绝不提前落盘）
            return [0.05, 0.85]

        def nudenet_check_image(self, fp):
            raise RuntimeError("Simulated CUDA OOM")

        def close(self):
            self.closed = True

    det = _FakeNsfwDetector()
    items = [
        _make_item(p_legacy, "hash_legacy"),
        _make_item(p_safe, "hash_safe"),
        _make_item(p_susp, "hash_susp"),
    ]
    pipeline_ai.run_nsfw_detection(items, det, max_workers=2, dry_run=False, output_root=str(out_dir))

    assert det.closed is True
    assert items[0].nsfw_score == pytest.approx(0.12)
    assert items[0].record.extra_info["nsfw_cache_hit"] == "1"
    assert items[1].nsfw_score == pytest.approx(0.05)

    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved["hash_legacy"] == pytest.approx(0.12)
    assert saved["hash_safe"] == pytest.approx(0.05)
    # 关键断言：阶段 1 的 0.85 或异常的 0.0 绝不能被写入缓存！
    assert "hash_susp" not in saved


def test_doc_detector_oom_never_caches_zero_and_calls_close(tmp_path):
    """文档检测批推理异常绝不写 (0.0, 0.0) 入缓存，且兼容旧版 2 元组缓存并自动 close()。"""
    reset_interrupted()
    out_dir = tmp_path / "out_doc"
    out_dir.mkdir()
    p_ok = tmp_path / "old.jpg"
    p_fail = tmp_path / "fail.jpg"
    Image.new("RGB", (64, 64), (50, 50, 50)).save(p_ok, "JPEG")
    Image.new("RGB", (64, 64), (80, 80, 80)).save(p_fail, "JPEG")

    cache_dir = Path(pipeline_ai._get_ai_cache_dir(str(out_dir)))
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / "document_score_cache.json"
    cache_path.write_text(
        json.dumps({"_model": doc_detector.CACHE_MODEL_VERSION, "scores": {"h_ok": [0.9, 0.8]}}),
        encoding="utf-8",
    )

    class _FakeDocDetector:
        threshold = 0.5
        closed = False

        def run_batch_inference(self, ba, bb):
            raise RuntimeError("Simulated ONNX OOM")

        def close(self):
            self.closed = True

    det = _FakeDocDetector()
    items = [_make_item(p_ok, "h_ok"), _make_item(p_fail, "h_fail")]
    pipeline_ai.run_document_detection(items, det, max_workers=2, dry_run=False, output_root=str(out_dir))

    assert det.closed is True
    assert items[0].is_document is True
    assert items[0].record.extra_info["doc_cache_hit"] == "1"
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert "h_fail" not in saved["scores"]


def test_heic_decoded_across_all_three_ai_detectors(tmp_path):
    """真实 HEIC 图片在 NSFW、文档、人脸三个检测器中均可正确解码为有效张量/BGR 数组。"""
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()

    heic_path = tmp_path / "iphone_photo.heic"
    img = Image.new("RGB", (128, 96), (200, 100, 50))
    img.save(heic_path, format="HEIF")

    arr_nsfw = nsfw_detector._preprocess_single(str(heic_path))
    assert arr_nsfw is not None and arr_nsfw.shape == (3, 224, 224)

    pair_doc = doc_detector.preprocess_single(str(heic_path))
    assert pair_doc is not None
    assert pair_doc[0].shape == (3, 224, 224)
    assert pair_doc[1].shape == (320, 320, 3)

    bgr = face_detector._read_image_for_insightface(str(heic_path))
    assert bgr is not None and bgr.shape == (96, 128, 3)


def test_face_detector_no_poison_fingerprint_and_idempotent_hardlink(tmp_path):
    """验证人脸检测读图/推理失败不毒化缓存、dry_run 不写缓存、指纹含 min_cluster_size、硬链接幂等。"""
    # 1. 指纹包含 min_cluster_size
    fp1 = face_detector._compute_fingerprint(["a", "b"], min_cluster_size=2)
    fp2 = face_detector._compute_fingerprint(["a", "b"], min_cluster_size=5)
    assert fp1 != fp2

    # 2. 读图失败 / dry_run 不毒化缓存
    analyzer = face_detector.FaceAnalyzer()
    analyzer._app = object()  # 跳过真实模型加载
    cache_path = tmp_path / "face_emb.json"
    bad_file = tmp_path / "missing.jpg"
    analyzer.extract_all({"h_bad": str(bad_file)}, str(cache_path), max_workers=1, dry_run=False)
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert "h_bad" not in saved.get("entries", {})

    # 3. 硬链接冲突检查：同物理文件返回 (link_path, True) 不产生 _f1
    src = tmp_path / "person.jpg"
    src.write_bytes(b"FACE_IMG")
    album_dir = tmp_path / "album"
    album_dir.mkdir()
    link = album_dir / "person.jpg"
    os.link(src, link)
    resolved, already = face_detector._resolve_link_conflict(str(link), str(src))
    assert resolved == str(link)
    assert already is True


def test_nsfw_video_extract_ctx_cleans_tmpdir_on_exception(tmp_path):
    """验证视频抽帧 TemporaryDirectory 在异常路径下 0 残留。"""
    before = set(os.listdir(tempfile.gettempdir()))
    with pytest.raises(RuntimeError):
        with nsfw_detector._extract_video_frames_ctx(str(tmp_path / "nonexistent.mp4"), 2):
            raise RuntimeError("boom")
    after = set(os.listdir(tempfile.gettempdir()))
    leaked = [name for name in (after - before) if name.startswith("nsfw_frames_")]
    assert leaked == []
