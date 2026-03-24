"""批量修复已整理文件的时间戳 + 年-季度路径修正。

策略：收集所有时间候选（EXIF、mtime、ctime、文件名），取最小合理值。
默认 dry-run 模式只输出报告，--apply 才真正修改。
"""

import argparse
import logging
import os
import re
import shutil
import sys
from datetime import datetime
from typing import Dict, List, Optional, Tuple

if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import MEDIA_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, EXCLUDED_DIRS
from exif_reader import (
    PhotoInfo, read_photo_info,
    _parse_date_from_filename, _parse_iso_datetime, _parse_exif_datetime,
    _load_meta_cache, _save_meta_cache, _meta_cache_path_for_drive,
    _time_match, _dict_to_photo_info, _photo_info_to_dict,
    _META_CACHE_VERSION,
)
from classifier import DeviceType, classify_device

_meta_caches: Dict[str, Dict[str, dict]] = {}
_meta_cache_paths: Dict[str, Optional[str]] = {}
_meta_cache_dirty: Dict[str, bool] = {}


def _ensure_cache_loaded(filepath: str) -> Dict[str, dict]:
    """确保文件所在盘的 meta_cache 已加载"""
    drv = os.path.splitdrive(filepath)[0].upper()
    if drv not in _meta_caches:
        cache_path = _meta_cache_path_for_drive(drv, [os.path.dirname(filepath)])
        _meta_cache_paths[drv] = cache_path
        _meta_caches[drv] = _load_meta_cache(cache_path) if cache_path else {}
        _meta_cache_dirty[drv] = False
        if _meta_caches[drv]:
            logger.info(f"加载缓存 {drv}: {len(_meta_caches[drv])} 条")
    return _meta_caches[drv]


def _update_cache_entry(filepath: str, info: PhotoInfo) -> None:
    """更新缓存条目"""
    drv = os.path.splitdrive(filepath)[0].upper()
    cache = _meta_caches.get(drv, {})
    try:
        st = os.stat(filepath)
        cache[filepath] = {
            "mtime": st.st_mtime,
            "ctime": st.st_ctime,
            "size": st.st_size,
            "info": _photo_info_to_dict(info),
        }
        _meta_cache_dirty[drv] = True
    except OSError:
        pass


def save_all_caches() -> None:
    """保存所有修改过的缓存"""
    for drv, dirty in _meta_cache_dirty.items():
        if dirty and _meta_cache_paths.get(drv):
            _save_meta_cache(_meta_cache_paths[drv], _meta_caches[drv])
            _meta_cache_dirty[drv] = False

from time_utils import (
    build_quarter_str as _build_quarter_str,
    get_true_shooting_time_from_candidates,
    set_file_times as _set_file_times,
)

_QUARTER_RE = re.compile(r"(\d{4})-Q\d-M\d+-\d+-\d+")
_QUARTER_FULL_RE = re.compile(r"\d{4}-Q\d-M\d+-\d+-\d+")


def _parse_iso_dt(val) -> Optional[datetime]:
    """从缓存中解析 isoformat 字符串或直接返回 datetime"""
    if not val:
        return None
    if isinstance(val, datetime):
        return val
    try:
        return datetime.fromisoformat(val)
    except (ValueError, TypeError):
        return None


def _read_candidates_from_cache(filepath: str) -> Optional[Dict[str, Optional[datetime]]]:

    """尝试从 meta_cache 中读取 EXIF 日期字段，缓存命中则返回候选 dict，否则 None。"""
    cache = _ensure_cache_loaded(filepath)
    entry = cache.get(filepath)
    if not entry:
        return None
    try:
        st = os.stat(filepath)
        if not (_time_match(entry, st.st_mtime, st.st_ctime) and st.st_size == entry["size"]):
            return None
    except OSError:
        return None

    info_d = entry.get("info", {})
    extra = info_d.get("extra", {})
    if "_exif_original" not in extra and "_video_creation" not in extra:
        return None

    candidates: Dict[str, Optional[datetime]] = {
        "exif_original": _parse_iso_dt(extra.get("_exif_original")),
        "exif_digitized": _parse_iso_dt(extra.get("_exif_digitized")),
        "exif_datetime": _parse_iso_dt(extra.get("_exif_datetime")),
        "video_creation": _parse_iso_dt(extra.get("_video_creation")),
        "mtime": datetime.fromtimestamp(st.st_mtime),
        "ctime": datetime.fromtimestamp(st.st_ctime),
        "filename": _parse_date_from_filename(os.path.basename(filepath)),
    }
    return candidates


