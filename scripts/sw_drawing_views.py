"""从模型选择主视方向，创建并核验 SolidWorks 派生视图。"""
from __future__ import annotations

from fractions import Fraction
import json
import math

from scripts.sw_connect import create_empty_dispatch_variant, get_com_member

# CreateDrawViewFromModelView3 需要模型保存的本地化视图名。
_MODEL_VIEW_NAMES = {
    "front": {"*front", "*前视"},
    "top": {"*top", "*上视", "*俯视"},
    "right": {"*right", "*右视"},
    "back": {"*back", "*后视"},
    "bottom": {"*bottom", "*下视", "*仰视"},
    "left": {"*left", "*左视"},
}
STANDARD_ROLES = {role: role.capitalize() for role in ("front", "top", "bottom", "left", "right", "isometric")}
DERIVED_VIEW_TYPES = {"sections": 2, "details": 3}  # swDrawingSectionView, swDrawingDetailView


def auto_front_requested(spec):
    return ((spec.get("views") or {}).get("front") or {}).get("orientation") == "auto"


def _model_view_requests(views):
    for collection in DERIVED_VIEW_TYPES:
        rows = views.get(collection)
        if isinstance(rows, list):
            for index, row in enumerate(rows):
                if isinstance(row, dict) and "parentView" in row:
                    yield collection, index, row


def requires_view_automation(spec):
    return auto_front_requested(spec) or any(_model_view_requests(spec.get("views") or {}))


def detail_scale_ratio(value):
    try:
        if isinstance(value, str):
            numerator, denominator = value.split(":")
            scale = Fraction(numerator.strip()) / Fraction(denominator.strip())
        else:
            scale = Fraction(str(value))
        ratio = scale.limit_denominator(1000)
        if ratio <= 0 or not math.isfinite(float(ratio)):
            raise ValueError()
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        raise ValueError("局部放大比例必须为有限正数") from error
    return [ratio.numerator, ratio.denominator]


def validate_view_requests(spec, paper_sizes):
    """在修改文档前检查自动主视及模型坐标派生视图。"""
    views = spec.get("views") or {}
    requests = list(_model_view_requests(views))
    if not auto_front_requested(spec) and not requests:
        return []
    from jsonschema import Draft202012Validator
    from scripts.drawing_spec import SCHEMA_PATH

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    issues = []
    if spec.get("documentType") != "part":
        issues.append({"code": "DRAWING_NATIVE_VIEWS_PART_REQUIRED", "path": "documentType",
                       "message": "自动主视、剖视和局部放大当前适用于单零件"})
    sheet = paper_sizes.get(spec.get("paperSize"))
    validators = {
        collection: Draft202012Validator({"$defs": schema["$defs"], "properties": schema["properties"],
                                         "$ref": f"#/$defs/{definition}"})
        for collection, definition in (("sections", "modelSectionView"), ("details", "modelDetailView"))
    }
    for collection, index, row in requests:
        path = f"views.{collection}[{index}]"
        if not validators[collection].is_valid(row):
            issues.append({"code": "DRAWING_REQUESTED_VIEWS_UNSUPPORTED", "path": path,
                           "message": "剖视和局部放大需要父视图、模型坐标和明确图纸位置"})
            continue
        if row["parentView"] not in views:
            issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".parentView",
                           "message": "派生视图必须引用已请求的正交标准视图"})
        if sheet and any(value >= sheet[axis] * 1000 for value, axis in zip(row["positionMm"], ("width_m", "height_m"))):
            issues.append({"code": "DRAWING_POSITION_OUTSIDE_SHEET", "path": path + ".positionMm",
                           "message": "派生视图位置必须位于图幅内"})
        if collection == "details":
            try:
                detail_scale_ratio(row["scale"])
            except ValueError as error:
                issues.append({"code": "DRAWING_DETAIL_SCALE_INVALID", "path": path + ".scale", "message": str(error)})
    return issues


