"""读取孔向导特征，在工程图中创建和验证关联的原生孔标注。"""
from __future__ import annotations

import math
import re

from scripts.sw_connect import get_com_member
from scripts.sw_document_data import _active_configuration_name
from scripts.sw_drawing_native import describe_target, orientation, select_drawing_edges, target_matches
from scripts.sw_edit import iter_features
from scripts.sw_gdt_copy import _persistent_id, _same_id, resolve_target

# swWzdHoleTypes_e。槽长使用端圆心距加槽宽，与原生孔标注采用的全长一致。
_WIZARD_TYPES = {
    14: ("counterbore_through", 1, "hw-cbdia",
         {"hw-thruholedia": "ThruHoleDiameter", "hw-cbdia": "CounterBoreDiameter", "hw-cbdepth": "CounterBoreDepth"}),
    22: ("blind_hole", 0, "hw-diam", {"hw-diam": "HoleDiameter", "hw-depth": "HoleDepth"}),
    69: ("blind_slot", 0, "hw-diam", {"hw-diam": "HoleDiameter", "hw-depth": "HoleDepth"}),
}
_HOLE_BINDING = "CAD_HOLE__"


def _wizard_feature(view, name):
    model = get_com_member(view, "ReferencedDocument")
    configuration = get_com_member(view, "ReferencedConfiguration")
    if get_com_member(model, "GetType") != 1 or not configuration or _active_configuration_name(model) != configuration:
        raise ValueError("孔标注要求视图引用单零件当前配置")
    features = [feature for feature in iter_features(model) if get_com_member(feature, "Name") == name]
    if len(features) != 1 or get_com_member(features[0], "GetTypeName2") != "HoleWzd":
        raise ValueError(f"找不到唯一的孔向导特征 {name!r}")
    definition = get_com_member(features[0], "GetDefinition")
    feature_type = get_com_member(definition, "Type")
    if feature_type not in _WIZARD_TYPES:
        raise ValueError(f"孔向导特征 {name!r} 的类型 {feature_type} 尚未验证")
    kind, end_condition, opening, properties = _WIZARD_TYPES[feature_type]
    quantity = get_com_member(definition, "GetSketchPointCount")
    if get_com_member(definition, "EndCondition") != end_condition or not isinstance(quantity, int) or quantity < 1:
        raise ValueError(f"无法确认 {name!r} 的孔终止条件或数量")
    sizes = {variable: get_com_member(definition, prop) * 1000.0 for variable, prop in properties.items()}
    if kind == "blind_slot":
        center_distance = get_com_member(definition, "Length") * 1000.0
        if quantity != 1 or not math.isfinite(center_distance) or center_distance <= 0:
            raise ValueError("原生槽标注要求单个直槽和有效的端圆心距")
        sizes["hw-slot-length"] = center_distance + sizes["hw-diam"]
    if any(not math.isfinite(value) or value <= 0 for value in sizes.values()):
        raise ValueError(f"无法回读 {name!r} 的孔向导尺寸")
    return {"name": name, "configuration": configuration, "kind": kind, "quantity": quantity,
            "opening_diameter_mm": sizes[opening], "sizes_mm": sizes}


def _opening_owner(edge):
    faces = get_com_member(edge, "GetTwoAdjacentFaces2") or ()
    if len(faces) != 2 or any(face is None for face in faces):
        return None
    features = [get_com_member(face, "GetFeature") for face in faces]
    wizard = [index for index, feature in enumerate(features)
              if feature is not None and get_com_member(feature, "GetTypeName2") == "HoleWzd"]
    if len(wizard) == 1 and get_com_member(get_com_member(faces[1 - wizard[0]], "GetSurface"), "IsPlane"):
        return str(get_com_member(features[wizard[0]], "Name"))
    return None