def _read_candidates_fresh(filepath: str) -> Dict[str, Optional[datetime]]:
    """重新读取文件获取所有日期候选。"""
    candidates: Dict[str, Optional[datetime]] = {}
    ext = os.path.splitext(filepath)[1].lower()

    if ext in IMAGE_EXTENSIONS:
        try:
            import exifread
            with open(filepath, "rb") as f:
                tags = exifread.process_file(f, details=False, stop_tag="EXIF DateTimeDigitized")
            raw_tags = {str(k): str(v) for k, v in tags.items()}
        except Exception:
            raw_tags = {}

        dto = raw_tags.get("EXIF DateTimeOriginal", "")
        candidates["exif_original"] = _parse_exif_datetime(dto) if dto else None
        dtd = raw_tags.get("EXIF DateTimeDigitized", "")
        candidates["exif_digitized"] = _parse_exif_datetime(dtd) if dtd else None
        idt = raw_tags.get("Image DateTime", "")
        candidates["exif_datetime"] = _parse_exif_datetime(idt) if idt else None
        candidates["video_creation"] = None

        info = read_photo_info(filepath)
        _update_cache_entry(filepath, info)
    elif ext in VIDEO_EXTENSIONS:
        info = read_photo_info(filepath)
        candidates["exif_original"] = None
        candidates["exif_digitized"] = None
        candidates["exif_datetime"] = None
        candidates["video_creation"] = info.date_taken if info.has_exif_date else None
        _update_cache_entry(filepath, info)
    else:
        candidates["exif_original"] = None
        candidates["exif_digitized"] = None
        candidates["exif_datetime"] = None
        candidates["video_creation"] = None

    try:
        st = os.stat(filepath)
        candidates["mtime"] = datetime.fromtimestamp(st.st_mtime)
        candidates["ctime"] = datetime.fromtimestamp(st.st_ctime)
    except OSError:
        candidates["mtime"] = None
        candidates["ctime"] = None

    candidates["filename"] = _parse_date_from_filename(os.path.basename(filepath))
    return candidates


def _get_true_shooting_time_fresh(filepath: str, device_type: DeviceType) -> Tuple[Optional[datetime], Dict]:
    """获取所有日期候选，返回 (真实拍摄时间, 候选详情 dict)。

    优先从缓存读取，缓存未命中时 fresh read。
    决策逻辑统一调用 time_utils.get_true_shooting_time_from_candidates()。
    """
    candidates = _read_candidates_from_cache(filepath)
    if candidates is None:
        candidates = _read_candidates_fresh(filepath)

    true_dt = get_true_shooting_time_from_candidates(candidates, device_type)
    return true_dt, candidates




def _infer_device_type(filepath: str) -> DeviceType:
    """从文件路径推断设备类型（All_1_ = PHONE, All_2_ = CAMERA, else UNKNOWN）"""
    norm = os.path.normcase(filepath)
    parts = norm.split(os.sep)
    for p in parts:
        if p.startswith("all_1_"):
            return DeviceType.PHONE
        if p.startswith("all_2_") or p.startswith("all_3_") or p.startswith("all_5_"):
            return DeviceType.CAMERA
    return DeviceType.UNKNOWN


def _compute_new_quarter_path(filepath: str, true_dt: datetime) -> Optional[str]:
    """如果文件所在的年-季度文件夹与 true_dt 不匹配，返回新路径，否则返回 None。"""
    correct_quarter = _build_quarter_str(true_dt)
    parts = filepath.split(os.sep)
    changed = False
    for i, part in enumerate(parts):
        if _QUARTER_FULL_RE.fullmatch(part):
            if part != correct_quarter:
                parts[i] = correct_quarter
                changed = True
            break
    return os.sep.join(parts) if changed else None


def _resolve_conflict(dest: str) -> str:
    if not os.path.exists(dest):
        return dest
    base, ext = os.path.splitext(dest)
    for n in range(1, 10000):
        candidate = f"{base}_po{n}{ext}"
        if not os.path.exists(candidate):
            return candidate
    return dest


