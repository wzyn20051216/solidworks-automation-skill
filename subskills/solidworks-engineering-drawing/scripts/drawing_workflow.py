"""
SolidWorks 工程图操作工具
"""
import math
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

try:
    from scripts.sw_preflight import import_com_dependencies
    from scripts.sw_connect import create_empty_dispatch_variant, get_com_member
except ImportError:
    from sw_preflight import import_com_dependencies
    from sw_connect import create_empty_dispatch_variant, get_com_member

pythoncom, _win32com, VARIANT = import_com_dependencies()


PAPER_SIZES = {
    "A4": {"code": 5, "width_m": 0.297, "height_m": 0.210},
    "A3": {"code": 6, "width_m": 0.420, "height_m": 0.297},
    "A2": {"code": 7, "width_m": 0.594, "height_m": 0.420},
    "A1": {"code": 8, "width_m": 0.841, "height_m": 0.594},
    "A0": {"code": 9, "width_m": 1.189, "height_m": 0.841},
}

STANDARD_DRAWING_SCALES = (10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01)

# 通用生成器可自动布局的标准视图；isometric 只做轴测表达，不参与投影对齐。
VIEW_KEYS = ("front", "top", "bottom", "left", "right", "isometric")
VIEW_ORIENTATION_NAMES = {
    "front": "*Front",
    "top": "*Top",
    "bottom": "*Bottom",
    "left": "*Left",
    "right": "*Right",
    "isometric": "*Isometric",
}
# 本地化 SolidWorks（如中文界面）的 CreateDrawViewFromModelView3 只认本地视图名；
# 中文 SW2026 真机确认 *Front/*Top/*Isometric 等英文名返回 None。
VIEW_CREATE_NAME_ALIASES = {
    "front": ("*前视",),
    "top": ("*上视", "*俯视"),
    "bottom": ("*下视", "*仰视"),
    "left": ("*左视",),
    "right": ("*右视",),
    "isometric": ("*等轴测", "*轴测"),
}
# 等轴测包围盒：宽约为 (W+D)*cos30°，高约为 H+(W+D)*sin30°。
ISO_WIDTH_FACTOR = 0.866
ISO_HEIGHT_FACTOR = 0.5

# SolidWorks.Interop.swconst.swAlignDimensionType_e（SW2026 Interop 反射确认）。
ALIGN_DIMENSION_TYPES = {
    "auto_arrange": 0,
    "space_evenly": 1,
    "colinear": 2,
    "stagger": 3,
    "top_align_text": 4,
    "bottom_align_text": 5,
    "left_align_text": 6,
    "right_align_text": 7,
}

# SolidWorks.Interop.swconst.swAutoInsertCenterMarkTypes_e
# （SW2026 Interop 反射与官方 API 帮助交叉确认）。
AUTO_CENTER_MARK_TARGETS = {
    "holes": 1,
    "fillets": 2,
    "slots": 4,
}


def _safe_member(obj, name, *args, default=None):
    """@brief 读取工程图 COM 成员，失败时返回默认值。"""
    if obj is None:
        return default
    try:
        value = get_com_member(obj, name, *args)
        return default if value is None else value
    except Exception:
        return default


def _as_sequence(value):
    """@brief 统一 COM 数组、元组和单对象返回值。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _normalise_box(value):
    """@brief 将 COM Outline/GetBox 数组统一为二维边界框。"""
    if isinstance(value, dict) and {"left", "bottom", "right", "top"} <= set(value):
        try:
            x1, y1, x2, y2 = (float(value[key]) for key in ("left", "bottom", "right", "top"))
        except (TypeError, ValueError):
            return None
        return {"left": min(x1, x2), "bottom": min(y1, y2), "right": max(x1, x2), "top": max(y1, y2)}
    values = _as_sequence(value)
    try:
        if len(values) >= 6:
            x1, y1, x2, y2 = float(values[0]), float(values[1]), float(values[3]), float(values[4])
        elif len(values) >= 4:
            x1, y1, x2, y2 = map(float, values[:4])
        else:
            return None
    except (TypeError, ValueError):
        return None
    return {
        "left": min(x1, x2),
        "bottom": min(y1, y2),
        "right": max(x1, x2),
        "top": max(y1, y2),
    }


def _annotation_box(owner):
    """@brief 读取尺寸、注释或表格注解的二维包围盒。"""
    annotation = _safe_member(owner, "GetAnnotation") or owner
    return _normalise_box(_safe_member(annotation, "GetBox"))


def _view_display_dimensions(view):
    """@brief 兼容数组接口与链式接口，返回视图中的真实 DisplayDimension。"""
    dimensions = _as_sequence(_safe_member(view, "GetDisplayDimensions", default=[]))
    if dimensions:
        return dimensions
    current = _safe_member(view, "GetFirstDisplayDimension5") or _safe_member(view, "GetFirstDisplayDimension")
    while current is not None:
        dimensions.append(current)
        current = _safe_member(view, "GetNextDisplayDimension", current)
    return dimensions


def auto_arrange_drawing_dimensions(drawing_model, *, spacing_m=0.01, mode="auto_arrange") -> dict:
    """@brief 使用 SolidWorks 官方 AlignDimensions 对每个视图的尺寸自动排列。

    该接口只负责 SolidWorks 自身的尺寸布局，不提供尺寸文字包围盒，也不能证明最终
    图面无重叠。调用后仍必须导出 PDF/BMP 做视觉复核。
    """
    spacing, spacing_valid = _finite_positive(spacing_m, 0.01)
    if not spacing_valid or spacing > 0.1:
        raise ValueError("spacing_m 必须是 (0, 0.1] 米范围内的有限数值。")
    if mode not in ALIGN_DIMENSION_TYPES:
        raise ValueError(f"未知尺寸排列模式: {mode}")
    extension = _safe_member(drawing_model, "Extension")
    if extension is None or not hasattr(extension, "AlignDimensions"):
        return {
            "status": "blocked",
            "stage": "arrange",
            "method": "IModelDocExtension.AlignDimensions",
            "mode": mode,
            "spacing_m": spacing,
            "views": [],
            "selected_dimension_count": 0,
            "manual_review_required": True,
            "retryable": False,
            "error_code": "DRAWING_ALIGN_DIMENSIONS_API_UNAVAILABLE",
        }

    results = []
    total_selected = 0
    sheets = _as_sequence(_safe_member(drawing_model, "GetSheetNames", default=[]))
    for sheet_name in sheets or [""]:
        sheet = _safe_member(drawing_model, "GetSheet", sheet_name) or _safe_member(drawing_model, "GetCurrentSheet")
        for view in _as_sequence(_safe_member(sheet, "GetViews", default=[])):
            dimensions = _view_display_dimensions(view)
            _safe_member(drawing_model, "ClearSelection2", True)
            selected = 0
            for dimension in dimensions:
                annotation = _safe_member(dimension, "GetAnnotation")
                if annotation is None:
                    continue
                selected_ok = _safe_member(annotation, "Select2", selected > 0, 0, default=False)
                if not selected_ok:
                    selected_ok = _safe_member(annotation, "Select", selected > 0, default=False)
                if selected_ok:
                    selected += 1
            attempted = selected >= 2
            aligned = False
            error = None
            if attempted:
                try:
                    aligned = bool(get_com_member(extension, "AlignDimensions", ALIGN_DIMENSION_TYPES[mode], spacing))
                except Exception as exc:
                    error = str(exc)
            results.append({
                "sheet": str(sheet_name),
                "view": str(_safe_member(view, "Name", default="") or ""),
                "dimension_count": len(dimensions),
                "selected_count": selected,
                "attempted": attempted,
                "aligned": aligned,
                "error": error,
            })
            total_selected += selected
    _safe_member(drawing_model, "ClearSelection2", True)
    _safe_member(drawing_model, "ForceRebuild3", False)
    _safe_member(drawing_model, "GraphicsRedraw2")
    attempted_results = [item for item in results if item["attempted"]]
    failed_results = [item for item in attempted_results if not item["aligned"]]
    if not attempted_results:
        status = "review_required"
        error_code = "DRAWING_ALIGN_DIMENSIONS_NOT_ENOUGH_PER_VIEW"
    elif failed_results:
        status = "review_required"
        error_code = "DRAWING_ALIGN_DIMENSIONS_PARTIAL"
    else:
        status = "pass"
        error_code = None
    return {
        "status": status,
        "stage": "arrange",
        "method": "IModelDocExtension.AlignDimensions",
        "mode": mode,
        "enum_value": ALIGN_DIMENSION_TYPES[mode],
        "spacing_m": spacing,
        "views": results,
        "selected_dimension_count": total_selected,
        "aligned_view_count": sum(1 for item in results if item["aligned"]),
        "manual_review_required": True,
        "retryable": bool(failed_results),
        "error_code": error_code,
        "limitations": ["官方排列接口不返回文字包围盒；排列后仍需 PDF/BMP 目视复核。"],
    }


def _finite_positive(value, default):
    """@brief 将 COM 数值转成有限正数，否则使用保守默认值。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default), False
    if not math.isfinite(number) or number <= 0:
        return float(default), False
    return number, True


def _dimension_text_evidence(display_dimension) -> dict:
    """@brief 收集尺寸文字片段；不伪造 SolidWorks 最终格式化文本。"""
    parts = []
    for index, label in ((0, "all"), (1, "prefix"), (2, "suffix"), (3, "callout_above"), (4, "callout_below")):
        value = str(_safe_member(display_dimension, "GetText", index, default="") or "")
        if value:
            parts.append({"index": index, "kind": label, "text": value})
    all_text = next((item["text"] for item in parts if item["kind"] == "all"), "")
    if all_text:
        lines = all_text.splitlines() or [all_text]
        source = "display_dimension_get_text_all"
        rendered_value_available = True
    else:
        explicit = [item["text"] for item in parts if item["kind"] != "all"]
        # GetText() 在 SW2026 常只返回用户前后缀，不返回格式化后的主尺寸值。
        # 用 8 个等宽字符作为主值占位，避免把空字符串估成零宽度。
        lines = ["".join(explicit) + "0000.000"]
        source = "explicit_parts_plus_conservative_value_placeholder" if explicit else "conservative_value_placeholder"
        rendered_value_available = False
    return {
        "parts": parts,
        "estimation_lines": lines,
        "source": source,
        "rendered_value_available": rendered_value_available,
    }


def estimate_dimension_text_box(display_dimension, *, padding_m=None) -> dict:
    """@brief 用 IAnnotation 锚点和 ITextFormat 保守估算尺寸文字边界。

    SW2026 没有尺寸文字的原生 bounding-box API。本函数输出任意旋转文字都能
    被覆盖的轴对齐外接方框，并明确标记 ``source=estimated``；不能作为原生几何证据。
    """
    annotation = _safe_member(display_dimension, "GetAnnotation")
    position = _as_sequence(_safe_member(annotation, "GetPosition", default=[]))
    try:
        x, y = float(position[0]), float(position[1])
        position_available = math.isfinite(x) and math.isfinite(y)
    except (IndexError, TypeError, ValueError):
        x = y = 0.0
        position_available = False

    text_format = _safe_member(annotation, "GetTextFormat", 0)
    format_source = "IAnnotation.GetTextFormat(0)"
    if text_format is None:
        text_format = _safe_member(display_dimension, "GetTextFormat")
        format_source = "IDisplayDimension.GetTextFormat()"
    char_height, char_height_available = _finite_positive(
        _safe_member(text_format, "CharHeight"),
        0.0035,
    )
    width_factor, width_factor_available = _finite_positive(
        _safe_member(text_format, "WidthFactor"),
        1.0,
    )
    spacing_factor, spacing_factor_available = _finite_positive(
        _safe_member(text_format, "CharSpacingFactor"),
        1.0,
    )
    text = _dimension_text_evidence(display_dimension)
    lines = text["estimation_lines"] or ["0000.000"]

    def line_units(line):
        """@brief 估算单行字宽；中文和全角字符按一个字高计。"""
        units = 0.0
        for character in line or " ":
            units += 1.0 if ord(character) > 0xFF else 0.62
        return max(units, 0.62)

    max_units = max(line_units(line) for line in lines)
    line_count = max(1, len(lines))
    estimated_width = max_units * char_height * width_factor * spacing_factor
    estimated_height = line_count * char_height * 1.25
    padding = max(0.001, char_height * 0.4) if padding_m is None else max(0.0, float(padding_m))
    # 尺寸文字角度未由 API 暴露；使用矩形对角线作为任意旋转下的方形包络。
    half_extent = math.hypot(estimated_width, estimated_height) / 2.0 + padding
    box = None
    if position_available:
        box = {
            "left": x - half_extent,
            "bottom": y - half_extent,
            "right": x + half_extent,
            "top": y + half_extent,
        }

    available_fields = sum((position_available, char_height_available, width_factor_available, spacing_factor_available))
    if position_available and available_fields == 4 and text["rendered_value_available"]:
        confidence = "medium"
    elif position_available:
        confidence = "low"
    else:
        confidence = "unavailable"
    return {
        "box": box,
        "source": "estimated",
        "confidence": confidence,
        "method": "annotation_position_text_format_arbitrary_rotation_envelope",
        "native_bounding_box_available": False,
        "position_m": [x, y] if position_available else None,
        "text_evidence": text,
        "text_format": {
            "source": format_source if text_format is not None else "conservative_defaults",
            "char_height_m": char_height,
            "width_factor": width_factor,
            "char_spacing_factor": spacing_factor,
            "char_height_available": char_height_available,
            "width_factor_available": width_factor_available,
            "char_spacing_factor_available": spacing_factor_available,
        },
        "estimated_unrotated_size_m": {"width": estimated_width, "height": estimated_height},
        "padding_m": padding,
        "orientation_assumption": "unknown_angle_conservative_square_envelope",
        "limitations": [
            "SolidWorks 2026 IAnnotation 不提供尺寸文字原生包围盒",
            "主尺寸格式化值可能不由 GetText 返回，缺失时使用保守占位宽度",
            "估算只能用于碰撞风险筛查，最终交付仍需 PDF/BMP 目视复核",
        ],
    }


