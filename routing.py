"""数据驱动的路由与路径决策纯函数模块（零硬编码盘符与中文前缀）。

职责：
  - RuntimePaths：不可变运行路径上下文，解耦 config.DEST_* / config.REPORT_DIR 全局变量；
  - 已分类目录与冻结目录判断（完全由配置常量派生，覆盖 All_1..All_7 / All_999 / All_F）；
  - 互斥路由计算（彻底消除 All_999_NSFW\\All_7_文档图片\\... 嵌套路径与 --report-dir 路径穿越）；
  - O(1) 计数冲突解决器。
"""

import os
from dataclasses import dataclass
from typing import Dict, Optional, Set, Tuple

import config
from hashing import is_subpath, normalize_path, to_long_path


@dataclass(frozen=True)
class RuntimePaths:
    output_root: str
    report_dir: str
    dest_camera: str
    dest_phone: str
    dest_dji: str
    dest_unknown: str
    dest_camera_other: str = ""
    dest_phone_other: str = ""
    dest_nsfw: str = ""
    dest_document: str = ""
    dest_screenshot: str = ""
    dest_face_album: str = ""

    @classmethod
    def from_config(cls, output_root: str = "") -> "RuntimePaths":
        resolved_out = output_root or (
            os.path.dirname(config.DEST_CAMERA) if config.DEST_CAMERA else config.REPORT_DIR
        )
        return cls(
            output_root=resolved_out,
            report_dir=config.REPORT_DIR or resolved_out,
            dest_camera=config.DEST_CAMERA,
            dest_phone=config.DEST_PHONE,
            dest_dji=config.DEST_DJI,
            dest_unknown=config.DEST_UNKNOWN,
            dest_camera_other=config.DEST_CAMERA_OTHER,
            dest_phone_other=config.DEST_PHONE_OTHER,
            dest_nsfw=config.DEST_NSFW,
            dest_document=config.DEST_DOCUMENT,
            dest_screenshot=config.DEST_SCREENSHOT,
            dest_face_album=config.DEST_FACE_ALBUM,
        )

    def all_dest_roots(self) -> Set[str]:
        roots = {
            self.dest_camera, self.dest_phone, self.dest_dji, self.dest_unknown,
            self.dest_camera_other, self.dest_phone_other,
            self.dest_nsfw, self.dest_document, self.dest_screenshot,
        }
        return {r for r in roots if r}

    def classified_top_dir_names(self) -> Set[str]:
        """从配置常量派生全部已分类顶级目录名（小写，零硬编码中文前缀）。"""
        names = {
            config.DEST_PHONE_NAME,
            config.DEST_CAMERA_NAME,
            config.DEST_DJI_NAME,
            config.DEST_UNKNOWN_NAME,
            config.DEST_TARGET_PHONE_NAME,
            config.DEST_TARGET_CAMERA_NAME,
            config.DEST_DJI_COPYALL_NAME,
            config.DEST_OTHER_PHONE_NAME,
            config.DEST_OTHER_CAMERA_NAME,
            config.DEST_OTHER_UNKNOWN_NAME,
            config.DEST_DOCUMENT_NAME,
            config.DEST_NSFW_NAME,
            config.DEST_FACE_ALBUM_NAME,
        }
        for r in self.all_dest_roots():
            if self.output_root and is_subpath(r, self.output_root):
                rel = os.path.relpath(r, self.output_root)
                top = rel.split(os.sep)[0]
                if top and top != ".":
                    names.add(top)
        return {n.lower() for n in names if n}


def get_top_subdir_under_output(filepath: str, output_root: str) -> str:
    """若 filepath 位于 output_root 内，返回其第一级子目录名（原大小写）；否则返回空串。"""
    if not output_root or not filepath:
        return ""
    if not is_subpath(filepath, output_root):
        return ""
    rel = os.path.relpath(os.path.abspath(filepath), os.path.abspath(output_root))
    parts = rel.split(os.sep)
    if len(parts) < 2 or parts[0] in ("", ".", ".."):
        return ""
    return parts[0]