def scan_and_report(scan_dirs: List[str], apply: bool = False,
                    write_exif: bool = False, write_video_meta: bool = False,
                    limit: int = 0) -> Dict:
    """扫描目录，计算时间修复方案。

    返回统计 dict。
    """
    all_files: List[str] = []
    for d in scan_dirs:
        for root, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if x.lower() not in EXCLUDED_DIRS]
            for fn in files:
                if os.path.splitext(fn)[1].lower() in MEDIA_EXTENSIONS:
                    all_files.append(os.path.join(root, fn))

    if limit > 0:
        import random
        random.seed(42)
        if len(all_files) > limit:
            all_files = random.sample(all_files, limit)

    stats = {
        "total": len(all_files),
        "need_time_fix": 0,
        "need_path_fix": 0,
        "no_date": 0,
        "already_ok": 0,
        "errors": 0,
        "time_diff_gt_1y": 0,
        "camera_reset_hit": 0,
        "by_type": {"photo": 0, "video": 0, "other": 0},
        "examples_time_fix": [],
        "examples_path_fix": [],
        "examples_no_date": [],
        "examples_anomaly": [],
        "all_moves": [],
        "all_records": [],
    }

    logger.info(f"扫描 {len(all_files)} 个文件...")

    for idx, fp in enumerate(all_files):
        if (idx + 1) % 500 == 0:
            logger.info(f"进度: {idx + 1}/{len(all_files)}")

        ext = os.path.splitext(fp)[1].lower()
        ftype = "photo" if ext in IMAGE_EXTENSIONS else ("video" if ext in VIDEO_EXTENSIONS else "other")
        stats["by_type"][ftype] = stats["by_type"].get(ftype, 0) + 1

        try:
            device_type = _infer_device_type(fp)
            true_dt, cands = _get_true_shooting_time_fresh(fp, device_type)
        except Exception as e:
            stats["errors"] += 1
            logger.debug(f"读取失败: {fp} - {e}")
            continue

        if not true_dt:
            stats["no_date"] += 1
            if len(stats["examples_no_date"]) < 20:
                stats["examples_no_date"].append(fp)
            continue

        try:
            st = os.stat(fp)
            cur_mtime = datetime.fromtimestamp(st.st_mtime)
            cur_ctime = datetime.fromtimestamp(st.st_ctime)
        except OSError:
            stats["errors"] += 1
            continue

        time_diff_mtime = abs((cur_mtime - true_dt).total_seconds())
        time_diff_ctime = abs((cur_ctime - true_dt).total_seconds())
        need_time = time_diff_mtime > 60 or time_diff_ctime > 60

        new_path = _compute_new_quarter_path(fp, true_dt)
        need_path = new_path is not None

        _cand_strs = {
            "exif_original": str(cands.get("exif_original", "") or ""),
            "exif_digitized": str(cands.get("exif_digitized", "") or ""),
            "exif_datetime": str(cands.get("exif_datetime", "") or ""),
            "video_creation": str(cands.get("video_creation", "") or ""),
            "mtime": str(cur_mtime),
            "ctime": str(cur_ctime),
            "filename_date": str(cands.get("filename", "") or ""),
        }

        if time_diff_mtime > 365 * 86400:
            stats["time_diff_gt_1y"] += 1
            if len(stats["examples_anomaly"]) < 20:
                stats["examples_anomaly"].append({
                    "file": fp, **_cand_strs,
                    "true_dt": str(true_dt),
                    "diff_days": int(time_diff_mtime / 86400),
                })

        if need_time:
            stats["need_time_fix"] += 1
            if len(stats["examples_time_fix"]) < 20:
                stats["examples_time_fix"].append({
                    "file": fp, **_cand_strs,
                    "true_dt": str(true_dt),
                })

        if need_path:
            stats["need_path_fix"] += 1
            cur_qm = _QUARTER_FULL_RE.search(fp)
            new_qm = _QUARTER_FULL_RE.search(new_path) if new_path else None
            move_record = {
                "file": fp,
                "filename": os.path.basename(fp),
                "source": fp,
                "destination": new_path,
                "from_quarter": cur_qm.group() if cur_qm else "?",
                "to_quarter": new_qm.group() if new_qm else "?",
                "true_dt": str(true_dt),
                **_cand_strs,
            }
            stats["all_moves"].append(move_record)
            if len(stats["examples_path_fix"]) < 20:
                stats["examples_path_fix"].append(move_record)

        cur_qm = _QUARTER_FULL_RE.search(fp)
        cur_quarter = cur_qm.group() if cur_qm else ""
        target_quarter = _build_quarter_str(true_dt)
        stats["all_records"].append({
            "filename": os.path.basename(fp),
            "source": fp,
            "destination": new_path or fp,
            "cur_quarter": cur_quarter,
            "target_quarter": target_quarter,
            "true_dt": str(true_dt),
            **_cand_strs,
            "need_time": need_time,
            "need_path": need_path,
            "type": ftype,
        })

        if not need_time and not need_path:
            stats["already_ok"] += 1
            continue

        if apply:
            dest = fp
            if need_path and new_path:
                os.makedirs(os.path.dirname(new_path), exist_ok=True)
                final_path = _resolve_conflict(new_path)
                try:
                    os.rename(fp, final_path)
                    dest = final_path
                except OSError:
                    try:
                        shutil.move(fp, final_path)
                        dest = final_path
                    except Exception as e:
                        logger.warning(f"移动失败: {fp} → {final_path}: {e}")
                        stats["errors"] += 1
                        continue

            if need_time:
                try:
                    _set_file_times(dest, true_dt)
                except Exception as e:
                    logger.warning(f"设置时间失败: {dest}: {e}")
                    stats["errors"] += 1

            if write_exif and ext in {".jpg", ".jpeg", ".tif", ".tiff"}:
                try:
                    _write_exif_datetime(dest, true_dt)
                except Exception as e:
                    logger.debug(f"写入EXIF失败: {dest}: {e}")

    save_all_caches()
    return stats