def select_drawing_template(candidates, *, paper_size="A3", require_gbt=True) -> dict:
    """@brief 从本机候选中选择图幅匹配且具有 GB/T 标识的图框模板。

    仅把文件名和扩展名作为候选证据，不把命名匹配宣称为模板内容已合规。
    """
    paper_size = str(paper_size).upper()
    if paper_size not in PAPER_SIZES:
        raise ValueError(f"不支持的图幅: {paper_size}")
    inspected = []
    for raw_path in candidates or []:
        path = Path(raw_path).expanduser().resolve()
        name = path.stem.casefold()
        compact_name = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", name)
        is_format = path.suffix.casefold() == ".slddrt"
        paper_match = paper_size.casefold() in name
        gbt_match = (
            "gbt" in compact_name
            or "国标" in compact_name
            or bool(re.search(r"(?:^|[^a-z0-9])gb(?:t)?(?:[^a-z0-9]|$)", name, re.IGNORECASE))
        )
        path_text = str(path).casefold()
        localized_candidate = any(token in path_text for token in ("chinese-simplified", "chinese_simplified", "简体中文"))
        score = int(path.is_file()) * 8 + int(is_format) * 4 + int(paper_match) * 2 + int(gbt_match) + int(localized_candidate) * 2
        inspected.append({
            "path": str(path),
            "exists": path.is_file(),
            "is_sheet_format": is_format,
            "paper_match": paper_match,
            "gbt_candidate": gbt_match,
            "localized_candidate": localized_candidate,
            "score": score,
        })
    eligible = [item for item in inspected if item["exists"] and item["is_sheet_format"] and item["paper_match"]]
    if require_gbt:
        eligible = [item for item in eligible if item["gbt_candidate"]]
    selected = max(eligible, key=lambda item: (item["score"], item["path"].casefold()), default=None)
    return {
        "status": "pass" if selected else "blocked",
        "paper_size": paper_size,
        "selected": selected["path"] if selected else None,
        "candidates": inspected,
        "gbt_content_verified": False,
        "manual_review_required": True,
        "error_code": None if selected else "DRAWING_GBT_TEMPLATE_MISSING" if require_gbt else "DRAWING_TEMPLATE_MISSING",
    }


def _requested_view_keys(views):
    """@brief 归一化请求的标准视图集合并校验主视图存在。"""
    if views is None:
        return ["front", "top", "right"]
    keys = []
    for item in views:
        key = _normalise_orientation(item)
        if key is None:
            raise ValueError(f"未知的标准视图方向: {item}")
        if key not in keys:
            keys.append(key)
    if "front" not in keys:
        raise ValueError("工程图布局必须包含主视图 front")
    return [key for key in VIEW_KEYS if key in keys]


def _view_cells(projection):
    """@brief 标准视图在 3x3 布局网格中的行列（行 0 在下，列 0 在左）。"""
    if projection == "first_angle":
        # GB/T 第一角：俯视在主视下方，仰视在上方；右视在主视左侧，左视在右侧。
        cells = {"front": (1, 1), "top": (1, 0), "bottom": (1, 2), "right": (0, 1), "left": (2, 1)}
    else:
        cells = {"front": (1, 1), "top": (1, 2), "bottom": (1, 0), "right": (2, 1), "left": (0, 1)}
    cells["isometric"] = (2, 0)
    return cells


def _view_cell_size(key, width, height, depth):
    """@brief 视图在比例 1 时的外包尺寸（米）。"""
    if key in ("top", "bottom"):
        return width, depth
    if key in ("left", "right"):
        return depth, height
    if key == "isometric":
        return (width + depth) * ISO_WIDTH_FACTOR, height + (width + depth) * ISO_HEIGHT_FACTOR
    return width, height


def plan_standard_view_layout(
    model_size_m,
    *,
    views=None,
    paper_size="A3",
    projection="third_angle",
    requested_scale=None,
    margin_m=0.012,
    gap_m=0.018,
    title_block_width_m=0.180,
    title_block_height_m=0.055,
    annotation_clearance_m=0.0,
) -> dict:
    """@brief 为请求的标准视图子集计算不会侵入标题栏的自适应或指定比例布局。"""
    paper_size = str(paper_size).upper()
    projection = str(projection).lower()
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection 必须是 first_angle 或 third_angle")
    spec = PAPER_SIZES.get(paper_size)
    if spec is None:
        raise ValueError(f"不支持的图幅: {paper_size}")
    try:
        width, height, depth = (float(item) for item in model_size_m)
    except (TypeError, ValueError) as exc:
        raise ValueError("model_size_m 必须包含三个米制外形尺寸") from exc
    if min(width, height, depth) <= 0 or not all(math.isfinite(item) for item in (width, height, depth)):
        raise ValueError("模型外形尺寸必须为有限正数")
    requested = _requested_view_keys(views)

    sheet_width = spec["width_m"]
    sheet_height = spec["height_m"]
    working_left = margin_m + annotation_clearance_m
    working_bottom = margin_m + title_block_height_m + gap_m + annotation_clearance_m
    working_right = sheet_width - margin_m - annotation_clearance_m
    working_top = sheet_height - margin_m - annotation_clearance_m
    available_width = working_right - working_left
    available_height = working_top - working_bottom

    cells = _view_cells(projection)
    sizes = {key: _view_cell_size(key, width, height, depth) for key in requested}
    columns = sorted({cells[key][0] for key in requested})
    rows = sorted({cells[key][1] for key in requested})
    column_widths = {
        column: max(sizes[key][0] for key in requested if cells[key][0] == column)
        for column in columns
    }
    row_heights = {
        row: max(sizes[key][1] for key in requested if cells[key][1] == row)
        for row in rows
    }
    sum_widths = sum(column_widths.values())
    sum_heights = sum(row_heights.values())
    gaps_width = gap_m * (len(columns) - 1)
    gaps_height = gap_m * (len(rows) - 1)
    # 视图间距按图纸毫米固定，不随比例缩放；可用尺寸先扣除间距再求解比例。
    content_width = sum_widths + gaps_width
    content_height = sum_heights + gaps_height
    raw_scale = min((available_width - gaps_width) / sum_widths, (available_height - gaps_height) / sum_heights)
    if raw_scale <= 0:
        return {
            "status": "blocked",
            "paper_size": paper_size,
            "sheet": {"width_m": sheet_width, "height_m": sheet_height},
            "views": [],
            "manual_review_required": True,
            "retryable": True,
            "error_code": "DRAWING_LAYOUT_WORKING_AREA_INVALID",
        }
    if requested_scale is None:
        scale = next((item for item in STANDARD_DRAWING_SCALES if item <= raw_scale + 1e-12), raw_scale)
    else:
        try:
            if isinstance(requested_scale, str):
                numerator_text, denominator_text = requested_scale.split(":", 1)
                scale = float(numerator_text.strip()) / float(denominator_text.strip())
            else:
                scale = float(requested_scale)
        except (TypeError, ValueError, ZeroDivisionError):
            return {
                "status": "blocked",
                "paper_size": paper_size,
                "views": [],
                "manual_review_required": True,
                "retryable": False,
                "error_code": "DRAWING_SCALE_INVALID",
            }
        if scale <= 0 or not math.isfinite(scale):
            return {
                "status": "blocked",
                "paper_size": paper_size,
                "views": [],
                "manual_review_required": True,
                "retryable": False,
                "error_code": "DRAWING_SCALE_INVALID",
            }
        if scale > raw_scale + 1e-12:
            return {
                "status": "blocked",
                "paper_size": paper_size,
                "requested_scale": requested_scale,
                "maximum_fit_scale": raw_scale,
                "views": [],
                "manual_review_required": True,
                "retryable": True,
                "error_code": "DRAWING_SCALE_DOES_NOT_FIT",
            }

    layout_width = sum_widths * scale + gaps_width
    layout_height = sum_heights * scale + gaps_height
    origin_x = working_left + max(0.0, (available_width - layout_width) / 2.0)
    origin_y = working_bottom + max(0.0, (available_height - layout_height) / 2.0)

    column_left = {}
    cursor = origin_x
    for column in columns:
        column_left[column] = cursor
        cursor += column_widths[column] * scale + gap_m
    row_bottom = {}
    cursor = origin_y
    for row in rows:
        row_bottom[row] = cursor
        cursor += row_heights[row] * scale + gap_m

    def view_record(key, left, bottom, view_width, view_height):
        """@brief 创建单个视图的中心点与边界框记录。"""
        return {
            "name": VIEW_ORIENTATION_NAMES[key],
            "view_key": key,
            "center": [left + view_width / 2.0, bottom + view_height / 2.0],
            "box": {"left": left, "bottom": bottom, "right": left + view_width, "top": bottom + view_height},
        }

    views = []
    for key in requested:
        column, row = cells[key]
        view_width = sizes[key][0] * scale
        view_height = sizes[key][1] * scale
        left = column_left[column] + (column_widths[column] * scale - view_width) / 2.0
        bottom = row_bottom[row] + (row_heights[row] * scale - view_height) / 2.0
        views.append(view_record(key, left, bottom, view_width, view_height))
    title_box = {
        "left": sheet_width - margin_m - title_block_width_m,
        "bottom": margin_m,
        "right": sheet_width - margin_m,
        "top": margin_m + title_block_height_m,
    }
    return {
        "status": "pass",
        "paper_size": paper_size,
        "projection": projection,
        "requested_views": requested,
        "gap_m": gap_m,
        "annotation_clearance_m": annotation_clearance_m,
        "sheet": {"width_m": sheet_width, "height_m": sheet_height},
        "working_area": {"left": working_left, "bottom": working_bottom, "right": working_right, "top": working_top},
        "title_block_box": title_box,
        "scale": scale,
        "scale_ratio": list(_scale_ratio(scale)),
        "views": views,
        "manual_review_required": True,
    }


def _scale_ratio(scale):
    """@brief 将浮点比例转换为 SolidWorks 可接受的整数比。"""
    ratio = Fraction(float(scale)).limit_denominator(1000)
    return ratio.numerator, ratio.denominator


def _apply_view_layout(view, item, numerator, denominator) -> dict:
    """@brief 将已创建视图移动到规划中心并设置独立比例。"""
    center = [float(item["center"][0]), float(item["center"][1])]
    if hasattr(view, "UseParentScale"):
        view.UseParentScale = False
    if hasattr(view, "UseSheetScale"):
        view.UseSheetScale = 0  # swView 使用独立比例，避免首次保存时模板自动比例改变视图。
    if hasattr(view, "PositionLocked"):
        view.PositionLocked = False
    view.ScaleRatio = (int(numerator), int(denominator))
    actual_scale = _as_sequence(_safe_member(view, "ScaleRatio", default=[]))
    if actual_scale != [int(numerator), int(denominator)]:
        view.ScaleRatio = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(numerator), float(denominator)])
        actual_scale = _as_sequence(_safe_member(view, "ScaleRatio", default=[]))
    if len(actual_scale) != 2 or abs(actual_scale[0] / actual_scale[1] - numerator / denominator) > 1e-8:
        raise RuntimeError("标准视图实际比例与计划不一致")
    position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, center)
    method = getattr(view, "SetViewPosition", None)
    if method is not None:
        moved = bool(get_com_member(view, "SetViewPosition", position, False))
        if not moved:
            raise RuntimeError(f"SetViewPosition 返回失败: {center}")
    else:
        view.Position = position
    actual_position = _view_position(view)
    position_verified = bool(
        actual_position
        and abs(actual_position[0] - center[0]) <= 1e-5
        and abs(actual_position[1] - center[1]) <= 1e-5
    )
    if not position_verified:
        raise RuntimeError(f"视图位置回读不一致: requested={center}, actual={actual_position}")
    return {
        "name": item["name"],
        "actual_name": str(_safe_member(view, "Name", default="")),
        "orientation": str(_safe_member(view, "GetOrientationName", default="")),
        "center": center,
        "actual_center": list(actual_position),
        "position_verified": True,
        "scale_ratio": [int(numerator), int(denominator)],
    }


def _normalise_orientation(value):
    """@brief 将 SolidWorks 标准视图方向统一为 front/top/bottom/left/right/isometric 键。"""
    compact = re.sub(r"[^a-z\u4e00-\u9fff]", "", str(value or "").casefold())
    aliases = {
        "front": "front",
        "top": "top",
        "bottom": "bottom",
        "left": "left",
        "right": "right",
        "isometric": "isometric",
        "frontview": "front",
        "topview": "top",
        "bottomview": "bottom",
        "leftview": "left",
        "rightview": "right",
        "isometricview": "isometric",
        "前视": "front",
        "主视": "front",
        "上视": "top",
        "俯视": "top",
        "仰视": "bottom",
        "下视": "bottom",
        "左视": "left",
        "右视": "right",
        "轴测": "isometric",
        "等轴测": "isometric",
    }
    return aliases.get(compact)


def _view_position(view):
    """@brief 读取工程图视图中心位置。"""
    values = _as_sequence(_safe_member(view, "Position", default=[]))
    try:
        if len(values) < 2:
            return None
        return float(values[0]), float(values[1])
    except (IndexError, TypeError, ValueError):
        return None


def _set_view_center(view, center) -> list[float]:
    """@brief 移动视图并回读中心点，供真实包围盒二次排布复用。"""
    target = [float(center[0]), float(center[1])]
    position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, target)
    method = getattr(view, "SetViewPosition", None)
    if method is not None:
        moved = bool(get_com_member(view, "SetViewPosition", position, False))
        if not moved:
            raise RuntimeError(f"SetViewPosition 返回失败: {target}")
    else:
        view.Position = position
    actual = _view_position(view)
    if actual is None or abs(actual[0] - target[0]) > 1e-5 or abs(actual[1] - target[1]) > 1e-5:
        raise RuntimeError(f"视图位置回读不一致: requested={target}, actual={actual}")
    return [float(actual[0]), float(actual[1])]