def is_in_classified_dir(filepath: str, paths: RuntimePaths) -> bool:
    """判断文件是否已位于 output_root 下的任一已分类顶级目录中。"""
    top = get_top_subdir_under_output(filepath, paths.output_root)
    if not top:
        return False
    return top.lower() in paths.classified_top_dir_names()


def is_in_frozen_dir(filepath: str, paths: RuntimePaths) -> bool:
    """判断文件是否位于已冻结的已分类目录（除未识别目录外，已分类目录不二次搬迁）。"""
    top = get_top_subdir_under_output(filepath, paths.output_root)
    if not top:
        return False
    tl = top.lower()
    unknown_names = {
        config.DEST_UNKNOWN_NAME.lower(),
        config.DEST_OTHER_UNKNOWN_NAME.lower(),
    }
    if tl in unknown_names:
        return False
    return tl in paths.classified_top_dir_names()


def compute_exclusive_dest(
    base_dest: str,
    paths: RuntimePaths,
    is_nsfw: bool = False,
    is_document: bool = False,
    is_screenshot: bool = False,
    is_dji: bool = False,
    nsfw_copy: bool = False,
) -> Tuple[str, str]:
    """计算互斥目标路径与路由原因，确保绝不出现 All_999_NSFW\\All_7_文档图片\\... 嵌套路径。

    互斥优先级：NSFW > 文档 > 截图 > DJI > 默认设备路径。
    使用 paths.output_root 计算相对子路径，彻底避免独立 --report-dir 引发路径穿越。
    """
    if is_nsfw and paths.dest_nsfw:
        # 提取去掉顶级分类目录后的相对子路径（设备/季度/文件名），防止嵌套
        sub_rel = _strip_top_category(base_dest, paths)
        dest = os.path.join(paths.dest_nsfw, sub_rel) if sub_rel else os.path.join(
            paths.dest_nsfw, os.path.basename(base_dest)
        )
        reason = "nsfw_copy" if nsfw_copy else "nsfw"
        return dest, reason

    if is_document and paths.dest_document:
        sub_rel = _strip_top_category(base_dest, paths)
        dest = os.path.join(paths.dest_document, sub_rel) if sub_rel else os.path.join(
            paths.dest_document, os.path.basename(base_dest)
        )
        return dest, "document"

    if is_screenshot and paths.dest_screenshot:
        return base_dest, "screenshot"

    if is_dji:
        return base_dest, "dji"

    return base_dest, "device"


def _strip_top_category(dest_path: str, paths: RuntimePaths) -> str:
    """从 dest_path 中剥离 output_root 及第一级分类目录，返回剩余相对路径（杜绝类别嵌套）。"""
    if not paths.output_root or not is_subpath(dest_path, paths.output_root):
        return os.path.basename(dest_path)
    rel = os.path.relpath(os.path.abspath(dest_path), os.path.abspath(paths.output_root))
    parts = rel.split(os.sep)
    if len(parts) >= 2 and parts[0].lower() in paths.classified_top_dir_names():
        return os.path.join(*parts[1:])
    return rel


def resolve_conflict_o1(
    dest: str,
    assigned_dests: Set[str],
    counters: Optional[Dict[str, int]] = None,
) -> str:
    """O(1) 均摊冲突解决器：记录同一 (目录, stem, ext) 的已分配最大序号，消除二次方探查。"""
    norm = os.path.normcase(dest)
    if norm not in assigned_dests and not os.path.exists(to_long_path(dest)):
        return dest

    base, ext = os.path.splitext(dest)
    key = os.path.normcase(base + ext)
    n = (counters.get(key, 0) + 1) if counters is not None else 1
    while True:
        cand = f"{base}_po{n}{ext}"
        cnorm = os.path.normcase(cand)
        if cnorm not in assigned_dests and not os.path.exists(to_long_path(cand)):
            if counters is not None:
                counters[key] = n
            return cand
        n += 1