def _write_exif_datetime(filepath: str, dt: datetime) -> None:
    """使用 piexif 写入 DateTimeOriginal（仅 JPEG/TIFF）"""
    try:
        import piexif
    except ImportError:
        logger.warning("piexif 未安装，跳过 EXIF 写入。安装: pip install piexif")
        return
    dt_str = dt.strftime("%Y:%m:%d %H:%M:%S")
    try:
        exif_dict = piexif.load(filepath)
    except Exception:
        exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}

    exif_dict["Exif"][piexif.ExifIFD.DateTimeOriginal] = dt_str.encode()
    if not exif_dict["Exif"].get(piexif.ExifIFD.DateTimeDigitized):
        exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = dt_str.encode()
    exif_bytes = piexif.dump(exif_dict)
    piexif.insert(exif_bytes, filepath)


def print_report(stats: Dict, apply: bool) -> None:
    mode = "APPLY（已执行修改）" if apply else "DRY-RUN（仅报告）"
    print(f"\n{'='*70}")
    print(f"  时间戳修复报告 [{mode}]")
    print(f"{'='*70}")
    print(f"  扫描文件总数:       {stats['total']}")
    print(f"  照片:               {stats['by_type']['photo']}")
    print(f"  视频:               {stats['by_type']['video']}")
    print(f"  需修复时间:         {stats['need_time_fix']}")
    print(f"  需修正路径(季度):   {stats['need_path_fix']}")
    print(f"  无法识别日期:       {stats['no_date']}")
    print(f"  已正确(无需修改):   {stats['already_ok']}")
    print(f"  时间差>1年(异常):   {stats['time_diff_gt_1y']}")
    print(f"  错误:               {stats['errors']}")
    print(f"{'='*70}")

    if stats["examples_time_fix"]:
        print(f"\n--- 需修复时间 示例 (前{len(stats['examples_time_fix'])}个) ---")
        for ex in stats["examples_time_fix"]:
            print(f"  [需修复] {ex['file']}")
            print(f"    Original: {ex['exif_original']} | Digitized: {ex['exif_digitized']} | DateTime: {ex['exif_datetime']} | Video: {ex['video_creation']}")
            print(f"    mtime: {ex['mtime']} | ctime: {ex['ctime']} | 文件名: {ex['filename_date']}")
            print(f"    → 真实拍摄时间: {ex['true_dt']}")

    if stats["examples_path_fix"]:
        print(f"\n--- 需修正路径 示例 (前{len(stats['examples_path_fix'])}个) ---")
        for ex in stats["examples_path_fix"]:
            print(f"  [路径修正] {ex['file']}")
            print(f"    {ex['from_quarter']} → {ex['to_quarter']}  (真实时间: {ex['true_dt']})")

    if stats["examples_anomaly"]:
        print(f"\n--- 异常案例(时间差>1年) (前{len(stats['examples_anomaly'])}个) ---")
        for ex in stats["examples_anomaly"]:
            print(f"  [异常] {ex['file']}")
            print(f"    Original: {ex['exif_original']} | Digitized: {ex['exif_digitized']} | DateTime: {ex['exif_datetime']} | Video: {ex['video_creation']}")
            print(f"    mtime: {ex['mtime']} | ctime: {ex['ctime']} | 文件名: {ex['filename_date']}")
            print(f"    → 真实拍摄时间: {ex['true_dt']}  差异: {ex['diff_days']}天")

    if stats["examples_no_date"]:
        print(f"\n--- 无法识别日期 示例 (前{len(stats['examples_no_date'])}个) ---")
        for fp in stats["examples_no_date"]:
            print(f"  {fp}")

    print()


