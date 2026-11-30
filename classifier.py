"""设备分类模块：根据 EXIF Make/Model 判定相机、手机或未知，并支持目标设备过滤"""

from enum import Enum
from typing import Optional, Set

import config
from exif_reader import PhotoInfo


class DeviceType(Enum):
    CAMERA = "camera"
    PHONE = "phone"
    UNKNOWN = "unknown"


def classify_device(info: PhotoInfo) -> DeviceType:
    """
    根据 PhotoInfo 中的 make/model 字段判定设备类型。

    分类优先级：
    1. 无 make 信息 -> UNKNOWN
    2. model 命中跨品类相机覆盖表（如 Samsung PL170 卡片机）-> CAMERA
    3. make 属于 AMBIGUOUS_BRANDS（如 Sony）-> 通过 model 进一步判定
    4. make 匹配 CAMERA_BRANDS -> CAMERA
    5. make 匹配 PHONE_BRANDS -> PHONE
    6. 都不匹配 -> UNKNOWN
    """
    make_lower = (info.make or "").lower().strip()
    model_lower = (info.model or "").lower().strip()

    if not make_lower:
        return DeviceType.UNKNOWN

    if model_lower and any(kw in model_lower for kw in config.CAMERA_MODEL_OVERRIDES):
        return DeviceType.CAMERA

    if make_lower in config.AMBIGUOUS_BRANDS or any(b in make_lower for b in config.AMBIGUOUS_BRANDS):
        # 注意：sony ericsson 属于明确手机品牌，需优先判定
        if "sony ericsson" in make_lower:
            return DeviceType.PHONE
        return _classify_ambiguous(make_lower, model_lower)

    if _match_brand(make_lower, config.CAMERA_BRANDS):
        return DeviceType.CAMERA

    if _match_brand(make_lower, config.PHONE_BRANDS):
        return DeviceType.PHONE

    return DeviceType.UNKNOWN


def _match_brand(make_lower: str, brand_set) -> bool:
    """检查 make 是否匹配品牌集合中的任一关键词"""
    for brand in brand_set:
        if brand in make_lower:
            return True
    return False


def _classify_ambiguous(make_lower: str, model_lower: str) -> DeviceType:
    """处理 Sony 等需要通过 Model 进一步判定的品牌"""
    for kw in config.SONY_PHONE_MODEL_KEYWORDS:
        if kw in model_lower:
            return DeviceType.PHONE

    for kw in config.SONY_CAMERA_MODEL_KEYWORDS:
        if kw in model_lower:
            return DeviceType.CAMERA

    return DeviceType.UNKNOWN


def is_target_device(info: PhotoInfo, target_brands: Optional[Set[str]] = None) -> bool:
    """
    检查文件是否属于目标设备。

    - 若显式传入 target_brands（如 CLI --devices），严格只按 target_brands 匹配，不泄漏 DEFAULT_TARGET_MODELS。
    - 若 target_brands 为 None，按 DEFAULT_TARGET_BRANDS 与 DEFAULT_TARGET_MODELS 共同匹配。
    """
    make_lower = (info.make or "").lower().strip()
    if not make_lower:
        return False

    model_lower = (info.model or "").lower().strip()

    if model_lower in config.EXCLUDED_TARGET_MODELS:
        return False

    explicit_custom = target_brands is not None
    brands = target_brands if explicit_custom else config.DEFAULT_TARGET_BRANDS
    for keyword in brands:
        if keyword and keyword.lower() in make_lower:
            return True

    if not explicit_custom:
        device_str = f"{make_lower} {model_lower}".strip()
        for target_model in config.DEFAULT_TARGET_MODELS:
            if target_model in device_str:
                return True

    return False
