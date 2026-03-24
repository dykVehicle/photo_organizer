"""针对 fix_timestamps_moves.csv 中的文件，用当前最新逻辑跑一遍时间匹配，生成新报告。"""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from datetime import datetime
from fix_timestamps import (
    _get_true_shooting_time_fresh, _infer_device_type, _QUARTER_FULL_RE,
)
from time_utils import build_quarter_str as _build_quarter_str

CSV_IN = os.path.join(os.path.dirname(__file__), "fix_timestamps_moves.csv")
CSV_OUT = os.path.join(os.path.dirname(__file__), "fix_timestamps_moves_v2.csv")


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


def _detect_source(true_dt, cands):
    """判断 true_dt 来自哪个候选"""
    if not true_dt:
        return "无有效时间"
    eo = cands.get("exif_original")
    ed = cands.get("exif_digitized")
    vc = cands.get("video_creation")
    if eo and true_dt == eo:
        return "DateTimeOriginal (直接信任)"
    if ed and true_dt == ed:
        return "DateTimeDigitized (直接信任)"
    if vc and true_dt == vc:
        return "video_creation (直接信任)"
    parts = []
    for key, label in [("filename", "文件名日期"), ("mtime", "mtime"),
                        ("ctime", "ctime"), ("exif_datetime", "Image DateTime")]:
        v = cands.get(key)
        if v and true_dt == v:
            parts.append(label)
    return "回退min(" + ",".join(parts) + ")" if parts else "回退min(其他)"


def main():
    with open(CSV_IN, "r", encoding="gbk") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    print(f"读取 {len(rows)} 条记录")

    results = []
    for i, row in enumerate(rows):
        fp = row.get("\ufeff文件名") and row["原路径"] or row.get("原路径", "")
        if not fp:
            for k in row:
                if "原路径" in k or "路径" in k:
                    fp = row[k]
                    break
        fname = os.path.basename(fp)

        if not os.path.isfile(fp):
            results.append({
                "序号": i + 1, "文件名": fname, "状态": "文件不存在",
                "原路径": fp, "原季度": row.get("原季度", ""),
                "时间来源": "", "真实拍摄时间": "",
                "EXIF拍摄时间(Original)": "", "EXIF数字化时间(Digitized)": "",
                "EXIF保存时间(DateTime)": "", "视频创建时间(creation)": "",
                "修改时间(mtime)": "", "创建时间(ctime)": "", "文件名日期": "",
                "新季度": "", "需移动": "",
            })
            continue

        dev_type = _infer_device_type(fp)
        true_dt, cands = _get_true_shooting_time_fresh(fp, dev_type)
        source = _detect_source(true_dt, cands)

        cur_qm = _QUARTER_FULL_RE.search(fp)
        cur_q = cur_qm.group() if cur_qm else ""
        new_q = _build_quarter_str(true_dt) if true_dt else ""
        need_move = "是" if cur_q and new_q and cur_q != new_q else "否"

        results.append({
            "序号": i + 1,
            "文件名": fname,
            "状态": "OK",
            "原路径": fp,
            "原季度": cur_q,
            "时间来源": source,
            "真实拍摄时间": _fmt(true_dt),
            "EXIF拍摄时间(Original)": _fmt(cands.get("exif_original")),
            "EXIF数字化时间(Digitized)": _fmt(cands.get("exif_digitized")),
            "EXIF保存时间(DateTime)": _fmt(cands.get("exif_datetime")),
            "视频创建时间(creation)": _fmt(cands.get("video_creation")),
            "修改时间(mtime)": _fmt(cands.get("mtime")),
            "创建时间(ctime)": _fmt(cands.get("ctime")),
            "文件名日期": _fmt(cands.get("filename")),
            "新季度": new_q,
            "需移动": need_move,
        })

    fieldnames = [
        "序号", "文件名", "状态", "原路径", "原季度", "新季度", "需移动",
        "时间来源", "真实拍摄时间",
        "EXIF拍摄时间(Original)", "EXIF数字化时间(Digitized)",
        "EXIF保存时间(DateTime)", "视频创建时间(creation)",
        "修改时间(mtime)", "创建时间(ctime)", "文件名日期",
    ]
    with open(CSV_OUT, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    print(f"\n{'='*80}")
    print(f"扫描完成: {len(results)} 个文件")
    missing = sum(1 for r in results if r["状态"] == "文件不存在")
    need_move = sum(1 for r in results if r["需移动"] == "是")
    print(f"  文件不存在: {missing}")
    print(f"  需移动:     {need_move}")
    print(f"  无需移动:   {len(results) - missing - need_move}")
    print(f"\n报告: {CSV_OUT}")

    print(f"\n{'='*80}")
    print(f"{'序号':<4} {'文件名':<50} {'时间来源':<35} {'原季度':<20} {'新季度':<20} {'移动'}")
    print("-" * 150)
    for r in results:
        flag = "***" if r["需移动"] == "是" else ""
        print(f"{r['序号']:<4} {r['文件名']:<50} {r['时间来源']:<35} {r['原季度']:<20} {r['新季度']:<20} {flag}")


if __name__ == "__main__":
    main()
