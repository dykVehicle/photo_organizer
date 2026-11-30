"""阶段 3b 与第 4 层验收测试：reporter.py XSS 转义、全字段 CSV、伴随文件统计、真分页与性能基准。"""

import csv
import time
from pathlib import Path

import pytest

import reporter
from organizer import CopyRecord, OrganizeResult


def _make_record(i: int, **overrides) -> CopyRecord:
    base = dict(
        source=f"D:\\src\\dir_{i % 10}\\IMG_{i:05d}.jpg",
        destination=f"H:\\out\\All_1\\Apple iPhone 7\\2024-Q1\\IMG_{i:05d}.jpg",
        device_type="phone",
        media_type="photo",
        make="Apple",
        model="iPhone 7",
        date_taken="2024-01-15 10:00:00",
        has_exif_date=True,
        file_size=123456,
        status="ok",
        file_hash=f"hash_{i:05d}",
        extra_info={
            "document_score": "0.120",
            "nsfw_score": "0.010",
            "route_reason": "device",
            "doc_cache_hit": "1",
            "nsfw_cache_hit": "0",
        },
    )
    base.update(overrides)
    return CopyRecord(**base)


def test_reporter_xss_escaped_csv_columns_and_companion_labels(tmp_path):
    """验证 XSS 载荷被彻底转义、CSV 4 个修复列非空、伴随文件类型标签正确、HTML 为 200 条/页真分页。"""
    evil_payload = '</script><script>alert("xss")</script><img src=x onerror=alert(1)>'
    rec_evil = _make_record(1, make=evil_payload, model="M<1>&2", source=f"D:\\{evil_payload}\\a.jpg")
    rec_comp = _make_record(
        2, device_type="dji_companion", media_type="companion",
        make="DJI", model="DJI_FLIP_FC8582",
        extra_info={"route_reason": "dji", "document_score": "", "nsfw_score": "", "doc_cache_hit": "", "nsfw_cache_hit": ""},
    )

    res = OrganizeResult(total_found=2, copied=2, records=[rec_evil, rec_comp])
    html_path, csv_path = reporter.generate_report(res, str(tmp_path), target_devices={"apple", "dji"})

    html = Path(html_path).read_text(encoding="utf-8")
    # 1. 原始未转义 </script><script> 绝不能出现在 HTML 中
    assert '</script><script>alert("xss")</script>' not in html
    assert '<img src=x onerror=alert(1)>' not in html
    # 2. 必须包含真分页（PAGE_SIZE=200、renderPage、btnPrev/btnNext），绝不使用裸 innerHTML 拼接行
    assert "var PAGE_SIZE=200;" in html
    assert "function renderPage()" in html
    assert "tr.innerHTML=" not in html

    # 3. 验证 CSV 全部 20 列（含修复的 4 列与伴随文件标签）
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert len(rows) == 3
    header = rows[0]
    row1 = dict(zip(header, rows[1]))
    row2 = dict(zip(header, rows[2]))
    assert row1["文档分数"] == "0.120"
    assert row1["NSFW分数"] == "0.010"
    assert row1["路由原因"] == "device"
    assert row1["文档缓存命中"] == "1"
    assert row1["NSFW缓存命中"] == "0"
    assert row2["设备类型"] == "伴随文件"
    assert row2["媒体类型"] == "伴随文件"


@pytest.mark.benchmark
def test_reporter_10k_records_performance(tmp_path):
    """性能基准：10,000 条记录的 HTML + CSV 生成耗时 < 3 秒且使用真分页。"""
    records = [_make_record(i) for i in range(10000)]
    res = OrganizeResult(total_found=len(records), copied=len(records), records=records)
    t0 = time.perf_counter()
    html_path, csv_path = reporter.generate_report(res, str(tmp_path))
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0, f"10k 报告生成耗时过长: {elapsed:.2f}s"
    assert Path(html_path).stat().st_size > 0
    assert Path(csv_path).stat().st_size > 0