def _refine_standard_view_spacing(view_objects, view_records, projection, gap_m=0.018) -> dict:
    """@brief 根据 SolidWorks 实际视图边界消除投影视图之间的确认重叠。"""
    aligned = {"front", "top", "bottom", "left", "right"}
    present = aligned & set(view_objects)
    if "front" not in present:
        return {"status": "review_required", "method": "native_outline", "adjustments": [], "error_code": "DRAWING_VIEW_OUTLINES_INCOMPLETE"}
    boxes = {key: _normalise_box(_safe_member(view_objects[key], "GetOutline")) for key in present}
    if any(box is None for box in boxes.values()):
        return {"status": "review_required", "method": "native_outline", "adjustments": [], "error_code": "DRAWING_VIEW_OUTLINES_INCOMPLETE"}
    try:
        gap = max(0.001, float(gap_m))
    except (TypeError, ValueError):
        gap = 0.018
    records = {item["name"]: item for item in view_records}
    names = {key: VIEW_ORIENTATION_NAMES[key] for key in present}
    adjustments = []

    def move_if_needed(axis, key, target_value):
        current_box = boxes[key]
        current_center = _view_position(view_objects[key])
        if current_center is None:
            return
        delta = float(target_value) - current_center[axis]
        if abs(delta) <= 1e-7:
            return
        new_center = list(current_center)
        new_center[axis] = float(target_value)
        actual_center = _set_view_center(view_objects[key], new_center)
        moved_box = _normalise_box(_safe_member(view_objects[key], "GetOutline"))
        boxes[key] = moved_box or current_box
        record = records.get(names[key])
        if record is not None:
            record["center"] = list(actual_center)
            record["actual_center"] = list(actual_center)
            record["layout_refined_from_native_outline"] = True
        adjustments.append({"view": names[key], "axis": "x" if axis == 0 else "y", "delta_m": delta, "center": list(actual_center)})

    front = boxes["front"]
    for key in ("right", "left"):
        if key not in boxes:
            continue
        width = boxes[key]["right"] - boxes[key]["left"]
        if projection == "first_angle":
            target_x = front["left"] - gap - width / 2.0 if key == "right" else front["right"] + gap + width / 2.0
        else:
            target_x = front["right"] + gap + width / 2.0 if key == "right" else front["left"] - gap - width / 2.0
        move_if_needed(0, key, target_x)
    for key in ("top", "bottom"):
        if key not in boxes:
            continue
        height = boxes[key]["top"] - boxes[key]["bottom"]
        if projection == "first_angle":
            target_y = front["bottom"] - gap - height / 2.0 if key == "top" else front["top"] + gap + height / 2.0
        else:
            target_y = front["top"] + gap + height / 2.0 if key == "top" else front["bottom"] - gap - height / 2.0
        move_if_needed(1, key, target_y)
    return {
        "status": "pass",
        "method": "native_outline",
        "projection": projection,
        "gap_m": gap,
        "adjustments": adjustments,
        "error_code": None,
        "manual_review_required": True,
    }


def _collect_drawing_views(drawing_model):
    """@brief 同时尝试 Sheet.GetViews 与 GetFirstView 链读取真实模型视图。"""
    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
    if len(views) >= 3:
        return views
    traversed = []
    sheet_view = _safe_member(drawing_model, "GetFirstView")
    current = _safe_member(sheet_view, "GetNextView")
    guard = 0
    while current is not None and guard < 1000:
        traversed.append(current)
        current = _safe_member(current, "GetNextView")
        guard += 1
    return traversed if len(traversed) >= len(views) else views


def _map_native_standard_views(views):
    """@brief 依据方向名及与主视图的轴对齐关系识别第一角/第三角三视图。"""
    by_orientation = {}
    diagnostics = []
    for view in views:
        orientation_name = str(_safe_member(view, "GetOrientationName", default=""))
        orientation = _normalise_orientation(orientation_name)
        base_view = _safe_member(view, "GetBaseView")
        position = _view_position(view)
        diagnostics.append({
            "name": str(_safe_member(view, "Name", default="")),
            "orientation": orientation_name,
            "position": list(position) if position else None,
            "has_base_view": base_view is not None,
            "referenced_model": str(_safe_member(view, "GetReferencedModelName", default="")),
        })
        if orientation and orientation not in by_orientation:
            by_orientation[orientation] = view
    mapping = dict(by_orientation)
    if {"front", "top", "right"} <= set(mapping):
        return mapping, diagnostics, "orientation_name"

    positioned = [(view, _view_position(view), _safe_member(view, "GetBaseView")) for view in views]
    positioned = [item for item in positioned if item[1] is not None]
    if len(positioned) >= 2:
        front = next((item for item in positioned if item[0] is mapping.get("front")), None)
        if front is None:
            base_candidates = [item for item in positioned if item[2] is None]
            front = min(base_candidates or positioned, key=lambda item: item[1][0] + item[1][1])
            mapping.setdefault("front", front[0])
        used = set(map(id, mapping.values()))
        remaining = [item for item in positioned if id(item[0]) not in used]
        # 第一角俯视图在下、右视图在左；不能以最大 y/x 判定方向，只凭与主视图的轴对齐关系。
        tops = [item for item in remaining if abs(item[1][0] - front[1][0]) <= 1e-5 and abs(item[1][1] - front[1][1]) > 1e-5]
        rights = [item for item in remaining if abs(item[1][1] - front[1][1]) <= 1e-5 and abs(item[1][0] - front[1][0]) > 1e-5]
        filled = False
        if "top" not in mapping and len(tops) == 1:
            mapping["top"] = tops[0][0]
            filled = True
        if "right" not in mapping and len(rights) == 1:
            mapping["right"] = rights[0][0]
            filled = True
        if filled:
            return mapping, diagnostics, "base_and_position"
    return mapping, diagnostics, "orientation_name" if mapping else "unresolved"


def _map_standard_views_from_sheet_views(sheet_views):
    """@brief 优先回读自动主视的关联投影，再按模型方向和图纸位置识别其他标准视图。"""
    from scripts.sw_drawing_views import STANDARD_ROLES

    standard_views = [
        view for view in sheet_views
        if _safe_member(view, "Type", default=None) not in (2, 3)
    ]
    by_name = {_safe_member(view, "Name"): view for view in standard_views}
    named = {role: by_name[name] for role, name in STANDARD_ROLES.items() if name in by_name}
    if len(named) == len(standard_views) and _safe_member(named.get("front"), "Type") == 7 and all(
        _safe_member(named[role], "Type") == 4
        and _safe_member(_safe_member(named[role], "GetBaseView"), "Name") == STANDARD_ROLES["front"]
        for role in named.keys() - {"front", "isometric"}
    ):
        return named, [], "linked_standard_views"
    return _map_native_standard_views(standard_views)


def _create_oriented_standard_views(drawing_model, source_path, layout, main_view_selection):
    """以选出的主视方向建立实际的原生投影视图。"""
    from scripts.sw_drawing_views import STANDARD_ROLES, verify_projected_views

    items = {_normalise_orientation(item["name"]): item for item in layout["views"]}
    numerator, denominator = layout["scale_ratio"]
    name = main_view_selection["selected"]["modelViewName"]
    center = items["front"]["center"]
    front = get_com_member(drawing_model, "CreateDrawViewFromModelView3", source_path, name, *center, 0.0)
    if front is None or not get_com_member(front, "SetName2", STANDARD_ROLES["front"]):
        raise RuntimeError("无法以选中的模型方向创建主视图")
    if not get_com_member(front, "SetDisplayMode3", False, 2, False, True):
        raise RuntimeError("无法设置主视图消隐线模式")
    objects = {"front": front}
    records = [_apply_view_layout(front, items["front"], numerator, denominator)]
    extension = get_com_member(drawing_model, "Extension")
    for role, item in items.items():
        if role == "front":
            continue
        get_com_member(drawing_model, "ClearSelection2", True)
        if role == "isometric":
            view, _ = _create_named_model_view(drawing_model, source_path, item)
        else:
            front_name = STANDARD_ROLES["front"]
            if not get_com_member(drawing_model, "ActivateView", front_name) or not get_com_member(
                extension, "SelectByID2", front_name, "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, create_empty_dispatch_variant(), 0,
            ):
                raise RuntimeError("不能激活并选中主视图")
            view = get_com_member(drawing_model, "CreateUnfoldedViewAt3", *item["center"], 0.0, False)
        if view is None or not get_com_member(view, "SetName2", STANDARD_ROLES[role]):
            raise RuntimeError(f"无法创建 {role} 原生视图")
        objects[role] = view
        records.append(_apply_view_layout(view, item, numerator, denominator))
    get_com_member(drawing_model, "ClearSelection2", True)
    get_com_member(drawing_model, "ForceRebuild3", False)
    spacing = _refine_standard_view_spacing(objects, records, layout["projection"], gap_m=layout["gap_m"])
    if "isometric" in objects:
        _refine_isometric_position(objects, records, layout)
    verify_projected_views(objects, main_view_selection, layout["projection"])
    return {"status": "pass", "views": records, "backend": "oriented_native_projection", "spacing": spacing,
            "manual_review_required": True}


def _create_named_model_view(drawing_model, part_path, item):
    view_key = item.get("view_key") or _normalise_orientation(item["name"])
    attempted = []
    for name in dict.fromkeys((item["name"], *VIEW_CREATE_NAME_ALIASES.get(view_key, ()))):
        attempted.append(name)
        view = drawing_model.CreateDrawViewFromModelView3(part_path, name, *item["center"], 0)
        if view is not None:
            return view, attempted
    return None, attempted


def create_adaptive_standard_views(drawing_model, part_path, layout) -> dict:
    """@brief 按预先计算的布局创建请求的标准视图（含轴测，可选任意投影视图子集）。"""
    created = []
    view_objects = {}
    numerator, denominator = layout.get("scale_ratio") or _scale_ratio(layout["scale"])
    requested_keys = [item.get("view_key") or _normalise_orientation(item["name"]) for item in layout.get("views", [])]
    # CreateDrawViewFromModelView3 在中文界面只接受本地化视图名，按候选名逐个回退。
    # 原生三视图回退只能覆盖前/俯/右；其它视图集必须由逐视图 API 创建。
    native_fallback_supported = set(requested_keys) <= {"front", "top", "right"}
    for item in layout.get("views", []):
        view, attempted = _create_named_model_view(drawing_model, part_path, item)
        if view is None:
            if not created and native_fallback_supported:
                projection = str(layout.get("projection", "third_angle")).lower()
                # 部分 SolidWorks 版本（包括当前 SW2026 COM 代理）没有
                # CreateFirstAngleViews2。先用可用的原生三视图 API 建立视图，
                # 再按 DrawingSpec 的第一角/第三角布局重新定位并回读位置。
                method_candidates = (
                    ("CreateFirstAngleViews2", "Create3rdAngleViews2")
                    if projection == "first_angle"
                    else ("Create3rdAngleViews2",)
                )
                native_created = False
                method_name = None
                for candidate in method_candidates:
                    if bool(_safe_member(drawing_model, candidate, str(part_path), default=False)):
                        native_created = True
                        method_name = candidate
                        break
                if native_created:
                    _safe_member(drawing_model, "ForceRebuild3", False)
                    _safe_member(drawing_model, "GraphicsRedraw2")
                    native_views = _collect_drawing_views(drawing_model)
                    by_orientation, diagnostics, mapping_method = _map_native_standard_views(native_views)
                    expected = {key: VIEW_ORIENTATION_NAMES[key] for key in requested_keys}
                    if set(by_orientation) >= set(expected):
                        layout_by_name = {entry["name"]: entry for entry in layout.get("views", [])}
                        try:
                            for orientation in [key for key in VIEW_KEYS if key in expected]:
                                view_objects[orientation] = by_orientation[orientation]
                                created.append(
                                    _apply_view_layout(
                                        by_orientation[orientation],
                                        layout_by_name[expected[orientation]],
                                        numerator,
                                        denominator,
                                    )
                                )
                        except Exception as exc:
                            return {
                                "status": "failed",
                                "stage": "layout",
                                "backend": f"native_{projection}",
                                "views": created,
                                "native_view_diagnostics": diagnostics,
                                "retryable": True,
                                "error_code": "DRAWING_VIEW_POSITION_FAILED",
                                "error": str(exc),
                            }
                        refinement = _refine_standard_view_spacing(
                            view_objects,
                            created,
                            projection,
                            layout.get("gap_m", 0.018),
                        )
                        backend = (
                            "native_3rd_angle"
                            if projection == "third_angle"
                            else "native_first_angle"
                            if method_name == "CreateFirstAngleViews2"
                            else "native_first_angle_via_3rd_angle"
                        )
                        return {
                            "status": "pass",
                            "stage": "create",
                            "backend": backend,
                            "creation_method": method_name,
                            "mapping_method": mapping_method,
                            "native_view_diagnostics": diagnostics,
                            "layout_refinement": refinement,
                            "views": created,
                            "view_count": len(created),
                            "retryable": False,
                            "error_code": None,
                            "manual_review_required": True,
                        }
                    return {
                        "status": "failed",
                        "stage": "map",
                        "backend": f"native_{projection}",
                        "views": [],
                        "orientations_found": sorted(by_orientation),
                        "mapping_method": mapping_method,
                        "native_view_diagnostics": diagnostics,
                        "retryable": True,
                        "error_code": "DRAWING_VIEW_ORIENTATION_MAP_FAILED",
                    }
            return {
                "status": "failed",
                "stage": "create",
                "views": created,
                "attempted_names": attempted,
                "retryable": True,
                "error_code": "DRAWING_VIEW_CREATE_FAILED",
            }
        try:
            orientation = _normalise_orientation(item["name"])
            if orientation:
                view_objects[orientation] = view
            created.append(_apply_view_layout(view, item, numerator, denominator))
        except Exception as exc:
            return {
                "status": "failed",
                "stage": "layout",
                "backend": "individual_model_views",
                "views": created,
                "retryable": True,
                "error_code": "DRAWING_VIEW_POSITION_FAILED",
                "error": str(exc),
            }
    refinement = _refine_standard_view_spacing(
        view_objects,
        created,
        str(layout.get("projection", "third_angle")).lower(),
        layout.get("gap_m", 0.018),
    )
    return {
        "status": "pass",
        "stage": "create",
        "backend": "individual_model_views",
        "views": created,
        "layout_refinement": refinement,
        "view_count": len(created),
        "retryable": False,
        "error_code": None,
        "manual_review_required": True,
    }


def create_standard_views(drawing_model, part_path):
    """
    创建标准三视图（第三角投影法）

    参数:
        drawing_model: IDrawingDoc
        part_path: 零件文件路径
    """
    return drawing_model.Create3rdAngleViews2(part_path)


def create_standard_views_with_projection(drawing_model, part_path, projection="first_angle"):
    """@brief 按指定投影法创建原生三视图并返回明确失败状态。"""
    projection = str(projection).lower()
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection 必须是 first_angle 或 third_angle")
    method_name = "CreateFirstAngleViews2" if projection == "first_angle" else "Create3rdAngleViews2"
    method = getattr(drawing_model, method_name, None)
    if method is None:
        return {
            "status": "blocked",
            "projection": projection,
            "method": method_name,
            "error_code": "DRAWING_PROJECTION_API_UNAVAILABLE",
            "manual_review_required": True,
        }
    created = bool(method(part_path))
    return {
        "status": "pass" if created else "failed",
        "projection": projection,
        "method": method_name,
        "created": created,
        "error_code": None if created else "DRAWING_STANDARD_VIEWS_CREATE_FAILED",
        "manual_review_required": True,
    }


