"""验证新 EXIF 优先级逻辑：读取 fix_timestamps_moves.csv 中的文件，对比新旧结果。"""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from datetime import datetime
from fix_timestamps import (
    _get_true_shooting_time_fresh, _infer_device_type, _QUARTER_FULL_RE,
)
from time_utils import build_quarter_str as _build_quarter_str

CSV_PATH = os.path.join(os.path.dirname(__file__), "fix_timestamps_moves.csv")
OUT_PATH = os.path.join(os.path.dirname(__file__), "verify_new_logic_report.csv")


def main():
    with open(CSV_PATH, "r", encoding="gbk") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    results = []
    for row in rows:
        fp = row["原路径"]
        old_true_dt_str = row["真实拍摄时间"]
        old_target_q = row["目标季度"]

        if not os.path.isfile(fp):
            results.append({
                "filename": row["文件名"],
                "filepath": fp,
                "status": "文件不存在",
                "old_true_dt": old_true_dt_str,
                "new_true_dt": "",
                "exif_original": "", "exif_digitized": "",
                "exif_datetime": "", "video_creation": "",
                "mtime": "", "ctime": "", "filename_date": "",
                "time_source": "",
                "old_target_q": old_target_q,
                "new_target_q": "",
                "result_changed": "",
            })
            continue

        dev_type = _infer_device_type(fp)
        true_dt, cands = _get_true_shooting_time_fresh(fp, dev_type)

        eo = cands.get("exif_original")
        ed = cands.get("exif_digitized")
        edt = cands.get("exif_datetime")
        vc = cands.get("video_creation")

        if eo and true_dt == eo:
            source = "DateTimeOriginal (直接信任)"
        elif ed and true_dt == ed:
            source = "DateTimeDigitized (直接信任)"
        elif vc and true_dt == vc:
            source = "video_creation (直接信任)"
        else:
            parts = []
            if cands.get("filename") and true_dt == cands["filename"]:
                parts.append("文件名日期")
            if cands.get("mtime") and true_dt == cands["mtime"]:
                parts.append("mtime")
            if cands.get("ctime") and true_dt == cands["ctime"]:
                parts.append("ctime")
            if edt and true_dt == edt:
                parts.append("Image DateTime")
            source = "回退min(" + ",".join(parts) + ")" if parts else "回退min(unknown)"

        new_q = _build_quarter_str(true_dt) if true_dt else ""
        new_dt_str = str(true_dt) if true_dt else ""

        changed = "是" if new_q != old_target_q else "否"

        results.append({
            "filename": row["文件名"],
            "filepath": fp,
            "status": "OK",
            "old_true_dt": old_true_dt_str,
            "new_true_dt": new_dt_str,
            "exif_original": str(eo or ""),
            "exif_digitized": str(ed or ""),
            "exif_datetime": str(edt or ""),
            "video_creation": str(vc or ""),
            "mtime": str(cands.get("mtime") or ""),
            "ctime": str(cands.get("ctime") or ""),
            "filename_date": str(cands.get("filename") or ""),
            "time_source": source,
            "old_target_q": old_target_q,
            "new_target_q": new_q,
            "result_changed": changed,
        })

    with open(OUT_PATH, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "filename", "filepath", "status",
            "old_true_dt", "new_true_dt", "time_source",
            "exif_original", "exif_digitized", "exif_datetime", "video_creation",
            "mtime", "ctime", "filename_date",
            "old_target_q", "new_target_q", "result_changed",
        ])
        writer.writeheader()
        writer.writerows(results)

    print(f"\n{'='*70}")
    print(f"验证完成: {len(results)} 个文件")
    missing = sum(1 for r in results if r["status"] == "文件不存在")
    changed = sum(1 for r in results if r["result_changed"] == "是")
    unchanged = sum(1 for r in results if r["result_changed"] == "否")
    print(f"  文件不存在: {missing}")
    print(f"  结果不变:   {unchanged}")
    print(f"  结果变化:   {changed}")
    print(f"\n报告已导出: {OUT_PATH}")

    print(f"\n{'='*70}")
    print("详细对比:")
    print(f"{'文件名':<50} {'时间来源':<30} {'旧季度':<20} {'新季度':<20} {'变化'}")
    print("-" * 140)
    for r in results:
        flag = "***" if r["result_changed"] == "是" else ""
        print(f"{r['filename']:<50} {r['time_source']:<30} {r['old_target_q']:<20} {r['new_target_q']:<20} {flag}")


if __name__ == "__main__":
    main()