def _orientation(value):
    name = str(value or "").strip().casefold()
    return next((direction for direction, names in _MODEL_VIEW_NAMES.items() if name in names), None)


def _scale(view):
    numerator, denominator = get_com_member(view, "ScaleRatio")
    scale = numerator / denominator
    if not math.isfinite(scale) or scale <= 0:
        raise RuntimeError("无法回读有效视图比例")
    return scale


def _transform_data(transform):
    data = tuple(get_com_member(transform, "ArrayData"))
    if len(data) != 16 or any(not math.isfinite(value) for value in data) or data[12] <= 0:
        raise RuntimeError("无法回读有效的视图坐标变换")
    return data


def _model_to_sheet(view):
    return _transform_data(get_com_member(view, "ModelToViewTransform"))


def _mapped_point(point, transform):
    return tuple(
        sum(point[axis] * transform[3 * axis + index] for axis in range(3)) * transform[12] + transform[9 + index]
        for index in range(3)
    )


def _oriented_model_size(size_mm, rotation):
    # IMathTransform 的前三行给出模型各坐标轴在新坐标系中的方向。
    return [sum(abs(rotation[3 * axis + index]) * size_mm[axis] for axis in range(3)) for index in range(3)]


def _view_visible_edges(view):
    components = get_com_member(view, "GetVisibleComponents") or ()
    if len(components) != 1:
        raise RuntimeError("不能确认单零件视图的可见几何")
    count = get_com_member(view, "GetVisibleEntityCount2", components[0], 1)  # swViewEntityType_Edge
    if not isinstance(count, int) or count <= 0:
        raise RuntimeError("视图没有可回读的可见边")
    return count


def select_main_view(drawing, model, source_path, model_size_mm, configuration):
    """在独立暂态图纸上比较六个标准方向的原生可见边，优先保留可见形状信息。"""
    import pythoncom
    from win32com.client import VARIANT

    available = {}
    for name in get_com_member(model, "GetModelViewNames") or ():
        direction = _orientation(name)
        if direction and direction in available:
            raise ValueError("源模型的标准视图名称不唯一")
        if direction:
            available[direction] = name
    if set(available) != set(_MODEL_VIEW_NAMES):
        raise ValueError("无法识别源模型的六个本地化标准视图名称")
    views = []
    for direction in _MODEL_VIEW_NAMES:
        name = available[direction]
        view = get_com_member(drawing, "CreateDrawViewFromModelView3", source_path, name, 0.15, 0.15, 0.0)
        if view is None or get_com_member(view, "ReferencedConfiguration") != configuration:
            raise RuntimeError(f"无法为源配置创建主视候选 {name}")
        view.UseSheetScale = 0
        view.ScaleRatio = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (1.0, 1.0))
        if not get_com_member(view, "SetDisplayMode3", False, 2, False, True):  # swViewDisplayMode_HiddenLinesRemoved
            raise RuntimeError(f"无法读取候选 {name} 的消隐线轮廓")
        views.append((direction, name, view))
    if not get_com_member(drawing, "ForceRebuild3", False):
        raise RuntimeError("主视候选视图重建失败")
    candidates = []
    for direction, name, view in views:
        if _orientation(get_com_member(view, "GetOrientationName")) != direction or get_com_member(view, "GetDisplayMode") != 2:
            raise RuntimeError(f"主视候选 {name} 的方向或消隐模式回读不一致")
        left, bottom, right, top = get_com_member(view, "GetOutline")
        area = (right - left) * (top - bottom) / _scale(view) ** 2
        candidate = {"orientation": direction, "modelViewName": name, "visibleEdges": _view_visible_edges(view),
                     "outlineAreaM2": round(area, 12), "layoutSizeMm": _oriented_model_size(model_size_mm, _model_to_sheet(view))}
        if not math.isfinite(area) or area <= 0:
            raise RuntimeError(f"主视候选 {name} 的包围轮廓不可用")
        candidates.append(candidate)
    selected = max(candidates, key=lambda candidate: (candidate["visibleEdges"], candidate["outlineAreaM2"]))
    return {"method": "visible_edges_then_outline_area", "selected": selected, "candidates": candidates}