def _visible_openings(view, feature):
    components = get_com_member(view, "GetVisibleComponents") or ()
    if len(components) != 1:
        raise ValueError("孔标注需要单零件视图")
    openings = []
    for edge in get_com_member(view, "GetVisibleEntities2", components[0], 1) or ():
        curve = get_com_member(edge, "GetCurve")
        if not get_com_member(curve, "IsCircle"):
            continue
        values = get_com_member(curve, "CircleParams")
        if math.isclose(values[6] * 2000, feature["opening_diameter_mm"], abs_tol=1e-5, rel_tol=0) and _opening_owner(edge) == feature["name"]:
            target = {"kind": "circle", "centerMm": [value * 1000 for value in values[:3]], "radiusMm": values[6] * 1000}
            openings.append((target, edge))
    expected = 2 if feature["kind"] == "blind_slot" else feature["quantity"]
    centers = {tuple(round(value, 5) for value in target["centerMm"]) for target, _ in openings}
    if len(openings) != expected or len(centers) != expected:
        raise ValueError(f"特征 {feature['name']!r} 的可见入口边数量与孔向导不一致")
    if expected == 2 and feature["kind"] == "blind_slot":
        span = math.dist(*[target["centerMm"] for target, _ in openings]) + feature["opening_diameter_mm"]
        if not math.isclose(span, feature["sizes_mm"]["hw-slot-length"], abs_tol=1e-5, rel_tol=0):
            raise ValueError("槽两端圆弧的全长与孔向导不一致")
    return sorted(openings, key=lambda item: item[0]["centerMm"])


def read_callout_variables(display):
    """将孔标注变量转成可存储的数值和文字，不保留 COM 对象。"""
    result = []
    for variable in get_com_member(display, "GetHoleCalloutVariables", default=None) or ():
        if isinstance(variable, (str, int, float)):
            result.append(variable)
            continue
        kind = get_com_member(variable, "Type")
        name = str(get_com_member(variable, "VariableName")).casefold()
        if kind == 1:  # swCalloutVariableType_Length
            result.append({"name": name, "length_mm": get_com_member(variable, "Length") * 1000.0})
        elif kind == 2:
            result.append({"name": name, "angle_rad": get_com_member(variable, "Angle")})
        elif kind == 3:
            result.append({"name": name, "text": str(get_com_member(variable, "String") or "")})
    return result


def read_wizard_callout(view, display):
    """从原生孔标注回读关联特征、实际标注变量和渲染文字位置。"""
    annotation = get_com_member(display, "GetAnnotation")
    name = str(get_com_member(annotation, "GetName", default="") or "")
    if not name.startswith(_HOLE_BINDING):
        return {}
    target = describe_target(display)
    if get_com_member(display, "IsHoleCallout") is not True or get_com_member(annotation, "IsDangling") is not False or target.get("kind") != "circle":
        raise ValueError("原生孔标注的圆边关联缺失")
    edge, = get_com_member(annotation, "GetAttachedEntities3")
    feature = _wizard_feature(view, _opening_owner(edge))
    openings = _visible_openings(view, feature)
    if not any(target_matches(target, opening) for opening, _ in openings):
        raise ValueError("孔标注未关联孔向导的可见入口")
    variables = read_callout_variables(display)
    by_name = {item["name"]: item for item in variables if isinstance(item, dict)}
    for key, expected in feature["sizes_mm"].items():
        value = by_name.get(key, {}).get("length_mm")
        if not isinstance(value, (int, float)) or not math.isclose(value, expected, abs_tol=1e-5, rel_tol=0):
            raise ValueError(f"孔标注变量 {key} 与孔向导尺寸不一致")
    if feature["kind"] == "counterbore_through" and not by_name.get("hw-thru", {}).get("text"):
        raise ValueError("沉孔孔标注缺少贯穿语义")
    data = get_com_member(annotation, "GetDisplayData")
    parts = []
    for index in range(get_com_member(data, "GetTextCount")):
        text = str(get_com_member(data, "GetTextAtIndex", index) or "").strip()
        if text and not re.fullmatch(r"<[^>]+>", text):
            position = get_com_member(data, "GetTextPositionAtIndex", index)
            parts.append({"text": text, "position_m": list(position[:2])})
    if not parts:
        raise ValueError("无法回读孔标注的渲染文字")
    if feature["quantity"] > 1:
        prefix = re.match(r"\s*(\d+)\s*[Xx×]", parts[0]["text"])
        if not prefix or int(prefix[1]) != feature["quantity"]:
            raise ValueError("原生孔标注的数量与孔向导实例数不一致")
    return {"id": name[len(_HOLE_BINDING):], "source_feature": feature, "target": target,
            "entry_centers_mm": [opening["centerMm"] for opening, _ in openings],
            "variables": variables, "rendered_text_parts": parts}