def add_view(drawing_model, part_path, view_name, x, y, scale=None):
    """
    添加单个视图

    参数:
        view_name: 视图方向名称
            "*Front", "*Back", "*Top", "*Bottom",
            "*Left", "*Right", "*Isometric",
            "*Trimetric", "*Dimetric"
        x, y: 视图放置位置（米）
        scale: 视图比例（如 0.5 表示 1:2），None 使用图纸默认
    """
    view = drawing_model.CreateDrawViewFromModelView3(
        part_path, view_name, x, y, 0
    )
    if view and scale:
        view.ScaleRatio = (1.0, 1.0 / scale)
    return view


def add_section_view(drawing_model, x, y, label="A", *, options=0):
    """@brief 在已选中的剖切线上创建剖视图；未选中剖切线时 SolidWorks 返回 None。"""
    return drawing_model.CreateSectionViewAt5(float(x), float(y), 0.0, str(label), int(options), None, 0.0)


def add_detail_view(drawing_model, x, y, *, label="A", scale=(2.0, 1.0), style=0, show_type=1, shape_intensity=1):
    """@brief 在已选中的局部圆上创建局部放大视图。

    SolidWorks API 实际签名为 12 参数；历史封装只传了 7 个，Scale2 落到 0 必然失败。
    """
    return drawing_model.CreateDetailViewAt4(
        float(x), float(y), 0.0, int(style), float(scale[0]), float(scale[1]), str(label),
        int(show_type), True, False, False, int(shape_intensity),
    )


def _start_view_sketch(drawing_model, base_view_name):
    """@brief 激活基础视图并进入视图自带草图。

    SW2026 真机：SelectByID2(DRAWINGVIEW)+InsertSketch 会新建图纸级草图，
    剖切线因此不被识别；必须用 ActivateView 激活视图，InsertSketch 才会
    进入视图自有草图（IView::GetSketch）。
    """
    try:
        drawing_model.ClearSelection2(True)
    except Exception:
        pass
    if not get_com_member(drawing_model, "ActivateView", str(base_view_name)):
        extension = get_com_member(drawing_model, "Extension")
        callout = create_empty_dispatch_variant()
        if not get_com_member(
            extension, "SelectByID2", str(base_view_name), "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, callout, 0
        ):
            raise RuntimeError(f"不能激活基础视图: {base_view_name}")
    sketch_manager = get_com_member(drawing_model, "SketchManager")
    # SW2026 真机 InsertSketch 成功时返回 None 而不是 True，不能按真值判断。
    result = get_com_member(sketch_manager, "InsertSketch", True)
    if result is False or _safe_member(sketch_manager, "ActiveSketch") is None:
        raise RuntimeError("无法在基础视图上进入草图")
    return sketch_manager


def _finish_view_sketch(drawing_model, sketch_manager):
    """@brief 退出视图草图并返回草图名。"""
    sketch = _safe_member(sketch_manager, "ActiveSketch")
    # SW2026 草图对象没有 GetName 返回值，Name 属性可用（如“草图1”）。
    sketch_name = str(_safe_member(sketch, "Name", default="") or "")
    if get_com_member(sketch_manager, "InsertSketch", True) is False:
        raise RuntimeError("退出剖切/局部草图失败")
    return sketch_name


def _select_sketch_entity(drawing_model, entity):
    """@brief 用实体对象自身选中剖切线/局部圆。

    退出视图草图后 SolidWorks 会自动选中父视图；SelectByID2 对视图草图内的
    线段无效（返回 False 且选择不变），必须清空选择后用实体自身的 Select4。
    """
    try:
        drawing_model.ClearSelection2(True)
    except Exception:
        pass
    if not get_com_member(entity, "Select4", False, create_empty_dispatch_variant()):
        raise RuntimeError("剖切/局部草图实体未被选中")


def _verify_drawing_view_type(view, expected_type, label):
    """@brief 回读视图类型，避免把失败创建当成剖视/局部视图。"""
    actual = get_com_member(view, "Type")
    if actual is not None and int(actual) != int(expected_type):
        raise RuntimeError(f"{label} 实际类型 {actual} 与期望 {expected_type} 不一致")


def create_section_view(drawing_model, base_view_name, line_m, *, position_m, label="A", flip=False, not_aligned=False):
    """@brief 在基础视图上绘制剖切线并创建原生剖视图。

    line_m 是视图局部米制坐标（原点=视图中心，SW2026 实测）；position_m 是图纸坐标。
    """
    try:
        x1, y1, x2, y2 = (float(value) for value in line_m)
        px, py = (float(value) for value in position_m)
    except (TypeError, ValueError) as exc:
        raise ValueError("剖切线/剖视图位置必须是米制数值") from exc
    if math.isclose(x1, x2, abs_tol=1e-12) and math.isclose(y1, y2, abs_tol=1e-12):
        raise ValueError("剖切线长度不能为零")
    sketch_manager = _start_view_sketch(drawing_model, base_view_name)
    try:
        segment = get_com_member(sketch_manager, "CreateLine", x1, y1, 0.0, x2, y2, 0.0)
        if segment is None:
            raise RuntimeError("剖切线草图创建失败")
    finally:
        _finish_view_sketch(drawing_model, sketch_manager)
    _select_sketch_entity(drawing_model, segment)
    options = (4 if flip else 0) | (1 if not_aligned else 0)
    view = add_section_view(drawing_model, px, py, label=label, options=options)
    if view is None:
        raise RuntimeError("剖视图创建失败：剖切线未被识别")
    _verify_drawing_view_type(view, 2, "剖视图")
    return view


def create_detail_view(drawing_model, base_view_name, center_m, radius_m, *, position_m, label="A", scale=(2.0, 1.0), style=0, show_type=1):
    """@brief 在基础视图上绘制局部圆并创建原生局部放大视图。

    center_m 是视图局部米制坐标（原点=视图中心）；position_m 是图纸坐标。
    """
    try:
        cx, cy = (float(value) for value in center_m)
        px, py = (float(value) for value in position_m)
        radius = float(radius_m)
        numerator, denominator = (float(value) for value in scale)
    except (TypeError, ValueError) as exc:
        raise ValueError("局部视图位置/半径/比例必须是数值") from exc
    if radius <= 0 or numerator <= 0 or denominator <= 0:
        raise ValueError("局部圆半径和比例必须为正数")
    sketch_manager = _start_view_sketch(drawing_model, base_view_name)
    try:
        circle = get_com_member(sketch_manager, "CreateCircleByRadius", cx, cy, 0.0, radius)
        if circle is None:
            raise RuntimeError("局部放大圆草图创建失败")
    finally:
        _finish_view_sketch(drawing_model, sketch_manager)
    _select_sketch_entity(drawing_model, circle)
    view = add_detail_view(drawing_model, px, py, label=label, scale=(numerator, denominator), style=style, show_type=show_type)
    if view is None:
        raise RuntimeError("局部视图创建失败：局部圆未被识别")
    _verify_drawing_view_type(view, 3, "局部视图")
    return view


def insert_dimensions(drawing_model, view=None):
    """
    自动标注尺寸（模型项目）

    参数:
        view: 目标视图对象，None 则标注所有视图
    """
    # SolidWorks 2024 新增 InsertModelAnnotations4，返回实际插入的 IAnnotation
    # 数组；旧版/动态代理仍可能只有 InsertModelAnnotations3。优先使用 4，
    # 再回退到 3，避免把“方法返回 True”误当成已经插入尺寸。
    # SW2024 swInsertAnnotation_e：32768=标记为工程图的模型尺寸。
    # 8 是通用尺寸类型、524288 是未标记尺寸；本机 SW2024 对二者组合静默
    # 返回 None，而 32768 会返回真实 IAnnotation 数组。
    args4 = (
        0,          # swImportModelItemsFromEntireModel
        32768,      # swInsertDimensionsMarkedForDrawing
        True, False, False, False,
        False, False,
    )
    args3 = args4[:6]
    # 官方 API 示例要求先激活一个工程图视图；未激活时 SW2024 会静默返回空结果。
    try:
        sheet = _safe_member(drawing_model, "GetCurrentSheet")
        views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
        if views:
            # 三视图第一个通常是前视图；通过对象 Name 读取失败时使用已知顺序，
            # 但仍要求 SelectByID2/ActivateView 真正返回成功。
            first_view = views[0]
            name = _safe_member(first_view, "Name", default="")
            if name:
                extension = getattr(drawing_model, "Extension", None)
                if extension is not None:
                    get_com_member(
                        extension, "SelectByID2",
                        name, "DRAWINGVIEW", 0, 0, 0, False, 0,
                        create_empty_dispatch_variant(), 0,
                    )
                get_com_member(drawing_model, "ActivateView", name)
    except Exception:
        # 激活失败仍继续尝试，让结构复核决定是否有真实尺寸证据。
        pass
    owners = (drawing_model, getattr(drawing_model, "Extension", None))
    for owner in owners:
        if owner is None:
            continue
        try:
            method4 = getattr(owner, "InsertModelAnnotations4", None)
            if method4 is not None:
                inserted = get_com_member(owner, "InsertModelAnnotations4", *args4)
                if inserted is not None:
                    return inserted
            method3 = getattr(owner, "InsertModelAnnotations3", None)
            if method3 is not None:
                return get_com_member(owner, "InsertModelAnnotations3", *args3)
        except (AttributeError, TypeError, pythoncom.com_error):
            continue
    # 新建三视图后 SW2024 有时尚未建立可导入的视图缓存；强制重建后仅重试
    # 一次。使用“标记为工程图”与消重语义，不会靠重复调用制造重复尺寸。
    try:
        get_com_member(drawing_model, "ForceRebuild3", False)
        get_com_member(drawing_model, "GraphicsRedraw2")
        for owner in owners:
            if owner is not None and getattr(owner, "InsertModelAnnotations4", None) is not None:
                inserted = get_com_member(owner, "InsertModelAnnotations4", *args4)
                if inserted is not None:
                    return inserted
    except (AttributeError, TypeError, pythoncom.com_error):
        pass
    # 调用方可以继续做结构复核，但必须把缺少真实尺寸证据显示为 warning。
    return False


def _note_text(note):
    """@brief 读取 INote 的实际文字，兼容动态 COM 未公开成员名称的情况。"""
    text = _safe_member(note, "GetText")
    if isinstance(text, str):
        return text
    ole_object = getattr(note, "_oleobj_", None)
    if ole_object is None:
        return ""
    try:
        # SW2026 sldworks.tlb: INote.GetText 的 DISPID 为 2，返回 BSTR。
        return str(ole_object.InvokeTypes(2, 0, 1, (8, 0), ()) or "")
    except Exception:
        return ""


def _note_annotation(note):
    """@brief 获取 INote 对应的 IAnnotation；动态 COM 不公开该成员时按类型库调用。"""
    annotation = _safe_member(note, "GetAnnotation")
    if annotation is not None:
        return annotation
    ole_object = getattr(note, "_oleobj_", None)
    if ole_object is None:
        return None
    try:
        # SW2026 sldworks.tlb: INote.GetAnnotation 的 DISPID 为 85。
        from win32com.client.dynamic import Dispatch

        return Dispatch(ole_object.InvokeTypes(85, 0, 1, (9, 0), ()))
    except Exception:
        return None


def _set_annotation_position(annotation, x, y, z=0.0):
    """@brief 设置 IAnnotation 的图纸坐标，返回 SolidWorks 的布尔结果。"""
    try:
        result = get_com_member(annotation, "SetPosition2", x, y, z)
        if isinstance(result, bool):
            return result
    except Exception:
        pass
    ole_object = getattr(annotation, "_oleobj_", None)
    if ole_object is None:
        return False
    try:
        # SW2026 sldworks.tlb: IAnnotation.SetPosition2 的 DISPID 为 91。
        return bool(ole_object.InvokeTypes(91, 0, 1, (11, 0), ((5, 1), (5, 1), (5, 1)), x, y, z))
    except Exception:
        return False