def _view_axes(view):
    rotation = _model_to_sheet(view)
    return tuple(rotation[index:9:3] for index in range(3))


def _view_name(view):
    return str(get_com_member(view, "Name") or "")


def verify_projected_views(views, selection, projection):
    from scripts.sw_drawing_native import orientation

    front = views["front"]
    name = _view_name(front)
    if get_com_member(front, "Type") != 7 or _orientation(get_com_member(front, "GetOrientationName")) != selection["selected"]["orientation"]:
        raise RuntimeError("原生主视方向与候选选择不一致")
    x_axis, y_axis, normal = _view_axes(front)
    neg_x, neg_y, inward = (tuple(-value for value in axis) for axis in (x_axis, y_axis, normal))
    expected_projections = {
        "top": (1, 1, (x_axis, inward, y_axis)),
        "bottom": (1, -1, (x_axis, normal, neg_y)),
        "right": (0, 1, (inward, y_axis, x_axis)),
        "left": (0, -1, (normal, y_axis, neg_x)),
    }
    front_position = get_com_member(front, "Position")
    side = -1 if projection == "first_angle" else 1
    for role, (moving_axis, direction, expected_axes) in expected_projections.items():
        if role not in views:
            continue
        view = views[role]
        base = get_com_member(view, "GetBaseView")
        if get_com_member(view, "Type") != 4 or base is None or _view_name(base) != name:
            raise RuntimeError(f"{role} 视图未关联主视图")
        actual = _view_axes(view)
        if any(not math.isclose(a, b, abs_tol=1e-7, rel_tol=0)
               for axis, expected in zip(actual, expected_axes) for a, b in zip(axis, expected)):
            raise RuntimeError(f"{role} 视图的原生投影方向不一致")
        position = get_com_member(view, "Position")
        if (abs(position[1 - moving_axis] - front_position[1 - moving_axis]) > 1e-5
                or side * direction * (position[moving_axis] - front_position[moving_axis]) <= 0):
            raise RuntimeError(f"{role} 视图的对齐或投影位置不一致")
    isometric = views.get("isometric")
    if isometric is not None and orientation(get_com_member(isometric, "GetOrientationName")) != "isometric":
        raise RuntimeError("原生等轴测视图的模型方向不一致")


def _sheet_to_sketch(view):
    sketch = get_com_member(view, "GetSketch")
    return _transform_data(get_com_member(sketch, "ModelToSketchTransform"))


def _millimetres_to_metres(point):
    return tuple(value / 1000.0 for value in point)


def _sketch_point(point):
    return [get_com_member(point, axis) for axis in ("X", "Y", "Z")]


def read_derived_view(view):
    """回读原生父子关系、可见几何及切线或局部圆的实际形状。"""
    native_type = get_com_member(view, "Type")
    if native_type not in (2, 3):
        return {}
    section = native_type == 2
    parent = get_com_member(view, "GetBaseView")
    owner = get_com_member(view, "GetSection" if section else "GetDetail")
    if parent is None or owner is None:
        raise RuntimeError("派生视图缺少原生父视图或轮廓对象")
    evidence = {
        "kind": "section" if section else "detail", "label": get_com_member(owner, "GetLabel"),
        "parentName": _view_name(parent), "positionM": list(get_com_member(view, "Position")[:2]),
        "scaleRatio": list(get_com_member(view, "ScaleRatio")), "parentScale": _scale(parent),
        "visibleEdges": _view_visible_edges(view), "modelToSheet": _model_to_sheet(view),
        "parentModelToSheet": _model_to_sheet(parent), "parentSheetToSketch": _sheet_to_sketch(parent),
    }
    if section:
        line = list(get_com_member(owner, "GetLineInfo") or ())
        if len(line) == 12:
            # 单段切线的每端包含切线端点和箭头起点。
            evidence["cutLineSketchM"] = [line[:3], line[6:9]]
        evidence["hatchCount"] = get_com_member(view, "GetFaceHatchCount")
    else:
        profile = get_com_member(owner, "GetProfileItems") or ()
        if len(profile) == 1:
            evidence["centerSketchM"] = _sketch_point(get_com_member(profile[0], "GetCenterPoint2"))
            evidence["radiusSketchM"] = get_com_member(profile[0], "GetRadius")
    return evidence