def _location_dimensions(view, app, request, feature, target):
    locations = request.get("locations") or []
    if not locations:
        return []
    if feature["quantity"] != 1 or feature["kind"] == "blind_slot":
        raise ValueError("从基准边自动定位要求一个圆孔，槽和成组孔需明确定位尺寸")
    import pythoncom
    from win32com.client import VARIANT

    transform = get_com_member(view, "ModelToViewTransform")
    scale = get_com_member(transform, "ArrayData")[12]
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("无法确认定位尺寸的视图比例")
    utility = get_com_member(app, "GetMathUtility")
    if hasattr(utility, "_FlagAsMethod"):
        utility._FlagAsMethod("CreatePoint")

    def project(point_mm):
        coordinates = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(value / 1000 for value in point_mm))
        point = get_com_member(utility, "CreatePoint", coordinates)
        if hasattr(point, "_FlagAsMethod"):
            point._FlagAsMethod("MultiplyTransform")
        return get_com_member(get_com_member(point, "MultiplyTransform", transform), "ArrayData")

    center = project(target["centerMm"])
    dimensions = []
    for row in locations:
        datum = row["datumEdge"]
        resolve_target(view, datum)
        start, end = project(datum["startMm"]), project(datum["endMm"])
        axis = 0 if row["axis"] == "horizontal" else 1
        if abs(start[axis] - end[axis]) > 1e-8 or abs(start[1 - axis] - end[1 - axis]) <= 1e-8:
            raise ValueError(f"定位尺寸 {row['id']} 的基准边与量测方向不垂直")
        distance = abs(center[axis] - start[axis]) * 1000.0 / scale
        dimensions.append({"id": row["id"], "kind": "linear", "view": request["view"], "axis": row["axis"],
                           "targets": [datum, target], "valueMm": distance, "positionMm": row["positionMm"]})
    return dimensions


def create_wizard_callouts(drawing, rows, views, app):
    """先解析全部入口和基准边，再创建标注并返回关联尺寸计划。"""
    plan = []
    location_dimensions = []
    for row in rows:
        view = views[orientation(row["view"])]
        feature = _wizard_feature(view, row["featureName"])
        target, edge = _visible_openings(view, feature)[0]
        location_dimensions.extend(_location_dimensions(view, app, row, feature, target))
        plan.append((row, view, target, edge))
    result = {}
    extension = get_com_member(drawing, "Extension")
    for row, view, target, edge in plan:
        view_name = select_drawing_edges(drawing, view, [edge])
        x, y = (value / 1000 for value in row["positionMm"])
        display = get_com_member(drawing, "AddHoleCallout2", x, y, 0.0)
        get_com_member(drawing, "ClearSelection2", True)
        if display is None or get_com_member(display, "IsHoleCallout") is not True:
            raise RuntimeError("创建原生孔标注失败：" + row["id"])
        annotation = get_com_member(display, "GetAnnotation")
        if not get_com_member(annotation, "SetName", _HOLE_BINDING + row["id"]):
            raise RuntimeError("无法持久绑定孔标注 ID：" + row["id"])
        evidence = read_wizard_callout(view, display)
        if evidence.get("id") != row["id"] or not target_matches(target, evidence.get("target")):
            raise RuntimeError("孔标注 ID 或入口边回读不一致：" + row["id"])
        result[row["id"]] = {"object": annotation, "view": view_name, "evidence": evidence,
                             "persistent_id": _persistent_id(extension, annotation)}
    return result, location_dimensions


def verify_wizard_callouts(drawing, records, views):
    if not records:
        return
    extension = get_com_member(drawing, "Extension")
    by_name = {get_com_member(view, "Name"): view for view in views.values()}
    for identifier, record in records.items():
        view = by_name[record["view"]]
        matches = []
        for display in get_com_member(view, "GetDisplayDimensions") or ():
            annotation = get_com_member(display, "GetAnnotation")
            if get_com_member(annotation, "GetName") == _HOLE_BINDING + identifier:
                matches.append((display, annotation))
        if len(matches) != 1 or not _same_id(extension, record["persistent_id"], _persistent_id(extension, matches[0][1])):
            raise RuntimeError("重开后孔标注持久引用不一致：" + identifier)
        display, annotation = matches[0]
        actual = read_wizard_callout(view, display)
        expected = record["evidence"]
        if actual["source_feature"] != expected["source_feature"] or not target_matches(expected["target"], actual["target"]):
            raise RuntimeError("重开后孔标注的规格或入口边不一致：" + identifier)
        old_text = [entry["text"] for entry in expected["rendered_text_parts"]]
        new_text = [entry["text"] for entry in actual["rendered_text_parts"]]
        position = get_com_member(annotation, "GetPosition")
        if old_text != new_text or any(not math.isclose(a, b, abs_tol=1e-8, rel_tol=0) for a, b in zip(position, record["saved_position"], strict=True)):
            raise RuntimeError("重开后孔标注的文字或位置不一致：" + identifier)