def _annotation_position(annotation):
    """@brief 回读 IAnnotation 图纸坐标，坐标不可用时返回 None。"""
    position = _safe_member(annotation, "GetPosition")
    values = _as_sequence(position)
    try:
        x, y = float(values[0]), float(values[1])
    except (IndexError, TypeError, ValueError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return [x, y, float(values[2]) if len(values) > 2 else 0.0]


def _note_box(note, annotation):
    """@brief 优先读取 INote 的图纸空间范围；没有时退回通用注释边界。"""
    extent = _safe_member(note, "GetExtent")
    if extent is None:
        ole_object = getattr(note, "_oleobj_", None)
        if ole_object is not None:
            try:
                # SW2026 sldworks.tlb: INote.GetExtent 的 DISPID 为 22。
                extent = ole_object.InvokeTypes(22, 0, 1, (12, 0), ())
            except Exception:
                extent = None
    return _normalise_box(extent) or _annotation_box(annotation)


def _note_evidence(note):
    """@brief 收集注释的文字、位置和边界，作为工程图结构证据。"""
    annotation = _note_annotation(note)
    return {
        "text": _note_text(note),
        "position_m": _annotation_position(annotation),
        "box": _note_box(note, annotation),
    }


def add_note(drawing_model, x, y, text):
    """@brief 创建并验证工程图文字注释。

    @param drawing_model SolidWorks IModelDoc2 工程图对象。
    @param x 注释锚点 X 坐标（米）。
    @param y 注释锚点 Y 坐标（米）。
    @param text 需要写入图纸的非空文字。
    @return 包含 COM 回读文字、坐标和边界的可审计结果。
    """
    expected_text = str(text)
    if not expected_text.strip() or not all(math.isfinite(float(value)) for value in (x, y)):
        return {
            "text": expected_text,
            "created": False,
            "status": "failed",
            "error_code": "DRAWING_NOTE_INPUT_INVALID",
        }
    note = _safe_member(drawing_model, "InsertNote", expected_text)
    if note is None:
        return {
            "text": expected_text,
            "created": False,
            "status": "failed",
            "error_code": "DRAWING_NOTE_INSERT_FAILED",
        }
    annotation = _note_annotation(note)
    positioned = _set_annotation_position(annotation, float(x), float(y)) if annotation is not None else False
    if positioned:
        # 刷新文字与坐标；边界仍必须在视图重枚举后的结构审查阶段读取。
        _safe_member(drawing_model, "ForceRebuild3", False)
    evidence = _note_evidence(note)
    position = evidence.get("position_m") or []
    text_matches = evidence.get("text") == expected_text
    position_matches = (
        len(position) >= 2
        and math.isclose(position[0], float(x), abs_tol=1e-6)
        and math.isclose(position[1], float(y), abs_tol=1e-6)
    )
    verified = bool(positioned and text_matches and position_matches)
    return {
        "text": expected_text,
        "created": True,
        "position_requested_m": [float(x), float(y), 0.0],
        "positioned": positioned,
        "text_evidence": evidence.get("text"),
        "position_evidence_m": position,
        "box": None,
        "box_source": "deferred_to_structure_inspection",
        "verified": verified,
        "status": "pass" if verified else "failed",
        "error_code": None if verified else "DRAWING_NOTE_COM_EVIDENCE_MISSING",
    }


def insert_bom_table(drawing_model, template_path, x, y, bom_type=1, config_name=""):
    """
    插入 BOM 表

    参数:
        template_path: BOM 模板路径（.sldbomtbt）
        x, y: 表格放置位置（米）
        bom_type: 1=顶层, 2=仅零件, 3=缩进
        config_name: 配置名称
    """
    return drawing_model.InsertBomTable4(
        template_path, x, y, bom_type, config_name, "", False
    )


def set_sheet_format(drawing_model, format_path):
    """
    设置图纸格式（图框）

    参数:
        format_path: 图纸格式文件路径（.slddrt）
    """
    sheet = drawing_model.GetCurrentSheet()
    return sheet.SetTemplateName(format_path)


def add_sheet(drawing_model, paper_size=7, template_path="", first_angle=True):
    """
    添加新图纸

    参数:
        paper_size: 纸张大小
            0=A, 1=B, 2=C, 3=D, 4=E,
            5=A4, 6=A3, 7=A2, 8=A1, 9=A0
        template_path: 图纸格式模板路径
    """
    return drawing_model.NewSheet4(
        "", paper_size, 12, 1.0, 1.0, bool(first_angle), template_path, 0, 0, "", 0, 0, 0, 0, 0, 0
    )


def add_a3_sheet(drawing_model, template_candidates, *, require_gbt=True, projection="first_angle") -> dict:
    """@brief 选择本机 A3 图框并创建横向 A3 工程图页。"""
    selection = select_drawing_template(template_candidates, paper_size="A3", require_gbt=require_gbt)
    if selection["selected"] is None:
        return {
            **selection,
            "stage": "preflight",
            "retryable": True,
            "created": False,
        }
    created = bool(add_sheet(
        drawing_model,
        paper_size=PAPER_SIZES["A3"]["code"],
        template_path=selection["selected"],
        first_angle=str(projection).lower() == "first_angle",
    ))
    return {
        **selection,
        "status": "pass" if created else "failed",
        "stage": "create",
        "retryable": not created,
        "created": created,
        "projection": str(projection).lower(),
        "error_code": None if created else "DRAWING_A3_SHEET_CREATE_FAILED",
    }


def setup_current_sheet_as_a3(drawing_model, template_candidates, *, require_gbt=True, projection="first_angle") -> dict:
    """@brief 使用 IDrawingDoc.SetupSheet6 将当前页设置为横向 A3。"""
    selection = select_drawing_template(template_candidates, paper_size="A3", require_gbt=require_gbt)
    if selection["selected"] is None:
        return {
            **selection,
            "stage": "preflight",
            "retryable": True,
            "configured": False,
        }
    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    sheet_name = str(_safe_member(sheet, "GetName", default="") or "")
    if not sheet_name:
        return {
            **selection,
            "status": "blocked",
            "stage": "preflight",
            "retryable": True,
            "configured": False,
            "error_code": "DRAWING_CURRENT_SHEET_MISSING",
        }
    projection = str(projection).lower()
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection 必须是 first_angle 或 third_angle")
    try:
        configured = bool(get_com_member(
            drawing_model,
            "SetupSheet6",
            sheet_name,
            PAPER_SIZES["A3"]["code"],
            12,
            1.0,
            1.0,
            projection == "first_angle",
            selection["selected"],
            0.0,
            0.0,
            "",
            False,
            0.0,
            0.0,
            0.0,
            0.0,
            0,
            0,
        ))
    except Exception as exc:
        return {
            **selection,
            "status": "failed",
            "stage": "create",
            "retryable": True,
            "configured": False,
            "error_code": "DRAWING_A3_SETUP_FAILED",
            "error": str(exc),
        }
    return {
        **selection,
        "status": "pass" if configured else "failed",
        "stage": "create",
        "retryable": not configured,
        "configured": configured,
        "sheet_name": sheet_name,
        "projection": projection,
        "error_code": None if configured else "DRAWING_A3_SETUP_FAILED",
    }


def get_all_views(drawing_model):
    """获取当前图纸上的所有视图"""
    sheet = get_com_member(drawing_model, "GetCurrentSheet")
    views = get_com_member(sheet, "GetViews")
    result = []
    if views:
        for view in views:
            result.append({
                "name": view.Name,
                "type": view.Type,
                "scale": view.ScaleRatio,
            })
    return result


def _paper_size_from_template(template_path):
    """@brief 从模板文件名推断标准图幅；无法判断时返回 None。"""
    name = Path(str(template_path or "")).stem.upper()
    for paper_size in PAPER_SIZES:
        if re.search(rf"(?:^|[^A-Z0-9]){paper_size}(?:[^A-Z0-9]|$)", name):
            return paper_size
    return None


TABLE_ANNOTATION_KINDS = {
    0: "general",
    1: "hole_chart",
    2: "bom",
    3: "revision",
    4: "weldment_cut_list",
    5: "title_block",
    6: "general_tolerance",
}


def _table_cell_text(table, row, column):
    """@brief 按新版优先、旧版回退的顺序读取表格显示文字。"""
    for member, args in (
        ("DisplayedText2", (row, column, False)),
        ("DisplayedText", (row, column)),
        ("Text2", (row, column, False)),
        ("Text", (row, column)),
    ):
        value = _safe_member(table, member, *args, default=None)
        if value is not None:
            return str(value)
    return ""


def _table_evidence(table, sheet_name):
    """@brief 回读表格类型、数据行、单元格及 BOM 配置证据。"""
    table_type = _safe_member(table, "Type", default=None)
    try:
        normalized_type = int(table_type)
    except (TypeError, ValueError):
        normalized_type = table_type
    try:
        row_count = int(_safe_member(table, "RowCount", default=0) or 0)
        column_count = int(_safe_member(table, "ColumnCount", default=0) or 0)
    except (TypeError, ValueError):
        row_count, column_count = 0, 0
    cells = []
    if 0 < row_count <= 500 and 0 < column_count <= 100 and row_count * column_count <= 5000:
        cells = [
            [_table_cell_text(table, row, column) for column in range(column_count)]
            for row in range(row_count)
        ]
    configuration = ""
    if normalized_type == 2:
        bom_feature = _safe_member(table, "BomFeature", default=None)
        configuration = str(_safe_member(bom_feature, "Configuration", default="") or "")
    return {
        "sheet": str(sheet_name),
        "type": normalized_type,
        "kind": TABLE_ANNOTATION_KINDS.get(normalized_type, "unknown"),
        "title": str(_safe_member(table, "Title", default="") or ""),
        "row_count": row_count,
        "column_count": column_count,
        "configuration": configuration,
        "cells": cells,
        "box": _annotation_box(table),
    }


def _annotation_text_parts(annotation_owner):
    """@brief 回读专业标注的可见文字片段，保留原始顺序。"""
    try:
        count = int(_safe_member(annotation_owner, "GetTextCount", default=0) or 0)
    except (TypeError, ValueError):
        count = 0
    if not 0 <= count <= 1000:
        count = 0
    parts = []
    for index in range(count):
        text = str(_safe_member(annotation_owner, "GetTextAtIndex", index, default="") or "")
        if text:
            parts.append(text)
    return parts


def _professional_annotation_record(owner, kind, view_record):
    """@brief 构造带所属视图、文字和边界的专业标注证据。"""
    annotation = _safe_member(owner, "GetAnnotation")
    annotation_name = str(_safe_member(annotation, "GetName", default="") or "")
    from scripts.sw_drawing_native import describe_target
    return {
        "kind": kind,
        "sheet": view_record["sheet"],
        "view": view_record["name"],
        "semantic_view": view_record.get("semantic_view") or "",
        "text_parts": _annotation_text_parts(owner),
        "box": _annotation_box(owner),
        "id": annotation_name.removeprefix("CAD_ANN__") if annotation_name.startswith("CAD_ANN__") else None,
        "position_m": _safe_member(annotation, "GetPosition"),
        "target": describe_target(owner),
    }


def first_center_mark(view):
    """@brief 仅对缺失成员回退旧接口，真实调用错误继续向上传递。"""
    for name in ("GetFirstCenterMark2", "GetFirstCenterMark"):
        value = get_com_member(view, name, default=None)
        if value is not None:
            return value
    return None


def _view_center_marks(view):
    """@brief 遍历视图中心标记，并兼容 SW2025 SP1 之前的回读接口。"""
    current = first_center_mark(view)
    marks = []
    seen = set()
    while current is not None and len(marks) < 10000:
        identity = id(current)
        if identity in seen:
            break
        seen.add(identity)
        marks.append(current)
        current = _safe_member(current, "GetNext")
    if marks:
        return marks
    # GetCenterMarks 不能返回注解型中心标记，仅作为旧版本兼容回退。
    return _as_sequence(_safe_member(view, "GetCenterMarks", default=[]))


def _gtol_frame_records(owner, frame_count):
    """回读 2022+ XML 或旧格式框；框序号从 1 开始。"""
    records = []
    format_type = _safe_member(owner, "GetFormat", default=None)
    for index in range(1, frame_count + 1):
        if format_type == 2:
            frame = _safe_member(owner, "GetFrame", index, default=None)
            xml = _safe_member(frame, "GetSymbolXml", default="") if frame else ""
            item = {"index": index, "symbols": [], "values": []}
            if isinstance(xml, str) and xml and len(xml) <= 65536 and "<!" not in xml:
                try:
                    root = ET.fromstring(xml)
                    if root.tag == "GtolFrame":
                        item["xml"] = xml
                        item["symbols"] = [node.text for node in root.findall("./ToleranceSymbol") if node.text]
                        item["values"] = [node.text for node in root.findall("./ToleranceRangeInfo/PrimaryToleranceValue") if node.text]
                        item["values"] += [node.text for node in root.findall(".//DatumLetter") if node.text]
                    else:
                        item["xml_error"] = "invalid_xml"
                except ET.ParseError:
                    item["xml_error"] = "invalid_xml"
            elif xml:
                item["xml_error"] = "invalid_xml"
            records.append(item)
        elif format_type == 1:
            records.append({"index": index,
                            "symbols": _as_sequence(_safe_member(owner, "GetFrameSymbols3", index, default=[])),
                            "values": _as_sequence(_safe_member(owner, "GetFrameValues", index, default=[]))})
        else:
            records.append({"index": index, "symbols": [], "values": [], "error": "unknown_gtol_format"})
    return records


def _collect_view_professional_annotations(view, view_record):
    """@brief 使用 SW2026 Interop 已反射确认的 IView 回读接口收集专业标注。"""
    result = {
        "center_marks": [],
        "center_lines": [],
        "datum_tags": [],
        "geometric_tolerances": [],
        "surface_finish_symbols": [],
        "weld_symbols": [],
    }
    for owner in _view_center_marks(view):
        record = _professional_annotation_record(owner, "center_mark", view_record)
        record.update({
            "size_m": _safe_member(owner, "Size", default=None),
            "show_lines": _safe_member(owner, "ShowLines", default=None),
            "style": _safe_member(owner, "Style", default=None),
        })
        result["center_marks"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetCenterLines", default=[])):
        result["center_lines"].append(_professional_annotation_record(owner, "center_line", view_record))
    for owner in _as_sequence(_safe_member(view, "GetDatumTags", default=[])):
        record = _professional_annotation_record(owner, "datum", view_record)
        record["label"] = str(_safe_member(owner, "GetLabel", default="") or "")
        record["display_style"] = _safe_member(owner, "GetDisplayStyle")
        result["datum_tags"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetGTols", default=[])):
        record = _professional_annotation_record(owner, "geometric_tolerance", view_record)
        try:
            frame_count = int(_safe_member(owner, "GetFrameCount", default=0) or 0)
        except (TypeError, ValueError):
            frame_count = 0
        frame_count = frame_count if 0 <= frame_count <= 100 else 0
        record["datum_identifier"] = str(_safe_member(owner, "GetDatumIdentifier", default="") or "")
        record["frames"] = _gtol_frame_records(owner, frame_count)
        result["geometric_tolerances"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetSFSymbols", default=[])):
        record = _professional_annotation_record(owner, "surface_finish", view_record)
        record.update({
            "symbol_type": _safe_member(owner, "GetSymbolType", default=None),
            "symbol": _safe_member(owner, "GetSymbol", default=None),
            "direction_of_lay": _safe_member(owner, "GetDirectionOfLay", default=None),
        })
        result["surface_finish_symbols"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetWeldSymbols", default=[])):
        result["weld_symbols"].append(_professional_annotation_record(owner, "weld_symbol", view_record))
    return result


def inspect_drawing_structure(drawing_model, *, paper_size_hint=None, title_block_box=None) -> dict:
    """@brief 读取工程图结构并返回可审计报告，不修改文档。"""
    sheets = _as_sequence(_safe_member(drawing_model, "GetSheetNames", default=[]))
    if not sheets:
        current_sheet = _safe_member(drawing_model, "GetCurrentSheet")
        current_name = _safe_member(current_sheet, "GetName", default="")
        if current_name:
            sheets = [current_name]
    views = []
    dimensions = []
    notes = []
    tables = []
    professional_annotations = {
        "center_marks": [],
        "center_lines": [],
        "hole_callouts": [],
        "datum_tags": [],
        "geometric_tolerances": [],
        "surface_finish_symbols": [],
        "weld_symbols": [],
    }
    for sheet_name in sheets or [""]:
        sheet = _safe_member(drawing_model, "GetSheet", sheet_name) or _safe_member(drawing_model, "GetCurrentSheet")
        sheet_views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
        mapped_views, _, _ = _map_standard_views_from_sheet_views(sheet_views)
        semantic_by_object = {id(view): name for name, view in mapped_views.items()}
        semantic_by_name = {_safe_member(view, "Name"): name for name, view in mapped_views.items()}
        for view in sheet_views:
            view_record = {
                "sheet": str(sheet_name),
                "name": _safe_member(view, "Name", default=""),
                "type": _safe_member(view, "Type", default=None),
                "orientation": _safe_member(view, "GetOrientationName", default=""),
                "semantic_view": semantic_by_object.get(id(view), ""),
                "scale": _safe_member(view, "ScaleRatio", default=None),
                "box": _normalise_box(_safe_member(view, "GetOutline")),
            }
            if view_record["type"] in (2, 3):
                from scripts.sw_drawing_views import read_derived_view
                try:
                    evidence = read_derived_view(view)
                    evidence["parentRole"] = semantic_by_name.get(evidence["parentName"])
                    view_record.update(kind=evidence["kind"], label=evidence["label"], derivedView=evidence)
                except Exception as error:
                    view_record["derivedViewError"] = str(error)
            views.append(view_record)
            view_annotations = _collect_view_professional_annotations(view, view_record)
            for key, records in view_annotations.items():
                professional_annotations[key].extend(records)
            view_dimensions = _view_display_dimensions(view)
            for dimension in view_dimensions:
                native_box = _annotation_box(dimension)
                estimated_box_evidence = estimate_dimension_text_box(dimension) if native_box is None else None
                dimension_record = {
                    "sheet": str(sheet_name),
                    "view": _safe_member(view, "Name", default=""),
                    "semantic_view": view_record["semantic_view"],
                    "name": (
                        _safe_member(dimension, "Name", default="")
                        or _safe_member(dimension, "GetNameForSelection", default="")
                        or _safe_member(_safe_member(dimension, "GetDimension"), "FullName", default="")
                    ),
                    "type": _safe_member(dimension, "Type2", default=None),
                    "text": _safe_member(dimension, "GetText", 0, default=""),
                    "box": native_box or estimated_box_evidence.get("box"),
                    "box_source": "native" if native_box else estimated_box_evidence.get("source"),
                    "box_confidence": "high" if native_box else estimated_box_evidence.get("confidence"),
                    "box_evidence": {
                        "box": native_box,
                        "source": "native",
                        "confidence": "high",
                        "method": "annotation_get_box",
                    } if native_box else estimated_box_evidence,
                    "is_hole_callout": bool(_safe_member(dimension, "IsHoleCallout", default=False)),
                    "hole_callout_variables": [],
                }
                from scripts.sw_drawing_native import dimension_binding
                native_annotation = _safe_member(dimension, "GetAnnotation")
                dimension_record.update(dimension_binding(_safe_member(native_annotation, "GetName", default=""), dimension_record["type"]))
                native_dimension = _safe_member(dimension, "GetDimension2", 0)
                system_value = _safe_member(native_dimension, "SystemValue")
                dimension_record["value_mm"] = float(system_value) * 1000 if isinstance(system_value, (int, float)) and dimension_record["type"] != 3 else None
                dimension_record["value_degrees"] = math.degrees(system_value) if isinstance(system_value, (int, float)) and dimension_record["type"] == 3 else None
                dimension_record["basic"] = _safe_member(_safe_member(native_dimension, "Tolerance"), "Type") == 1
                dimension_record["prefix"] = _safe_member(dimension, "GetText", 1, default="")
                dimensions.append(dimension_record)
                if dimension_record["is_hole_callout"]:
                    from scripts.sw_drawing_hole_callout import read_callout_variables, read_wizard_callout
                    try:
                        evidence = read_wizard_callout(view, dimension)
                        variables = evidence.get("variables") or read_callout_variables(dimension)
                    except Exception as error:
                        evidence = {"error": str(error)}
                        variables = []
                    rendered_parts = evidence.get("rendered_text_parts") or []
                    if rendered_parts:
                        dimension_record["hole_callout_text_parts"] = rendered_parts
                    text_parts = [part["text"] for part in rendered_parts]
                    if not text_parts and dimension_record["text"]:
                        text_parts = [dimension_record["text"]]
                    dimension_record["hole_callout_variables"] = variables
                    professional_annotations["hole_callouts"].append({
                        "kind": "hole_callout",
                        "sheet": dimension_record["sheet"],
                        "view": dimension_record["view"],
                        "semantic_view": dimension_record["semantic_view"],
                        "name": dimension_record["name"],
                        "text_parts": text_parts,
                        "variables": variables,
                        "box": dimension_record["box"],
                        **evidence,
                    })
            for note in _as_sequence(_safe_member(view, "GetNotes", default=[])):
                note_evidence = _note_evidence(note)
                note_text = str(note_evidence.get("text") or "").strip()
                owner_view_type = view_record["type"]
                is_view_label = owner_view_type in {2, 3} and (
                    not note_text or "<VLLABEL>" in str(_safe_member(note, "PropertyLinkedText") or note_text)
                )
                notes.append({
                    "sheet": str(sheet_name),
                    "owner_view": view_record["name"],
                    "owner_view_type": owner_view_type,
                    "note_kind": "view_label" if is_view_label else "note",
                    **note_evidence,
                })
            for table in _as_sequence(_safe_member(view, "GetTableAnnotations", default=[])):
                tables.append(_table_evidence(table, sheet_name))
    current_sheet = _safe_member(drawing_model, "GetCurrentSheet")
    template = _safe_member(current_sheet, "GetTemplateName", default="")
    paper_size = str(paper_size_hint or _paper_size_from_template(template) or "").upper() or None
    spec = PAPER_SIZES.get(paper_size)
    inferred_title_box = title_block_box
    if inferred_title_box is None and spec is not None:
        inferred_title_box = {
            "left": spec["width_m"] - 0.012 - 0.180,
            "bottom": 0.012,
            "right": spec["width_m"] - 0.012,
            "top": 0.067,
        }
    compact_template_name = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", Path(str(template or "")).stem.casefold())
    template_name = Path(str(template or "")).stem.casefold()
    gbt_candidate = (
        "gbt" in compact_template_name
        or "国标" in compact_template_name
        or bool(re.search(r"(?:^|[^a-z0-9])gb(?:t)?(?:[^a-z0-9]|$)", template_name, re.IGNORECASE))
    )
    outline_count = sum(item.get("box") is not None for item in views)
    dimension_box_count = sum(item.get("box") is not None for item in dimensions)
    native_dimension_box_count = sum(item.get("box_source") == "native" for item in dimensions)
    estimated_dimension_box_count = sum(item.get("box_source") == "estimated" and item.get("box") is not None for item in dimensions)
    low_confidence_dimension_box_count = sum(item.get("box_confidence") in {"low", "unavailable"} for item in dimensions)
    result = {
        "status": "pass" if views else "blocked",
        "stage": "review",
        "sheets": [str(item) for item in sheets],
        "views": views,
        "dimensions": dimensions,
        "notes": notes,
        "tables": tables,
        "professional_annotations": professional_annotations,
        "template_path": str(template or ""),
        "paper_size": paper_size,
        "sheet_size": {"width_m": spec["width_m"], "height_m": spec["height_m"]} if spec else None,
        "title_block": {
            "candidate": bool(template),
            "gbt_candidate": gbt_candidate,
            "content_verified": any(item.get("kind") == "title_block" and item.get("row_count", 0) > 0 for item in tables),
            "fields": {},
            "box": _normalise_box(title_block_box) if title_block_box is not None else inferred_title_box,
        },
        "view_count": len(views),
        "dimension_count": len(dimensions),
        "table_count": len(tables),
        "view_outline_count": outline_count,
        "dimension_box_count": dimension_box_count,
        "native_dimension_box_count": native_dimension_box_count,
        "estimated_dimension_box_count": estimated_dimension_box_count,
        "low_confidence_dimension_box_count": low_confidence_dimension_box_count,
        "manual_review_required": True,
        "retryable": not bool(views),
        "error_code": None if views else "DRAWING_VIEWS_MISSING",
        "checks": [
            {"id": "drawing-views", "status": "pass" if views else "fail", "message": "工程图包含视图" if views else "未读取到工程图视图"},
            {"id": "drawing-template", "status": "pass" if template else "warning", "message": "已读取图框模板" if template else "图框模板需要人工确认"},
            {"id": "drawing-a3-sheet", "status": "pass" if paper_size == "A3" else "warning", "message": "当前图幅识别为 A3" if paper_size == "A3" else "当前图幅不是 A3 或无法识别"},
            {"id": "drawing-gbt-template", "status": "pass" if gbt_candidate else "warning", "message": "模板名称是 GB/T 候选，内容仍需目视复核" if gbt_candidate else "未发现 GB/T 图框候选证据"},
            {"id": "drawing-dimensions", "status": "pass" if dimensions else "warning", "message": "已读取真实尺寸实体" if dimensions else "未读取到尺寸实体"},
            {"id": "drawing-view-outlines", "status": "pass" if views and outline_count == len(views) else "warning", "message": "已读取全部视图边界" if views and outline_count == len(views) else "部分视图缺少边界，无法完整检查碰撞"},
            {
                "id": "drawing-dimension-boxes",
                "status": "pass" if dimensions and native_dimension_box_count == len(dimensions) else "warning",
                "message": (
                    "已读取全部尺寸文字原生边界"
                    if dimensions and native_dimension_box_count == len(dimensions)
                    else f"原生边界 {native_dimension_box_count}/{len(dimensions)}，保守估算 {estimated_dimension_box_count}/{len(dimensions)}；估算不等于原生证据"
                ),
            },
        ],
    }
    return result


def auto_insert_center_marks(drawing_model, requirements) -> dict:
    """@brief 按视图自动插入中心标记，并以实体数量回读作为成功依据。"""
    requested = list(requirements or [])
    if not requested:
        return {
            "status": "not_requested",
            "requested": False,
            "requirements": [],
            "manual_review_required": False,
            "error_code": None,
        }

    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    sheet_views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
    mapped_views, diagnostics, mapping_method = _map_standard_views_from_sheet_views(sheet_views)
    drawing_path = str(_safe_member(drawing_model, "GetPathName", default="") or "")
    results = []
    for requirement in requested:
        requirement_id = str(requirement.get("id") or "")
        orientation = _normalise_orientation(requirement.get("view"))
        expected_count = int(requirement.get("count") or 0)
        targets = list(requirement.get("targets") or [])
        insert_type = 0
        for target in targets:
            insert_type |= AUTO_CENTER_MARK_TARGETS.get(str(target), 0)
        view = mapped_views.get(orientation)
        if view is None or not orientation or insert_type == 0 or expected_count <= 0:
            results.append({
                "id": requirement_id,
                "status": "failed",
                "view": orientation or str(requirement.get("view") or ""),
                "targets": targets,
                "expected_count": expected_count,
                "before_count": 0,
                "after_count": 0,
                "created_count": 0,
                "api_returned": None,
                "error_code": "DRAWING_CENTER_MARK_REQUIREMENT_UNRESOLVED",
            })
            continue

        before_count = len(_view_center_marks(view))
        api_returned = None
        error = None
        if before_count < expected_count:
            view_name = str(_safe_member(view, "Name", default="") or "")
            if view_name:
                _safe_member(drawing_model, "ActivateView", view_name)
            try:
                api_returned = bool(get_com_member(
                    view,
                    "AutoInsertCenterMarks2",
                    insert_type,
                    0,      # swCenterMarkConnectionLine_None
                    True,   # 线性槽使用槽中心
                    True,   # 圆弧槽使用槽中心
                    True,   # 使用文档默认尺寸与间隙
                    0.0,
                    0.0,
                    False,
                    True,
                    0.0,
                ))
            except Exception as exc:
                error = str(exc)
            _safe_member(drawing_model, "ForceRebuild3", False)
            _safe_member(drawing_model, "GraphicsRedraw2")
        after_count = len(_view_center_marks(view))
        passed = after_count >= expected_count
        failure_code = None
        if not passed:
            failure_code = (
                "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"
                if api_returned is True and not drawing_path
                else "DRAWING_CENTER_MARK_INSERT_OR_READBACK_FAILED"
            )
        results.append({
            "id": requirement_id,
            "status": "pass" if passed else "failed",
            "view": orientation,
            "actual_view": str(_safe_member(view, "Name", default="") or ""),
            "targets": targets,
            "insert_type": insert_type,
            "expected_count": expected_count,
            "before_count": before_count,
            "after_count": after_count,
            "created_count": max(0, after_count - before_count),
            "api_returned": api_returned,
            "error": error,
            "error_code": failure_code,
        })

    failed = [item for item in results if item["status"] != "pass"]
    aggregate_error = None
    if failed:
        aggregate_error = (
            "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"
            if all(item.get("error_code") == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED" for item in failed)
            else "DRAWING_CENTER_MARK_INSERT_OR_READBACK_FAILED"
        )
    return {
        "status": "failed" if failed else "pass",
        "requested": True,
        "requirements": results,
        "mapping_method": mapping_method,
        "mapping_diagnostics": diagnostics,
        "drawing_path": drawing_path,
        "manual_review_required": True,
        "retryable": aggregate_error == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED",
        "error_code": aggregate_error,
    }


def export_sheet_to_pdf(model, output_path, sheet_names=None, sw_app=None):
    """
    将工程图导出为 PDF

    参数:
        model: IModelDoc2（工程图文档）
        output_path: 输出 PDF 路径
        sheet_names: 图纸名称列表，None=所有图纸
        sw_app: 可选的 SldWorks.Application 对象；传入会话对象可避免 SW2024
            动态 IModelDoc2 未暴露 GetSldWorksObject 的兼容性问题。
    """
    sw = sw_app
    if sw is None:
        for prog_id in ("SldWorks.Application.32", "SldWorks.Application"):
            try:
                sw = _win32com.GetActiveObject(prog_id)
                break
            except Exception:
                continue
    if sw is None:
        return False
    try:
        pdf_data = get_com_member(sw, "GetExportFileData", 1)  # 1 = swExportPDFData
    except Exception:
        return False

    if sheet_names is None:
        drawing = model
        sheet_names = get_com_member(drawing, "GetSheetNames")

    try:
        pdf_data.SetSheets(0, sheet_names)  # 0 = swExportData_ExportSpecifiedSheets
    except Exception:
        return False

    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    success = model.Extension.SaveAs(output_path, 0, 1, pdf_data, errors, warnings)

    if success:
        print(f"PDF 导出成功: {output_path}")
    else:
        print(f"PDF 导出失败, 错误码: {errors.value}")
    return success


def setup_current_sheet(drawing_model, template_candidates, *, paper_size="A3", projection="first_angle",
                        require_gbt=True, remove_modified_notes=False) -> dict:
    """@brief 按 DrawingSpec 配置当前图纸页并回读基本配置证据。"""
    paper_size = str(paper_size).upper()
    projection = str(projection).lower()
    if paper_size not in PAPER_SIZES:
        raise ValueError(f"不支持的图幅: {paper_size}")
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection 必须是 first_angle 或 third_angle")
    selection = select_drawing_template(template_candidates, paper_size=paper_size, require_gbt=require_gbt)
    if not selection["selected"]:
        return {**selection, "status": "blocked", "stage": "preflight", "configured": False, "retryable": True}
    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    sheet_name = str(_safe_member(sheet, "GetName", default="") or "")
    if not sheet_name:
        return {**selection, "status": "blocked", "stage": "preflight", "configured": False, "error_code": "DRAWING_CURRENT_SHEET_MISSING"}
    try:
        configured = bool(get_com_member(
            drawing_model,
            "SetupSheet6",
            sheet_name,
            PAPER_SIZES[paper_size]["code"],
            12,
            1.0,
            1.0,
            projection == "first_angle",
            selection["selected"],
            0.0,
            0.0,
            "",
            remove_modified_notes,
            0.0,
            0.0,
            0.0,
            0.0,
            0,
            0,
        ))
    except Exception as exc:
        return {**selection, "status": "failed", "stage": "create", "configured": False, "projection": projection, "error_code": "DRAWING_SHEET_SETUP_FAILED", "error": str(exc)}
    return {
        **selection,
        "status": "pass" if configured else "failed",
        "stage": "create",
        "configured": configured,
        "paper_size": paper_size,
        "projection": projection,
        "sheet_name": sheet_name,
        "error_code": None if configured else "DRAWING_SHEET_SETUP_FAILED",
        "manual_review_required": True,
    }


def _outline_boxes(view_objects):
    """@brief 收集所有基础视图的原生轮廓；读取失败时跳过。"""
    boxes = []
    for view in view_objects.values():
        box = _normalise_box(_safe_member(view, "GetOutline"))
        if box is not None:
            boxes.append(box)
    return boxes


def _box_overlaps(box, others, gap=0.0):
    """@brief 判断候选视图框是否与已有视图或标题栏相交。"""
    for other in others:
        if (box["right"] + gap <= other["left"] or box["left"] >= other["right"] + gap
                or box["top"] + gap <= other["bottom"] or box["bottom"] >= other["top"] + gap):
            continue
        return True
    return False


def _pick_auxiliary_position(base_box, size, working, others, gap, margin=0.012, *, allow_overlap=True):
    """@brief 在基础视图右侧/下方/上方寻找第一个不重叠的放置点（米）。"""
    width, height = size
    center_x = (base_box["left"] + base_box["right"]) / 2.0
    center_y = (base_box["bottom"] + base_box["top"]) / 2.0
    candidates = [
        ("right_of_base", base_box["right"] + gap + width / 2.0, center_y),
        ("top_right_corner", working["right"] - margin - width / 2.0, working["top"] - margin - height / 2.0),
        ("below_base", center_x, base_box["bottom"] - gap - height / 2.0),
        ("above_base", center_x, base_box["top"] + gap + height / 2.0),
    ]
    fallback = None
    for label, cx, cy in candidates:
        box = {"left": cx - width / 2.0, "bottom": cy - height / 2.0, "right": cx + width / 2.0, "top": cy + height / 2.0}
        inside = (box["left"] >= working["left"] and box["right"] <= working["right"]
                  and box["bottom"] >= working["bottom"] and box["top"] <= working["top"])
        if not inside:
            continue
        if fallback is None:
            fallback = (label, cx, cy)
        if not _box_overlaps(box, others, gap):
            return label, cx, cy
    if fallback is not None and allow_overlap:
        return fallback
    return "unplaced", center_x, base_box["bottom"] - gap - height / 2.0


def _refine_isometric_position(view_objects, records, layout):
    view = view_objects["isometric"]
    box = _normalise_box(_safe_member(view, "GetOutline"))
    front_box = _normalise_box(_safe_member(view_objects["front"], "GetOutline"))
    others = _outline_boxes({key: item for key, item in view_objects.items() if key != "isometric"})
    gap = layout["gap_m"]
    if not box or not front_box or not _box_overlaps(box, others, gap):
        return
    width, height = box["right"] - box["left"], box["top"] - box["bottom"]
    placement, x, y = _pick_auxiliary_position(front_box, (width, height), layout["working_area"], others, gap,
                                                allow_overlap=False)
    if placement == "unplaced":
        return
    origin_x, origin_y = _view_position(view)
    center = _set_view_center(view, (origin_x + x - box["left"] - width / 2, origin_y + y - box["bottom"] - height / 2))
    record = next(item for item in records if item["name"] == VIEW_ORIENTATION_NAMES["isometric"])
    record.update(center=center, actual_center=center, layout_refined_from_native_outline=True)


def create_auxiliary_views(drawing_model, spec, layout, view_objects):
    """@brief 创建结构化剖视/局部视图；未显式给出的几何由布局推导并记录来源。"""
    from scripts.sw_drawing_views import _mapped_point, _sheet_to_sketch

    views_spec = dict(spec.get("views") or {})
    requested = [(kind, row) for kind in ("sections", "details")
                 for row in views_spec.get(kind) or [] if "parentView" not in row]
    if not requested:
        return {"status": "not_requested", "views": []}
    working = dict(layout.get("working_area") or {})
    gap = float(layout.get("gap_m") or 0.018)
    records = []
    for kind, row in requested:
        base_key = _normalise_orientation(row.get("baseView", "front"))
        base_view = view_objects.get(base_key)
        if base_view is None:
            raise RuntimeError(f"剖视/局部视图引用的基础视图不存在: {base_key}")
        base_name = str(_safe_member(base_view, "Name", default=""))
        base_box = _normalise_box(_safe_member(base_view, "GetOutline"))
        if base_box is None:
            raise RuntimeError(f"基础视图 {base_key} 缺少原生轮廓，无法定位剖切线/局部圆")
        others = _outline_boxes(view_objects)
        label = str(row.get("label") or row["id"])
        derived = {}
        # 视图草图的变换包含父视图的原点和比例。
        sheet_to_sketch = _sheet_to_sketch(base_view)
        if kind == "sections":
            local_line = row.get("lineMmLocal")
            if local_line is not None:
                # 画布直出的视图局部坐标（原点=视图中心），无需按基础视图中心换算
                line_local = [float(value) / 1000.0 for value in local_line]
                derived["lineMmLocal"] = "explicit_view_local"
            else:
                line_mm = row.get("lineMm")
                if line_mm is None:
                    x_mm = (base_box["left"] + base_box["right"]) * 500.0
                    line_mm = [x_mm, (base_box["bottom"] - gap) * 1000.0, x_mm, (base_box["top"] + gap) * 1000.0]
                    derived["lineMm"] = "vertical_through_base_center"
                # 图纸毫米坐标经父视图的实际变换（含原点与比例）换算为视图局部坐标。
                x1, y1, x2, y2 = (float(value) / 1000.0 for value in line_mm)
                start = _mapped_point((x1, y1, 0.0), sheet_to_sketch)
                end = _mapped_point((x2, y2, 0.0), sheet_to_sketch)
                line_local = [start[0], start[1], end[0], end[1]]
            size = (base_box["right"] - base_box["left"], base_box["top"] - base_box["bottom"])
            position_mm = row.get("positionMm")
            if position_mm is None:
                placement, cx, cy = _pick_auxiliary_position(base_box, size, working, others, gap)
                position_mm = [cx * 1000.0, cy * 1000.0]
                derived["positionMm"] = placement
            view = create_section_view(
                drawing_model,
                base_name,
                line_local,
                position_m=[float(value) / 1000.0 for value in position_mm],
                label=label,
                flip=bool(row.get("flip")),
                not_aligned=bool(row.get("notAligned")),
            )
        else:
            radius_mm = row.get("radiusMm")
            if radius_mm is None:
                radius_mm = max(2.0, min(10.0, min(base_box["right"] - base_box["left"], base_box["top"] - base_box["bottom"]) * 1000.0 * 0.2))
                derived["radiusMm"] = "auto_20_percent_of_base"
            local_center = row.get("centerMmLocal")
            if local_center is not None:
                center_local = [float(local_center[0]) / 1000.0, float(local_center[1]) / 1000.0]
                derived["centerMmLocal"] = "explicit_view_local"
            else:
                center_mm = row.get("centerMm")
                if center_mm is None:
                    center_mm = [(base_box["left"] + base_box["right"]) * 500.0, (base_box["bottom"] + base_box["top"]) * 500.0]
                    derived["centerMm"] = "base_center"
                # 图纸毫米坐标经父视图的实际变换（含原点与比例）换算为视图局部坐标。
                x, y = (float(value) / 1000.0 for value in center_mm)
                center = _mapped_point((x, y, 0.0), sheet_to_sketch)
                center_local = [center[0], center[1]]
            numerator, denominator = _scale_value(row.get("scale", "2:1"))
            scale_factor = numerator / denominator
            radius_m = float(radius_mm) / 1000.0 * sheet_to_sketch[12]
            diameter = 2.0 * radius_m * scale_factor
            size = (diameter, diameter)
            position_mm = row.get("positionMm")
            if position_mm is None:
                placement, cx, cy = _pick_auxiliary_position(base_box, size, working, others, gap)
                position_mm = [cx * 1000.0, cy * 1000.0]
                derived["positionMm"] = placement
            view = create_detail_view(
                drawing_model,
                base_name,
                center_local,
                radius_m,
                position_m=[float(value) / 1000.0 for value in position_mm],
                label=label,
                scale=(numerator, denominator),
                style=int(row.get("style", 0)),
                show_type=int(row.get("showType", 1)),
            )
        records.append({
            "id": row["id"],
            "kind": kind,
            "base_view": base_key,
            "label": label,
            "name": str(_safe_member(view, "Name", default="")),
            "type": get_com_member(view, "Type"),
            "derived": derived,
        })
    return {"status": "pass", "views": records}


def _validate_auxiliary_view_requests(views, standard_keys):
    """@brief 校验结构化剖视/局部视图请求；几何缺省值由布局阶段确定。"""
    issues = []
    seen = set()
    definitions = {
        "sections": ({"id", "baseView", "label", "positionMm", "lineMm", "lineMmLocal", "flip", "notAligned"}, "剖视"),
        "details": ({"id", "baseView", "label", "positionMm", "centerMm", "centerMmLocal", "radiusMm", "scale", "style", "showType"}, "局部视图"),
    }
    for kind, (fields, label) in definitions.items():
        rows = views.get(kind)
        if rows is None:
            continue
        if not isinstance(rows, list):
            issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": f"views.{kind}", "message": f"{label}请求必须是数组。"})
            continue
        for index, row in enumerate(rows):
            path = f"views.{kind}[{index}]"
            if not isinstance(row, dict):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path, "message": f"{label}请求必须是对象。"})
                continue
            view_id = row.get("id")
            if not isinstance(view_id, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,15}", view_id):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".id", "message": f"{label}必须提供 1..16 位字母开头的唯一 id。"})
            elif view_id.casefold() in seen:
                code = "DRAWING_AUXILIARY_VIEW_ID_DUPLICATE" if "parentView" in row else "DRAWING_AUXILIARY_VIEW_SPEC_INVALID"
                issues.append({"code": code, "path": path + ".id", "message": f"{label} id 重复: {view_id}"})
            else:
                seen.add(view_id.casefold())
            if "parentView" in row:
                continue
            unknown = sorted(set(row) - fields)
            if unknown:
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path, "fields": unknown, "message": f"{label}请求包含未支持字段。"})
            base_view = _normalise_orientation(row.get("baseView", "front"))
            if base_view not in standard_keys or base_view == "isometric":
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".baseView", "message": f"{label}必须引用已请求的正交标准视图。"})
            for field in ("positionMm", "centerMm"):
                if field in row and not _is_point_mm(row[field]):
                    issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": f"{path}.{field}", "message": "位置必须是 2 个非负毫米数值。"})
            if kind == "sections" and "lineMm" in row and not _is_line_mm(row["lineMm"]):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".lineMm", "message": "剖切线必须是 4 个毫米数值且长度大于零。"})
            if kind == "details" and "radiusMm" in row:
                radius = row["radiusMm"]
                if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
                    issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".radiusMm", "message": "局部圆半径必须为正数。"})
            if kind == "details" and "scale" in row and not _is_scale_value(row["scale"]):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".scale", "message": "局部视图比例必须是正数或 N:M 形式。"})
            for field in ("flip", "notAligned"):
                if field in row and not isinstance(row[field], bool):
                    issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": f"{path}.{field}", "message": f"{field} 必须为布尔值。"})
    return issues