def _same_point(actual, expected, tolerance=1e-6):
    return isinstance(actual, (tuple, list)) and len(actual) == len(expected) and all(
        math.isclose(value, target, abs_tol=tolerance, rel_tol=0) for value, target in zip(actual, expected)
    )


def derived_view_matches(evidence, row, kind):
    """按实际原生对象核对标签、切线／圆和图纸放置位置。"""
    try:
        if evidence["kind"] != kind or evidence["label"] != row["id"] or evidence["visibleEdges"] <= 0:
            return False
        n, d = evidence["scaleRatio"]
        scale = n / d
        position = _millimetres_to_metres(row["positionMm"])
        point = _millimetres_to_metres(row["throughMm"] if kind == "section" else row["centerMm"])
        x, y, _ = _mapped_point(point, evidence["parentModelToSheet"])
        transform = evidence["parentSheetToSketch"]
        center = _mapped_point((x, y, 0.0), transform)
        if kind == "section":
            if (evidence["hatchCount"] <= 0 or not _same_point(evidence["positionM"], position, 1e-5)
                    or not math.isclose(scale, evidence["parentScale"], abs_tol=1e-8, rel_tol=0)):
                return False
            start, end = evidence["cutLineSketchM"]
            advance = (1.0, 0.0) if row["axis"] == "horizontal" else (0.0, 1.0)
            # 将切线两端换回图纸基向量对应的草图方向，确认经过指定模型点。
            second = _mapped_point((x + advance[0], y + advance[1], 0.0), transform)
            direction = [b - a for a, b in zip(center, second)]
            norm = math.sqrt(sum(value * value for value in direction))
            unit = [value / norm for value in direction]
            distances = []
            for endpoint in (start, end):
                delta = [b - a for a, b in zip(center, endpoint)]
                distance = sum(a * b for a, b in zip(delta, unit))
                if math.sqrt(sum((a - distance * b) ** 2 for a, b in zip(delta, unit))) > 1e-6:
                    return False
                distances.append(distance)
            return min(distances) <= 0 <= max(distances) and abs(distances[0] - distances[1]) > 1e-6
        n, d = detail_scale_ratio(row["scale"])
        wanted_radius = row["radiusMm"] / 1000.0 * evidence["parentScale"] * transform[12]
        actual_anchor = _mapped_point(point, evidence["modelToSheet"])[:2]
        return (scale > evidence["parentScale"] and math.isclose(scale, n / d, abs_tol=1e-8, rel_tol=0)
                and _same_point(evidence["centerSketchM"], center)
                and math.isclose(evidence["radiusSketchM"], wanted_radius, abs_tol=1e-6, rel_tol=0)
                and _same_point(actual_anchor, position, 1e-5))
    except (KeyError, ValueError, TypeError, ZeroDivisionError, IndexError):
        return False


def _move_detail_anchor(view, point, target):
    import pythoncom
    from win32com.client import VARIANT

    actual = _mapped_point(point, _model_to_sheet(view))[:2]
    if _same_point(actual, target, 1e-5):
        return
    position = get_com_member(view, "Position")
    view.Position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [
        position[index] + target[index] - actual[index] for index in range(2)
    ])