def export_moves_csv(moves: List[Dict], csv_path: str) -> None:
    """导出需要移动的文件列表为 CSV"""
    import csv
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "文件名", "原路径", "目标路径",
            "原季度", "目标季度", "真实拍摄时间",
            "EXIF拍摄时间(DateTimeOriginal)", "EXIF数字化时间(DateTimeDigitized)",
            "EXIF保存时间(ImageDateTime)", "视频创建时间(creation_time)",
            "修改时间(mtime)", "创建时间(ctime)", "文件名日期",
        ])
        for m in moves:
            writer.writerow([
                m["filename"], m["source"], m["destination"],
                m["from_quarter"], m["to_quarter"], m["true_dt"],
                m["exif_original"], m["exif_digitized"],
                m["exif_datetime"], m["video_creation"],
                m["mtime"], m["ctime"], m["filename_date"],
            ])
    logger.info(f"移动报告已导出: {csv_path} ({len(moves)} 条)")


def export_full_report_csv(records: List[Dict], csv_path: str) -> None:
    """导出完整扫描报告为 CSV（包含所有文件的修复详情）"""
    import csv
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "文件名", "文件类型", "原路径", "目标路径",
            "原季度", "目标季度", "真实拍摄时间",
            "EXIF拍摄时间(DateTimeOriginal)", "EXIF数字化时间(DateTimeDigitized)",
            "EXIF保存时间(ImageDateTime)", "视频创建时间(creation_time)",
            "修改时间(mtime)", "创建时间(ctime)", "文件名日期",
            "需修复时间", "需移动路径",
        ])
        for r in records:
            writer.writerow([
                r["filename"], r["type"], r["source"], r["destination"],
                r["cur_quarter"], r["target_quarter"], r["true_dt"],
                r["exif_original"], r["exif_digitized"],
                r["exif_datetime"], r["video_creation"],
                r["mtime"], r["ctime"], r["filename_date"],
                "是" if r["need_time"] else "否",
                "是" if r["need_path"] else "否",
            ])
    logger.info(f"完整报告已导出: {csv_path} ({len(records)} 条)")


def main():
    parser = argparse.ArgumentParser(description="批量修复已整理文件的时间戳和年-季度路径")
    parser.add_argument("--scan-dir", nargs="+", required=True, help="扫描目录")
    parser.add_argument("--apply", action="store_true", help="实际修改（默认 dry-run）")
    parser.add_argument("--write-exif", action="store_true", help="对 JPEG 写入缺失的 EXIF DateTimeOriginal")
    parser.add_argument("--write-video-meta", action="store_true", help="对 MP4/MOV 用 ffmpeg 写入 creation_time（较慢）")
    parser.add_argument("--limit", type=int, default=0, help="限制扫描文件数（用于验证，0=全量）")
    parser.add_argument("--export-moves", type=str, default="", help="导出需移动文件的 CSV 报告路径")
    args = parser.parse_args()

    for d in args.scan_dir:
        if not os.path.isdir(d):
            logger.error(f"目录不存在: {d}")
            sys.exit(1)

    if args.apply:
        logger.warning("⚠ APPLY 模式：将实际修改文件时间戳和移动文件！")
    else:
        logger.info("DRY-RUN 模式：仅输出报告，不修改任何文件。")

    stats = scan_and_report(
        scan_dirs=args.scan_dir,
        apply=args.apply,
        write_exif=args.write_exif,
        write_video_meta=args.write_video_meta,
        limit=args.limit,
    )

    print_report(stats, args.apply)

    target_dir = os.path.abspath(args.scan_dir[0])
    if args.export_moves:
        report_dir = os.path.dirname(args.export_moves) or target_dir
    else:
        report_dir = target_dir

    if stats["all_records"]:
        full_csv = os.path.join(report_dir, "fix_timestamps_full_report.csv")
        export_full_report_csv(stats["all_records"], full_csv)

    if stats["all_moves"]:
        moves_csv = args.export_moves or os.path.join(report_dir, "fix_timestamps_moves.csv")
        export_moves_csv(stats["all_moves"], moves_csv)


if __name__ == "__main__":
    main()