def _is_point_mm(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(item) and item >= 0 for item in value))


def _is_line_mm(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return False
    if not all(not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(item) for item in value):
        return False
    return not (math.isclose(value[0], value[2], abs_tol=1e-9) and math.isclose(value[1], value[3], abs_tol=1e-9))


def _is_scale_value(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value > 0
    if isinstance(value, str):
        match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*", value)
        return bool(match) and float(match[1]) > 0 and float(match[2]) > 0
    return False


def _scale_value(value):
    """@brief 将 2 / "2:1" / "1:2" 统一为分子分母。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ratio = Fraction(float(value)).limit_denominator(1000)
        return ratio.numerator, ratio.denominator
    numerator, denominator = re.split(r"\s*:\s*", str(value).strip())
    return float(numerator), float(denominator)


def validate_generic_drawing_generation(spec) -> dict:
    """@brief 在修改文档前声明通用生成器无法可靠执行的 DrawingSpec 字段。"""
    issues = []
    views = dict(spec.get("views") or {})
    standard_keys = [name for name in VIEW_KEYS if name in views]
    if "front" not in standard_keys:
        issues.append({
            "code": "DRAWING_STANDARD_VIEW_SET_UNSUPPORTED",
            "path": "views",
            "message": "通用生成器要求主视图 front 必须存在；top/bottom/left/right/isometric 可选。",
        })
    from scripts.sw_drawing_native import validate_native_requests, _position
    from scripts.sw_drawing_views import validate_view_requests
    configured_views = [name for name in standard_keys if views.get(name)
                        and (set(views[name]) - ({"positionMm", "orientation"} if name == "front" else {"positionMm"})
                             or ("positionMm" in views[name] and not _position(views[name]["positionMm"]))
                             or ("orientation" in views[name] and views[name]["orientation"] != "auto"))]
    if configured_views:
        issues.append({
            "code": "DRAWING_VIEW_OPTIONS_UNSUPPORTED",
            "path": "views",
            "views": configured_views,
            "message": "标准视图支持显式 positionMm，主视图可选择 orientation=auto。",
        })
    issues.extend(_validate_auxiliary_view_requests(views, set(standard_keys)))
    issues.extend(validate_view_requests(spec, PAPER_SIZES))
    issues.extend(validate_native_requests(spec))
    professional_annotations = dict(spec.get("professionalAnnotations") or {})
    unsupported_professional_fields = sorted(
        name for name, values in professional_annotations.items()
        if name not in {"centerMarks", "datums", "geometricTolerances", "holeCallouts"} and values
    )
    if unsupported_professional_fields:
        issues.append({
            "code": "DRAWING_PROFESSIONAL_ANNOTATIONS_UNSUPPORTED",
            "path": "professionalAnnotations",
            "fields": unsupported_professional_fields,
            "message": "请求的专业标注需要专项脚本。",
        })
    title_fields = sorted(set((spec.get("titleBlock") or {})) - {"required", "format"})
    if title_fields:
        issues.append({
            "code": "DRAWING_TITLE_BLOCK_FIELDS_UNSUPPORTED",
            "path": "titleBlock",
            "fields": title_fields,
            "message": "通用生成器尚不能绑定标题栏业务字段。",
        })
    if spec.get("sheetMetal"):
        issues.append({
            "code": "DRAWING_SHEET_METAL_OPTIONS_UNSUPPORTED",
            "path": "sheetMetal",
            "message": "通用生成器尚不能执行展开图、折弯表或钣金专用选项。",
        })
    return {
        "status": "blocked" if issues else "pass",
        "stage": "capability_preflight",
        "issues": issues,
        "error_code": "DRAWING_SPEC_CAPABILITY_UNSUPPORTED" if issues else None,
        "manual_review_required": bool(issues),
    }


def generate_drawing_from_spec(drawing_model, spec, source_model_path, template_candidates=None, *, sw_app=None,
                               initial_save_path=None, evidence_context=None, fresh_drawing=False) -> dict:
    """@brief 按已校验 DrawingSpec 创建标准工程图结构和制造标注入口。"""
    capability = validate_generic_drawing_generation(spec)
    if capability["status"] != "pass":
        return capability
    from scripts.sw_drawing_native import requires_native_drawing
    from scripts.sw_drawing_views import auto_front_requested, create_derived_views, requires_view_automation
    professional_annotations = spec.get("professionalAnnotations") or {}
    hole_requests = professional_annotations.get("holeCallouts") or []
    view_automation = requires_view_automation(spec)
    native_requested = requires_native_drawing(spec) or view_automation
    if native_requested:
        from scripts.drawing_spec import validate_drawing_spec
        validation = validate_drawing_spec(spec)
        if validation["status"] == "blocked":
            return validation
        revision = str(_safe_member(sw_app, "RevisionNumber", default="") or "")
        if revision.split(".")[0] != "34" or initial_save_path is None or evidence_context is None:
            return {"status": "blocked", "stage": "capability_preflight", "error_code": "DRAWING_NATIVE_CONTEXT_REQUIRED",
                    "message": "原生标注和派生视图需要 SW2026 受控出图包完成保存重开核验。", "manual_review_required": True}
    main_view_selection = (evidence_context or {}).get("main_view_selection")
    if auto_front_requested(spec) and not main_view_selection:
        return {"status": "blocked", "stage": "planning", "error_code": "DRAWING_MAIN_VIEW_SELECTION_REQUIRED",
                "message": "自动主视需要受控出图包回读模型候选视图。", "manual_review_required": True}
    paper_size = str(spec.get("paperSize", "A3")).upper()
    projection = str(spec.get("projection", "first_angle")).lower()
    model_size_mm = spec.get("modelSizeMm")
    if not isinstance(model_size_mm, (list, tuple)) or len(model_size_mm) != 3:
        return {
            "status": "blocked",
            "stage": "planning",
            "error_code": "DRAWING_MODEL_SIZE_MISSING",
            "message": "底层生成器需要 modelSizeMm 才能布局。零件省略该字段时，请走受控出图包回读源模型。",
            "manual_review_required": True,
        }
    candidates = list(template_candidates or spec.get("templateCandidates") or [])
    sheet_setup = setup_current_sheet(
        drawing_model,
        candidates,
        paper_size=paper_size,
        projection=projection,
        require_gbt=spec.get("standard") == "GB_T",
        # 新图纸更换图框时，清除文档模板带入的旧分区注释。
        remove_modified_notes=fresh_drawing,
    )
    if sheet_setup.get("status") != "pass":
        return {"status": sheet_setup.get("status", "blocked"), "stage": "sheet", "sheetSetup": sheet_setup, "error_code": sheet_setup.get("error_code"), "manual_review_required": True}
    model_size_m = tuple(float(value) / 1000.0 for value in model_size_mm)
    if main_view_selection:
        model_size_m = tuple(value / 1000.0 for value in main_view_selection["selected"]["layoutSizeMm"])
    requested_scale = spec.get("scale")
    import_model_dimensions = spec.get("insertModelDimensions", True) and not (spec.get("requiredDimensions") or hole_requests)
    layout = plan_standard_view_layout(
        model_size_m,
        views=[key for key in VIEW_KEYS if key in (spec.get("views") or {})],
        paper_size=paper_size,
        projection=projection,
        requested_scale=requested_scale,
        gap_m=0.055 if spec.get("requiredDimensions") or hole_requests else 0.018,
        annotation_clearance_m=0.020 if requested_scale is None and import_model_dimensions else 0.0,
    )
    if layout.get("status") != "pass":
        return {"status": "blocked", "stage": "layout", "sheetSetup": sheet_setup, "layout": layout, "error_code": layout.get("error_code"), "manual_review_required": True}
    if main_view_selection:
        views = _create_oriented_standard_views(drawing_model, str(source_model_path), layout, main_view_selection)
    else:
        views = create_adaptive_standard_views(drawing_model, str(source_model_path), layout)
    if views.get("status") != "pass":
        return {"status": "failed", "stage": "views", "sheetSetup": sheet_setup, "layout": layout, "views": views, "error_code": views.get("error_code"), "manual_review_required": True}
    from scripts.sw_drawing_native import map_views, create_dimensions, create_professional_annotations
    view_objects = map_views(drawing_model, views)
    missing_views = [record["view_key"] for record in layout["views"] if record["view_key"] not in view_objects]
    if missing_views:
        return {
            "status": "failed",
            "stage": "views",
            "error_code": "DRAWING_VIEW_READBACK_INCOMPLETE",
            "missing_views": missing_views,
            "sheetSetup": sheet_setup,
            "layout": layout,
            "views": views,
            "manual_review_required": True,
        }
    for key, view in view_objects.items():
        if (spec.get("views", {}).get(key) or {}).get("positionMm"):
            position = [value / 1000 for value in spec["views"][key]["positionMm"]]
            view.Position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, position)
            if any(abs(actual - intended) > 1e-7 for actual, intended in zip(get_com_member(view, "Position")[:2], position)):
                raise RuntimeError("标准视图位置设置未生效")
            for records in (layout["views"], views["views"]):
                for record in records:
                    if _normalise_orientation(record["name"]) == key:
                        record.update(center=position, actual_center=position, explicit_position=True)
    auxiliary = {"status": "not_requested", "views": []}
    if (spec.get("views") or {}).get("sections") or (spec.get("views") or {}).get("details"):
        try:
            auxiliary = create_auxiliary_views(drawing_model, spec, layout, view_objects)
        except Exception as error:
            return {
                "status": "failed",
                "stage": "auxiliary_views",
                "error_code": "DRAWING_AUXILIARY_VIEW_CREATE_FAILED",
                "message": f"{type(error).__name__}: {error}",
                "sheetSetup": sheet_setup,
                "layout": layout,
                "views": views,
                "auxiliaryViews": auxiliary,
                "manual_review_required": True,
            }
    if view_automation:
        # swDisplayOrigins (6), swDetailingNoOptionSpecified (0)。只设置当前图纸。
        extension = get_com_member(drawing_model, "Extension")
        if not get_com_member(extension, "SetUserPreferenceToggle", 6, 0, False):
            raise RuntimeError("无法隐藏新图纸的视图原点")
    if initial_save_path is not None:
        sheet = get_com_member(drawing_model, "GetCurrentSheet")
        numerator, denominator = layout["scale_ratio"]
        if not get_com_member(sheet, "SetScale", float(numerator), float(denominator), False, False):
            raise RuntimeError("图纸比例设置失败")
        properties = get_com_member(sheet, "GetProperties2")
        if len(properties) != 8 or abs(properties[2] / properties[3] - numerator / denominator) > 1e-8:
            raise RuntimeError("图纸比例回读与计划不一致")
        try:
            from scripts.sw_connect import save_document
            if not save_document(drawing_model, str(initial_save_path)):
                raise RuntimeError("工程图初次保存失败")
        except Exception as error:
            return {"status": "failed", "stage": "initial_save", "error_code": "DRAWING_INITIAL_SAVE_FAILED", "message": str(error), "manual_review_required": True}
    center_marks = auto_insert_center_marks(drawing_model, professional_annotations.get("centerMarks"))
    if center_marks.get("status") == "failed":
        save_required = center_marks.get("error_code") == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"
        return {
            "status": "blocked" if save_required else "failed",
            "stage": "professional_annotations",
            "professionalAnnotations": {"centerMarks": center_marks},
            "sheetSetup": sheet_setup,
            "layout": layout,
            "views": views,
            "error_code": center_marks.get("error_code"),
            "retryable": bool(center_marks.get("retryable")),
            "manual_review_required": True,
        }
    derived_views = create_derived_views(drawing_model, spec["views"], view_objects)
    hole_records, location_dimensions = {}, []
    if hole_requests:
        from scripts.sw_drawing_hole_callout import create_wizard_callouts
        hole_records, location_dimensions = create_wizard_callouts(drawing_model, hole_requests, view_objects, sw_app)
    dimension_rows = [*(spec.get("requiredDimensions") or []), *location_dimensions]
    dimensions = create_dimensions(drawing_model, dimension_rows, view_objects) if dimension_rows else {}
    dimension_result = bool(dimensions) or (import_model_dimensions and insert_dimensions(drawing_model))
    arrangement = {"status": "pass", "method": "explicit_positions"} if dimensions else auto_arrange_drawing_dimensions(drawing_model) if dimension_result else {"status": "review_required", "error_code": "DRAWING_DIMENSIONS_NOT_REQUESTED"}
    native_records = []
    if any(professional_annotations.get(key) for key in ("datums", "geometricTolerances")):
        paper = PAPER_SIZES[paper_size]
        native_records = create_professional_annotations(drawing_model, professional_annotations, views, sw_app, dimensions, (paper["width_m"], paper["height_m"]))
    if evidence_context is not None:
        evidence_context.update(dimensions=dimensions, native_records=native_records, hole_records=hole_records)
    bom_spec = spec.get("bom") or {}
    bom_requested = bool(bom_spec.get("required")) or spec.get("documentType") == "assembly"
    bom_result = {"requested": bom_requested, "created": False, "status": "not_requested"}
    if bom_requested:
        template_path = str(bom_spec.get("templatePath") or "")
        if not template_path or not Path(template_path).expanduser().is_file():
            return {"status": "blocked", "stage": "bom", "error_code": "DRAWING_BOM_TEMPLATE_MISSING", "message": "BOM 已要求但模板不存在，不能伪造表格交付。", "sheetSetup": sheet_setup, "layout": layout, "views": views, "manual_review_required": True}
        position = bom_spec.get("positionMm") or [250.0, 45.0]
        bom_table = insert_bom_table(drawing_model, template_path, float(position[0]) / 1000.0, float(position[1]) / 1000.0, int(bom_spec.get("bomType", 1)), str(bom_spec.get("configuration", "")))
        bom_result = {"requested": True, "created": bom_table is not None, "status": "pass" if bom_table is not None else "failed", "template_path": template_path, "position_mm": position, "error_code": None if bom_table is not None else "DRAWING_BOM_INSERT_FAILED"}
        if bom_table is None:
            return {"status": "failed", "stage": "bom", "bom": bom_result, "sheetSetup": sheet_setup, "layout": layout, "views": views, "manual_review_required": True}
    notes = []
    for index, note_text in enumerate(spec.get("notes") or []):
        note_result = add_note(drawing_model, 0.02, 0.02 + index * 0.006, str(note_text))
        notes.append(note_result)
        if note_result.get("status") != "pass":
            return {
                "status": "failed",
                "stage": "notes",
                "error_code": note_result.get("error_code") or "DRAWING_NOTE_COM_EVIDENCE_MISSING",
                "notes": notes,
                "sheetSetup": sheet_setup,
                "layout": layout,
                "views": views,
                "manual_review_required": True,
            }
    structure = inspect_drawing_structure(
        drawing_model,
        paper_size_hint=paper_size,
        title_block_box=layout.get("title_block_box"),
    )
    status = "pass" if structure.get("status") == "pass" and dimension_result else "review_required"
    return {
        "status": status,
        "stage": "review",
        "source_model": str(source_model_path),
        "standard": spec.get("standard"),
        "projection": projection,
        "sheetSetup": sheet_setup,
        "layout": layout,
        "views": views,
        "auxiliaryViews": auxiliary,
        "mainViewSelection": main_view_selection,
        "derivedViews": derived_views,
        "professionalAnnotations": {"centerMarks": center_marks, "holeLocationDimensions": location_dimensions},
        "dimensions": {"inserted": bool(dimension_result), "arrangement": arrangement},
        "bom": bom_result,
        "notes": notes,
        "structure": structure,
        "manual_review_required": True,
        "error_code": None if status == "pass" else "DRAWING_GENERATION_REVIEW_REQUIRED",
    }


def generate_drawing_package(spec_source, output_dir, drawing_filename="drawing.slddrw", *, overwrite=False):
    """完整受控入口；CLI、Skill 和现有 MCP 出图工具共用。"""
    from scripts.sw_drawing_package import generate_package
    return generate_package(spec_source, output_dir, drawing_filename, overwrite=overwrite)