def create_derived_views(drawing, requests, views):
    """在父视图自己的草图坐标系内作图，再调用原生剖视或局部视图 API。"""
    model_requests = list(_model_view_requests(requests))
    if not model_requests:
        return []
    from scripts.sw_drawing import add_detail_view, add_section_view

    sketch_manager = get_com_member(drawing, "SketchManager")
    created = []
    for collection, _, row in model_requests:
        section = collection == "sections"
        parent = views[row["parentView"]]
        name = _view_name(parent)
        point = _millimetres_to_metres(row["throughMm"] if section else row["centerMm"])
        x, y, _ = _mapped_point(point, _model_to_sheet(parent))
        left, bottom, right, top = get_com_member(parent, "GetOutline")
        if not (left < x < right and bottom < y < top):
            raise ValueError(f"视图 {row['id']} 的目标投影超过父视图")
        transform = _sheet_to_sketch(parent)
        position = _millimetres_to_metres(row["positionMm"])
        get_com_member(drawing, "ClearSelection2", True)
        if not get_com_member(drawing, "ActivateView", name):
            raise RuntimeError("无法激活派生视图的父视图")
        if section:
            endpoints = (
                ((x, bottom - 0.004, 0.0), (x, top + 0.004, 0.0))
                if row["axis"] == "vertical"
                else ((left - 0.004, y, 0.0), (right + 0.004, y, 0.0))
            )
            first, second = (_mapped_point(endpoint, transform) for endpoint in endpoints)
            segment = get_com_member(sketch_manager, "CreateLine", *first, *second)
        else:
            numerator, denominator = detail_scale_ratio(row["scale"])
            parent_scale = _scale(parent)
            if numerator / denominator <= parent_scale:
                raise ValueError("局部视图比例必须大于父视图比例")
            center = _mapped_point((x, y, 0.0), transform)
            radius = row["radiusMm"] / 1000.0 * parent_scale * transform[12]
            segment = get_com_member(sketch_manager, "CreateCircleByRadius", *center, radius)
        if segment is None or not get_com_member(segment, "Select4", False, create_empty_dispatch_variant()):
            raise RuntimeError(f"无法选中 {row['id']} 的原生切线或局部圆")
        if section:
            view = add_section_view(drawing, *position, label=row["id"], options=1)
        else:
            view = add_detail_view(drawing, *position, label=row["id"], scale=(numerator, denominator), shape_intensity=0)
        if view is None or get_com_member(view, "Type") != DERIVED_VIEW_TYPES[collection]:
            raise RuntimeError(f"未生成原生派生视图 {row['id']}")
        if not section:
            _move_detail_anchor(view, point, position)
        created.append((row, name, view, "section" if section else "detail"))
    get_com_member(drawing, "ClearSelection2", True)
    if not get_com_member(drawing, "ForceRebuild3", False):
        raise RuntimeError("派生视图重建失败")
    result = []
    for row, parent_name, view, kind in created:
        evidence = read_derived_view(view)
        if evidence.get("parentName") != parent_name or not derived_view_matches(evidence, row, kind):
            raise RuntimeError(f"派生视图 {row['id']} 的切线、放大圆、位置或可见几何未通过回读")
        result.append({"spec": row, "kind": kind, "actualName": _view_name(view), "created": evidence})
    return result


def verify_derived_views(drawing, created, standard_views):
    if not created:
        return
    sheet = get_com_member(drawing, "GetCurrentSheet")
    actual = get_com_member(sheet, "GetViews") or ()
    for record in created:
        row = record["spec"]
        candidates = [view for view in actual if _view_name(view) == record["actualName"]]
        if len(candidates) != 1:
            raise RuntimeError(f"重开后无法确认派生视图 {row['id']} 的身份")
        evidence = read_derived_view(candidates[0])
        parent_name = _view_name(standard_views[row["parentView"]])
        if evidence.get("parentName") != parent_name or not derived_view_matches(evidence, row, record["kind"]):
            raise RuntimeError(f"重开后派生视图 {row['id']} 的原生关系、形状或比例不一致")
        record["reopened"] = evidence
